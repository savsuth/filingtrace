"""httpx2 compatibility: rate limiting, status retries and Retry-After, via MockTransport."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx2
import pytest

from weekly_intel.collect.http import (
    PoliteClient,
    RetryPolicy,
    TokenBucket,
    build_client,
    parse_retry_after,
)

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _client(responses: list[httpx2.Response], seen: list[httpx2.Request]) -> httpx2.Client:
    queue = iter(responses)

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return next(queue)

    return build_client(
        "weekly-intel test test@example.com", transport=httpx2.MockTransport(handler)
    )


def _polite(
    client: httpx2.Client, clock: FakeClock, policy: RetryPolicy | None = None
) -> PoliteClient:
    bucket = TokenBucket(rate=1000, clock=clock, sleep=clock.sleep)
    return PoliteClient(client, bucket, policy, sleep=clock.sleep, now=lambda: NOW)


def test_token_bucket_spaces_requests_at_the_configured_rate() -> None:
    clock = FakeClock()
    bucket = TokenBucket(rate=5, clock=clock, sleep=clock.sleep)

    for _ in range(6):
        bucket.acquire()

    assert clock.now == pytest.approx(1.0)
    assert clock.sleeps == pytest.approx([0.2] * 5)


def test_declared_user_agent_is_sent() -> None:
    seen: list[httpx2.Request] = []
    client = _client([httpx2.Response(200)], seen)

    _polite(client, FakeClock()).get("https://example.test/a")

    assert seen[0].headers["User-Agent"] == "weekly-intel test test@example.com"


def test_empty_user_agent_is_refused() -> None:
    with pytest.raises(ValueError, match="User-Agent"):
        build_client("  ")


def test_429_retries_after_the_server_supplied_delay() -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock()
    client = _client(
        [httpx2.Response(429, headers={"Retry-After": "7"}), httpx2.Response(200, text="ok")],
        seen,
    )

    response = _polite(client, clock).get("https://example.test/a")

    assert response.status_code == 200
    assert len(seen) == 2
    assert 7.0 in clock.sleeps


def test_503_uses_exponential_backoff_without_retry_after() -> None:
    clock = FakeClock()
    client = _client([httpx2.Response(503), httpx2.Response(503), httpx2.Response(200)], [])

    _polite(client, clock, RetryPolicy(base_delay=1.0)).get("https://example.test/a")

    backoffs = [s for s in clock.sleeps if s >= 1.0]
    assert backoffs == [1.0, 2.0]


def test_gives_up_after_max_attempts_and_returns_last_response() -> None:
    seen: list[httpx2.Request] = []
    client = _client([httpx2.Response(503)] * 3, seen)

    response = _polite(client, FakeClock(), RetryPolicy(max_attempts=3)).get(
        "https://example.test/a"
    )

    assert response.status_code == 503
    assert len(seen) == 3


def test_non_retryable_status_returns_immediately() -> None:
    seen: list[httpx2.Request] = []
    client = _client([httpx2.Response(404)], seen)

    assert _polite(client, FakeClock()).get("https://example.test/a").status_code == 404
    assert len(seen) == 1


def test_retry_after_is_capped_by_max_delay() -> None:
    clock = FakeClock()
    client = _client(
        [httpx2.Response(429, headers={"Retry-After": "3600"}), httpx2.Response(200)], []
    )

    _polite(client, clock, RetryPolicy(max_delay=30.0)).get("https://example.test/a")

    assert max(clock.sleeps) == 30.0


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("12", 12.0),
        (format_datetime(NOW + timedelta(seconds=90), usegmt=True), 90.0),
        (format_datetime(NOW - timedelta(seconds=90), usegmt=True), 0.0),
        ("not a date", None),
        (" 12 ", 12.0),
        ("0", 0.0),
        ("", None),
        ("-5", None),
        ("1.5", None),
        ("+5", None),
        ("\u00b2", None),  # a superscript digit: str.isdigit() accepts it, float() does not
        ("\u0661\u0662", None),  # Arabic-Indic digits
        ("99999999999999999999", 1e20),  # parsed as given; the SEC gate caps its pause
        ("Wed, 21 Oct 2015 07:28:00 -0000", 0.0),  # a date with no zone is read as UTC
        (format_datetime(NOW + timedelta(seconds=90)).replace("+0000", "-0000"), 90.0),
        ("Wed, 99 Foo 2015 99:99:99 GMT", None),
        ("Mon, 01 Jan 10000 00:00:00 GMT", None),
    ],
)
def test_parse_retry_after(header: str | None, expected: float | None) -> None:
    assert parse_retry_after(header, NOW) == expected


def test_open_leaves_the_body_unread_and_closes_what_it_retries() -> None:
    class Body(httpx2.SyncByteStream):
        def __init__(self) -> None:
            self.read = self.closed = False

        def __iter__(self) -> Iterator[bytes]:
            self.read = True
            yield b"body"

        def close(self) -> None:
            self.closed = True

    failed, good = Body(), Body()
    client = _client([httpx2.Response(503, stream=failed), httpx2.Response(200, stream=good)], [])

    response = _polite(client, FakeClock()).open("https://example.test/a")

    assert (failed.read, failed.closed) == (False, True)
    assert (good.read, good.closed) == (False, False)
    assert b"".join(response.iter_bytes()) == b"body"
    response.close()
    assert good.closed


def test_get_still_returns_the_whole_body() -> None:
    client = _client([httpx2.Response(503, text="busy"), httpx2.Response(200, text="ok")], [])
    response = _polite(client, FakeClock()).get("https://example.test/a")
    assert (response.text, response.is_closed) == ("ok", True)
