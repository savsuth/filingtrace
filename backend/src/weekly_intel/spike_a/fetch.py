"""One planned request to one verified document, under every stop condition.

``RunTransport`` sits in front of the SEC gateway's own transport, so it sees every hop
and every retry, exactly as the gateway does. For each, in this order, it:

1. refuses once the run has stopped (a 403, or any other stop, is final);
2. refuses a URL that is not the planned one. A redirect may change the host between
   SEC's two, never the path: another file is not a substitute;
3. checks the free disk space;
4. refuses if the request limit is used up;
5. records the attempt in the journal, *before* sending, so that a crash can only leave
   the count too high;
6. sends through the gateway, which applies the identity, lock, rate and pause rules.

The size limit covers the bytes of every response as they arrive, redirects and errors
included, and the decompressed bytes of the document. Nothing is stored under a hash until
all of it has arrived, and it counts as downloaded only after it was checked (``validate``).
"""

from __future__ import annotations

import errno
import html
import re
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, quote_plus

import httpx2

from weekly_intel.collect.http import PoliteClient, build_client
from weekly_intel.collect.sec import MAX_REDIRECTS, SEC_HOSTS, SecGateway, SecRefusalError
from weekly_intel.document_store import CorruptDocumentError, DocumentStore
from weekly_intel.spike_a.journal import Journal
from weekly_intel.spike_a.plan import PlannedRequest, ResponseInvalidError
from weekly_intel.spike_a.scope import Scope
from weekly_intel.spike_a.stops import StopExecution

SOURCE = "spike_a"
DISK_CHECK_EVERY = 16 * 1024 * 1024
REFUSAL_BODY_LIMIT = 64 * 1024
# Response headers worth keeping. Request headers carry the identity and are never kept. A
# redirect's Location may carry credentials; the next attempt records where it led.
_KEPT_HEADERS = (
    "content-type",
    "content-length",
    "content-encoding",
    "date",
    "etag",
    "last-modified",
    "retry-after",
    "server",
)
_MISSING = frozenset({404, 410})

FreeBytes = Callable[[Path], int]
Validate = Callable[[PlannedRequest, bytes], None]
Result = Literal["downloaded", "missing", "failed"]


class IncompleteBodyError(Exception):
    """The body ended before the length the server declared."""


class _CountedStream(httpx2.SyncByteStream):
    """A response body that stops the run if it grows past the limit."""

    def __init__(self, inner: httpx2.SyncByteStream, check: Callable[[int], None]) -> None:
        self._inner = inner
        self._check = check

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self._inner:
            self._check(len(chunk))
            yield chunk

    def close(self) -> None:
        self._inner.close()


def _without_identity(body: bytes, identity: str) -> tuple[bytes, bool]:
    """``body`` without the declared contact, as written or as a page would encode it."""
    email = identity.rsplit(" ", 1)[-1]
    forms = {f(t) for t in (identity, email) for f in (str, quote, quote_plus, html.escape)}
    forms |= {f.replace("@", at) for f in tuple(forms) for at in ("&#64;", "&#x40;", "&commat;")}
    pattern = b"|".join(re.escape(f.encode()) for f in sorted(forms, key=len, reverse=True))
    cleaned, count = re.subn(pattern, b"[identity removed]", body, flags=re.IGNORECASE)
    return cleaned, count > 0


def _stop_for(refusal: SecRefusalError) -> StopExecution:
    """The run's stop for a refusal by the gate. Nothing was sent."""
    if refusal.reason == "campaign_budget":
        return StopExecution("request_budget", f"the campaign's requests are used up: {refusal}")
    if refusal.reason in ("authorization_expired", "authorization_refused"):
        return StopExecution("authorization_invalid", str(refusal))
    return StopExecution("gateway_refused", refusal.reason)


class RunTransport(httpx2.BaseTransport):
    """The run's own limits, in front of the SEC gateway (see the module doc)."""

    def __init__(
        self,
        inner: httpx2.BaseTransport,
        journal: Journal,
        scope: Scope,
        store: DocumentStore,
        free_bytes: FreeBytes,
    ) -> None:
        self._inner = inner
        self._journal = journal
        self._scope = scope
        self._store = store
        self._free_bytes = free_bytes
        self.request: PlannedRequest | None = None
        self.stopped: StopExecution | None = None

    def stop(self, stop: StopExecution) -> StopExecution:
        """Make a stop final for this transport, and return the first one."""
        self.stopped = self.stopped or stop
        return self.stopped

    def check_disk(self) -> None:
        free = self._free_bytes(self._store.root)
        if free < self._scope.min_free_bytes:
            detail = f"{free} bytes free, {self._scope.min_free_bytes} required"
            raise self.stop(StopExecution("disk_space", detail))

    def _permitted(self, url: httpx2.URL) -> bool:
        if self.request is None:
            return False
        planned = httpx2.URL(self.request.url)
        return (
            url.scheme == "https"
            and url.host in SEC_HOSTS
            and url.raw_path == planned.raw_path
            and not url.userinfo
        )

    def _counter(self, what: str) -> Callable[[int], None]:
        total = unchecked = 0

        def count(size: int) -> None:
            nonlocal total, unchecked
            total += size
            unchecked += size
            if total > self._scope.max_file_bytes:
                detail = f"{what} exceeds {self._scope.max_file_bytes} bytes"
                raise self.stop(StopExecution("file_too_large", detail))
            if unchecked >= DISK_CHECK_EVERY:
                unchecked = 0
                self.check_disk()

        return count

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        if self.stopped is not None:
            raise self.stopped
        planned = self.request
        if planned is None or request.method != "GET" or not self._permitted(request.url):
            detail = f"{request.method} {request.url.copy_with(userinfo=None)} was not planned"
            raise self.stop(StopExecution("out_of_scope", detail))
        self.check_disk()
        used = self._journal.record.attempts
        if used >= self._scope.max_requests:
            raise self.stop(StopExecution("request_budget", f"{used} requests already used"))
        n = used + 1
        self._journal.append("attempt", n=n, request=planned.id, url=str(request.url))
        try:
            response = self._inner.handle_request(request)
        except SecRefusalError as exc:
            self._journal.append(
                "attempt_failed", n=n, request=planned.id, error=exc.reason, refused=True
            )
            raise self.stop(_stop_for(exc)) from None
        except Exception as exc:
            error = type(exc).__name__
            self._journal.append("attempt_failed", n=n, request=planned.id, error=error)
            raise
        kept = {k: response.headers[k] for k in _KEPT_HEADERS if k in response.headers}
        self._journal.append(
            "response", n=n, request=planned.id, status=response.status_code, headers=kept
        )
        if response.status_code == 403:
            detail = f"SEC refused {planned.id}; wait 10 minutes and review before a new run"
            self.stop(StopExecution("http_403", detail))
        assert isinstance(response.stream, httpx2.SyncByteStream)  # noqa: S101 - httpx2's contract
        response.stream = _CountedStream(response.stream, self._counter(planned.id))
        return response

    def close(self) -> None:
        self._inner.close()


class Fetcher:
    """Fetches planned requests through the gateway into the document store."""

    def __init__(
        self,
        gateway: SecGateway[Any],
        journal: Journal,
        scope: Scope,
        store: DocumentStore,
        validate: Validate,
        *,
        free_bytes: FreeBytes,
        sleep: Callable[[float], None],
    ) -> None:
        self._identity = gateway.identity.value
        self._journal = journal
        self._scope = scope
        self._store = store
        self._validate = validate
        self.transport = RunTransport(gateway.transport(SOURCE), journal, scope, store, free_bytes)
        self._client = build_client(
            self._identity, transport=self.transport, max_redirects=MAX_REDIRECTS
        )
        self._polite = PoliteClient(self._client, sleep=sleep)

    def close(self) -> None:
        self._client.close()

    def fetch(self, request: PlannedRequest) -> Result:
        """Fetch one document and journal how it ended, or raise ``StopExecution``."""
        self.transport.request = request
        try:
            return self._fetch(request)
        except StopExecution as stop:
            raise self.transport.stop(stop) from None
        finally:
            self.transport.request = None

    def _failed(self, request: PlannedRequest, reason: str, **data: Any) -> Result:
        self._journal.append("failed", request=request.id, reason=reason, **data)
        return "failed"

    def _fetch(self, request: PlannedRequest) -> Result:
        try:
            with closing(self._polite.open(request.url)) as response:
                status = response.status_code
                if status == 403:
                    self._keep_refusal(request, response)
                    raise StopExecution("http_403", request.id)  # the transport's detail wins
                if status == 429:
                    raise StopExecution("rate_limited", f"{request.id} still 429 after retries")
                if status in _MISSING:
                    self._journal.append("missing", request=request.id, reason=f"http_{status}")
                    return "missing"
                if status != 200:
                    return self._failed(request, f"http_{status}")
                stored = self._store.put_stream(self._body(request, response))
        except (httpx2.RequestError, IncompleteBodyError) as exc:
            return self._failed(request, f"interrupted:{type(exc).__name__}")
        except CorruptDocumentError as exc:
            raise StopExecution("store_corrupt", f"{request.id}: {exc}") from None
        except OSError as exc:
            if exc.errno not in (errno.ENOSPC, errno.EDQUOT):
                raise
            raise StopExecution("disk_space", f"{request.id}: the disk is full") from None
        try:
            self._validate(request, self._store.read(stored.sha256))
        except ResponseInvalidError as exc:
            return self._failed(
                request, f"invalid:{exc.code}", detail=str(exc)[:300], sha256=stored.sha256
            )
        self._journal.append(
            "downloaded",
            request=request.id,
            sha256=stored.sha256,
            byte_size=stored.byte_size,
            new_in_store=stored.created,
        )
        return "downloaded"

    def _body(self, request: PlannedRequest, response: httpx2.Response) -> Iterator[bytes]:
        """The decompressed body, bounded, and checked against the declared length."""
        declared = response.headers.get("Content-Length", "")
        digits = declared.isascii() and declared.isdigit()
        length = int(declared[:19]) if digits else None  # 19 digits are far over any limit
        if length is not None and length > self._scope.max_file_bytes:
            detail = f"{request.id} declares {declared[:19]} bytes"
            raise StopExecution("file_too_large", detail)
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > self._scope.max_file_bytes:
                detail = f"{request.id} decompresses beyond {self._scope.max_file_bytes} bytes"
                raise StopExecution("file_too_large", detail)
            yield chunk
        if length is not None and response.num_bytes_downloaded != length:
            raise IncompleteBodyError(f"{response.num_bytes_downloaded} of {length} bytes")
        if size == 0:
            raise IncompleteBodyError("empty body")

    def _keep_refusal(self, request: PlannedRequest, response: httpx2.Response) -> None:
        """Keep the start of a 403 page, without our identity if the page repeats it."""
        body = b""
        complete = False
        try:
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) >= REFUSAL_BODY_LIMIT:
                    break
            else:
                complete = True
        except (httpx2.RequestError, StopExecution):
            pass  # keep what arrived: the refusal itself is already recorded
        kept, removed = _without_identity(body, self._identity)
        if not complete:  # the cut may fall inside the identity
            kept = kept[: -len(self._identity)]
        kept = kept[:REFUSAL_BODY_LIMIT]
        stored = self._store.put(kept) if kept else None
        self._journal.append(
            "refusal_evidence",
            request=request.id,
            sha256=stored.sha256 if stored else None,
            byte_size=len(kept),
            complete=complete,
            identity_removed=removed,
        )
