"""The SEC ledger: one budget and one pause for every process, gateway and run.

Every test is offline. Gateways send to ``httpx2.MockTransport``; wall clocks are fakes
that only the tests move, and other processes are real subprocesses.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.conftest import BACKEND_DIR
from weekly_intel.collect.boot_clock import RATE_MARGIN, BootTime
from weekly_intel.collect.campaign import (
    MAX_PAUSE,
    POLICY_LIMIT,
    UNKNOWN_OUTCOME_PAUSE,
    CampaignGuard,
    Grant,
    LedgerMissingError,
    LedgerRefusalError,
    Reservation,
    SecLedger,
)
from weekly_intel.collect.http import PoliteClient
from weekly_intel.collect.sec import (
    PAUSE_AFTER_403,
    SecBudget,
    SecGateway,
    SecIdentity,
    SecLockNotHeldError,
)

pytestmark = pytest.mark.usefixtures("no_network")

IDENTITY = SecIdentity.parse("weekly-intel-tests ci@weekly-intel.test")
START = 1_800_000_000.0  # 2027-01-15
TEST_BOOT, BOOT_AT_START = "test:boot", 1000.0
PAUSE_HELD = MAX_PAUSE * (1 + RATE_MARGIN)  # what a 600 s pause waits on a boot clock


class Wall:
    """A wall clock that moves only when something sleeps on it."""

    def __init__(self, now: float = START) -> None:
        self.now = now
        self.slept = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.slept += seconds

    def boot(self) -> BootTime:
        """The boot clock of one boot, moving with this wall clock unless a test says not."""
        return BootTime(TEST_BOOT, self.now - START + BOOT_AT_START)


def ledger(directory: Path, wall: Wall, **join: Any) -> SecLedger:
    found = SecLedger.create(directory, ledger_id="test-ledger", wall=wall, boot=wall.boot)
    found.join(**run(**join))
    return found


def run(**changes: Any) -> dict[str, Any]:
    return {**MOCK_RUN, **changes}


MOCK_RUN: dict[str, Any] = {
    "campaign": "test-campaign",
    "run": "primary",
    "role": "primary",
    "mode": "mock",
    "anchor": "a" * 64,
    "plan_hash": "b" * 64,
    "grant": None,
    "limit": POLICY_LIMIT,
}


def reserve(found: SecLedger, holder: str = "me", run: str = "primary") -> Reservation | float:
    return found.reserve(
        campaign="test-campaign", run=run, holder=holder, source="t", host="h", path="/"
    )


def take(found: SecLedger, wall: Wall, holder: str = "me", run: str = "primary") -> Reservation:
    """Reserve, waiting as long as the ledger says, but never forever."""
    for _ in range(100):
        if isinstance(got := reserve(found, holder, run), Reservation):
            return got
        wall.sleep(got)
    raise AssertionError("the ledger never allowed an attempt")


Handler = Callable[[httpx2.Request], httpx2.Response]


def gateway(found: SecLedger, wall: Wall, handler: Handler, run: str = "primary") -> Any:
    """A new gateway, with a new in-memory budget, on the shared ledger."""
    return SecGateway(
        IDENTITY,
        Held(),
        budget=SecBudget(clock=wall, sleep=wall.sleep),
        inner_factory=lambda **_: httpx2.MockTransport(handler),
        guard=CampaignGuard(found, "test-campaign", run),
    )


class Held:
    def __init__(self, checks: int = 10**9) -> None:
        self.left = checks

    def assert_held(self) -> None:
        self.left -= 1
        if self.left < 0:
            raise SecLockNotHeldError("lost")


def status(code: int, retry_after: str | None = None) -> Handler:
    headers = {"Retry-After": retry_after} if retry_after else {}
    return lambda _: httpx2.Response(code, headers=headers)


# The budget -------------------------------------------------------------------------------


def test_the_budget_survives_reopening_and_never_exceeds_the_limit(tmp_path: Path) -> None:
    wall = Wall()
    ledger(tmp_path, wall, limit=5)
    for _ in range(5):
        found = SecLedger(tmp_path, wall, wall.boot)  # a new process each time
        found.answered(take(found, wall))
    with pytest.raises(LedgerRefusalError, match="campaign_budget"):
        reserve(SecLedger(tmp_path, wall, wall.boot))
    assert SecLedger(tmp_path, wall, wall.boot).state.campaigns["test-campaign"].attempts == 5


def test_runs_of_one_campaign_share_its_budget_and_its_lowest_limit(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall, limit=10)
    for _ in range(4):
        found.answered(take(found, wall))
    joined = found.join(
        **run(run="second", role="supplemental", limit=600),
        parent=("primary", "a" * 64),
    )
    assert (joined.limit, joined.attempts) == (10, 4)  # a later, higher limit does not count
    for _ in range(6):
        found.answered(take(found, wall, run="second"))
    with pytest.raises(LedgerRefusalError, match="campaign_budget"):
        reserve(found, run="second")
    with pytest.raises(LedgerRefusalError, match="campaign_budget"):
        reserve(found)


def test_a_campaign_cannot_be_opened_twice_or_joined_by_a_stranger(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)
    with pytest.raises(LedgerRefusalError, match="campaign_exists"):
        found.join(**run(run="another-primary"))
    supplemental = run(run="second", role="supplemental")
    for parent in (None, ("primary", "c" * 64), ("someone", "a" * 64)):
        with pytest.raises(LedgerRefusalError, match="campaign_mismatch"):
            found.join(**supplemental, parent=parent)
    real = run(run="second", role="supplemental", mode="real", grant=GRANT)
    with pytest.raises(LedgerRefusalError, match="campaign_mismatch"):
        found.join(**real, parent=("primary", "a" * 64))
    with pytest.raises(LedgerRefusalError, match="campaign_mismatch"):  # same run, other plan
        found.join(**run(plan_hash="c" * 64))
    with pytest.raises(LedgerRefusalError, match="campaign_unknown"):
        found.reserve(
            campaign="test-campaign", run="x", holder="me", source="t", host="h", path="/"
        )


def test_a_limit_over_the_policy_is_refused(tmp_path: Path) -> None:
    with pytest.raises(LedgerRefusalError, match="campaign_budget"):
        ledger(tmp_path, Wall(), limit=POLICY_LIMIT + 1)


CONCURRENT = textwrap.dedent(
    """
    import sys, time
    sys.path.insert(0, {src!r})
    from weekly_intel.collect.campaign import LedgerRefusalError, Reservation, SecLedger
    T0 = {t0!r}
    from weekly_intel.collect.boot_clock import BootTime
    wall = lambda: 1_800_000_000.0 + (time.time() - T0) * 1000  # 0.2 s spacing = 0.2 ms
    boot = lambda: BootTime("test:boot", wall() - 1_800_000_000.0)
    ledger = SecLedger(__import__("pathlib").Path({path!r}), wall, boot)
    got = []
    while True:
        try:
            r = ledger.reserve(campaign="test-campaign", run="primary", holder="me",
                               source="p", host="h", path="/")
        except LedgerRefusalError as exc:
            assert exc.reason == "campaign_budget", exc
            break
        if isinstance(r, Reservation):
            ledger.answered(r, status=200)
            got.append(r.n)
        else:
            time.sleep(0.0005)
    print(",".join(map(str, got)))
    """
)


def test_concurrent_processes_never_take_the_same_or_one_too_many(tmp_path: Path) -> None:
    import time

    t0 = time.time()
    found = SecLedger.create(tmp_path, ledger_id="test-ledger", wall=lambda: START)
    found.join(**run(limit=40))
    script = CONCURRENT.format(src=str(BACKEND_DIR / "src"), t0=t0, path=str(tmp_path))
    workers = [
        subprocess.Popen(  # noqa: S603 - this interpreter with a test script
            [sys.executable, "-I", "-c", script], stdout=subprocess.PIPE, text=True
        )
        for _ in range(4)
    ]
    numbers = [
        n for w in workers for n in filter(None, w.communicate(timeout=120)[0].strip().split(","))
    ]
    assert all(w.returncode == 0 for w in workers)
    assert sorted(map(int, numbers)) == list(range(1, 41))


def test_an_attempt_reserved_by_a_crashed_process_is_spent_and_pauses(tmp_path: Path) -> None:
    wall = Wall()
    ledger(tmp_path, wall)
    script = textwrap.dedent(
        f"""
        import os, sys
        sys.path.insert(0, {str(BACKEND_DIR / "src")!r})
        from weekly_intel.collect.boot_clock import BootTime
        from weekly_intel.collect.campaign import SecLedger
        boot = lambda: BootTime({TEST_BOOT!r}, {BOOT_AT_START!r})
        ledger = SecLedger(__import__("pathlib").Path({str(tmp_path)!r}), lambda: {START!r}, boot)
        ledger.reserve(campaign="test-campaign", run="primary", holder="dead",
                       source="p", host="h", path="/")
        os._exit(9)  # as if killed before the request, or before its answer, was recorded
        """
    )
    subprocess.run([sys.executable, "-I", "-c", script], check=False, timeout=60)  # noqa: S603
    found = SecLedger(tmp_path, wall, wall.boot)
    assert found.state.campaigns["test-campaign"].attempts == 1  # counted, never refunded
    held = UNKNOWN_OUTCOME_PAUSE * (1 + RATE_MARGIN)
    assert reserve(found) == pytest.approx(held)  # it may have been a 403
    wall.sleep(held)
    assert isinstance(reserve(found), Reservation)


def test_a_torn_last_line_is_set_aside_and_was_never_an_attempt(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)
    with (tmp_path / "ledger.jsonl").open("ab") as handle:
        handle.write(b'{"seq": 9, "event": "attempt", "da')
    reopened = SecLedger(tmp_path, wall, wall.boot)
    assert reopened.state.campaigns["test-campaign"].attempts == 0
    assert len(list(tmp_path.glob("ledger.torn-*"))) == 1
    assert isinstance(reserve(reopened), Reservation)
    del found


DAMAGES: list[Callable[[bytes], bytes]] = [
    lambda raw: raw.replace(b'"limit":600', b'"limit":601'),
    lambda raw: raw.replace(b'"test-campaign"', b'"test-campaigx"', 1),
    lambda raw: b"\n".join(raw.split(b"\n")[1:]),  # a line removed that is not the last
    lambda raw: raw + raw.split(b"\n")[1] + b"\n",  # an event added after the head
    lambda raw: raw + b"not json\n",
    lambda raw: b"",
]


@pytest.mark.parametrize("damage", DAMAGES)
def test_a_damaged_ledger_refuses_every_request(
    tmp_path: Path, damage: Callable[[bytes], bytes]
) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)
    path = tmp_path / "ledger.jsonl"
    path.write_bytes(damage(path.read_bytes()))
    seen: list[str] = []
    gw = gateway(found, wall, lambda r: seen.append(str(r.url)) or httpx2.Response(200))
    with gw.client() as client, pytest.raises(LedgerRefusalError, match="ledger_corrupt"):
        client.get("https://www.sec.gov/x")
    with pytest.raises(LedgerRefusalError, match="ledger_corrupt"):
        SecLedger(tmp_path, wall, wall.boot)
    assert seen == []


def test_a_removed_head_or_ledger_refuses(tmp_path: Path) -> None:
    wall = Wall()
    ledger(tmp_path, wall)
    (tmp_path / "ledger.head.json").unlink()
    with pytest.raises(LedgerRefusalError, match="ledger_corrupt"):
        SecLedger(tmp_path, wall, wall.boot)
    with pytest.raises(LedgerMissingError):
        SecLedger(tmp_path / "elsewhere", wall, wall.boot)
    with pytest.raises(LedgerRefusalError, match="ledger_exists"):
        SecLedger.create(tmp_path)


def test_a_clock_that_went_back_refuses_traffic(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)
    found.answered(take(found, wall))
    wall.now -= 120
    with pytest.raises(LedgerRefusalError, match="clock_inconsistent"):
        reserve(found)


# Through the gateway: retries, redirects, refusals ----------------------------------------


def test_retries_redirects_and_failures_each_spend_one_attempt(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)
    answers = iter(
        [
            httpx2.Response(302, headers={"Location": "https://data.sec.gov/y"}),
            httpx2.Response(503),
            httpx2.Response(200),
        ]
    )
    calls = {"n": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx2.ConnectError("refused", request=request)
        return next(answers)

    gw = gateway(found, wall, handler)
    with gw.client() as client:
        assert (
            PoliteClient(client, sleep=wall.sleep).get("https://www.sec.gov/x").status_code == 200
        )
    state = found.state
    assert state.campaigns["test-campaign"].attempts == calls["n"] == 4
    assert state.unanswered == {}


def test_requests_refused_before_sending_spend_nothing(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)
    gw = gateway(found, wall, status(200))
    gw.lock = Held(checks=0)
    with gw.client() as client:
        for url in ("https://www.sec.gov/x", "https://evil.test/x"):
            with pytest.raises(Exception, match=r"lost|SEC host"):
                client.get(url)
    assert found.state.campaigns["test-campaign"].attempts == 0
    reasons = [
        json.loads(line)["data"]["reason"]
        for line in (tmp_path / "ledger.jsonl").read_text().splitlines()
        if '"event":"refused"' in line
    ]
    assert reasons == ["lock_not_held", "disallowed_host"]


def test_an_exhausted_budget_stops_the_gateway_before_sending(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall, limit=2)
    seen: list[str] = []
    gw = gateway(found, wall, lambda r: seen.append(str(r.url)) or httpx2.Response(503))
    with gw.client() as client, pytest.raises(LedgerRefusalError, match="campaign_budget"):
        PoliteClient(client, sleep=wall.sleep).get("https://www.sec.gov/x")
    assert len(seen) == 2


# The persistent pause ---------------------------------------------------------------------


def test_a_403_pauses_a_new_gateway_and_a_new_process(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)
    with gateway(found, wall, status(403, "1")).client() as client:
        assert client.get("https://www.sec.gov/x").status_code == 403  # returned as it came
    refused_at = wall.now
    fresh = SecLedger(tmp_path, wall, wall.boot)  # a new process; its new gateway has a new budget
    with gateway(fresh, wall, status(200)).client() as client:
        assert client.get("https://www.sec.gov/y").status_code == 200
    assert wall.now >= refused_at + PAUSE_AFTER_403  # the short Retry-After did not count
    assert fresh.state.pause_status == 403


def test_a_second_403_restarts_the_whole_pause(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)
    first, second, third = (take(found, wall) for _ in range(3))  # all sent before the answers
    found.answered(first, status=403, pause=PAUSE_AFTER_403)
    wall.sleep(300)
    found.answered(second, status=403, pause=PAUSE_AFTER_403)
    assert reserve(found) == pytest.approx(PAUSE_HELD)  # 600 s from the second 403
    found.answered(third, status=429, pause=1.0)  # a shorter pause shortens nothing
    assert reserve(found) == pytest.approx(PAUSE_HELD)


def test_a_pause_cannot_be_longer_than_the_policy(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)
    found.answered(take(found, wall), status=429, pause=10**9)
    assert reserve(found) == pytest.approx(PAUSE_HELD)


def test_after_a_pause_the_budget_and_the_lock_are_checked_again(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall, limit=1)
    with gateway(found, wall, status(403)).client() as client:
        client.get("https://www.sec.gov/x")
    gw = gateway(SecLedger(tmp_path, wall, wall.boot), wall, status(200))
    with gw.client() as client, pytest.raises(LedgerRefusalError, match="campaign_budget"):
        client.get("https://www.sec.gov/y")  # refused at once, not after waiting

    wall2 = Wall()
    found2 = ledger(tmp_path / "2", wall2)
    with gateway(found2, wall2, status(403)).client() as client:
        client.get("https://www.sec.gov/x")
    held = Held(checks=1)  # the lock goes while the request waits out the pause
    gw2 = gateway(SecLedger(tmp_path / "2", wall2, wall2.boot), wall2, status(200))
    gw2.lock = held
    with gw2.client() as client, pytest.raises(SecLockNotHeldError):
        client.get("https://www.sec.gov/y")
    assert found2.state.campaigns["test-campaign"].attempts == 1


def test_callers_waiting_together_all_wait_out_a_403(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)
    guard = threading.Lock()

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(403 if request.url.path == "/first" else 200)

    gw = gateway(found, wall, handler)
    times: list[float] = []

    def call(path: str) -> None:
        with gw.client() as client:
            client.get(f"https://www.sec.gov{path}")
        with guard:
            times.append(wall.now)

    call("/first")
    refused_at = wall.now
    threads = [threading.Thread(target=call, args=(f"/{n}",)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(times) == 5
    assert min(times[1:]) >= refused_at + PAUSE_AFTER_403


EDGAR = textwrap.dedent(
    """
    import json, socket, sys
    def refuse(*a, **k): raise OSError("network blocked by test")
    socket.socket.connect = refuse
    socket.create_connection = refuse
    sys.path.insert(0, {src!r})
    from pathlib import Path
    import httpx2
    from weekly_intel.collect.boot_clock import BootTime
    from weekly_intel.collect.campaign import CampaignGuard, SecLedger
    from weekly_intel.collect.sec import SecBudget, SecGateway, SecIdentity
    from weekly_intel.collect.edgar_setup import configure_edgartools
    clock = {{"now": {start!r}}}
    wall = lambda: clock["now"]
    def sleep(s): clock["now"] += s
    class Held:
        def assert_held(self): pass
    boot = lambda: BootTime("test:boot", clock["now"] - {origin!r})
    ledger = SecLedger(Path({path!r}), wall, boot)
    gw = SecGateway(
        SecIdentity.parse("weekly-intel-tests ci@weekly-intel.test"), Held(),
        budget=SecBudget(clock=wall, sleep=sleep),
        inner_factory=lambda **_: httpx2.MockTransport(lambda r: httpx2.Response({code})),
        guard=CampaignGuard(ledger, "test-campaign", "primary"),
    )
    configure_edgartools(gw, Path("edgar-data"))
    from edgar import httprequests
    status = httprequests.get_with_retry("https://www.sec.gov/edgar").status_code
    print(json.dumps({{"status": status, "now": clock["now"]}}))
    """
)


def edgartools(directory: Path, start: float, code: int) -> dict[str, Any]:
    script = EDGAR.format(
        src=str(BACKEND_DIR / "src"),
        start=start,
        origin=START - BOOT_AT_START,
        path=str(directory),
        code=code,
    )
    done = subprocess.run(  # noqa: S603 - this interpreter with a test script
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        cwd=directory,
        env={"HOME": str(directory), "PATH": "/usr/bin:/bin"},
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_403_to_our_client_holds_edgartools_in_another_process(tmp_path: Path) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)
    with gateway(found, wall, status(403)).client() as client:
        PoliteClient(client, sleep=wall.sleep).get("https://www.sec.gov/x")
    result = edgartools(tmp_path, wall.now, 200)
    assert result["status"] == 200
    assert result["now"] >= wall.now + PAUSE_AFTER_403 - 1


def test_a_403_to_edgartools_holds_our_client(tmp_path: Path) -> None:
    wall = Wall()
    ledger(tmp_path, wall)
    result = edgartools(tmp_path, wall.now, 403)
    assert result["status"] == 403
    fresh = SecLedger(tmp_path, wall, wall.boot)
    wall.now = result["now"]
    with gateway(fresh, wall, status(200)).client() as client:
        PoliteClient(client, sleep=wall.sleep).get("https://www.sec.gov/y")
    assert wall.now >= result["now"] + PAUSE_AFTER_403


# Authorization in the ledger --------------------------------------------------------------

GRANT = Grant("auth-0001-test", "d" * 64, START + 3600, 50)
REAL_RUN = run(mode="real", grant=GRANT)


def test_a_real_campaign_needs_a_live_unrevoked_grant(tmp_path: Path) -> None:
    wall = Wall()
    found = SecLedger.create(tmp_path, ledger_id="test-ledger", wall=wall, boot=wall.boot)
    with pytest.raises(LedgerRefusalError, match="authorization_refused"):
        found.join(**run(mode="real", grant=None))
    joined = found.join(**REAL_RUN)
    assert joined.limit == 50  # the grant's limit, lower than the policy
    guard = CampaignGuard(found, "test-campaign", "primary")
    assert guard.network_allowed
    found.revoke(GRANT.id)
    assert not guard.network_allowed
    with pytest.raises(LedgerRefusalError, match="authorization_refused"):
        reserve(found)


def test_an_expired_grant_refuses_traffic_even_mid_run(tmp_path: Path) -> None:
    wall = Wall()
    found = SecLedger.create(tmp_path, ledger_id="test-ledger", wall=wall, boot=wall.boot)
    found.join(**REAL_RUN)
    found.answered(take(found, wall))
    wall.sleep(3600)
    assert not CampaignGuard(found, "test-campaign", "primary").network_allowed
    with pytest.raises(LedgerRefusalError, match="authorization_expired"):
        reserve(found)


def test_one_authorization_serves_one_run_and_one_content(tmp_path: Path) -> None:
    wall = Wall()
    found = SecLedger.create(tmp_path, ledger_id="test-ledger", wall=wall, boot=wall.boot)
    found.join(**REAL_RUN)
    other = run(mode="real", grant=GRANT, campaign="other-campaign", run="other-primary")
    with pytest.raises(LedgerRefusalError, match="already used"):
        found.join(**other)
    edited = Grant(GRANT.id, "e" * 64, GRANT.expires_at, GRANT.limit)
    with pytest.raises(LedgerRefusalError, match="already used"):
        found.join(**run(mode="real", grant=edited))
    found.revoke("not-yet-used-0001")
    unused = Grant("not-yet-used-0001", "f" * 64, START + 60, 5)
    with pytest.raises(LedgerRefusalError, match="authorization_refused"):
        found.join(**run(mode="real", grant=unused, campaign="other-campaign", run="other-run"))


def test_a_ledger_failure_never_hides_the_original_error_or_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wall = Wall()
    found = ledger(tmp_path, wall)

    def broken(*args: object, **kwargs: object) -> None:
        raise LedgerRefusalError("ledger_busy", "test")

    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    gw = gateway(found, wall, down)
    monkeypatch.setattr(found, "answered", broken)
    with gw.client() as client, pytest.raises(httpx2.ConnectError):
        client.get("https://www.sec.gov/x")
    with gateway(found, wall, status(403)).client() as client:
        assert client.get("https://www.sec.gov/y").status_code == 403
    monkeypatch.undo()
    # Both attempts stayed without an answer, so another process waits as after a 403.
    assert len(SecLedger(tmp_path, wall, wall.boot).state.unanswered) == 2


@pytest.mark.parametrize("fails", ["head", "log"])
def test_a_failed_ledger_write_is_no_reservation_and_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    """A full disk on the head (written first) leaves nothing. On the log, after the head,
    the attempt is not reserved now and nothing is sent, but the head holds it: it is rolled
    forward and counts, unanswered, which pauses later traffic. The safe direction."""
    from weekly_intel import chained_log

    wall = Wall()
    found = ledger(tmp_path, wall)
    seen: list[str] = []
    gw = gateway(found, wall, lambda r: seen.append(str(r.url)) or httpx2.Response(200))
    write = chained_log.write_synced

    def full(path: Path, data: bytes, flags: int, mode: int = 0o644) -> None:
        if path.name == {"head": "ledger.head.json.new", "log": "ledger.jsonl"}[fails]:
            raise OSError(28, "No space left on device")
        write(path, data, flags, mode)

    monkeypatch.setattr(chained_log, "write_synced", full)
    with gw.client() as client, pytest.raises(LedgerRefusalError, match="ledger_write_failed"):
        client.get("https://www.sec.gov/x")
    monkeypatch.undo()
    assert seen == []
    state = SecLedger(tmp_path, wall, wall.boot).state
    assert state.campaigns["test-campaign"].attempts == (fails == "log")
    assert len(state.unanswered) == (fails == "log")


def test_the_last_event_removed_is_restored_from_the_head_never_lost(tmp_path: Path) -> None:
    """The head holds the last event whole: written first, so that a crash between the head
    and the log leaves it to roll forward. A removed last line is therefore put back. Before
    this, removing it right after such a crash went unnoticed, and a revocation was lost."""
    wall = Wall()
    found = ledger(tmp_path, wall)
    found.revoke("test-authorization")
    path = tmp_path / "ledger.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(lines[:-1]))
    assert "test-authorization" in SecLedger(tmp_path, wall, wall.boot).state.revoked
    assert path.read_bytes().splitlines(keepends=True) == lines  # written back, byte for byte
    path.write_bytes(b"".join(lines[:-2]))  # two removed: the head cannot account for them
    with pytest.raises(LedgerRefusalError, match="ledger_corrupt"):
        SecLedger(tmp_path, wall, wall.boot)
