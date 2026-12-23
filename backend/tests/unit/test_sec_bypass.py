"""Nothing reaches SEC except through one gate, and the gate fails closed.

These check the source itself, and the conditions ``open_sec_gateway`` puts on the network
transport. Database lock time limits are checked against a server that never answers.
"""

from __future__ import annotations

import re
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine

from tests.conftest import BACKEND_DIR
from weekly_intel.collect import sec
from weekly_intel.collect.campaign import CampaignGuard, Grant, SecLedger
from weekly_intel.collect.http import SecHostRefusedError, _NotSec, build_client  # pyright: ignore[reportPrivateUsage]
from weekly_intel.collect.sec import (
    IdentityError,
    NoTransportError,
    SecIdentity,
    SecLock,
    SecLockNotHeldError,
    open_sec_gateway,
)

SOURCE = BACKEND_DIR / "src" / "weekly_intel"


def where(pattern: str) -> set[str]:
    """The source files that match ``pattern``."""
    found = re.compile(pattern)
    return {
        path.relative_to(SOURCE).as_posix()
        for path in SOURCE.rglob("*.py")
        if found.search(path.read_text(encoding="utf-8"))
    }


def test_only_the_gate_builds_the_network_transport() -> None:
    # http.py builds the network for other sources; that transport refuses every SEC host.
    assert where(r"_network_transport\b|HTTPTransport\b") == {"collect/sec.py", "collect/http.py"}


@pytest.mark.parametrize(
    "url",
    [
        "https://www.sec.gov/x",
        "https://data.sec.gov/x",
        "https://SEC.GOV./x",
        "http://efts.sec.gov/",
    ],
)
def test_the_client_for_other_sources_refuses_sec(url: str, no_network: None) -> None:
    client = build_client("weekly-intel tests t@weekly-intel.test")
    with client, pytest.raises(SecHostRefusedError):
        client.get(url)


def test_a_redirect_to_sec_from_another_source_is_refused(no_network: None) -> None:
    import httpx2

    class Elsewhere(httpx2.BaseTransport):
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(302, headers={"Location": "https://www.sec.gov/x"})

    guarded = _NotSec()
    calls: list[str] = []

    class Chain(httpx2.BaseTransport):
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            calls.append(str(request.url))
            if request.url.host.endswith("sec.gov"):
                return guarded.handle_request(request)
            return Elsewhere().handle_request(request)

    client = httpx2.Client(transport=Chain(), follow_redirects=True)
    with client, pytest.raises(SecHostRefusedError):
        client.get("https://fred.example.test/series")
    assert calls == ["https://fred.example.test/series", "https://www.sec.gov/x"]


def test_only_the_real_backend_opens_a_gateway_to_the_network() -> None:
    assert where(r"\bopen_sec_gateway\(") == {"collect/sec.py", "spike_a/real_sec.py"}


def test_only_the_command_line_chooses_real_mode() -> None:
    assert where(r"\bRealSec\(") == {"spike_a/cli.py"}


def test_only_the_runner_and_the_gateway_handle_guards() -> None:
    assert where(r"\bCampaignGuard\(") == {"spike_a/runner.py"}
    assert where(r"SecLedger\.create\(") == {"spike_a/runner.py", "spike_a/cli.py"}


def test_nothing_writes_an_authorization() -> None:
    """The program reads authorizations and prints a non-authorizing template, nothing more."""
    assert where(r'"permit_real_execution":\s*True') == set()
    assert where(r"authorization.*\.write_(text|bytes)\(") == set()


class Engine:
    """An engine that must not be touched."""

    def connect(self) -> None:
        raise AssertionError("the database was used before the authorization was checked")


UNTOUCHABLE: Any = Engine()


def guard(tmp_path: Path, mode: str) -> CampaignGuard:
    ledger = SecLedger.create(tmp_path, ledger_id="bypass-ledger")
    grant = Grant("bypass-auth-0001", "d" * 64, time.time() + 3600, 10) if mode == "real" else None
    ledger.join(
        campaign="bypass-campaign",
        run="primary",
        role="primary",
        mode=mode,
        anchor="a" * 64,
        plan_hash="b" * 64,
        grant=grant,
        limit=10,
    )
    return CampaignGuard(ledger, "bypass-campaign", "primary")


def test_no_network_without_an_authorized_run(tmp_path: Path) -> None:
    identity = SecIdentity.parse("Offline Tester offline@weekly-intel-offline.org")
    with (
        pytest.raises(NoTransportError, match="no valid authorization"),
        open_sec_gateway(UNTOUCHABLE, identity, guard=guard(tmp_path, "mock")),
    ):
        pass


def test_no_network_for_a_test_identity(tmp_path: Path) -> None:
    identity = SecIdentity.parse("tester ci@weekly-intel.test")
    with (
        pytest.raises(IdentityError, match="test address"),
        open_sec_gateway(UNTOUCHABLE, identity, guard=guard(tmp_path, "real")),
    ):
        pass


def test_no_network_once_the_authorization_is_revoked(tmp_path: Path) -> None:
    found = guard(tmp_path, "real")
    assert found.network_allowed
    found.ledger.revoke("bypass-auth-0001")
    identity = SecIdentity.parse("Offline Tester offline@weekly-intel-offline.org")
    with (
        pytest.raises(NoTransportError),
        open_sec_gateway(UNTOUCHABLE, identity, guard=found),
    ):
        pass


@pytest.fixture
def silent_server() -> Iterator[int]:
    """A local port that accepts connections and never says anything, as on 2026-12-18."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    held: list[socket.socket] = []
    stop = threading.Event()

    def accept() -> None:
        server.settimeout(0.1)
        while not stop.is_set():
            try:
                held.append(server.accept()[0])
            except TimeoutError:
                continue

    worker = threading.Thread(target=accept, daemon=True)
    worker.start()
    yield server.getsockname()[1]
    stop.set()
    worker.join(2)
    for connection in held:
        connection.close()
    server.close()


def test_a_database_that_never_answers_cannot_hold_the_lock(
    silent_server: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sec, "CONNECT_SECONDS", 1.0)
    engine = create_engine(
        f"postgresql+psycopg://u:p@127.0.0.1:{silent_server}/db",
        connect_args={"connect_timeout": 60},
    )
    started = time.monotonic()
    with pytest.raises(SecLockNotHeldError, match="longer than"):
        SecLock(engine, wait_seconds=0, check_seconds=0.5).acquire()
    assert time.monotonic() - started < 5


def test_an_environment_proxy_gives_the_gateway_client_no_other_route(
    monkeypatch: pytest.MonkeyPatch, no_network: None
) -> None:
    import httpx2

    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://proxy.example.test:3128")
    seen: list[str] = []
    gateway = sec.SecGateway(
        SecIdentity.parse("weekly-intel tests ci@weekly-intel.test"),
        Held(),
        inner_factory=lambda **_: httpx2.MockTransport(
            lambda r: seen.append(str(r.url)) or httpx2.Response(200)
        ),
    )
    with gateway.client() as client:
        assert client._mounts == {}  # pyright: ignore[reportPrivateUsage]
        assert client.get("https://www.sec.gov/x").status_code == 200
    assert seen == ["https://www.sec.gov/x"]


class Held:
    def assert_held(self) -> None: ...
