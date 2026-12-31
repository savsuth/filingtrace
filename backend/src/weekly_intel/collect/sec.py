"""The SEC access layer: every request to SEC passes one gate.

Our own client and edgartools (see ``edgar_setup``) both send through ``SecTransport``.
For each request, in this order, the gate:

1. refuses anything but https on port 443 to ``www.sec.gov`` or ``data.sec.gov`` (and
   ``xbrl.sec.gov``, for a gateway opened for SEC's standard definitions);
2. refuses a ``User-Agent`` other than the configured SEC identity;
3. waits for a slot from the process-wide ``SecBudget`` (at least 200 ms apart, no
   bursts, none during a 429 pause);
4. after the wait, refuses unless this process still holds the cross-process SEC lock;
5. takes the slot only if the spacing and any 429 pause still allow it (otherwise it
   waits again and repeats step 4);
6. with a ``CampaignGuard``, reserves the attempt in the SEC ledger (``campaign.py``):
   refused if the campaign's budget is used up or its authorization is no longer valid,
   and sent back to step 3 while any pause recorded by any process is still running;
7. records the request in the ``RequestLedger`` and sends it at once. Its answer, with
   any pause it causes, is recorded in the SEC ledger as one event.

**The only way to the network.** A gateway sends nothing unless it is given a transport:
the default refuses every request. ``open_sec_gateway`` is the one place that builds the
network transport, and only for a guard whose run the SEC ledger records as authorized
(``CampaignGuard.network_allowed``), with an identity that is not a test address.

Each redirect hop and each retry is a separate request through the gate, so all are
checked, limited and counted. A 429, or any 403, pauses every request not yet sent,
including callers already waiting for a slot; a request already sent cannot be recalled.
A 403 is returned to the caller unchanged and is never retried here.

Refusals raise subclasses of ``SecRefusalError``, which derives from ``Exception`` and
from no httpx or OS error, so edgartools' retry predicate
(``isinstance(exc, RETRYABLE_EXCEPTIONS)``) never retries them.

The cross-process SEC lock (``SecLock``) is a PostgreSQL session advisory lock named
``sec_budget``, so at most one process using the database talks to SEC at a time:

* acquired by ``open_sec_gateway`` (or ``SecLock.acquire``) before the gateway is used,
  on a dedicated AUTOCOMMIT connection, waiting at most ``wait_seconds``;
* held for the gateway's whole lifetime on that connection;
* checked on every request after its budget wait and just before it is sent, by asking
  ``pg_locks`` on that same connection whether this backend still holds it; a lost
  connection or a missing lock refuses the request. The gateway never re-acquires it:
  open a new gateway instead;
* released when the gateway closes (``pg_advisory_unlock``, then the connection closes),
  and released by PostgreSQL itself when the connection or the process dies. If the
  unlock (or the acquire) fails, the connection is discarded rather than returned to the
  pool, so no pooled session can keep the lock;
* owned by the process that acquired it: a forked child inherits the connection, but its
  requests are refused;
* never waited on without limit: acquiring it, and each check, run with a time limit. A
  check that runs out of time counts as a lost lock and refuses the request.

The in-memory budget is shared by every gateway in the process, so a pause outlives the
gateway that caused it. Between processes, runs and restarts, the SEC ledger carries the
pauses, the spacing and the campaign's budget.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Protocol

import httpx2
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from weekly_intel.collect.campaign import CampaignGuard, Reservation
from weekly_intel.collect.http import build_client, parse_retry_after
from weekly_intel.collect.refusal import SecRefusalError
from weekly_intel.db.locks import lock_key

logger = logging.getLogger(__name__)

SEC_HOSTS = frozenset({"www.sec.gov", "data.sec.gov"})
# Where SEC publishes the standard taxonomies. Not in SEC_HOSTS, which authorized plans name.
DEFINITIONS_HOST = "xbrl.sec.gov"
MIN_INTERVAL = 0.2
DEFAULT_429_PAUSE = 10.0  # a 429 with a missing or malformed Retry-After
# The longest shared pause any 429 can cause: honours any plausible Retry-After, while a
# malformed or absurd value cannot stall the process indefinitely.
MAX_429_PAUSE = 600.0
# Every 403 from SEC pauses all SEC requests this long. SEC documents that a client over
# its rate limit may resume once its rate has stayed below the threshold for 10 minutes,
# but not which status it uses, nor how to tell a rate limit from an identity or policy
# refusal. So every 403 gets the full 10 minutes (our decision; see PLAN.md 3.2).
PAUSE_AFTER_403 = 600.0
MAX_REDIRECTS = 3
CONNECT_SECONDS = 15.0  # to open the lock's database connection
CHECK_SECONDS = 10.0  # for one lock check
SEC_LOCK_NAME = "sec_budget"
PLACEHOLDER = "weekly-intel your-name your-email@example.com"
# Reserved by RFC 2606, so never a real contact. ``.test`` is left out: the tests and the
# image check need an identity that parses and cannot be anyone's.
_RESERVED_DOMAINS = (
    "example.com",
    "example.net",
    "example.org",
    "example",
    "invalid",
    "localhost",
)
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_LOCK_NOT_AVAILABLE = "55P03"


class IdentityError(SecRefusalError):
    reason = "invalid_identity"


class DisallowedHostError(SecRefusalError):
    reason = "disallowed_host"


class IdentityMismatchError(SecRefusalError):
    reason = "identity_mismatch"


class SecLockNotHeldError(SecRefusalError):
    reason = "lock_not_held"


class SecLockBusyError(SecRefusalError):
    reason = "lock_busy"


class AsyncRequestRefusedError(SecRefusalError):
    reason = "async_refused"


class NoTransportError(SecRefusalError):
    reason = "no_transport"


@dataclass(frozen=True, repr=False)
class SecIdentity:
    """The declared SEC contact. Its value never appears in ``repr`` or ``str``."""

    value: str

    def __repr__(self) -> str:
        return "SecIdentity(<hidden>)"

    __str__ = __repr__

    @classmethod
    def parse(cls, value: str | None) -> SecIdentity:
        if value is None or not value.strip():
            raise IdentityError("WI_SEC_USER_AGENT is not set")
        declared = " ".join(value.split())
        if declared == PLACEHOLDER:
            raise IdentityError("WI_SEC_USER_AGENT is still the .env.example placeholder")
        if not (declared.isascii() and declared.isprintable()):
            raise IdentityError("WI_SEC_USER_AGENT must be printable ASCII")
        parts = declared.split(" ")
        if len(parts) < 2 or not _EMAIL.match(parts[-1]):
            raise IdentityError("WI_SEC_USER_AGENT must be '<name> <contact email>'")
        domain = parts[-1].rsplit("@", 1)[1].lower().rstrip(".")
        if any(domain == d or domain.endswith("." + d) for d in _RESERVED_DOMAINS):
            raise IdentityError("WI_SEC_USER_AGENT uses a reserved example domain")
        return cls(declared)


class SecBudget:
    """One process-wide budget: grants at least ``MIN_INTERVAL`` apart, never in bursts.

    Callers wait outside the lock and re-check on waking, so a ``pause`` made while they
    wait holds them too. A slot is granted only at the moment the caller is about to
    send, after its ``check``; a pause or another grant made during the check sends the
    caller back to waiting.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._next = float("-inf")
        self._paused_until = float("-inf")
        self._lock = threading.Lock()

    def acquire(self, check: Callable[[], None] | None = None) -> float:
        """Wait for a slot, run ``check``, take the slot; return its time on the clock."""
        while True:
            with self._lock:
                wait = max(self._next, self._paused_until) - self._clock()
            if wait > 0:
                self._sleep(wait)
                continue
            if check is not None:
                check()  # may raise: no slot is taken
            with self._lock:
                now = self._clock()
                if now >= self._next and now >= self._paused_until:
                    self._next = now + MIN_INTERVAL
                    return now

    def sleep(self, seconds: float) -> None:
        self._sleep(seconds)

    def pause(self, seconds: float) -> None:
        """Hold every grant not yet made for ``seconds`` (a 429), capped at MAX_429_PAUSE."""
        seconds = min(max(seconds, 0.0), MAX_429_PAUSE)
        with self._lock:
            self._paused_until = max(self._paused_until, self._clock() + seconds)


# The budget of every gateway in this process, so closing and reopening one keeps its pauses.
_PROCESS_BUDGET = SecBudget()


@dataclass
class SentRequest:
    source: str
    method: str
    host: str
    path: str
    at: float
    status: int | None = None
    error: str | None = None


@dataclass(frozen=True)
class Refusal:
    source: str
    reason: str
    host: str


class RequestLedger:
    """Every request handed to the network, and every refusal, kept apart."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sent: list[SentRequest] = []
        self._refusals: list[Refusal] = []

    def record_sent(
        self, source: str, method: str, host: str, path: str, *, at: float
    ) -> SentRequest:
        entry = SentRequest(source, method, host, path, at)
        with self._lock:
            self._sent.append(entry)
        return entry

    def record_refusal(self, source: str, reason: str, host: str) -> Refusal:
        entry = Refusal(source, reason, host)
        with self._lock:
            self._refusals.append(entry)
        return entry

    def sent(self) -> list[SentRequest]:
        with self._lock:
            return list(self._sent)

    def refusals(self) -> list[Refusal]:
        with self._lock:
            return list(self._refusals)

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for entry in self.sent():
            counts[entry.source] = counts.get(entry.source, 0) + 1
        return counts


class LockGuard(Protocol):
    def assert_held(self) -> None: ...


class UnheldLock:
    """A lock that is never held: every request through its gateway is refused."""

    backend_pid: int | None = None

    def assert_held(self) -> None:
        raise SecLockNotHeldError("this process does not hold the SEC lock")


class SecLock:
    """The cross-process SEC lock: a PostgreSQL session advisory lock (see module doc)."""

    def __init__(
        self,
        engine: Engine,
        *,
        name: str = SEC_LOCK_NAME,
        wait_seconds: float = 60.0,
        check_seconds: float = CHECK_SECONDS,
    ) -> None:
        self._engine = engine
        self._check_seconds = check_seconds
        self._key = lock_key(name)
        unsigned = self._key & 0xFFFFFFFFFFFFFFFF
        self._classid = unsigned >> 32
        self._objid = unsigned & 0xFFFFFFFF
        self._wait = wait_seconds
        self._connection: Connection | None = None
        self._owner_pid: int | None = None
        self._mutex = threading.Lock()
        self.backend_pid: int | None = None
        self.scope: str | None = None  # the database whose advisory locks this one excludes
        self.clock_offset: float | None = None  # this machine's wall clock minus the server's
        self.clock_uncertainty = 0.0  # half the round trip of that reading

    def acquire(self) -> None:
        with self._mutex:
            if self._connection is not None:
                raise RuntimeError("the SEC lock is already held by this object")
            limit = max(self._wait, 0) + self._check_seconds + CONNECT_SECONDS
            connection, pid = _bounded(self._open, limit, _discard_pair, "acquiring the SEC lock")
            self.backend_pid = pid
            self._connection = connection
            self._owner_pid = os.getpid()

    def _open(self) -> tuple[Connection, int]:
        connection = self._engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        try:
            if not self._take(connection):
                raise SecLockBusyError("another process holds the SEC lock")
            pid = int(connection.execute(text("SELECT pg_backend_pid()")).scalar_one())
            before = time.time()
            scope, server = connection.execute(_SCOPE).one()
            after = time.time()
            self.scope = str(scope)
            self.clock_offset = (before + after) / 2 - float(server)
            self.clock_uncertainty = (after - before) / 2
        except BaseException:
            _discard(connection)  # never pool a session whose lock state is unknown
            raise
        return connection, pid

    def _take(self, connection: Connection) -> bool:
        key = {"k": self._key}
        if self._wait <= 0:
            return bool(
                connection.execute(text("SELECT pg_try_advisory_lock(:k)"), key).scalar_one()
            )
        connection.execute(
            text("SELECT set_config('lock_timeout', :t, false)"),
            {"t": f"{int(self._wait * 1000)}ms"},
        )
        try:
            connection.execute(text("SELECT pg_advisory_lock(:k)"), key)
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == _LOCK_NOT_AVAILABLE:
                return False
            raise
        finally:
            connection.execute(text("SELECT set_config('lock_timeout', '0', false)"))
        return True

    def assert_held(self) -> None:
        with self._mutex:
            connection = self._connection
            if connection is None:
                raise SecLockNotHeldError("this process does not hold the SEC lock")
            if self._owner_pid != os.getpid():
                raise SecLockNotHeldError("the SEC lock belongs to the parent process")

            def query() -> bool:
                return bool(
                    connection.execute(
                        text(
                            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
                            "AND pid = pg_backend_pid() AND granted AND classid::bigint = :c "
                            "AND objid::bigint = :o AND objsubid = 1)"
                        ),
                        {"c": self._classid, "o": self._objid},
                    ).scalar_one()
                )

            try:
                held = _bounded(query, self._check_seconds, None, "checking the SEC lock")
            except SQLAlchemyError as exc:  # the connection died or was invalidated
                raise SecLockNotHeldError("the SEC lock connection is gone") from exc
            except SecLockNotHeldError:
                # The connection is left to its stuck thread; this object never uses it again.
                self._connection = None
                raise
            if not held:
                raise SecLockNotHeldError("the SEC lock is no longer held")

    def release(self) -> None:
        with self._mutex:
            connection, self._connection = self._connection, None
            if connection is None or self._owner_pid != os.getpid():
                return  # a forked child must not touch its parent's session
            try:
                connection.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": self._key})
            except SQLAlchemyError:
                # The lock may still be held: discard the connection instead of pooling it,
                # so PostgreSQL ends the session and releases the lock.
                logger.warning("SEC lock unlock failed; discarding its connection")
                connection.invalidate()
            finally:
                connection.close()

    def __enter__(self) -> SecLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()


# Advisory locks exclude each other only within one database of one cluster.
# The server's clock is shared by every machine that uses this database: comparing each one
# with it bounds how far two machines' wall clocks can differ.
_SCOPE = text(
    "SELECT current_database() || '@' || "
    "(SELECT system_identifier FROM pg_control_system())::text, "
    "extract(epoch FROM clock_timestamp())"
)


def _discard(connection: Connection) -> None:
    connection.invalidate()
    connection.close()


def _discard_pair(value: tuple[Connection, int]) -> None:
    _discard(value[0])


def _bounded[T](
    call: Callable[[], T], seconds: float, late: Callable[[T], None] | None, what: str
) -> T:
    """``call()`` in a thread, waited for at most ``seconds``. Past that, the lock counts as
    not held: ``SecLockNotHeldError``. A result that arrives later goes to ``late``."""
    outcome: list[T] = []
    failure: list[BaseException] = []
    guard = threading.Lock()
    abandoned = False

    def body() -> None:
        try:
            value = call()
        except BaseException as exc:
            failure.append(exc)
            return
        with guard:
            if not abandoned:
                outcome.append(value)
                return
        if late is not None:
            late(value)

    worker = threading.Thread(target=body, daemon=True, name=f"sec-lock: {what}")
    worker.start()
    worker.join(seconds)
    with guard:
        if not outcome and not failure:
            abandoned = True
    if abandoned:
        raise SecLockNotHeldError(f"{what} took longer than {seconds:.0f} s")
    if failure:
        raise failure[0]
    return outcome[0]


class TransportFactory(Protocol):
    """Builds the innermost transport from the transport parameters a client passes."""

    def __call__(self, **params: Any) -> httpx2.BaseTransport: ...


def _network_transport(**params: Any) -> httpx2.BaseTransport:
    # No hidden connection retries: each attempt must pass the gate to be counted.
    return httpx2.HTTPTransport(retries=0, **params)


class _NoNetwork(httpx2.BaseTransport):
    """The default: a gateway that was given no transport sends nothing."""

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        raise NoTransportError("this gateway has no network transport")


def _no_network(**params: Any) -> httpx2.BaseTransport:
    return _NoNetwork()


class SecGateway[LockT: LockGuard]:
    """The identity, cross-process lock, shared budget and ledger behind every SEC request."""

    def __init__(
        self,
        identity: SecIdentity,
        lock: LockT,
        budget: SecBudget | None = None,
        ledger: RequestLedger | None = None,
        inner_factory: TransportFactory | None = None,
        guard: CampaignGuard | None = None,
    ) -> None:
        self.identity = identity
        self.lock = lock
        self.budget = budget or _PROCESS_BUDGET
        self.ledger = ledger or RequestLedger()
        self.guard = guard
        self.hosts = SEC_HOSTS
        self._inner_factory = inner_factory or _no_network

    def allow_definitions(self) -> None:
        """Let this gateway reach SEC's standard taxonomies too, under every other rule."""
        self.hosts = SEC_HOSTS | {DEFINITIONS_HOST}

    def transport(self, source: str, **params: Any) -> SecTransport:
        return SecTransport(self, source, self._inner_factory(**params))

    def client(self, source: str = "weekly_intel", timeout: float = 30.0) -> httpx2.Client:
        return build_client(
            self.identity.value,
            timeout=timeout,
            transport=self.transport(source),
            max_redirects=MAX_REDIRECTS,
        )


class SecTransport(httpx2.BaseTransport):
    """The gate (see module doc). One per client; the gateway is shared."""

    def __init__(self, gateway: SecGateway[Any], source: str, inner: httpx2.BaseTransport) -> None:
        self.gateway = gateway
        self.source = source
        self._inner = inner

    def _refuse(self, error: SecRefusalError, host: str) -> SecRefusalError:
        self.gateway.ledger.record_refusal(self.source, error.reason, host)
        if self.gateway.guard is not None:
            try:
                self.gateway.guard.refused(self.source, error.reason, host)
            except SecRefusalError:
                logger.warning("the SEC ledger could not record a refusal")
        return error

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        gateway, url = self.gateway, request.url
        if url.scheme != "https" or url.host not in gateway.hosts or url.port not in (None, 443):
            raise self._refuse(
                DisallowedHostError(f"refused {url.scheme}://{url.host}: not an SEC host"),
                url.host,
            )
        if request.headers.get("User-Agent") != gateway.identity.value:
            raise self._refuse(
                IdentityMismatchError("request does not carry the configured SEC identity"),
                url.host,
            )

        def lock_still_held() -> None:  # after the budget wait, just before sending
            try:
                gateway.lock.assert_held()
            except SecLockNotHeldError as exc:
                raise self._refuse(exc, url.host) from None

        guard = gateway.guard
        reservation: Reservation | None = None
        while True:
            at = gateway.budget.acquire(check=lock_still_held)
            if guard is None:
                break
            try:
                reserved = guard.reserve(self.source, url.host, url.path)
            except SecRefusalError as exc:
                raise self._refuse(exc, url.host) from None
            if isinstance(reserved, Reservation):
                reservation = reserved
                break
            gateway.budget.sleep(reserved)  # a pause or spacing another process recorded
        entry = gateway.ledger.record_sent(self.source, request.method, url.host, url.path, at=at)
        try:
            response = self._inner.handle_request(request)
        except BaseException as exc:
            entry.error = type(exc).__name__
            if guard is not None and reservation is not None:
                try:
                    guard.answered(reservation, error=entry.error)
                except SecRefusalError:  # left unanswered, it pauses later traffic
                    logger.error("the SEC ledger could not record a failed attempt")
            raise
        entry.status = response.status_code
        pause: float | None = None
        if response.status_code == 403:
            # The identity is not logged; the response body is left to the caller.
            logger.warning(
                "SEC answered 403 for %s %s%s; pausing every SEC request for %.0f s",
                request.method,
                url.host,
                url.path,
                PAUSE_AFTER_403,
            )
            pause = PAUSE_AFTER_403
        if response.status_code == 429:
            delay = parse_retry_after(response.headers.get("Retry-After"), datetime.now(UTC))
            pause = min(DEFAULT_429_PAUSE if delay is None else delay, MAX_429_PAUSE)
        if pause is not None:
            gateway.budget.pause(pause)
        if guard is not None and reservation is not None:
            try:
                guard.answered(reservation, status=response.status_code, pause=pause)
            except SecRefusalError:
                # Unrecorded, the attempt stays without an answer, which pauses every later
                # request as a 403 would. The response still reaches the caller.
                logger.error("the SEC ledger could not record an answer")
        return response

    def close(self) -> None:
        self._inner.close()


_TEST_DOMAINS = (".test", ".example", ".invalid", ".localhost")


def require_real_identity(identity: SecIdentity) -> SecIdentity:
    """Refuse an identity the tests use: real requests need a real contact."""
    domain = identity.value.rsplit("@", 1)[1].lower().rstrip(".")
    if domain.endswith(_TEST_DOMAINS):
        raise IdentityError("a test address cannot be used for real SEC requests")
    return identity


@contextmanager
def open_sec_gateway(
    engine: Engine,
    identity: SecIdentity,
    *,
    guard: CampaignGuard,
    wait_seconds: float = 60.0,
    inner_factory: TransportFactory | None = None,
    budget: SecBudget | None = None,
) -> Generator[SecGateway[SecLock], None, None]:
    """Acquire the cross-process SEC lock, yield the gateway, release the lock on exit.

    Without ``inner_factory`` the gateway sends to the network. That needs a guard whose run
    the SEC ledger records as authorized, and an identity that is not a test address.
    Nothing else in the project builds a network transport.
    """
    if inner_factory is None:
        if not guard.network_allowed:
            raise NoTransportError("the SEC ledger records no valid authorization for this run")
        require_real_identity(identity)
    lock = SecLock(engine, wait_seconds=wait_seconds)
    lock.acquire()
    try:
        yield SecGateway(
            identity,
            lock,
            budget=budget,
            inner_factory=inner_factory or _network_transport,
            guard=guard,
        )
    finally:
        lock.release()
