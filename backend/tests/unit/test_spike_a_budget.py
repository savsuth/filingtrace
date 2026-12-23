"""What a campaign costs, what is proved about it, and that nothing closes one that could fit.

Two numbers are proved as soon as they are known: the attempts that are certain to be needed, and
the most that can be needed if nothing is repeated. These tests hold both against the true cost,
withhold every kind of document, and look for a way past the 600. Synthetic and offline.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.spike_a_helpers import CORPUS, events, host, redirect, run_dir, sec
from weekly_intel.collect.campaign import CampaignGuard, SecLedger
from weekly_intel.collect.sec import SecLockNotHeldError
from weekly_intel.spike_a.budget import WORST_REQUEST
from weekly_intel.spike_a.dependencies import bounds_line
from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF, MockSec, answer
from weekly_intel.spike_a.report import verdict
from weekly_intel.spike_a.runner import (
    RunRefusedError,
    RunView,
    inspect_dependencies,
    inspect_run,
    resume_run,
    start_run,
)
from weekly_intel.spike_a.scope import SPIKE_A, Scope
from weekly_intel.spike_a.walk import DryRun

pytestmark = pytest.mark.usefixtures("no_network")

Documents = dict[str, bytes]
LISTS = 13  # submissions of six companies, one older page, and Company Facts
FILINGS = 97
ROLES = re.compile(rb'xlink:role="[^"]*LinkbaseRef" ')
WINDOWS = {
    ticker: [f.accession for f in window.filings]
    for ticker, window in DryRun(SPIKE_A, CORPUS_AS_OF, CORPUS).windows.items()
}
# Four filings of one company: two ordinary ones, then the latest 10-K and 10-Q.
SHORT = replace(SPIKE_A, companies=(SPIKE_A.company("MSFT"),), quarters=4)


ORDINARY, LATEST = WINDOWS["MSFT"][-3], WINDOWS["MSFT"][-1]


def total(documents: Documents, scope: Scope = SPIKE_A) -> int:
    """What the whole plan truly costs if nothing is repeated."""
    return len(DryRun(scope, CORPUS_AS_OF, documents).requests)


def directory(accession: str) -> str:
    return f"/{accession.replace('-', '')}/"


def url_of(ending: str, accession: str) -> str:
    [url] = [u for u in CORPUS if directory(accession) in u and u.endswith(ending)]
    return url


def without_roles(accessions: Iterable[str]) -> Documents:
    """The corpus, with schemas of these filings that do not say what linkbases hold."""
    changed = tuple(directory(a) for a in accessions)
    return {
        url: ROLES.sub(b"", data)
        if url.endswith(".xsd") and any(c in url for c in changed)
        else data
        for url, data in CORPUS.items()
    }


def picked(choose: Callable[[int, int], bool]) -> list[str]:
    """The filings whose position in their company's window ``choose`` accepts."""
    return [a for own in WINDOWS.values() for i, a in enumerate(own) if choose(i, len(own))]


UNSTATED = without_roles(picked(lambda i, n: True))


def start(root: Path, offline: MockSec, scope: Scope = SPIKE_A) -> RunView:
    return start_run(root, offline, scope=scope, run_id="r", host=host())


def resume(root: Path, offline: MockSec) -> RunView:
    return resume_run(run_dir(root), offline, host=host())


def interrupted(root: Path, offline: MockSec, cut: int, scope: Scope = SPIKE_A) -> None:
    """Start, and break off while request number ``cut`` is on its way."""

    def interrupt(_: httpx2.Request) -> httpx2.Response | None:
        if len(offline.seen) == cut:
            raise KeyboardInterrupt
        return None

    offline.intercept = interrupt
    with pytest.raises(KeyboardInterrupt):
        start(root, offline, scope)


def bounds(view: RunView) -> list[dict[str, Any]]:
    return [e["data"] for e in events(view.run_dir, "bounds")]


def stop(view: RunView) -> tuple[str, str | None]:
    return view.state, view.record.stop_reason


def assert_closed(root: Path, view: RunView, offline: MockSec) -> None:
    """Nobody can take the run for a whole one, and nothing brings it back to life."""
    assert stop(view) == ("stopped", "request_budget")
    assert not view.record.resumable
    before = len(offline.seen)
    with pytest.raises(RunRefusedError, match="request_budget"):
        resume(root, offline)
    assert len(offline.seen) == before
    outputs = max(view.run_dir.glob("outputs-*"))
    summary = json.loads((outputs / "summary.json").read_text())
    assert (summary["result"], summary["resumable"]) == ("closed_incomplete", False)
    held, planned = len(view.record.outcomes), len(view.record.planned)
    assert summary["documents"]["unanswered"] >= planned - held > 0
    assert json.loads((outputs / "dependencies.json").read_text())["result"] == "closed_incomplete"
    assert "**CLOSED INCOMPLETE: " in (outputs / "report.md").read_text()


# The two proved numbers ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "documents",
    [
        CORPUS,
        without_roles(picked(lambda i, n: i in (0, n // 2, n - 1))),
        without_roles(picked(lambda i, n: i % 4 == 0)),
        UNSTATED,
    ],
    ids=["ordinary", "ends and middle", "every fourth", "all"],
)
def test_the_true_cost_always_lies_between_the_two_numbers(
    tmp_path: Path, documents: Documents
) -> None:
    view = start(tmp_path, sec(documents=documents))
    true, found = total(documents), bounds(view)
    assert found[0]["unread"] == FILINGS  # every listing is read, and no schema
    assert all(b["least"] <= true <= b["most"] for b in found)
    for earlier, later in pairwise(found):
        assert earlier["least"] <= later["least"] <= later["most"] <= earlier["most"]
        assert later["unread"] < earlier["unread"]
    if true <= 600:
        assert view.state == "completed"
        last = found[-1]
        assert (last["least"], last["most"], last["unread"]) == (true, true, 0)
        assert view.record.attempts == true
    else:
        assert_closed(tmp_path, view, sec(documents=documents))


def test_a_campaign_that_fits_is_not_closed_by_its_dearest_filings(tmp_path: Path) -> None:
    """The newest, the oldest and the middle filing of every company ask for everything. An
    estimate from these three closed the campaign, which fits."""
    documents = without_roles(picked(lambda i, n: i in (0, n // 2, n - 1)))
    offline = sec(documents=documents)
    view = start(tmp_path, offline)
    assert view.state == "completed"
    assert sorted(offline.seen) == sorted(
        r.url for r in DryRun(SPIKE_A, CORPUS_AS_OF, documents).requests
    )
    assert bounds(view)[0]["most"] > 600  # noted, and no reason to stop


def test_a_plan_that_cannot_fit_stops_before_the_large_files(tmp_path: Path) -> None:
    offline = sec(documents=UNSTATED)
    view = start(tmp_path, offline)
    assert_closed(tmp_path, view, offline)
    assert total(UNSTATED) > 600
    schemas = sum(1 for url in offline.seen if url.endswith(".xsd"))
    assert view.record.attempts == len(offline.seen) == LISTS + FILINGS + schemas
    assert schemas < FILINGS  # company by company, not after the last schema
    assert not any(url.endswith(("_htm.xml", "_def.xml")) for url in offline.seen)
    last = bounds(view)[-1]
    assert last["least"] > last["limit"] == 600
    assert "are certain to be needed" in view.record.detail


@pytest.mark.parametrize("spare", [0, -1])
def test_the_line_is_drawn_exactly(tmp_path: Path, spare: int) -> None:
    documents = without_roles(WINDOWS["MSFT"])
    need = total(documents, SHORT)
    assert need == total(CORPUS, SHORT) + 2 * 3
    offline = sec(documents=documents)
    view = start(tmp_path, offline, replace(SHORT, max_requests=need + spare))
    if spare < 0:
        assert_closed(tmp_path, view, offline)
        assert not any(url.endswith("_htm.xml") for url in offline.seen)
    else:
        assert (view.state, view.record.attempts) == ("completed", need)


def test_an_unread_schema_is_unknown_and_not_without_needs(tmp_path: Path) -> None:
    """Its filing keeps the run from an exact count, and from being complete."""
    [schema] = [u for u in CORPUS if directory(WINDOWS["MSFT"][-3]) in u and u.endswith(".xsd")]
    view = start(tmp_path, sec({schema: [answer(503) for _ in range(5)]}), SHORT)
    last = bounds(view)[-1]
    assert (view.state, last["unread"], last["most"] - last["least"]) == ("failed", 1, 4)
    assert "the plan itself was not known in full" in verdict(view.record)
    [found] = [f for f in inspect_dependencies(view)["filings"] if f["need"] is None]
    assert not found["complete"]
    view = resume(tmp_path, sec())
    assert (view.state, bounds(view)[-1]["unread"]) == ("completed", 0)


def test_a_failed_request_still_has_its_price(tmp_path: Path) -> None:
    """The five tries leave less than the rest of the plan needs, the failed schema included."""
    schema = url_of(".xsd", ORDINARY)
    need = total(CORPUS, SHORT) + 5
    offline = sec({schema: [answer(503) for _ in range(5)]})
    view = start(tmp_path, offline, replace(SHORT, max_requests=need - 1))
    assert_closed(tmp_path, view, offline)
    assert not any(url.endswith("_htm.xml") for url in offline.seen)
    fits = tmp_path / "fits"
    faults = {schema: [answer(503) for _ in range(5)]}
    view = start(fits, sec(faults), replace(SHORT, max_requests=need))
    assert (view.state, resume(fits, sec()).record.attempts) == ("failed", need)


def test_an_attempt_the_gate_refused_counts_in_the_run(tmp_path: Path) -> None:
    """The ledger does not count it, because it was never sent. The run's own count does."""

    class Losing(MockSec):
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

    need = total(CORPUS, SHORT)
    view = start(tmp_path, Losing(CORPUS), replace(SHORT, max_requests=need))
    assert (stop(view), view.record.attempts) == (("stopped", "gateway_refused"), 6)
    offline = sec()
    assert_closed(tmp_path, resume(tmp_path, offline), offline)
    assert not any(url.endswith(".xsd") for url in offline.seen)


def test_without_a_listing_there_is_no_upper_number(tmp_path: Path) -> None:
    where = f"{directory(WINDOWS['MSFT'][-3])}index.json"
    view = start(tmp_path, sec({where: [answer(503) for _ in range(5)]}), SHORT)
    first, last = bounds(view)[0], bounds(view)[-1]
    assert (first["most"], first["unread"], last["most"], last["unread"]) == (None, 4, None, 1)
    assert "at most an unknown number" in (view.run_dir / "outputs-001" / "report.md").read_text()
    assert resume(tmp_path, sec()).state == "completed"


def test_a_company_without_a_filing_list_is_unknown_and_not_empty(tmp_path: Path) -> None:
    scope = replace(SHORT, companies=(SPIKE_A.company("MSFT"), SPIKE_A.company("CAT")))
    where = f"submissions/CIK{SPIKE_A.company('CAT').cik}.json"
    view = start(tmp_path, sec({where: [answer(503) for _ in range(5)]}), scope)
    last = bounds(view)[-1]
    assert (view.state, last["unread"], last["unlisted"], last["most"]) == (
        "failed",
        0,
        ["CAT"],
        None,
    )
    assert "the plan itself was not known in full" in verdict(view.record)
    assert "with the filing list of CAT not read" in bounds_line(last)
    view = resume(tmp_path, sec())
    assert view.state == "completed"
    assert bounds(view)[-1]["unlisted"] == []


# What is withheld ---------------------------------------------------------------------------------

# ending of the file, whether the facts of its filing need it, whether only the latest reports ask
CLASSES = {
    "instance": ("_htm.xml", True, False),
    "schema": (".xsd", True, False),
    "definitions": ("_def.xml", True, False),
    "calculations": ("_cal.xml", False, True),
    "labels": ("_lab.xml", False, True),
    "presentation": ("_pre.xml", False, True),
    "summary": ("FilingSummary.xml", False, True),
}


def unlisted(url: str, *, then: str | None = None) -> Documents:
    """The corpus without this file, also not in the listing; or under another name there."""
    base, _, name = url.rpartition("/")
    documents = {**CORPUS}
    body = documents.pop(url)
    listing = json.loads(documents[f"{base}/index.json"])
    items = [i for i in listing["directory"]["item"] if i["name"] != name]
    if then is not None:
        items.append({"name": then})
        documents[f"{base}/{then}"] = body
    listing["directory"]["item"] = items
    documents[f"{base}/index.json"] = json.dumps(listing).encode()
    return documents


def inventory(view: RunView, accession: str) -> dict[str, Any]:
    [found] = [f for f in inspect_dependencies(view)["filings"] if f["accession"] == accession]
    return found


@pytest.mark.parametrize("how", ["not at SEC", "not listed", "not served"])
@pytest.mark.parametrize("kind", CLASSES)
def test_a_withheld_document_is_never_passed_over(tmp_path: Path, kind: str, how: str) -> None:
    ending, needed, only_latest = CLASSES[kind]
    accession = LATEST if only_latest else ORDINARY
    url = url_of(ending, accession)
    if how == "not served":  # it is there, and SEC only answers with errors
        view = start(tmp_path, sec({url: [answer(503) for _ in range(5)]}), SHORT)
        assert (view.state, view.record.count("failed")) == ("failed", 1)
        assert re.match(
            r"UNFINISHED: \d+ of \d+ planned requests answered, 1 not", verdict(view.record)
        )
        assert inventory(view, accession)["complete"] is not needed
        view = resume(tmp_path, sec())
        assert view.state == "completed"
        assert inventory(view, accession)["complete"]
        return
    gone = how == "not at SEC"
    documents = {u: d for u, d in CORPUS.items() if u != url} if gone else unlisted(url)
    offline = sec(documents=documents)
    view = start(tmp_path, offline, SHORT)
    assert view.state == "completed"  # every request was answered; the gap is the filing's
    assert inventory(view, accession)["complete"] is not needed
    if gone:
        assert [o.status for o in view.record.outcomes.values()].count("missing") == 1
        assert "SEC does not have 1 of them" in verdict(view.record)
    else:
        assert any(g.accession == accession for g in view.record.gaps)
    last = bounds(view)[-1]
    assert last["least"] == last["most"] == len(offline.seen)
    others = [f for f in inspect_dependencies(view)["filings"] if f["accession"] != accession]
    assert all(f["complete"] for f in others)


@pytest.mark.parametrize("gone", [True, False], ids=["not at SEC", "not served"])
def test_a_withheld_listing_leaves_its_filing_open(tmp_path: Path, gone: bool) -> None:
    url = url_of("index.json", ORDINARY)
    if gone:
        view = start(tmp_path, sec(documents={u: d for u, d in CORPUS.items() if u != url}), SHORT)
        assert (view.state, [g.code for g in view.record.gaps]) == ("completed", ["index_missing"])
    else:
        view = start(tmp_path, sec({url: [answer(503) for _ in range(5)]}), SHORT)
        assert view.state == "failed"
    found = inventory(view, ORDINARY)
    assert (found["listed"], found["complete"], found["need"]) == (False, False, None)


@pytest.mark.parametrize(
    ("name", "requested"),
    [
        ("definitions.xml", True),
        ("d1e33.XML", True),
        ("R9.xml", True),
        ("definitions.xbrl", False),  # no linkbase has such a name: a gap, not a request
    ],
)
def test_an_unexpected_name_is_found_by_the_schema(
    tmp_path: Path, name: str, requested: bool
) -> None:
    documents = unlisted(url_of("_def.xml", ORDINARY), then=name)
    schema = url_of(".xsd", ORDINARY)
    documents[schema] = re.sub(rb'href="[^"]*_def\.xml"', f'href="{name}"'.encode(), CORPUS[schema])
    assert documents[schema] != CORPUS[schema]
    offline = sec(documents=documents)
    view = start(tmp_path, offline, SHORT)
    assert view.state == "completed"
    assert any(url.endswith(f"/{name}") for url in offline.seen) is requested
    found = inventory(view, ORDINARY)
    assert found["complete"] is requested
    assert found["linkbases"] == {name: "collected" if requested else "not requested"}
    assert ("needed_linkbase_not_xml" in {g.code for g in view.record.gaps}) is not requested
    first = bounds(view)[0]
    assert first["least"] <= len(offline.seen) <= first["most"]


def test_missing_roles_ask_for_every_linkbase(tmp_path: Path) -> None:
    offline = sec(documents=without_roles([ORDINARY]))
    view = start(tmp_path, offline, SHORT)
    found = inventory(view, ORDINARY)
    assert (view.state, found["need"], found["complete"]) == ("completed", "unstated", True)
    assert {n[-7:-4] for n in found["linkbases"]} == {"cal", "def", "lab", "pre"}
    assert len(offline.seen) == total(CORPUS, SHORT) + 3 <= bounds(view)[0]["most"]


def test_embedded_definitions_cost_nothing_and_are_no_gap(tmp_path: Path) -> None:
    scope = replace(SPIKE_A, companies=(SPIKE_A.company("ORCL"),))
    offline = sec()
    view = start(tmp_path, offline, scope)
    [found] = [f for f in inspect_dependencies(view)["filings"] if f["embedded_linkbases"]]
    assert (view.state, found["need"], found["complete"]) == ("completed", "nothing", True)
    assert not any(g.accession == found["accession"] for g in view.record.gaps)
    assert not any(
        directory(found["accession"]) in u and u.endswith(("_cal.xml", "_lab.xml", "_pre.xml"))
        for u in offline.seen
    )


@pytest.mark.parametrize("body", [b"<xs:schema", b"<html/>", b"x"], ids=["cut", "page", "text"])
def test_a_malformed_schema_is_no_schema_without_needs(tmp_path: Path, body: bytes) -> None:
    view = start(tmp_path, sec({url_of(".xsd", ORDINARY): [answer(200, body)]}), SHORT)
    found = inventory(view, ORDINARY)
    assert (view.state, found["need"], found["complete"]) == ("failed", None, False)
    assert list(found["schemas"].values()) == ["invalid"]
    [problem] = found["unsupported"]
    assert problem["code"] == "document_unreadable"
    assert "invalid" in problem["detail"]
    assert bounds(view)[-1]["unread"] == 1
    view = resume(tmp_path, sec())
    assert (view.state, inventory(view, ORDINARY)["complete"]) == ("completed", True)


# Interruption and resume --------------------------------------------------------------------------

# Two companies: two filing lists, two of Company Facts, eight filings.
TWO = replace(SHORT, companies=(SPIKE_A.company("MSFT"), SPIKE_A.company("CAT")))
PHASES = {
    "a filing list": 2,
    "company facts": 4,
    "the first listing": 5,
    "a listing": 9,
    "the last listing": 12,
    "the first schema": 13,
    "a schema of the second company": 18,
    "the last schema": 20,
    "a large file": 35,
}


@pytest.mark.parametrize("cut", PHASES.values(), ids=PHASES)
def test_an_interruption_changes_neither_the_plan_nor_the_cost(tmp_path: Path, cut: int) -> None:
    documents = without_roles(picked(lambda i, n: i == n - 3))  # one dear filing each
    whole = DryRun(TWO, CORPUS_AS_OF, documents)
    assert [r.kind for r in whole.requests].count("index") == 8
    offline = sec(documents=documents)
    interrupted(tmp_path, offline, cut, TWO)
    assert verdict(inspect_run(run_dir(tmp_path)).record).startswith("UNFINISHED: ")
    view = resume(tmp_path, offline)
    assert view.state == "completed"
    assert view.record.attempts == len(whole.requests) + 1  # only the one cut short is repeated
    assert {r.id for r in view.record.planned.values()} == {r.id for r in whole.requests}
    last = bounds(view)[-1]
    assert last["least"] == last["most"] == len(whole.requests) + 1
    assert all(b["most"] >= len(whole.requests) for b in bounds(view))


@pytest.mark.parametrize("cut", [LISTS + 3, LISTS + FILINGS + 30])
def test_an_interrupted_run_comes_to_the_same_stop(tmp_path: Path, cut: int) -> None:
    once = start(tmp_path / "once", sec(documents=UNSTATED))
    offline = sec(documents=UNSTATED)
    interrupted(tmp_path, offline, cut)
    view = resume(tmp_path, offline)
    assert_closed(tmp_path, view, offline)
    assert view.record.attempts == once.record.attempts + 1


# Never more than 600 ------------------------------------------------------------------------------


def firsts(respond: Callable[[httpx2.Request], httpx2.Response]) -> Any:
    """Answer the first request for each URL with ``respond``, and the rest as they should be."""
    seen: set[str] = set()

    def intercept(request: httpx2.Request) -> httpx2.Response | None:
        url = str(request.url)
        if url in seen:
            return None
        seen.add(url)
        return respond(request)

    return intercept


def with_status(status: int) -> Callable[[httpx2.Request], httpx2.Response]:
    return lambda _: answer(status, b"x" * 100)


def elsewhere(request: httpx2.Request) -> httpx2.Response:
    return redirect(str(request.url))


@pytest.mark.parametrize("documents", [CORPUS, UNSTATED], ids=["ordinary", "unstated"])
@pytest.mark.parametrize(
    "respond",
    [with_status(503), elsewhere, with_status(500)],
    ids=["retries", "redirects", "errors"],
)
def test_if_everything_is_asked_for_twice_the_limit_still_holds(
    tmp_path: Path, documents: Documents, respond: Any
) -> None:
    offline = sec(documents=documents)
    offline.intercept = firsts(respond)
    view = start(tmp_path, offline)
    assert len(offline.seen) == view.record.attempts <= 600
    assert_closed(tmp_path, view, offline)
    ledger = SecLedger(tmp_path / "ledger").state.campaigns[view.record.header["campaign"]]
    assert ledger.attempts == view.record.attempts


@pytest.mark.parametrize("spare", [0, 3])
@pytest.mark.parametrize("kind", ["index", *CLASSES])
def test_trouble_with_any_kind_of_document_never_passes_the_limit(
    tmp_path: Path, kind: str, spare: int
) -> None:
    """Every document of the kind fails for good, and the run is resumed until it cannot be."""
    ending = "index.json" if kind == "index" else CLASSES[kind][0]
    scope = replace(SHORT, max_requests=total(CORPUS, SHORT) + spare)

    def broken(request: httpx2.Request) -> httpx2.Response | None:
        return answer(503) if str(request.url).endswith(ending) else None

    offline = sec()
    offline.intercept = broken
    view = start(tmp_path, offline, scope)
    for _ in range(20):
        if not view.record.resumable:
            break
        view = resume(tmp_path, offline)
    assert len(offline.seen) == view.record.attempts <= scope.max_requests
    assert_closed(tmp_path, view, offline)


def test_one_request_at_its_worst_is_the_number_the_plan_shows(tmp_path: Path) -> None:
    """Three redirects and an error, five times over."""
    target, hops = url_of("_htm.xml", ORDINARY), 0

    def awful(request: httpx2.Request) -> httpx2.Response | None:
        nonlocal hops
        if str(request.url) != target:
            return None
        hops += 1
        return answer(503) if hops % 4 == 0 else redirect(target)

    offline = sec()
    offline.intercept = awful
    view = start(tmp_path, offline, SHORT)
    assert (view.state, hops) == ("failed", WORST_REQUEST)
