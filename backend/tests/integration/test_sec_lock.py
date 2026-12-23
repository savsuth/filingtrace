"""The cross-process SEC lock: a PostgreSQL session advisory lock named ``sec_budget``.

Separate connections are separate PostgreSQL sessions, exactly as separate processes or
containers would be; one test also uses a real second process that dies holding the lock.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from sqlalchemy import Engine, event, text

from tests.conftest import BACKEND_DIR
from tests.integration.helpers import PIPELINE, Worker, role_engine, wait_until_query_waits
from weekly_intel.collect.campaign import CampaignGuard, SecLedger
from weekly_intel.collect.sec import (
    SEC_LOCK_NAME,
    SecBudget,
    SecIdentity,
    SecLock,
    SecLockBusyError,
    SecLockNotHeldError,
    open_sec_gateway,
)
from weekly_intel.db.locks import lock_key

pytestmark = pytest.mark.db

IDENTITY = SecIdentity.parse("weekly-intel-tests ci@weekly-intel.test")


def campaign_guard(directory: Path) -> CampaignGuard:
    """A mock campaign in a fresh SEC ledger, for gateways whose transport is a mock."""
    ledger = SecLedger.create(directory / "ledger", ledger_id="it-ledger")
    ledger.join(
        campaign="it-campaign",
        run="it-run",
        role="primary",
        mode="mock",
        anchor="a" * 64,
        plan_hash="b" * 64,
        grant=None,
        limit=600,
    )
    return CampaignGuard(ledger, "it-campaign", "it-run")


@pytest.fixture
def pipeline(migrated_database: str) -> Iterator[Engine]:
    db = role_engine(migrated_database, PIPELINE)
    try:
        yield db
    finally:
        db.dispose()


def test_one_holder_at_a_time(pipeline: Engine) -> None:
    first, second = SecLock(pipeline, wait_seconds=0), SecLock(pipeline, wait_seconds=0)
    first.acquire()
    try:
        with pytest.raises(SecLockBusyError):
            second.acquire()
    finally:
        first.release()
    second.acquire()
    second.assert_held()
    second.release()


def test_acquire_gives_up_after_its_wait(pipeline: Engine) -> None:
    with SecLock(pipeline, wait_seconds=0):
        started = time.monotonic()
        with pytest.raises(SecLockBusyError):
            SecLock(pipeline, wait_seconds=0.5).acquire()
        assert time.monotonic() - started >= 0.4


def test_a_waiting_process_gets_the_lock_when_it_is_released(
    pipeline: Engine, engine: Engine
) -> None:
    first = SecLock(pipeline, wait_seconds=0)
    first.acquire()
    second = SecLock(pipeline, wait_seconds=10)
    waiter = Worker(second.acquire).start()
    wait_until_query_waits(engine, "%pg_advisory_lock%")
    first.release()
    waiter.join()
    assert waiter.error is None
    second.assert_held()
    second.release()


def test_lock_is_released_when_its_connection_dies(pipeline: Engine, engine: Engine) -> None:
    holder = SecLock(pipeline, wait_seconds=0)
    holder.acquire()
    with engine.begin() as admin:
        admin.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": holder.backend_pid})
    with pytest.raises(SecLockNotHeldError):
        holder.assert_held()
    successor = SecLock(pipeline, wait_seconds=5)
    successor.acquire()
    successor.release()
    holder.release()  # safe after the connection is gone


def test_lock_is_released_when_its_process_dies(migrated_database: str, pipeline: Engine) -> None:
    script = textwrap.dedent(
        f"""
        import os, sys
        sys.path.insert(0, {str(BACKEND_DIR / "src")!r})
        from sqlalchemy import create_engine
        from weekly_intel.collect.sec import SecLock
        lock = SecLock(create_engine({migrated_database!r}), wait_seconds=0)
        lock.acquire()
        print("HELD", flush=True)
        os._exit(1)  # die without releasing
        """
    )
    completed = subprocess.run(  # noqa: S603 - this interpreter with a test script
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "HELD" in completed.stdout, completed.stderr
    successor = SecLock(pipeline, wait_seconds=5)
    successor.acquire()
    successor.release()


def test_a_lock_released_on_a_live_connection_is_noticed(pipeline: Engine) -> None:
    sessions: list[Any] = []

    def remember(dbapi_connection: Any, record: object, proxy: object) -> None:
        sessions.append(dbapi_connection)

    event.listen(pipeline, "checkout", remember)
    lock = SecLock(pipeline, wait_seconds=0)
    lock.acquire()
    sessions[-1].execute("SELECT pg_advisory_unlock_all()")  # the connection stays usable
    with pytest.raises(SecLockNotHeldError, match="no longer held"):
        lock.assert_held()
    lock.release()


def test_a_forked_child_does_not_hold_its_parents_lock(migrated_database: str) -> None:
    script = textwrap.dedent(
        f"""
        import os, sys
        sys.path.insert(0, {str(BACKEND_DIR / "src")!r})
        from sqlalchemy import create_engine
        from weekly_intel.collect.sec import SecLock, SecLockNotHeldError
        lock = SecLock(create_engine({migrated_database!r}), wait_seconds=0)
        lock.acquire()
        child = os.fork()  # inherits the lock object and its database connection
        if child == 0:
            try:
                lock.assert_held()
                print("CHILD HOLDS", flush=True)
            except SecLockNotHeldError:
                print("CHILD REFUSED", flush=True)
            lock.release()  # must leave the parent's session alone
            os._exit(0)
        os.waitpid(child, 0)
        lock.assert_held()
        print("PARENT HOLDS", flush=True)
        lock.release()
        """
    )
    completed = subprocess.run(  # noqa: S603 - this interpreter with a test script
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.stdout.splitlines() == ["CHILD REFUSED", "PARENT HOLDS"], completed.stderr


def ok(_: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200)


def test_gateway_sends_only_while_it_holds_the_lock(pipeline: Engine, tmp_path: Path) -> None:
    with open_sec_gateway(
        pipeline,
        IDENTITY,
        guard=campaign_guard(tmp_path),
        inner_factory=lambda **_: httpx2.MockTransport(ok),
    ) as gateway:
        with gateway.client() as client:
            assert client.get("https://www.sec.gov/a").status_code == 200
        with pytest.raises(SecLockBusyError):  # no other process can hold it meanwhile
            SecLock(pipeline, wait_seconds=0).acquire()
    with gateway.client() as client, pytest.raises(SecLockNotHeldError):
        client.get("https://www.sec.gov/b")
    assert len(gateway.ledger.sent()) == 1
    assert [r.reason for r in gateway.ledger.refusals()] == ["lock_not_held"]


def test_no_request_is_sent_after_the_lock_is_lost(
    pipeline: Engine, engine: Engine, tmp_path: Path
) -> None:
    seen: list[str] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return httpx2.Response(200)

    with open_sec_gateway(
        pipeline,
        IDENTITY,
        guard=campaign_guard(tmp_path),
        inner_factory=lambda **_: httpx2.MockTransport(record),
    ) as gateway:
        with engine.begin() as admin:
            admin.execute(
                text("SELECT pg_terminate_backend(:pid)"), {"pid": gateway.lock.backend_pid}
            )
        with gateway.client() as client, pytest.raises(SecLockNotHeldError):
            client.get("https://www.sec.gov/a")
    assert seen == []


def test_lock_checks_are_safe_from_several_threads(pipeline: Engine) -> None:
    with SecLock(pipeline, wait_seconds=0) as lock:
        errors: list[BaseException] = []

        def check() -> None:
            try:
                for _ in range(20):
                    lock.assert_held()
            except BaseException as exc:  # reported to the test thread
                errors.append(exc)

        threads = [threading.Thread(target=check) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert errors == []


def terminate(engine: Engine, pid: int | None) -> None:
    """End a backend and wait until PostgreSQL has removed it, so the next step is fixed."""
    with engine.begin() as admin:
        admin.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with engine.connect() as admin:
            gone = not admin.execute(
                text("SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid = :pid)"),
                {"pid": pid},
            ).scalar_one()
        if gone:
            return
        time.sleep(0.02)
    raise AssertionError(f"backend {pid} did not exit")


def test_lock_lost_while_waiting_for_a_budget_slot_sends_nothing(
    pipeline: Engine, engine: Engine, tmp_path: Path
) -> None:
    seen: list[str] = []
    holder: dict[str, int | None] = {}

    class Clock:
        now = 100.0

        def __call__(self) -> float:
            return self.now

        def sleep(self, seconds: float) -> None:
            terminate(engine, holder["pid"])  # the lock goes while the request waits
            self.now += seconds

    clock = Clock()
    budget = SecBudget(clock=clock, sleep=clock.sleep)
    budget.pause(5.0)  # the request has to wait for its slot

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return httpx2.Response(200)

    with open_sec_gateway(
        pipeline,
        IDENTITY,
        guard=campaign_guard(tmp_path),
        budget=budget,
        inner_factory=lambda **_: httpx2.MockTransport(record),
    ) as gateway:
        holder["pid"] = gateway.lock.backend_pid
        with gateway.client() as client, pytest.raises(SecLockNotHeldError):
            client.get("https://www.sec.gov/a")
    assert seen == []
    assert gateway.ledger.sent() == []
    assert [r.reason for r in gateway.ledger.refusals()] == ["lock_not_held"]


def sessions_holding_the_sec_lock(engine: Engine) -> int:
    unsigned = lock_key(SEC_LOCK_NAME) & 0xFFFFFFFFFFFFFFFF
    with engine.connect() as admin:
        return admin.execute(
            text(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted "
                "AND classid::bigint = :c AND objid::bigint = :o AND objsubid = 1"
            ),
            {"c": unsigned >> 32, "o": unsigned & 0xFFFFFFFF},
        ).scalar_one()


def test_a_failed_unlock_discards_the_connection_instead_of_pooling_it(
    pipeline: Engine, engine: Engine
) -> None:
    with engine.begin() as admin:  # this test database only: unlock now fails, lock still works
        admin.execute(text("REVOKE EXECUTE ON FUNCTION pg_advisory_unlock(bigint) FROM PUBLIC"))
    holder = SecLock(pipeline, wait_seconds=0)
    holder.acquire()
    pid = holder.backend_pid
    holder.release()  # pg_advisory_unlock is refused: permission denied
    deadline = time.monotonic() + 10
    while sessions_holding_the_sec_lock(engine) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert sessions_holding_the_sec_lock(engine) == 0
    with engine.connect() as admin:
        alive = admin.execute(
            text("SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid = :pid)"), {"pid": pid}
        ).scalar_one()
    assert alive is False
    with pipeline.connect() as reused:  # the pool hands out a new session, not the old one
        assert reused.execute(text("SELECT pg_backend_pid()")).scalar_one() != pid


def test_a_failed_acquire_discards_the_connection(pipeline: Engine, engine: Engine) -> None:
    with engine.begin() as admin:  # pg_backend_pid() fails after the lock is taken
        admin.execute(text("REVOKE EXECUTE ON FUNCTION pg_backend_pid() FROM PUBLIC"))
    with pytest.raises(Exception, match="permission denied"):
        SecLock(pipeline, wait_seconds=0).acquire()
    deadline = time.monotonic() + 10
    while sessions_holding_the_sec_lock(engine) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert sessions_holding_the_sec_lock(engine) == 0


def test_the_network_transport_is_built_only_for_an_authorized_run_after_the_lock(
    pipeline: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real path, with the network replaced by a recorder. Nothing leaves the machine."""
    import time as clock

    from weekly_intel.collect.campaign import Grant

    events: list[str] = []

    class Recorder(httpx2.BaseTransport):
        def __init__(self, **params: object) -> None:
            events.append(f"built with retries={params.get('retries')}")

        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            events.append(f"sent {request.url}")
            return httpx2.Response(200)

    monkeypatch.setattr(httpx2, "HTTPTransport", Recorder)
    ledger = SecLedger.create(tmp_path / "ledger", ledger_id="it-ledger")
    ledger.join(
        campaign="it-campaign",
        run="it-run",
        role="primary",
        mode="real",
        anchor="a" * 64,
        plan_hash="b" * 64,
        grant=Grant("it-auth-0001", "d" * 64, clock.time() + 3600, 5),
        limit=600,
    )
    guard = CampaignGuard(ledger, "it-campaign", "it-run")
    identity = SecIdentity.parse("Offline Tester offline@weekly-intel-offline.org")
    with open_sec_gateway(pipeline, identity, guard=guard) as gateway:
        assert gateway.lock.backend_pid is not None
        assert events == []  # nothing is built before a request needs it
        with gateway.client() as client:
            assert client.get("https://www.sec.gov/a").status_code == 200
    assert events == ["built with retries=0", "sent https://www.sec.gov/a"]
    assert ledger.state.campaigns["it-campaign"].attempts == 1
    assert ledger.state.campaigns["it-campaign"].limit == 5  # the authorization's limit


def test_a_lock_check_that_hangs_counts_as_a_lost_lock(
    pipeline: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.engine import Connection

    lock = SecLock(pipeline, wait_seconds=0, check_seconds=0.5)
    lock.acquire()
    real = Connection.execute

    def slow(self: Connection, statement: Any, *args: Any, **kwargs: Any) -> Any:
        if "pg_locks" in str(statement):
            time.sleep(3)
        return real(self, statement, *args, **kwargs)

    monkeypatch.setattr(Connection, "execute", slow)
    started = time.monotonic()
    with pytest.raises(SecLockNotHeldError, match="longer than"):
        lock.assert_held()
    assert time.monotonic() - started < 2
    with pytest.raises(SecLockNotHeldError):  # and it is never trusted again
        lock.assert_held()
    lock.release()
