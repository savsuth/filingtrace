"""Polite HTTP access on httpx2: one client configuration, a token bucket, status retries.

Responses with retryable status codes (429 and 5xx) and failed connections are retried
here with exponential backoff, honouring ``Retry-After``, so every attempt passes back
through the client's transport (the SEC gate counts each one). Clock and sleep are
injectable so tests run instantly.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx2

Clock = Callable[[], float]
Sleep = Callable[[float], None]


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 5
    base_delay: float = 1.0
    max_delay: float = 60.0
    retry_statuses: frozenset[int] = field(
        default_factory=lambda: frozenset({429, 500, 502, 503, 504})
    )

    def backoff(self, attempt: int) -> float:
        """Delay before retry number ``attempt`` (1-based)."""
        return min(self.max_delay, self.base_delay * 2 ** (attempt - 1))


class TokenBucket:
    """Allows ``rate`` requests per second on average, bursts up to ``capacity``."""

    def __init__(
        self,
        rate: float,
        capacity: float = 1.0,
        clock: Clock = time.monotonic,
        sleep: Sleep = time.sleep,
    ) -> None:
        if rate <= 0 or capacity < 1:
            raise ValueError("rate must be positive and capacity at least 1")
        self._rate = rate
        self._capacity = capacity
        self._tokens = capacity
        self._clock = clock
        self._sleep = sleep
        self._updated = clock()

    def acquire(self) -> None:
        now = self._clock()
        self._tokens = min(self._capacity, self._tokens + (now - self._updated) * self._rate)
        self._updated = now
        if self._tokens < 1:
            wait = (1 - self._tokens) / self._rate
            self._sleep(wait)
            self._updated = self._clock()
            self._tokens = 1.0
        self._tokens -= 1


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Seconds to wait from a ``Retry-After`` header (ASCII delta-seconds or HTTP-date).

    Anything else, including malformed or negative values, gives ``None``; never raises.
    """
    if value is None:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():  # isdigit alone accepts digits like "²"
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if moment.tzinfo is None:  # "-0000": a UTC time from an unknown zone (RFC 5322)
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (moment - now).total_seconds())


class SecHostRefusedError(RuntimeError):
    """SEC is reached only through the SEC gate (``collect/sec.py``), never from here."""


class _NotSec(httpx2.HTTPTransport):
    """The network for other sources. It refuses every SEC host, redirects included."""

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        host = request.url.host.lower().rstrip(".")
        if host == "sec.gov" or host.endswith(".sec.gov"):
            raise SecHostRefusedError(f"{host} is reachable only through the SEC gate")
        return super().handle_request(request)


def build_client(
    user_agent: str,
    *,
    timeout: float = 30.0,
    connect_retries: int = 3,
    transport: httpx2.BaseTransport | None = None,
    max_redirects: int = 20,
) -> httpx2.Client:
    """An httpx2 client with a declared User-Agent and explicit timeouts."""
    if not user_agent.strip():
        raise ValueError("a declared User-Agent is required")
    return httpx2.Client(
        headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
        timeout=httpx2.Timeout(timeout, connect=10.0),
        transport=transport or _NotSec(retries=connect_retries),
        follow_redirects=True,
        max_redirects=max_redirects,
    )


_CONNECT_ERRORS = (httpx2.ConnectError, httpx2.ConnectTimeout)


class PoliteClient:
    """GET with status and connection retries, rate-limited when given a limiter.

    Returns the last response if status retries run out; re-raises the last connection
    error if connection retries run out. SEC traffic passes no limiter: its transport
    holds the shared budget.
    """

    def __init__(
        self,
        client: httpx2.Client,
        limiter: TokenBucket | None = None,
        policy: RetryPolicy | None = None,
        sleep: Sleep = time.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client = client
        self._limiter = limiter
        self._policy = policy or RetryPolicy()
        self._sleep = sleep
        self._now = now

    def get(self, url: str, headers: Mapping[str, str] | None = None) -> httpx2.Response:
        response = self.open(url, headers)
        try:
            response.read()
        finally:
            response.close()
        return response

    def open(self, url: str, headers: Mapping[str, str] | None = None) -> httpx2.Response:
        """Like ``get``, but the body is not read yet. The caller must close the response.

        Retries end when the headers arrive: a body that breaks off is not retried.
        """
        attempt = 1
        while True:
            if self._limiter is not None:
                self._limiter.acquire()
            try:
                request = self._client.build_request("GET", url, headers=dict(headers or {}))
                response = self._client.send(request, stream=True)
            except _CONNECT_ERRORS:
                if attempt >= self._policy.max_attempts:
                    raise
                self._sleep(self._policy.backoff(attempt))
                attempt += 1
                continue
            retryable = response.status_code in self._policy.retry_statuses
            if not retryable or attempt >= self._policy.max_attempts:
                return response
            response.close()
            delay = parse_retry_after(response.headers.get("Retry-After"), self._now())
            self._sleep(min(self._policy.max_delay, delay or self._policy.backoff(attempt)))
            attempt += 1
