"""The SEC access layer: identity, shared budget, ledger and the gated transport.

All offline: httpx2.MockTransport stands in for the network and a fake clock for time.
"""

from __future__ import annotations

import itertools
import logging
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx2
import pytest

from tests.conftest import BACKEND_DIR
from tests.manual_clock import ManualClock
from weekly_intel.collect import sec
from weekly_intel.collect.http import PoliteClient, RetryPolicy
from weekly_intel.collect.sec import (
    DEFAULT_429_PAUSE,
    MAX_429_PAUSE,
    MIN_INTERVAL,
    PAUSE_AFTER_403,
    SEC_HOSTS,
    DisallowedHostError,
    IdentityError,
    IdentityMismatchError,
    LockGuard,
    RequestLedger,
    SecBudget,
    SecGateway,
    SecIdentity,
    SecLockNotHeldError,
    SecRefusalError,
    UnheldLock,
)
from weekly_intel.settings import load_settings

IDENTITY = "weekly-intel-tests ci@weekly-intel.test"


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class HeldLock:
    """Stands in for the PostgreSQL advisory lock (tested with a database elsewhere)."""

    def __init__(self) -> None:
        self.checks = 0

    def assert_held(self) -> None:
        self.checks += 1


Handler = Callable[[httpx2.Request], httpx2.Response]


def gateway(
    handler: Handler, clock: FakeClock | None = None, lock: LockGuard | None = None
) -> tuple[SecGateway[LockGuard], list[httpx2.Request]]:
    seen: list[httpx2.Request] = []
    clock = clock or FakeClock()

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    gw = SecGateway(
        SecIdentity.parse(IDENTITY),
        lock=lock or HeldLock(),
        budget=SecBudget(clock=clock, sleep=clock.sleep),
        inner_factory=lambda **_: httpx2.MockTransport(record),
    )
    return gw, seen


def ok(_: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, text="ok")


# Identity ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "   ",
        "weekly-intel your-name your-email@example.com",  # the .env.example placeholder
        "weekly-intel someone@example.com",
        "weekly-intel someone@sub.example.org",
        "weekly-intel someone@example.net",
        "weekly-intel no-email-here",
        "ci@weekly-intel.test",  # an email but no name before it
        "weekly-intel not@an@email",
        "weekly-intel someone@example.com.",  # the same domain, fully qualified
        "weekly-intel someone@corp.example",  # reserved top-level domains (RFC 2606)
        "weekly-intel someone@corp.invalid",
        "weekly-intel someone@corp.localhost",
        "weekly\x00intel someone@weekly-intel.test",  # not sendable in a header
        "weekly-intel Zo\u00eb zoe@weekly-intel.test",
    ],
)
def test_invalid_identities_are_refused(value: str | None) -> None:
    with pytest.raises(IdentityError):
        SecIdentity.parse(value)


def test_identity_value_is_never_in_its_repr() -> None:
    identity = SecIdentity.parse(IDENTITY)
    assert identity.value == IDENTITY
    assert "ci@" not in repr(identity)
    assert "ci@" not in str(identity)


def test_settings_repr_hides_the_sec_contact() -> None:
    settings = load_settings(
        {"WI_DATABASE_URL": "postgresql+psycopg://u:p@h/db", "WI_SEC_USER_AGENT": IDENTITY}
    )
    assert settings.sec_user_agent == IDENTITY
    assert "ci@weekly-intel.test" not in repr(settings)


def test_gateway_from_settings_refuses_the_placeholder() -> None:
    settings = load_settings(
        {
            "WI_DATABASE_URL": "postgresql+psycopg://u:p@h/db",
            "WI_SEC_USER_AGENT": "weekly-intel your-name your-email@example.com",
        }
    )
    with pytest.raises(IdentityError, match="placeholder"):
        SecIdentity.parse(settings.sec_user_agent)


def test_refusals_are_not_http_errors() -> None:
    """edgartools retries httpx errors; our refusals must never look like one."""
    for error in (SecRefusalError, DisallowedHostError, IdentityMismatchError, SecLockNotHeldError):
        assert not issubclass(error, (httpx2.HTTPError, httpx2.RequestError, OSError, EOFError))


# Budget -----------------------------------------------------------------------------------


def test_budget_spaces_every_grant_by_at_least_200_ms() -> None:
    clock = FakeClock()
    budget = SecBudget(clock=clock, sleep=clock.sleep)
    grants = [budget.acquire() for _ in range(20)]
    gaps = [b - a for a, b in itertools.pairwise(grants)]
    assert pytest.approx(0.2) == MIN_INTERVAL
    assert min(gaps) >= MIN_INTERVAL - 1e-9
    assert grants[-1] - grants[0] == pytest.approx(19 * MIN_INTERVAL)


def test_budget_allows_no_burst_after_idle_time() -> None:
    clock = FakeClock()
    budget = SecBudget(clock=clock, sleep=clock.sleep)
    budget.acquire()
    clock.now += 10.0  # idle for a long time
    first, second = budget.acquire(), budget.acquire()
    assert second - first == pytest.approx(MIN_INTERVAL)


def test_budget_is_thread_safe() -> None:
    clock = FakeClock()
    budget = SecBudget(clock=clock, sleep=clock.sleep)
    grants: list[float] = []
    guard = threading.Lock()

    def worker() -> None:
        for _ in range(5):
            at = budget.acquire()
            with guard:
                grants.append(at)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    grants.sort()
    assert len(grants) == 40
    assert min(b - a for a, b in itertools.pairwise(grants)) >= MIN_INTERVAL - 1e-9


def test_budget_spacing_holds_on_the_real_clock() -> None:
    budget = SecBudget()
    grants = [budget.acquire() for _ in range(4)]
    assert grants[-1] - grants[0] >= 3 * MIN_INTERVAL - 0.01


def test_pause_delays_every_later_grant() -> None:
    clock = FakeClock()
    budget = SecBudget(clock=clock, sleep=clock.sleep)
    before = budget.acquire()
    budget.pause(7.0)
    assert budget.acquire() >= before + 7.0


def test_a_slot_taken_during_the_check_sends_the_caller_back_to_wait() -> None:
    clock = FakeClock()
    budget = SecBudget(clock=clock, sleep=clock.sleep)
    others: list[float] = []

    def check() -> None:  # another caller takes the slot while this one checks its lock
        if not others:
            others.append(budget.acquire())

    assert budget.acquire(check=check) - others[0] == pytest.approx(MIN_INTERVAL)


def test_a_shorter_pause_does_not_shorten_a_longer_one() -> None:
    clock = FakeClock()
    budget = SecBudget(clock=clock, sleep=clock.sleep)
    started = clock.now
    budget.pause(PAUSE_AFTER_403)
    budget.pause(1.0)
    assert budget.acquire() == pytest.approx(started + PAUSE_AFTER_403)


def test_the_network_transport_never_retries_out_of_sight(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[dict[str, object]] = []

    def record(**params: object) -> httpx2.BaseTransport:
        built.append(params)
        return httpx2.MockTransport(ok)

    monkeypatch.setattr(httpx2, "HTTPTransport", record)
    sec._network_transport(http2=False)  # pyright: ignore[reportPrivateUsage]
    assert built == [{"retries": 0, "http2": False}]


def test_a_gateway_without_a_transport_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(**params: object) -> None:
        raise AssertionError("a network transport was built")

    monkeypatch.setattr(httpx2, "HTTPTransport", refuse)
    gw = SecGateway(SecIdentity.parse(IDENTITY), lock=HeldLock())
    with gw.client() as client, pytest.raises(sec.NoTransportError):
        client.get("https://www.sec.gov/x")


def test_a_new_gateway_in_the_same_process_keeps_the_403_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    shared = SecBudget(clock=clock, sleep=clock.sleep)
    monkeypatch.setattr(sec, "_PROCESS_BUDGET", shared, raising=False)
    sent_at: list[float] = []
    for path, status in (("/forbidden", 403), ("/after", 200)):  # closed, then reopened
        gw = SecGateway(
            SecIdentity.parse(IDENTITY),
            lock=HeldLock(),
            inner_factory=lambda **_: httpx2.MockTransport(forbidden_then_ok),
        )
        with gw.client() as client:
            assert client.get(f"https://www.sec.gov{path}").status_code == status
        sent_at.append(gw.ledger.sent()[0].at)
    assert sent_at[1] - sent_at[0] == pytest.approx(PAUSE_AFTER_403)


# Gate: host, identity, lock --------------------------------------------------------------


def test_sec_hosts_are_exactly_the_two_used() -> None:
    assert frozenset({"www.sec.gov", "data.sec.gov"}) == SEC_HOSTS


@pytest.mark.parametrize(
    "url",
    [
        "https://example.test/x",
        "https://sec.gov.evil.test/x",
        "https://efts.sec.gov/LATEST/search-index",
        "http://www.sec.gov/x",  # plain http
        "https://www.sec.gov:8443/x",  # unexpected port
    ],
)
def test_disallowed_destination_is_refused_before_any_network_use(url: str) -> None:
    gw, seen = gateway(ok)
    with gw.client() as client, pytest.raises(DisallowedHostError):
        client.get(url)
    assert seen == []
    assert len(gw.ledger.sent()) == 0
    assert len(gw.ledger.refusals()) == 1


def test_identity_mismatch_is_refused() -> None:
    gw, seen = gateway(ok)
    with gw.client() as client, pytest.raises(IdentityMismatchError):
        client.get("https://www.sec.gov/x", headers={"User-Agent": "someone-else x@y.test"})
    assert seen == []
    assert gw.ledger.refusals()[0].reason == "identity_mismatch"


def test_no_request_without_the_cross_process_lock() -> None:
    gw, seen = gateway(ok, lock=UnheldLock())
    with gw.client() as client, pytest.raises(SecLockNotHeldError):
        client.get("https://www.sec.gov/x")
    assert seen == []
    assert gw.ledger.refusals()[0].reason == "lock_not_held"


def test_lock_is_checked_on_every_request() -> None:
    lock = HeldLock()
    gw, _ = gateway(ok, lock=lock)
    with gw.client() as client:
        for _ in range(3):
            client.get("https://data.sec.gov/submissions/CIK0001045810.json")
    assert lock.checks == 3


def test_allowed_request_is_sent_once_with_the_identity_and_recorded() -> None:
    gw, seen = gateway(ok)
    with gw.client() as client:
        response = client.get("https://data.sec.gov/submissions/CIK0001045810.json")
    assert response.status_code == 200
    assert [r.headers["User-Agent"] for r in seen] == [IDENTITY]
    sent = gw.ledger.sent()
    assert len(sent) == 1
    assert (sent[0].source, sent[0].host, sent[0].status) == ("weekly_intel", "data.sec.gov", 200)


# Redirects --------------------------------------------------------------------------------


def redirecting(location: str) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/start":
            return httpx2.Response(301, headers={"Location": location})
        return httpx2.Response(200, text="ok")

    return handler


def test_redirect_within_sec_is_followed_and_both_hops_counted() -> None:
    gw, seen = gateway(redirecting("https://data.sec.gov/end"))
    with gw.client() as client:
        assert client.get("https://www.sec.gov/start").status_code == 200
    assert [str(r.url) for r in seen] == ["https://www.sec.gov/start", "https://data.sec.gov/end"]
    assert len(gw.ledger.sent()) == 2


@pytest.mark.parametrize("location", ["https://evil.test/end", "http://www.sec.gov/end"])
def test_redirect_away_from_sec_is_refused_before_it_is_followed(location: str) -> None:
    gw, seen = gateway(redirecting(location))
    with gw.client() as client, pytest.raises(DisallowedHostError):
        client.get("https://www.sec.gov/start")
    assert [str(r.url) for r in seen] == ["https://www.sec.gov/start"]
    assert len(gw.ledger.sent()) == 1
    assert len(gw.ledger.refusals()) == 1


def test_redirect_chain_is_capped() -> None:
    gw, _ = gateway(
        lambda r: httpx2.Response(302, headers={"Location": "https://www.sec.gov/loop"})
    )
    with gw.client() as client, pytest.raises(httpx2.TooManyRedirects):
        client.get("https://www.sec.gov/loop")
    assert len(gw.ledger.sent()) == 4  # the first request plus three redirects


# Retries and 429 --------------------------------------------------------------------------


def test_status_retries_each_pass_the_gate() -> None:
    responses = iter([httpx2.Response(503), httpx2.Response(503), httpx2.Response(200)])
    clock = FakeClock()
    gw, seen = gateway(lambda _: next(responses), clock)
    with gw.client() as client:
        polite = PoliteClient(client, policy=RetryPolicy(base_delay=1.0), sleep=clock.sleep)
        assert polite.get("https://www.sec.gov/x").status_code == 200
    assert len(seen) == 3
    assert [s.status for s in gw.ledger.sent()] == [503, 503, 200]


def test_connection_failures_are_retried_and_each_attempt_counted() -> None:
    attempts = {"n": 0}

    def flaky(request: httpx2.Request) -> httpx2.Response:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise httpx2.ConnectError("refused", request=request)
        return httpx2.Response(200)

    clock = FakeClock()
    gw, _ = gateway(flaky, clock)
    with gw.client() as client:
        polite = PoliteClient(client, sleep=clock.sleep)
        assert polite.get("https://www.sec.gov/x").status_code == 200
    sent = gw.ledger.sent()
    assert len(sent) == 3
    assert [s.error for s in sent[:2]] == ["ConnectError", "ConnectError"]


def test_connection_failures_give_up_after_max_attempts() -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    clock = FakeClock()
    gw, _ = gateway(down, clock)
    with gw.client() as client, pytest.raises(httpx2.ConnectError):
        PoliteClient(client, policy=RetryPolicy(max_attempts=3), sleep=clock.sleep).get(
            "https://www.sec.gov/x"
        )
    assert len(gw.ledger.sent()) == 3


def test_429_pauses_the_shared_budget_for_every_caller() -> None:
    clock = FakeClock()
    responses = iter([httpx2.Response(429, headers={"Retry-After": "9"}), httpx2.Response(200)])
    gw, _ = gateway(lambda _: next(responses), clock)
    with gw.client() as client:
        client.get("https://www.sec.gov/a")
        throttled_at = clock.now
    with gw.client(source="edgartools") as other:  # a different caller, same budget
        other.get("https://www.sec.gov/b")
    sent = gw.ledger.sent()
    assert sent[1].at >= throttled_at + 9.0
    assert (sent[0].status, sent[1].source) == (429, "edgartools")


def test_429_without_retry_after_still_pauses_conservatively() -> None:
    clock = FakeClock()
    responses = iter([httpx2.Response(429), httpx2.Response(200)])
    gw, _ = gateway(lambda _: next(responses), clock)
    with gw.client() as client:
        client.get("https://www.sec.gov/a")
        throttled_at = clock.now
        client.get("https://www.sec.gov/b")
    assert gw.ledger.sent()[1].at >= throttled_at + 10.0


# Ledger -----------------------------------------------------------------------------------


def test_ledger_counts_by_source_and_keeps_refusals_apart() -> None:
    ledger = RequestLedger()
    ledger.record_sent("weekly_intel", "GET", "www.sec.gov", "/a", at=1.0)
    ledger.record_sent("edgartools", "GET", "data.sec.gov", "/b", at=1.2)
    ledger.record_refusal("edgartools", "disallowed_host", "evil.test")
    assert ledger.counts() == {"weekly_intel": 1, "edgartools": 1}
    assert len(ledger.refusals()) == 1
    assert len(ledger.sent()) == 2


# Finding 1: the lock is checked after the budget wait, right before sending ----------------


class LosableLock:
    """Held until ``lose`` is called; counts checks."""

    def __init__(self) -> None:
        self.held = True
        self.checks = 0

    def assert_held(self) -> None:
        self.checks += 1
        if not self.held:
            raise SecLockNotHeldError("lost")


def test_lock_lost_while_waiting_for_a_budget_slot_sends_nothing() -> None:
    lock = LosableLock()
    clock = FakeClock()

    def sleep(seconds: float) -> None:
        lock.held = False  # the lock is lost while the request waits for its slot
        clock.sleep(seconds)

    seen: list[httpx2.Request] = []
    gw = SecGateway(
        SecIdentity.parse(IDENTITY),
        lock=lock,
        budget=SecBudget(clock=clock, sleep=sleep),
        inner_factory=lambda **_: httpx2.MockTransport(lambda r: seen.append(r) or ok(r)),
    )
    gw.budget.pause(5.0)  # the request has to wait
    with gw.client() as client, pytest.raises(SecLockNotHeldError):
        client.get("https://www.sec.gov/a")
    assert seen == []
    assert gw.ledger.sent() == []
    assert [r.reason for r in gw.ledger.refusals()] == ["lock_not_held"]


def test_each_redirect_hop_rechecks_the_lock_after_its_own_budget_wait() -> None:
    lock = LosableLock()
    clock = FakeClock()

    def sleep(seconds: float) -> None:
        lock.held = False  # lost while the second hop waits its 200 ms
        clock.sleep(seconds)

    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return redirecting("https://www.sec.gov/end")(request)

    gw = SecGateway(
        SecIdentity.parse(IDENTITY),
        lock=lock,
        budget=SecBudget(clock=clock, sleep=sleep),
        inner_factory=lambda **_: httpx2.MockTransport(handler),
    )
    with gw.client() as client, pytest.raises(SecLockNotHeldError):
        client.get("https://www.sec.gov/start")
    assert [r.url.path for r in seen] == ["/start"]
    assert lock.checks == 2


def test_each_retry_rechecks_the_lock_before_it_is_sent() -> None:
    lock = LosableLock()
    clock = FakeClock()
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        lock.held = False  # lost after the first attempt was sent
        return httpx2.Response(503)

    gw = SecGateway(
        SecIdentity.parse(IDENTITY),
        lock=lock,
        budget=SecBudget(clock=clock, sleep=clock.sleep),
        inner_factory=lambda **_: httpx2.MockTransport(handler),
    )
    with gw.client() as client, pytest.raises(SecLockNotHeldError):
        PoliteClient(client, sleep=clock.sleep).get("https://www.sec.gov/x")
    assert len(seen) == 1
    assert len(gw.ledger.sent()) == 1


# Finding 3: a 429 holds back every request not yet sent, including waiting ones -----------


def run_thread(target: Callable[[], object]) -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def body() -> None:
        try:
            target()
        except BaseException as exc:  # reported to the test thread
            errors.append(exc)

    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    return thread, errors


def joined(thread: threading.Thread) -> None:
    thread.join(10)
    assert not thread.is_alive()


class Throttler:
    """Answers /throttled with a 429 (Retry-After: 5) once ``release`` is set."""

    def __init__(self) -> None:
        self.arrived = threading.Event()
        self.release = threading.Event()
        self.seen: list[str] = []
        self._guard = threading.Lock()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        with self._guard:
            self.seen.append(request.url.path)
        if request.url.path == "/throttled":
            self.arrived.set()
            assert self.release.wait(10)
            return httpx2.Response(429, headers={"Retry-After": "5"})
        return httpx2.Response(200)


def concurrent_gateway(
    throttler: Throttler, clock: ManualClock, lock: LockGuard | None = None
) -> SecGateway[LockGuard]:
    return SecGateway(
        SecIdentity.parse(IDENTITY),
        lock=lock or HeldLock(),
        budget=SecBudget(clock=clock, sleep=clock.sleep),
        inner_factory=lambda **_: httpx2.MockTransport(throttler),
    )


def test_a_429_holds_back_a_caller_already_waiting_for_its_slot() -> None:
    clock, throttler = ManualClock(100.0), Throttler()
    gw = concurrent_gateway(throttler, clock)
    with gw.client(source="edgartools") as theirs, gw.client() as ours:
        polite = PoliteClient(ours, sleep=clock.sleep)
        throttled, t_errors = run_thread(lambda: theirs.get("https://www.sec.gov/throttled"))
        assert throttler.arrived.wait(10)  # sent at 100.0; its answer is held back
        waiting, w_errors = run_thread(lambda: polite.get("https://www.sec.gov/ours"))
        clock.wait_for_sleepers(100.2)  # ours waits for the next 200 ms slot
        throttler.release.set()  # the 429 arrives while ours is waiting
        joined(throttled)
        clock.advance_to(100.2)  # ours wakes, sees the pause and waits again
        clock.wait_for_sleepers(105.0)
        assert throttler.seen == ["/throttled"]  # nothing was sent during the pause
        clock.advance_to(104.999)
        clock.wait_for_sleepers(105.0)
        assert throttler.seen == ["/throttled"]
        clock.advance_to(105.0)
        joined(waiting)
        after, a_errors = run_thread(lambda: theirs.get("https://www.sec.gov/after"))
        clock.wait_for_sleepers(105.2)  # normal 200 ms spacing resumes after the pause
        clock.advance_to(105.2)
        joined(after)
    assert t_errors == w_errors == a_errors == []
    sent = [(s.source, s.path, round(s.at, 6), s.status) for s in gw.ledger.sent()]
    assert sent == [
        ("edgartools", "/throttled", 100.0, 429),
        ("weekly_intel", "/ours", 105.0, 200),
        ("edgartools", "/after", 105.2, 200),
    ]


class BlockingLock:
    """Blocks the first check made from ``/ours``'s thread until the test lets it go."""

    def __init__(self) -> None:
        self.checking = threading.Event()
        self.proceed = threading.Event()
        self.blocked_thread: int | None = None

    def assert_held(self) -> None:
        if self.blocked_thread == threading.get_ident() and not self.proceed.is_set():
            self.checking.set()
            assert self.proceed.wait(10)


def test_a_429_during_the_lock_check_stops_a_slot_that_was_not_yet_sent() -> None:
    clock, throttler, lock = ManualClock(100.0), Throttler(), BlockingLock()
    gw = concurrent_gateway(throttler, clock, lock)
    with gw.client(source="edgartools") as theirs, gw.client() as ours:
        polite = PoliteClient(ours, sleep=clock.sleep)

        def ours_request() -> None:
            lock.blocked_thread = threading.get_ident()
            polite.get("https://www.sec.gov/ours")

        throttled, t_errors = run_thread(lambda: theirs.get("https://www.sec.gov/throttled"))
        assert throttler.arrived.wait(10)
        waiting, w_errors = run_thread(ours_request)
        clock.wait_for_sleepers(100.2)
        clock.advance_to(100.2)
        assert lock.checking.wait(10)  # ours is past its wait, checking the lock
        throttler.release.set()  # the 429 arrives before ours is sent
        joined(throttled)
        lock.proceed.set()
        clock.wait_for_sleepers(105.2)  # ours goes back to waiting out the pause
        assert throttler.seen == ["/throttled"]
        clock.advance_to(105.2)
        joined(waiting)
    assert t_errors == w_errors == []
    sent = [(s.path, round(s.at, 6)) for s in gw.ledger.sent()]
    assert sent == [("/throttled", 100.0), ("/ours", 105.2)]


# Finding 4: Retry-After at the gate --------------------------------------------------------


def http_date(seconds_from_now: float) -> str:
    return format_datetime(datetime.now(UTC) + timedelta(seconds=seconds_from_now), usegmt=True)


@pytest.mark.parametrize(
    ("retry_after", "pause"),
    [
        ("7", 7.0),
        ("0", 0.0),
        (None, DEFAULT_429_PAUSE),
        ("", DEFAULT_429_PAUSE),
        ("soon", DEFAULT_429_PAUSE),
        ("-5", DEFAULT_429_PAUSE),
        ("1.5", DEFAULT_429_PAUSE),
        ("²", DEFAULT_429_PAUSE),  # a superscript digit
        ("١٢", DEFAULT_429_PAUSE),  # Arabic-Indic digits
        ("86400000", MAX_429_PAUSE),
        ("9" * 400, MAX_429_PAUSE),
    ],
)
def test_retry_after_sets_a_bounded_shared_pause(retry_after: str | None, pause: float) -> None:
    clock = FakeClock()
    # Raw bytes, as a header arrives from the network.
    headers = [] if retry_after is None else [(b"Retry-After", retry_after.encode())]
    responses = iter([httpx2.Response(429, headers=headers), httpx2.Response(200)])
    gw, _ = gateway(lambda _: next(responses), clock)
    with gw.client() as client:
        client.get("https://www.sec.gov/a")
        throttled_at = clock.now
        client.get("https://www.sec.gov/b")
    assert gw.ledger.sent()[1].at - throttled_at == pytest.approx(max(pause, MIN_INTERVAL))


@pytest.mark.parametrize(("offset", "pause"), [(30.0, 30.0), (-30.0, 0.0), (10**7, MAX_429_PAUSE)])
def test_retry_after_http_dates_set_a_bounded_shared_pause(offset: float, pause: float) -> None:
    clock = FakeClock()
    throttle = httpx2.Response(429, headers={"Retry-After": http_date(offset)})
    responses = iter([throttle, httpx2.Response(200)])
    gw, _ = gateway(lambda _: next(responses), clock)
    with gw.client() as client:
        client.get("https://www.sec.gov/a")
        throttled_at = clock.now
        client.get("https://www.sec.gov/b")
    waited = gw.ledger.sent()[1].at - throttled_at
    assert waited == pytest.approx(max(pause, MIN_INTERVAL), abs=2.0)


def test_pause_is_capped() -> None:
    clock = FakeClock()
    budget = SecBudget(clock=clock, sleep=clock.sleep)
    budget.acquire()
    budget.pause(10**12)
    assert budget.acquire() - clock.now <= 0  # granted now, after waiting
    assert clock.sleeps == [pytest.approx(MAX_429_PAUSE)]


# 403: every SEC 403 pauses all callers for PAUSE_AFTER_403 and is never retried ----------


def forbidden_then_ok(request: httpx2.Request) -> httpx2.Response:
    if request.url.path.startswith("/forbidden"):
        return httpx2.Response(403, headers={"Retry-After": "1"}, text="Access Denied")
    return httpx2.Response(200)


def test_403_pause_is_ten_minutes() -> None:
    assert PAUSE_AFTER_403 == 600.0
    assert PAUSE_AFTER_403 <= MAX_429_PAUSE  # the budget's cap does not shorten it


def test_403_is_sent_once_by_polite_client_and_returned_unchanged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock()
    gw, seen = gateway(forbidden_then_ok, clock)
    caplog.set_level(logging.WARNING, logger="weekly_intel.collect.sec")
    with gw.client() as client:
        response = PoliteClient(client, sleep=clock.sleep).get("https://www.sec.gov/forbidden")
    assert response.status_code == 403
    assert response.text == "Access Denied"
    assert len(seen) == 1
    assert [(s.status, s.path) for s in gw.ledger.sent()] == [(403, "/forbidden")]
    assert "403" in caplog.text
    assert IDENTITY not in caplog.text
    assert "ci@weekly-intel.test" not in caplog.text


def test_403_from_polite_client_pauses_a_later_edgartools_request() -> None:
    clock = FakeClock()
    gw, _ = gateway(forbidden_then_ok, clock)
    with gw.client() as ours, gw.client(source="edgartools") as theirs:
        PoliteClient(ours, sleep=clock.sleep).get("https://www.sec.gov/forbidden")
        forbidden_at = clock.now
        theirs.get("https://data.sec.gov/after")
    sent = gw.ledger.sent()
    assert (sent[1].source, sent[1].at) == ("edgartools", pytest.approx(forbidden_at + 600.0))


def test_403_from_edgartools_pauses_a_later_polite_client_request() -> None:
    clock = FakeClock()
    gw, _ = gateway(forbidden_then_ok, clock)
    with gw.client(source="edgartools") as theirs, gw.client() as ours:
        assert theirs.get("https://www.sec.gov/forbidden").status_code == 403
        forbidden_at = clock.now
        PoliteClient(ours, sleep=clock.sleep).get("https://www.sec.gov/after")
    sent = gw.ledger.sent()
    assert (sent[1].source, sent[1].at) == ("weekly_intel", pytest.approx(forbidden_at + 600.0))


def test_403_with_a_short_retry_after_still_pauses_for_the_full_ten_minutes() -> None:
    clock = FakeClock()
    gw, _ = gateway(forbidden_then_ok, clock)  # the 403 carries Retry-After: 1
    with gw.client() as client:
        client.get("https://www.sec.gov/forbidden")
        forbidden_at = clock.now
        client.get("https://www.sec.gov/after")
    assert gw.ledger.sent()[1].at == pytest.approx(forbidden_at + PAUSE_AFTER_403)


class HeldAnswers:
    """Answers each path in ``held`` with ``status`` once its ``release`` event is set."""

    def __init__(self, status: int, *held: str) -> None:
        self.status = status
        self.arrived = {path: threading.Event() for path in held}
        self.release = {path: threading.Event() for path in held}
        self.seen: list[str] = []
        self._guard = threading.Lock()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        with self._guard:
            self.seen.append(path)
        if path in self.release:
            self.arrived[path].set()
            assert self.release[path].wait(10)
            return httpx2.Response(self.status)
        return httpx2.Response(200)


def held_gateway(answers: HeldAnswers, clock: ManualClock) -> SecGateway[LockGuard]:
    return SecGateway(
        SecIdentity.parse(IDENTITY),
        lock=HeldLock(),
        budget=SecBudget(clock=clock, sleep=clock.sleep),
        inner_factory=lambda **_: httpx2.MockTransport(answers),
    )


def test_a_403_holds_back_a_caller_already_waiting_for_its_slot() -> None:
    clock, answers = ManualClock(100.0), HeldAnswers(403, "/forbidden")
    gw = held_gateway(answers, clock)
    with gw.client(source="edgartools") as theirs, gw.client() as ours:
        polite = PoliteClient(ours, sleep=clock.sleep)
        forbidden, f_errors = run_thread(lambda: theirs.get("https://www.sec.gov/forbidden"))
        assert answers.arrived["/forbidden"].wait(10)  # sent at 100.0, answer held back
        waiting, w_errors = run_thread(lambda: polite.get("https://www.sec.gov/ours"))
        clock.wait_for_sleepers(100.2)
        answers.release["/forbidden"].set()  # the 403 arrives while ours is waiting
        joined(forbidden)
        clock.advance_to(100.2)
        clock.wait_for_sleepers(700.0)  # ours waits out the full 600 s
        clock.advance_to(699.999)
        clock.wait_for_sleepers(700.0)
        assert answers.seen == ["/forbidden"]  # nothing was sent during the pause
        clock.advance_to(700.0)
        joined(waiting)
        after, a_errors = run_thread(lambda: theirs.get("https://www.sec.gov/after"))
        clock.wait_for_sleepers(700.2)  # normal 200 ms spacing resumes
        clock.advance_to(700.2)
        joined(after)
    assert f_errors == w_errors == a_errors == []
    sent = [(s.source, s.path, round(s.at, 6), s.status) for s in gw.ledger.sent()]
    assert sent == [
        ("edgartools", "/forbidden", 100.0, 403),
        ("weekly_intel", "/ours", 700.0, 200),
        ("edgartools", "/after", 700.2, 200),
    ]


def test_a_second_403_during_a_pause_restarts_it() -> None:
    clock, answers = ManualClock(100.0), HeldAnswers(403, "/forbidden-1", "/forbidden-2")
    gw = held_gateway(answers, clock)
    with gw.client(source="edgartools") as theirs, gw.client() as ours:
        polite = PoliteClient(ours, sleep=clock.sleep)
        first, e1 = run_thread(lambda: theirs.get("https://www.sec.gov/forbidden-1"))
        assert answers.arrived["/forbidden-1"].wait(10)  # sent at 100.0
        second, e2 = run_thread(lambda: theirs.get("https://www.sec.gov/forbidden-2"))
        clock.wait_for_sleepers(100.2)
        clock.advance_to(100.2)
        assert answers.arrived["/forbidden-2"].wait(10)  # sent at 100.2, still in flight
        waiting, w_errors = run_thread(lambda: polite.get("https://www.sec.gov/ours"))
        clock.wait_for_sleepers(100.4)
        answers.release["/forbidden-1"].set()  # first 403 at 100.2: pause until 700.2
        joined(first)
        clock.advance_to(300.0)
        clock.wait_for_sleepers(700.2)
        answers.release["/forbidden-2"].set()  # second 403 at 300.0: pause until 900.0
        joined(second)
        clock.advance_to(700.2)
        clock.wait_for_sleepers(900.0)  # the first pause's end no longer releases anyone
        assert answers.seen == ["/forbidden-1", "/forbidden-2"]
        clock.advance_to(900.0)
        joined(waiting)
        after, a_errors = run_thread(lambda: theirs.get("https://www.sec.gov/after"))
        clock.wait_for_sleepers(900.2)
        clock.advance_to(900.2)
        joined(after)
    assert e1 == e2 == w_errors == a_errors == []
    sent = [(s.path, round(s.at, 6), s.status) for s in gw.ledger.sent()]
    assert sent == [
        ("/forbidden-1", 100.0, 403),
        ("/forbidden-2", 100.2, 403),
        ("/ours", 900.0, 200),
        ("/after", 900.2, 200),
    ]


# Bypass: no other module may build an HTTP client or import edgartools --------------------

NETWORK_USE = re.compile(
    r"\bhttpx2?\b|\bbuild_client\(|\burllib\.request\b|\burlopen\(|\burllib3\b|"
    r"\baiohttp\b|\bhttp\.client\b|^\s*(?:import|from) (?:requests|socket|edgar)\b",
    re.MULTILINE,
)


def test_only_reviewed_modules_can_reach_the_network() -> None:
    """A new entry here needs a review: SEC requests must go through ``SecGateway``."""
    root = BACKEND_DIR / "src" / "weekly_intel"
    found = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if NETWORK_USE.search(path.read_text(encoding="utf-8"))
    }
    assert found == {
        "collect/http.py",
        "collect/sec.py",
        "collect/edgar_setup.py",
        "onboard/definitions.py",  # its publishers only; SEC's own through the gateway
        # Wraps SecGateway's transport, and calls build_client only with that transport.
        "spike_a/fetch.py",
        # The offline stand-in for SEC: it answers from memory and opens nothing.
        "spike_a/mock_sec.py",
    }
