"""Polite HTTP access on httpx2: one client configuration, a token bucket, status retries.

httpx2's ``HTTPTransport(retries=...)`` retries failed connections only. Responses
with retryable status codes (429 and 5xx) are retried here with exponential backoff,
honouring ``Retry-After``. Clock and sleep are injectable so tests run instantly.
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
    """Seconds to wait from a ``Retry-After`` header (delta-seconds or HTTP-date)."""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, (moment - now).total_seconds())


def build_client(
    user_agent: str,
    *,
    timeout: float = 30.0,
    connect_retries: int = 3,
    transport: httpx2.BaseTransport | None = None,
) -> httpx2.Client:
    """An httpx2 client with a declared User-Agent and explicit timeouts."""
    if not user_agent.strip():
        raise ValueError("a declared User-Agent is required")
    return httpx2.Client(
        headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
        timeout=httpx2.Timeout(timeout, connect=10.0),
        transport=transport or httpx2.HTTPTransport(retries=connect_retries),
        follow_redirects=True,
    )


class PoliteClient:
    """Rate-limited GET with status retries. Returns the last response if retries run out."""

    def __init__(
        self,
        client: httpx2.Client,
        limiter: TokenBucket,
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
        attempt = 1
        while True:
            self._limiter.acquire()
            response = self._client.get(url, headers=dict(headers or {}))
            retryable = response.status_code in self._policy.retry_statuses
            if not retryable or attempt >= self._policy.max_attempts:
                return response
            delay = parse_retry_after(response.headers.get("Retry-After"), self._now())
            self._sleep(min(self._policy.max_delay, delay or self._policy.backoff(attempt)))
            attempt += 1
