"""The Spike A runner end to end, against the synthetic SEC behind the real gateway.

Nothing here can reach a network: sockets are refused, and building a network transport
fails the test.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import random
import re
import subprocess
import sys
import textwrap
import threading
import urllib.parse
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.conftest import BACKEND_DIR
from tests.spike_a_helpers import (
    CORPUS,
    PLENTY,
    SMALL,
    SMALL_REQUESTS,
    Fault,
    breaking_off,
    events,
    host,
    redirect,
    run_dir,
    sec,
    small,
    stored,
)
from weekly_intel.collect.campaign import CampaignGuard
from weekly_intel.collect.sec import IdentityError, SecLockNotHeldError
from weekly_intel.document_store import DocumentStore
from weekly_intel.spike_a import runner
from weekly_intel.spike_a.budget import STAGE_2
from weekly_intel.spike_a.fetch import Fetcher, RunTransport
from weekly_intel.spike_a.journal import Journal, ManifestError, RunLockedError, run_lock
from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF, MOCK_IDENTITY, MockSec, answer
from weekly_intel.spike_a.runner import (
    RunRefusedError,
    RunView,
    inspect_run,
    report_run,
    resume_run,
    start_run,
    temporary_prefix,
)
from weekly_intel.spike_a.scope import FORMS, SPIKE_A, Scope, ScopeError
from weekly_intel.spike_a.stops import StopExecution
from weekly_intel.spike_a.walk import DryRun

INSTANCE = "msft-20260930_htm.xml"  # the latest quarter's instance
BEFORE_INSTANCE = 12  # requests a small run makes before it
INSTANCE_URL = next(u for u in CORPUS if u.endswith(INSTANCE))


@pytest.fixture(autouse=True)
def offline_only(no_network: None, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a network transport was built in an offline run")

    monkeypatch.setattr(httpx2, "HTTPTransport", refuse)


def start(root: Path, offline: MockSec, scope: Scope = SMALL, **kwargs: Any) -> RunView:
    kwargs.setdefault("host", host())
    return start_run(root, offline, scope=scope, run_id="r", **kwargs)


def resume(root: Path, offline: MockSec | None = None) -> RunView:
    return resume_run(run_dir(root), offline or sec(), host=host())


def assert_no_partial_files(root: Path) -> None:
    """Every stored file is complete: named by its own hash, and nothing is left in tmp."""
    store = DocumentStore(root / "documents")
    assert store.temporary_files() == []
    for path in stored(root):
        store.verify(path.name)


def stop(view: RunView) -> tuple[str, str | None]:
    return view.state, view.record.stop_reason


# Success ----------------------------------------------------------------------------------


def test_the_full_scope_runs_offline_and_sends_exactly_the_dry_runs_plan(tmp_path: Path) -> None:
    offline = sec()
    view = start(tmp_path, offline, SPIKE_A)
    assert view.state == "completed"
    plan = DryRun(SPIKE_A, CORPUS_AS_OF, CORPUS)
    assert sorted(offline.seen) == sorted(r.url for r in plan.requests)
    assert len(offline.seen) == view.record.attempts == view.record.answered == 451
    assert view.record.count("downloaded") == 451
    assert view.record.gaps == ()
    assert offline.clock.slept >= 0.2 * 450 - 1e-6  # the shared budget spaced every request
    assert_no_partial_files(tmp_path)
    for request, outcome in view.record.outcomes.items():
        url = view.record.planned[request].url
        assert DocumentStore(tmp_path / "documents").read(str(outcome.sha256)) == CORPUS[url]
    assert not view.record.resumable


def test_the_same_run_writes_the_same_journal(tmp_path: Path) -> None:
    for name in ("a", "b"):
        start(tmp_path / name, sec())
    first, second = ((run_dir(tmp_path / n) / "journal.jsonl").read_bytes() for n in ("a", "b"))
    assert first == second


def test_a_dry_run_sends_nothing_and_writes_nothing(tmp_path: Path) -> None:
    offline = sec()
    plan = DryRun(SMALL, CORPUS_AS_OF, offline.documents)
    assert len(plan.requests) == SMALL_REQUESTS
    assert offline.seen == []
    assert list(tmp_path.iterdir()) == []


def test_the_same_bytes_from_two_urls_are_stored_once(tmp_path: Path) -> None:
    view = start(tmp_path, sec())
    summaries = [o for r, o in view.record.outcomes.items() if r.endswith("FilingSummary.xml")]
    assert len(summaries) == 2
    assert len({o.sha256 for o in summaries}) == 1
    flags = [
        e["data"]["new_in_store"]
        for e in events(run_dir(tmp_path), "downloaded")
        if e["data"]["request"].endswith("FilingSummary.xml")
    ]
    assert flags == [True, False]


# Request budget ---------------------------------------------------------------------------


def test_the_full_scope_fits_when_every_fourth_request_has_to_be_repeated(tmp_path: Path) -> None:
    offline = sec()
    firsts: set[str] = set()

    def busy(request: httpx2.Request) -> httpx2.Response | None:
        url = str(request.url)
        first = url not in firsts
        firsts.add(url)
        return answer(503) if first and len(firsts) % 4 == 0 else None

    offline.intercept = busy
    view = start(tmp_path, offline, SPIKE_A)
    assert view.state == "completed"
    assert view.record.attempts == len(offline.seen) == 451 + 451 // 4
    assert view.record.attempts + STAGE_2 <= SPIKE_A.max_requests


def test_a_need_that_only_schemas_show_is_counted_before_the_instances(tmp_path: Path) -> None:
    """References without roles make every linkbase necessary, and then the plan is too big."""
    roles = re.compile(rb'xlink:role="[^"]*LinkbaseRef" ')
    unclear = {u: roles.sub(b"", d) if u.endswith(".xsd") else d for u, d in CORPUS.items()}
    offline = sec(documents=unclear)
    view = start(tmp_path, offline, SPIKE_A)
    assert stop(view) == ("stopped", "request_budget")
    assert view.record.attempts == 13 + 97 + 97  # lists, listings and schemas
    assert not any(url.endswith("_htm.xml") for url in offline.seen)


def test_what_a_schema_needs_is_planned_once_even_if_the_schema_came_late(tmp_path: Path) -> None:
    """Caterpillar's filing without roles needs three linkbases that no name announced."""
    scope = replace(SPIKE_A, companies=(SPIKE_A.company("CAT"),))
    whole = DryRun(scope, CORPUS_AS_OF, CORPUS)
    [phase] = [p for p in start(tmp_path / "0", sec(), scope).record.phases if "dependen" in p]
    accession = phase.partition(":")[2]
    schema = next(r for r in whole.requests if r.kind == "schema" and r.accession == accession)

    view = start(tmp_path, sec({schema.url: [answer(503) for _ in range(5)]}), scope)
    assert (view.state, phase in view.record.phases) == ("failed", False)
    view = resume(tmp_path)
    assert view.state == "completed"
    assert {r.url for r in view.record.planned.values()} == {r.url for r in whole.requests}
    assert view.record.count("downloaded") == len(whole.requests)


def test_the_inventory_says_what_each_filing_depends_on(tmp_path: Path) -> None:
    scope = replace(SPIKE_A, companies=(SPIKE_A.company("CAT"), SPIKE_A.company("ORCL")))
    lost = next(u for u in CORPUS if u.endswith("cat-20260930_def.xml"))
    kept = {u: d for u, d in CORPUS.items() if u != lost}
    view = start(tmp_path, sec(documents=kept), scope)
    outputs = view.run_dir / "outputs-001"
    filings = json.loads((outputs / "dependencies.json").read_text())["filings"]
    assert len(filings) == 32
    needs = Counter(tuple(sorted({n[-7:-4] for n in f["linkbases"]})) for f in filings)
    assert needs == {("def",): 30, ("cal", "def", "lab", "pre"): 1, (): 1}
    [incomplete] = [f for f in filings if not f["complete"]]
    assert incomplete["linkbases"] == {"cat-20260930_def.xml": "missing"}
    overview = json.loads((outputs / "summary.json").read_text())
    assert overview["dependencies"] == {"complete": 31, "incomplete": [incomplete["accession"]]}


def test_a_run_that_needs_exactly_the_limit_completes(tmp_path: Path) -> None:
    view = start(tmp_path, sec(), small(max_requests=SMALL_REQUESTS))
    assert (view.state, view.record.attempts) == ("completed", SMALL_REQUESTS)


def test_a_plan_over_the_limit_stops_before_spending_it(tmp_path: Path) -> None:
    offline = sec()
    view = start(tmp_path, offline, small(max_requests=SMALL_REQUESTS - 1))
    assert stop(view) == ("stopped", "request_budget")
    assert len(offline.seen) == 4  # submissions, Company Facts, two listings: no files
    assert not view.record.resumable


def test_every_retry_counts_and_the_limit_is_never_passed(tmp_path: Path) -> None:
    offline = sec({"FilingSummary.xml": [answer(503) for _ in range(9)]})
    view = start(tmp_path, offline, small(max_requests=SMALL_REQUESTS + 2))
    assert stop(view) == ("stopped", "request_budget")
    assert len(offline.seen) == view.record.attempts == SMALL_REQUESTS + 2


def test_a_retried_request_is_counted_each_time(tmp_path: Path) -> None:
    faults: dict[str, list[Fault]] = {
        INSTANCE: [answer(503), httpx2.ConnectError("refused"), answer(500)]
    }
    offline = sec(faults)
    view = start(tmp_path, offline)
    assert view.state == "completed"
    assert view.record.attempts == len(offline.seen) == SMALL_REQUESTS + 3
    assert view.record.answered == SMALL_REQUESTS + 2  # the refused connection had no answer


def test_redirects_are_counted_and_may_only_change_the_host(tmp_path: Path) -> None:
    moved = INSTANCE_URL.replace("www.sec.gov", "data.sec.gov")
    offline = sec({INSTANCE_URL: [redirect(moved)], moved: [answer(200, CORPUS[INSTANCE_URL])]})
    view = start(tmp_path, offline)
    assert view.state == "completed"
    assert view.record.attempts == len(offline.seen) == SMALL_REQUESTS + 1


def test_a_redirect_loop_is_capped_and_counted(tmp_path: Path) -> None:
    offline = sec({INSTANCE_URL: [redirect(INSTANCE_URL) for _ in range(9)]})
    view = start(tmp_path, offline)
    assert view.state == "failed"
    assert view.record.attempts == len(offline.seen) == SMALL_REQUESTS + 3
    [failure] = events(run_dir(tmp_path), "failed")
    assert failure["data"]["reason"] == "interrupted:TooManyRedirects"


def test_redirects_use_up_the_limit_too(tmp_path: Path) -> None:
    loops: list[Fault] = [redirect(INSTANCE_URL) for _ in range(9)]
    offline = sec({INSTANCE_URL: loops})
    view = start(tmp_path, offline, small(max_requests=SMALL_REQUESTS))
    assert stop(view) == ("stopped", "request_budget")
    assert len(offline.seen) == SMALL_REQUESTS


@pytest.mark.parametrize(
    "target",
    [
        INSTANCE_URL.replace(INSTANCE, "another_htm.xml"),
        INSTANCE_URL.replace("789019", "320193"),  # another company
        INSTANCE_URL + "?x=1",
        INSTANCE_URL.replace("https://", "http://"),
        INSTANCE_URL.replace("https://", "https://user:secret@"),
        "https://evil.test/x",
        "https://www.sec.gov/cgi-bin/browse-edgar",
    ],
)
def test_a_redirect_to_anything_else_stops_the_run_unsent(tmp_path: Path, target: str) -> None:
    offline = sec({INSTANCE_URL: [redirect(target)]})
    view = start(tmp_path, offline)
    assert stop(view) == ("stopped", "out_of_scope")
    assert offline.seen[-1] == INSTANCE_URL
    assert "secret" not in (run_dir(tmp_path) / "journal.jsonl").read_text()


# HTTP 403 ---------------------------------------------------------------------------------


def refusal(page: str = "Request rate threshold exceeded") -> httpx2.Response:
    return answer(403, page.encode(), {"Retry-After": "1"})


@pytest.mark.parametrize("where", ["submissions/CIK0001045810", "companyfacts", INSTANCE])
def test_a_403_stops_every_company_at_once(tmp_path: Path, where: str) -> None:
    offline = sec({where: [refusal()]})
    view = start(tmp_path, offline, SPIKE_A)
    assert stop(view) == ("stopped", "http_403")
    assert where in offline.seen[-1]  # nothing was sent after it, not even a retry
    assert sum(where in u for u in offline.seen) == 1
    assert view.record.statuses[403] == 1
    assert not view.record.resumable
    again = sec()
    with pytest.raises(RunRefusedError, match="http_403"):
        resume(tmp_path, again)
    assert again.seen == []


def test_a_403_on_a_retry_or_a_redirect_hop_also_stops(tmp_path: Path) -> None:
    other = INSTANCE_URL.replace("www.sec.gov", "data.sec.gov")
    cases: dict[str, dict[str, list[Fault]]] = {
        "retry": {INSTANCE_URL: [answer(503), refusal()]},
        "hop": {INSTANCE_URL: [redirect(other)], other: [refusal()]},
    }
    for name, faults in cases.items():
        offline = sec(faults)
        view = start(tmp_path / name, offline)
        assert stop(view) == ("stopped", "http_403")
        assert INSTANCE in offline.seen[-1]


def test_nothing_is_sent_after_a_stop_whatever_the_caller_does(tmp_path: Path) -> None:
    """The stop is latched in the transport, so a caller that carries on sends nothing."""
    offline = sec({"companyfacts": [refusal()]})
    journal = Journal(tmp_path, host().now)
    facts, listing = (
        r
        for r in DryRun(SMALL, CORPUS_AS_OF, CORPUS).requests
        if r.kind in ("companyfacts", "submissions")
    )
    journal.append("run_created", run_id="r")
    journal.append("state", state="running")
    planned = [facts.as_json(), listing.as_json()]
    journal.append("planned", phase="x", requests=planned, gaps=[])
    fetcher = Fetcher(
        offline.gateway(MOCK_IDENTITY),
        journal,
        SMALL,
        DocumentStore(tmp_path / "documents"),
        lambda request, data: None,
        free_bytes=lambda _: PLENTY,
        sleep=offline.clock.sleep,
    )
    for request in (listing, facts, listing):
        with contextlib.suppress(StopExecution):
            fetcher.fetch(request)
    assert sum("companyfacts" in url for url in offline.seen) == 1
    assert "companyfacts" in offline.seen[-1]


def test_the_transport_itself_sends_nothing_after_a_403(tmp_path: Path) -> None:
    """Even for a client that never looks at the answer, such as one that retries a 403."""
    offline = sec({"companyfacts": [refusal()]})
    journal = Journal(tmp_path, host().now)
    [facts] = [r for r in DryRun(SMALL, CORPUS_AS_OF, CORPUS).requests if r.kind == "companyfacts"]
    journal.append("run_created", run_id="r")
    journal.append("state", state="running")
    journal.append("planned", phase="x", requests=[facts.as_json()], gaps=[])
    gated = offline.gateway(MOCK_IDENTITY).transport("test")
    store = DocumentStore(tmp_path / "documents")
    transport = RunTransport(gated, journal, SMALL, store, lambda _: PLENTY)
    transport.request = facts
    with httpx2.Client(transport=transport, headers={"User-Agent": MOCK_IDENTITY}) as client:
        assert client.get(facts.url).status_code == 403
        with pytest.raises(StopExecution, match="http_403"):
            client.get(facts.url)
    assert offline.seen == [facts.url]


def test_a_lost_sec_lock_stops_the_run_unsent_and_unretried(tmp_path: Path) -> None:
    class Losing(MockSec):
        """Its gateway loses the cross-process lock after five requests."""

        def gateway(self, identity: str, guard: CampaignGuard | None = None) -> Any:
            gateway = super().gateway(identity, guard)

            class Lock:
                checks = 0

                def assert_held(self) -> None:
                    self.checks += 1
                    if self.checks > 5:
                        raise SecLockNotHeldError("lost")

            gateway.lock = Lock()  # pyright: ignore[reportAttributeAccessIssue]
            return gateway

    offline = Losing(CORPUS)
    view = start(tmp_path, offline)
    assert stop(view) == ("stopped", "gateway_refused")
    assert len(offline.seen) == 5
    assert view.record.attempts == 6  # the refused one is counted too: never too few
    assert resume(tmp_path).state == "completed"


def test_the_403_page_is_kept_without_our_identity(tmp_path: Path) -> None:
    email = MOCK_IDENTITY.rsplit(" ", 1)[1]
    forms = [
        MOCK_IDENTITY,
        email,
        email.upper(),
        urllib.parse.quote(MOCK_IDENTITY),
        urllib.parse.quote_plus(MOCK_IDENTITY),
        email.replace("@", "&#64;"),
    ]
    page = "Undeclared Automated Tool. Reference 0.1 " + " | ".join(forms)
    view = start(tmp_path, sec({"companyfacts": [refusal(page)]}))
    assert view.record.stop_reason == "http_403"
    [event] = events(run_dir(tmp_path), "refusal_evidence")
    kept = DocumentStore(tmp_path / "documents").read(event["data"]["sha256"]).decode()
    assert kept.startswith("Undeclared Automated Tool. Reference 0.1 ")
    assert kept.count("[identity removed]") == len(forms)
    assert "weekly-intel.test" not in kept.lower()
    assert event["data"]["identity_removed"] is True


def test_a_huge_or_broken_403_page_still_stops_and_keeps_its_start(tmp_path: Path) -> None:
    cut = b"x" * (64 * 1024 - 20) + MOCK_IDENTITY.encode()  # the identity crosses the cut
    for name, page in {
        "huge": answer(403, cut + b"y" * 500_000),
        "broken": breaking_off([cut[:-9]], httpx2.ReadError("lost"), 403),
        "cut short": breaking_off([MOCK_IDENTITY.encode()[:-3]], httpx2.ReadError("lost"), 403),
        "empty": answer(403),
    }.items():
        root = tmp_path / name
        view = start(root, sec({"companyfacts": [page]}), small(max_file_bytes=400_000))
        assert stop(view) == ("stopped", "http_403"), name
        assert all(b"offline@" not in p.read_bytes() for p in stored(root)), name


# HTTP 429 and server errors ---------------------------------------------------------------


def test_a_429_waits_through_the_gateways_pause_and_goes_on(tmp_path: Path) -> None:
    quiet = sec()
    start(tmp_path / "quiet", quiet)
    offline = sec({INSTANCE: [answer(429, b"", {"Retry-After": "300"})]})
    view = start(tmp_path / "throttled", offline)
    assert view.state == "completed"
    assert view.record.attempts == SMALL_REQUESTS + 1
    # PoliteClient waits at most 60 s, so 300 s can only come from the gateway's pause.
    assert offline.clock.slept - quiet.clock.slept >= 299


def test_a_429_that_does_not_end_stops_the_run_which_can_resume(tmp_path: Path) -> None:
    offline = sec({INSTANCE: [answer(429) for _ in range(5)]})
    view = start(tmp_path, offline)
    assert stop(view) == ("stopped", "rate_limited")
    assert INSTANCE in offline.seen[-1]
    assert view.record.resumable
    assert resume(tmp_path).state == "completed"


def test_failures_in_a_row_stop_the_run(tmp_path: Path) -> None:
    down: list[Fault] = [httpx2.ConnectError("refused") for _ in range(99)]
    offline = sec({"/Archives/": down})
    view = start(tmp_path, offline)
    assert stop(view) == ("failed", None)  # two listings failed, nothing else could be planned
    offline = sec({".xsd": down[:10], "_htm.xml": down[10:15]})  # two schemas, one instance
    view = start(tmp_path / "2", offline)
    assert stop(view) == ("stopped", "repeated_failures")
    assert len(offline.seen) == 4 + 3 * 5


# File size --------------------------------------------------------------------------------


class Endless(httpx2.SyncByteStream):
    """Far more than any limit, but finite: without a limit a test fails instead of hanging."""

    def __init__(self, total: int = 200 * 100_000) -> None:
        self.sent = 0
        self.total = total

    def __iter__(self) -> Iterator[bytes]:
        while self.sent < self.total:
            self.sent += 1000
            yield b"x" * 1000


LIMIT = 100_000


def test_a_file_over_the_limit_stops_while_it_is_streaming(tmp_path: Path) -> None:
    body = Endless()
    offline = sec({INSTANCE: [httpx2.Response(200, stream=body)]})
    view = start(tmp_path, offline, small(max_file_bytes=LIMIT))
    assert stop(view) == ("stopped", "file_too_large")
    assert body.sent == LIMIT + 1000
    assert INSTANCE in offline.seen[-1]
    assert INSTANCE_URL not in {
        view.record.planned[r].url
        for r, o in view.record.outcomes.items()
        if o.status == "downloaded"
    }
    assert_no_partial_files(tmp_path)
    assert not view.record.resumable


def test_a_declared_size_over_the_limit_stops_before_the_body(tmp_path: Path) -> None:
    body = Endless()
    huge = httpx2.Response(200, headers={"Content-Length": str(LIMIT + 1)}, stream=body)
    view = start(tmp_path, sec({INSTANCE: [huge]}), small(max_file_bytes=LIMIT))
    assert stop(view) == ("stopped", "file_too_large")
    assert body.sent == 0


def test_a_compressed_file_is_limited_by_its_real_size(tmp_path: Path) -> None:
    bomb = gzip.compress(b"x" * (LIMIT * 20))
    assert len(bomb) < LIMIT // 20
    packed = answer(200, bomb, {"Content-Encoding": "gzip"})
    view = start(tmp_path, sec({INSTANCE: [packed]}), small(max_file_bytes=LIMIT))
    assert stop(view) == ("stopped", "file_too_large")
    assert_no_partial_files(tmp_path)


@pytest.mark.parametrize("status", [302, 503, 404])
def test_a_huge_body_cannot_hide_in_a_redirect_or_an_error(tmp_path: Path, status: int) -> None:
    body = Endless()
    headers = {"Location": INSTANCE_URL} if status == 302 else {}
    first = httpx2.Response(status, headers=headers, stream=body)
    view = start(tmp_path, sec({INSTANCE: [first]}), small(max_file_bytes=LIMIT))
    assert body.sent <= LIMIT + 1000
    if status == 302:  # httpx2 reads a redirect's body whole before it follows it
        assert stop(view) == ("stopped", "file_too_large")


def test_a_compressed_document_is_stored_decompressed(tmp_path: Path) -> None:
    packed = answer(200, gzip.compress(CORPUS[INSTANCE_URL]), {"Content-Encoding": "gzip"})
    view = start(tmp_path, sec({INSTANCE: [packed]}))
    assert view.state == "completed"


# Disk -------------------------------------------------------------------------------------


def test_too_little_space_refuses_the_run_before_anything_exists(tmp_path: Path) -> None:
    offline = sec()
    with pytest.raises(RunRefusedError, match="bytes free"):
        start(tmp_path, offline, host=host(lambda: SMALL.min_free_bytes - 1))
    assert offline.seen == []
    assert list(tmp_path.iterdir()) == []


def test_space_running_out_between_requests_stops_the_run(tmp_path: Path) -> None:
    offline = sec()
    view = start(tmp_path, offline, host=host(lambda: PLENTY if len(offline.seen) < 5 else 0))
    assert stop(view) == ("stopped", "disk_space")
    assert len(offline.seen) == 5
    assert view.record.resumable
    assert resume(tmp_path).state == "completed"


def test_space_running_out_inside_a_download_stops_it(tmp_path: Path) -> None:
    offline = sec()
    megabytes = 0

    class Large(httpx2.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            nonlocal megabytes
            for _ in range(100):
                megabytes += 1
                yield b"x" * 1024 * 1024

    def intercept(request: httpx2.Request) -> httpx2.Response | None:
        return httpx2.Response(200, stream=Large()) if INSTANCE in str(request.url) else None

    offline.intercept = intercept
    view = start(tmp_path, offline, host=host(lambda: PLENTY if megabytes < 1 else 0))
    assert stop(view) == ("stopped", "disk_space")
    assert megabytes == 16  # the first checkpoint inside the body
    assert_no_partial_files(tmp_path)


def test_a_full_disk_stops_the_run(tmp_path: Path) -> None:
    full = breaking_off([b"<x"], OSError(28, "No space left on device"))
    view = start(tmp_path, sec({INSTANCE: [full]}))
    assert stop(view) == ("stopped", "disk_space")
    assert_no_partial_files(tmp_path)


# Identity ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "identity", [None, "", "weekly-intel your-name your-email@example.com", "no-email", "a b@c"]
)
def test_an_invalid_identity_refuses_the_run(tmp_path: Path, identity: str | None) -> None:
    offline = sec()
    with pytest.raises(IdentityError):
        start(tmp_path, offline, identity=identity)
    assert offline.seen == []
    assert list(tmp_path.iterdir()) == []


def test_the_identity_is_written_nowhere(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    secret = "Private Person private.person@weekly-intel.test"
    faults: dict[str, list[Fault]] = {
        INSTANCE: [answer(503), httpx2.ConnectError(f"for {secret}")],
        "_def.xml": [refusal(f"blocked {secret}")],
    }
    view = start(tmp_path, sec(faults), identity=secret)
    assert view.record.stop_reason == "http_403"
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert b"private.person" not in path.read_bytes(), path
    assert "private.person" not in caplog.text


# Missing documents ------------------------------------------------------------------------


def without(*parts: str) -> dict[str, bytes]:
    return {u: b for u, b in CORPUS.items() if not any(p in u for p in parts)}


def test_a_missing_document_is_recorded_and_replaced_by_nothing(tmp_path: Path) -> None:
    offline = sec(documents=without(INSTANCE))
    view = start(tmp_path, offline)
    assert view.state == "completed"
    assert view.record.count("missing") == 1
    assert len(offline.seen) == SMALL_REQUESTS
    rows = observations(view)
    assert {o["status"] for o in rows if o["id"] == "O2"} == {"collected", "missing_source"}


def test_a_missing_listing_leaves_its_filing_out_as_a_gap(tmp_path: Path) -> None:
    listing = INSTANCE_URL.replace(INSTANCE, "index.json")
    offline = sec(documents=without(listing))
    view = start(tmp_path, offline)
    assert view.state == "completed"
    assert [g.code for g in view.record.gaps] == ["index_missing"]
    assert INSTANCE_URL not in offline.seen


def test_a_company_without_submissions_is_a_gap_not_a_guess(tmp_path: Path) -> None:
    offline = sec(documents=without("submissions/CIK0000789019"))
    view = start(tmp_path, offline)
    assert [g.code for g in view.record.gaps] == ["submissions_missing"]
    assert [u.split("/")[-1] for u in offline.seen] == ["CIK0000789019.json"] * 2


def test_a_missing_older_page_shows_as_missing_quarters(tmp_path: Path) -> None:
    jpm = replace(SPIKE_A, companies=(SPIKE_A.company("JPM"),))
    view = start(tmp_path, sec(documents=without("submissions-001")), jpm)
    assert view.state == "completed"
    assert [g.code for g in view.record.gaps] == ["quarters_missing"]


# Corrupt and interrupted downloads --------------------------------------------------------

NOTICE = b"<!DOCTYPE html><html><body>Service notice</body></html>"


@pytest.mark.parametrize(
    "part",
    ["submissions/", "companyfacts", "index.json", "_htm.xml", ".xsd", "_def.xml", "FilingSummary"],
)
def test_an_html_page_with_status_200_is_not_the_document(tmp_path: Path, part: str) -> None:
    view = start(tmp_path, sec({part: [answer(200, NOTICE)]}))
    assert view.state == "failed"
    [failure] = events(run_dir(tmp_path), "failed")
    assert failure["data"]["reason"].startswith("invalid:")
    # The page is kept as evidence, but never as the document.
    assert DocumentStore(tmp_path / "documents").read(failure["data"]["sha256"]) == NOTICE
    done = resume(tmp_path)
    assert done.state == "completed"
    assert done.record.attempts == SMALL_REQUESTS + 1


def test_company_facts_of_another_company_are_refused(tmp_path: Path) -> None:
    other = next(b for u, b in CORPUS.items() if "companyfacts/CIK0001045810" in u)
    view = start(tmp_path, sec({"companyfacts": [answer(200, other)]}))
    [failure] = events(run_dir(tmp_path), "failed")
    assert (view.state, failure["data"]["reason"]) == ("failed", "invalid:wrong_company")


BODY = CORPUS[INSTANCE_URL]
SHORT = {"Content-Length": str(len(BODY))}


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        (lambda: breaking_off([BODY[:500]], httpx2.ReadError("reset")), "interrupted:ReadError"),
        (
            lambda: breaking_off([BODY[:500]], httpx2.ReadTimeout("slow")),
            "interrupted:ReadTimeout",
        ),
        (lambda: answer(200, BODY[:500], SHORT), "interrupted:IncompleteBodyError"),
        (lambda: answer(200, b""), "interrupted:IncompleteBodyError"),
        (lambda: answer(206, BODY[:500]), "http_206"),
        (lambda: answer(200, BODY[:500]), "invalid:malformed_xml"),
        (
            lambda: answer(200, b"not gzip", {"Content-Encoding": "gzip"}),
            "interrupted:DecodingError",
        ),
    ],
)
def test_a_broken_download_is_never_complete(tmp_path: Path, broken: Any, reason: str) -> None:
    view = start(tmp_path, sec({INSTANCE: [broken()]}))
    assert view.state == "failed"
    [failure] = events(run_dir(tmp_path), "failed")
    assert failure["data"]["reason"] == reason
    assert view.record.count("downloaded") == SMALL_REQUESTS - 1
    assert_no_partial_files(tmp_path)
    offline = sec()
    done = resume(tmp_path, offline)
    assert done.state == "completed"
    assert offline.seen == [INSTANCE_URL]  # only the broken one is fetched again
    assert done.record.reused == SMALL_REQUESTS - 1
    assert done.record.attempts == SMALL_REQUESTS + 1


# Interruption and resume ------------------------------------------------------------------


def test_an_operators_interrupt_is_recorded_and_can_resume(tmp_path: Path) -> None:
    offline = sec({INSTANCE: [breaking_off([BODY[:500]], KeyboardInterrupt())]})
    with pytest.raises(KeyboardInterrupt):
        start(tmp_path, offline)
    assert inspect_run(run_dir(tmp_path)).state == "interrupted"
    assert_no_partial_files(tmp_path)
    second = sec()
    done = resume(tmp_path, second)
    assert done.state == "completed"
    assert not set(second.seen) & set(offline.seen[:-1])
    assert done.record.sessions == 2


def test_a_killed_process_loses_nothing_and_hides_nothing(tmp_path: Path) -> None:
    script = textwrap.dedent(
        f"""
        import os, sys
        sys.path[:0] = [{str(BACKEND_DIR)!r}, {str(BACKEND_DIR / "src")!r}]
        from pathlib import Path
        import httpx2
        from tests.spike_a_helpers import SMALL, host, sec
        from weekly_intel.spike_a.runner import start_run
        class Body(httpx2.SyncByteStream):
            def __iter__(self):
                yield b"x" * 200_000
                os._exit(9)  # no cleanup of any kind
        offline = sec({{{INSTANCE!r}: [httpx2.Response(200, stream=Body())]}})
        start_run(Path({str(tmp_path)!r}), offline, scope=SMALL, run_id="r", host=host())
        """
    )
    killed = subprocess.run(  # noqa: S603 - this interpreter with a test script
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert killed.returncode == 9, killed.stderr
    [leftover] = DocumentStore(tmp_path / "documents").temporary_files()
    foreign = leftover.with_name(".spike-a-other-1.tmp")
    foreign.write_bytes(b"another run's")
    view = inspect_run(run_dir(tmp_path))
    assert view.state == "interrupted"
    assert view.record.attempts == BEFORE_INSTANCE + 1  # counted, though it has no outcome
    offline = sec()
    done = resume(tmp_path, offline)
    assert done.state == "completed"
    assert done.record.attempts == SMALL_REQUESTS + 1
    assert len(offline.seen) == SMALL_REQUESTS - BEFORE_INSTANCE
    assert DocumentStore(tmp_path / "documents").temporary_files() == [foreign]
    [removed] = events(run_dir(tmp_path), "temporary_files_removed")
    assert removed["data"]["files"] == [leftover.name]


def test_a_completed_run_cannot_run_again(tmp_path: Path) -> None:
    start(tmp_path, sec())
    offline = sec()
    with pytest.raises(RunRefusedError, match="completed"):
        resume(tmp_path, offline)
    with pytest.raises(RunRefusedError, match="already exists"):
        start(tmp_path, offline)
    assert offline.seen == []


def interrupted(root: Path) -> Path:
    with pytest.raises(KeyboardInterrupt):
        start(root, sec({INSTANCE: [KeyboardInterrupt()]}))
    return run_dir(root)


def test_a_damaged_document_is_never_reused(tmp_path: Path) -> None:
    directory = interrupted(tmp_path)
    path = next(p for p in stored(tmp_path) if p.stat().st_size > 100)
    path.chmod(0o644)
    path.write_bytes(path.read_bytes()[:-1] + b"!")
    offline = sec()
    view = resume(tmp_path, offline)
    assert stop(view) == ("stopped", "store_corrupt")
    assert offline.seen == []
    overview = json.loads((directory / "outputs-001" / "summary.json").read_text())
    assert len(overview["unreadable_in_store"]) == 1  # and the outputs do without it
    assert not inspect_run(directory).record.resumable


def test_a_deleted_document_is_fetched_again_and_that_is_recorded(tmp_path: Path) -> None:
    directory = interrupted(tmp_path)
    for path in stored(tmp_path):
        path.unlink()
    offline = sec()
    view = resume(tmp_path, offline)
    assert view.state == "completed"
    assert len(events(directory, "document_lost")) == BEFORE_INSTANCE
    assert len(offline.seen) == SMALL_REQUESTS


def test_a_filing_document_that_changed_is_not_accepted(tmp_path: Path) -> None:
    directory = interrupted(tmp_path)
    listing = INSTANCE_URL.replace(INSTANCE, "index.json")
    lost = next(
        e["data"]["sha256"]
        for e in events(directory, "downloaded")
        if e["data"]["request"].endswith("000018:index.json")
    )
    DocumentStore(tmp_path / "documents").path_for(lost).unlink()
    view = resume(tmp_path, sec({listing: [answer(200, CORPUS[listing] + b" ")]}))
    assert stop(view) == ("stopped", "plan_diverged")


def test_a_changed_filing_is_noticed_even_after_another_interruption(tmp_path: Path) -> None:
    directory = interrupted(tmp_path)
    listing = INSTANCE_URL.replace(INSTANCE, "index.json")
    lost = next(
        e["data"]["sha256"]
        for e in events(directory, "downloaded")
        if e["data"]["request"].endswith("000018:index.json")
    )
    DocumentStore(tmp_path / "documents").path_for(lost).unlink()
    with pytest.raises(KeyboardInterrupt):  # stopped after noticing, before fetching again
        resume(tmp_path, sec({listing: [KeyboardInterrupt()]}))
    view = resume(tmp_path, sec({listing: [answer(200, CORPUS[listing] + b" ")]}))
    assert stop(view) == ("stopped", "plan_diverged")


def test_cleaning_up_leaves_the_files_of_a_run_with_a_longer_name(tmp_path: Path) -> None:
    interrupted(tmp_path)
    active = DocumentStore(tmp_path / "documents", temporary_prefix=temporary_prefix("r-2"))

    def chunks() -> Iterator[bytes]:
        yield b"half of "
        assert resume(tmp_path).state == "completed"  # run "r" cleans up meanwhile
        yield b"run r-2's file"

    stored_document = active.put_stream(chunks())
    assert active.read(stored_document.sha256) == b"half of run r-2's file"


def test_outputs_cut_short_never_look_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.write_text

    def cut(self: Path, data: str, **kwargs: Any) -> int:
        if self.name == "observations.jsonl":
            raise KeyboardInterrupt
        return real(self, data, **kwargs)

    monkeypatch.setattr(Path, "write_text", cut)
    with pytest.raises(KeyboardInterrupt):
        start(tmp_path, sec())
    monkeypatch.setattr(Path, "write_text", real)
    directory = run_dir(tmp_path)
    assert list(directory.glob("outputs-*")) == []
    assert inspect_run(directory).state == "completed"
    assert report_run(directory, host=host()).name == "outputs-001"


def test_a_removed_output_does_not_lead_to_an_overwrite(tmp_path: Path) -> None:
    view = start(tmp_path, sec())
    second = report_run(view.run_dir, host=host())
    (view.run_dir / "outputs-001").rename(tmp_path / "moved")
    assert report_run(view.run_dir, host=host()).name == "outputs-003"
    assert second.is_dir()


def test_an_absurd_content_length_is_not_an_internal_error(tmp_path: Path) -> None:
    absurd = answer(200, BODY, {"Content-Length": "9" * 5000})
    view = start(tmp_path, sec({INSTANCE: [absurd]}))
    assert stop(view) == ("stopped", "file_too_large")


def test_a_null_in_company_facts_is_skipped_not_fatal(tmp_path: Path) -> None:
    url = next(u for u in CORPUS if "companyfacts/CIK0000789019" in u)
    facts = json.loads(CORPUS[url])
    facts["facts"]["us-gaap"]["Assets"]["units"]["USD"][0]["val"] = None
    view = start(tmp_path, sec({url: [answer(200, json.dumps(facts).encode())]}))
    assert view.state == "completed"


def test_a_plan_that_no_longer_matches_stops(tmp_path: Path) -> None:
    directory = interrupted(tmp_path)
    url = "https://data.sec.gov/submissions/CIK0000789019.json"
    lost = events(directory, "downloaded")[0]["data"]["sha256"]
    DocumentStore(tmp_path / "documents").path_for(lost).unlink()
    changed = json.loads(CORPUS[url])
    for column in changed["filings"]["recent"].values():
        del column[2]  # SEC's list no longer has a filing the plan was made from
    view = resume(tmp_path, sec({url: [answer(200, json.dumps(changed).encode())]}))
    assert stop(view) == ("stopped", "plan_diverged")


def rewritten(directory: Path, change: Callable[[dict[str, Any]], None]) -> None:
    """Rebuild the whole chain with other content, as a forger with file access could."""
    history = events(directory)
    change(history[0]["data"])
    (directory / "journal.jsonl").unlink()
    journal = Journal(directory, host().now)
    for event in history:
        journal.append(event["event"], **event["data"])


def header(**values: object) -> Callable[[dict[str, Any]], None]:
    return lambda recorded: recorded.update(values)


def widen(recorded: dict[str, Any]) -> None:
    recorded["scope"]["max_requests"] = 10_000


def add_company(recorded: dict[str, Any]) -> None:
    recorded["scope"]["companies"].append(
        {
            "ticker": "AAPL",
            "cik": "0000320193",
            "year_end_window": ["0922", "0930"],
            "week_based": True,
        }
    )


def consistently(change: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, Any]], None]:
    """The change, with the scope's fingerprint recomputed to match it."""

    def forge(recorded: dict[str, Any]) -> None:
        change(recorded)
        scope = {**recorded["scope"], "forms": FORMS}
        encoded = json.dumps(scope, sort_keys=True).encode()
        recorded["scope_fingerprint"] = hashlib.sha256(encoded).hexdigest()

    return forge


def fewer_quarters(recorded: dict[str, Any]) -> None:
    recorded["scope"]["quarters"] = 1


UNUSABLE = "the recorded scope is not usable"
OTHER_RUNNER = "another runner version or mode"


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        (widen, UNUSABLE),  # each check is pinned by its own refusal, although the plan
        (add_company, UNUSABLE),  # hash checked later would refuse every one of them too
        (fewer_quarters, "does not match its fingerprint"),
        (consistently(widen), UNUSABLE),
        (consistently(add_company), UNUSABLE),
        (header(mode="sec"), OTHER_RUNNER),
        (header(runner_version="spike-a-runner/0"), OTHER_RUNNER),
        (header(as_of="soon"), UNUSABLE),
        (header(scope=None), UNUSABLE),
        (header(source_fingerprint="0" * 64), "not the ones the run began with"),
    ],
)
def test_an_incompatible_or_forged_run_cannot_resume(
    tmp_path: Path, change: Callable[[dict[str, Any]], None], refusal: str
) -> None:
    directory = interrupted(tmp_path)
    rewritten(directory, change)
    before = (directory / "journal.jsonl").read_bytes()
    offline = sec()
    with pytest.raises(RunRefusedError, match=refusal):
        resume(tmp_path, offline)
    assert offline.seen == []
    assert (directory / "journal.jsonl").read_bytes() == before


def test_a_run_against_other_documents_cannot_resume(tmp_path: Path) -> None:
    interrupted(tmp_path)
    with pytest.raises(RunRefusedError, match="not the ones"):
        resume(tmp_path, sec(documents=without(INSTANCE)))


def test_resume_applies_the_identity_and_disk_rules_again(tmp_path: Path) -> None:
    directory = interrupted(tmp_path)
    before = (directory / "journal.jsonl").read_bytes()
    with pytest.raises(IdentityError):
        resume_run(directory, sec(), identity=None, host=host())
    with pytest.raises(RunRefusedError, match="bytes free"):
        resume_run(directory, sec(), host=host(lambda: 0))
    assert (directory / "journal.jsonl").read_bytes() == before


# Scope, concurrency, outputs --------------------------------------------------------------


def test_a_run_outside_the_approved_scope_never_starts(tmp_path: Path) -> None:
    offline = sec()
    company = replace(SPIKE_A.company("NVDA"), ticker="AMD", cik="0000002488")
    with pytest.raises(ScopeError):
        start(tmp_path, offline, replace(SPIKE_A, companies=(company,)))
    with pytest.raises(ScopeError):
        start(tmp_path, offline, replace(SPIKE_A, max_requests=601))
    assert offline.seen == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("run_id", ["../x", "a/b", ".", "..", ".hidden", "x" * 65, "a\n"])
def test_a_run_id_is_one_plain_name(tmp_path: Path, run_id: str) -> None:
    with pytest.raises(RunRefusedError):
        start_run(tmp_path, sec(), scope=SMALL, run_id=run_id, host=host())
    assert list(tmp_path.iterdir()) == []


def test_a_run_in_use_cannot_be_resumed(tmp_path: Path) -> None:
    directory = interrupted(tmp_path)
    offline = sec()
    with run_lock(directory), pytest.raises(RunLockedError):
        resume(tmp_path, offline)
    assert offline.seen == []


def test_only_one_of_several_starts_of_the_same_run_wins(tmp_path: Path) -> None:
    results: list[str] = []
    barrier = threading.Barrier(4)

    def attempt() -> None:
        barrier.wait(10)
        try:
            results.append(start(tmp_path, sec()).state)
        except RunRefusedError:
            results.append("refused")

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(results) == ["completed", "refused", "refused", "refused"]
    assert_no_partial_files(tmp_path)


def observations(view: RunView) -> list[dict[str, Any]]:
    latest = sorted(view.run_dir.glob("outputs-*"))[-1]
    return [json.loads(line) for line in (latest / "observations.jsonl").read_text().splitlines()]


def test_outputs_are_added_never_replaced(tmp_path: Path) -> None:
    view = start(tmp_path, sec())
    first = {p: p.read_bytes() for p in (view.run_dir / "outputs-001").iterdir()}
    assert {p.name for p in first} == {
        "summary.json",
        "observations.jsonl",
        "dependencies.json",
        "report.md",
    }
    second = report_run(view.run_dir, host=host())
    assert second.name == "outputs-002"
    assert {p: p.read_bytes() for p in first} == first
    assert (second / "observations.jsonl").read_bytes() == first[
        view.run_dir / "outputs-001" / "observations.jsonl"
    ]


def test_an_unfinished_run_has_no_report(tmp_path: Path) -> None:
    directory = interrupted(tmp_path)
    rewound = events(directory)[:-1]
    (directory / "journal.jsonl").unlink()
    journal = Journal(directory, host().now)
    for event in rewound:  # as if the process died before recording the interrupt
        journal.append(event["event"], **event["data"])
    with pytest.raises(RunRefusedError, match="not ended"):
        report_run(directory, host=host())


def test_an_internal_error_is_recorded_and_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object) -> None:
        raise ZeroDivisionError("a defect")

    monkeypatch.setattr(runner, "validate_document", broken)
    with pytest.raises(ZeroDivisionError):
        start(tmp_path, sec())
    view = inspect_run(run_dir(tmp_path))
    assert (view.state, view.record.detail) == ("failed", "internal error: ZeroDivisionError")
    monkeypatch.undo()


def test_a_directory_without_a_run_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ManifestError):
        inspect_run(tmp_path)


# Random faults ----------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(25))
def test_invariants_hold_under_random_faults_and_resumes(tmp_path: Path, seed: int) -> None:
    """Whatever happens: limits hold, 403 is final, and only whole documents are kept."""
    rnd = random.Random(seed)  # noqa: S311 - a reproducible schedule, not a secret
    scope = small(max_requests=60)
    seen: list[str] = []
    refused = False

    def fault(request: httpx2.Request) -> httpx2.Response | None:
        nonlocal refused
        assert not refused, "a request was sent after a 403"
        seen.append(str(request.url))
        body = CORPUS[str(request.url)]
        roll = rnd.random()
        if roll < 0.70:
            return None
        if roll < 0.72:
            refused = True
            return answer(403, b"no")
        if roll < 0.75:
            raise KeyboardInterrupt
        choices: list[Any] = [
            lambda: answer(429, b"", {"Retry-After": rnd.choice(["0", "5", "x"])}),
            lambda: answer(rnd.choice([500, 502, 503, 404 if "xsd" in seen[-1] else 500])),
            lambda: breaking_off([body[: len(body) // 2]], httpx2.ReadError("reset")),
            lambda: answer(200, body[: len(body) // 2], {"Content-Length": str(len(body))}),
            lambda: answer(200, NOTICE),
            lambda: redirect(str(request.url)),
            lambda: httpx2.ConnectTimeout("slow"),
        ]
        result = rnd.choice(choices)()
        if isinstance(result, BaseException):
            raise result
        return result

    offline = MockSec(CORPUS, fault)
    state = "new"
    for _ in range(30):
        try:
            view = (
                start(tmp_path, offline, scope)
                if state == "new"
                else resume_run(run_dir(tmp_path), offline, host=host())
            )
        except KeyboardInterrupt:
            view = inspect_run(run_dir(tmp_path))
        state = view.state
        assert view.record.attempts == len(seen) <= scope.max_requests
        assert_no_partial_files(tmp_path)
        for request, outcome in view.record.outcomes.items():
            if outcome.status == "downloaded":
                url = view.record.planned[request].url
                data = DocumentStore(tmp_path / "documents").read(str(outcome.sha256))
                assert data == CORPUS[url]
        if not view.record.resumable:
            break
    else:
        pytest.fail("the run never came to an end")
    assert state in ("completed", "stopped")
    if refused:
        assert stop(view) == ("stopped", "http_403")
    with pytest.raises(RunRefusedError):
        resume_run(run_dir(tmp_path), offline, host=host())
