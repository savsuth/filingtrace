"""The one walk through Spike A's plan, shared by a run, a dry run and the reports.

``walk`` decides what is needed and in which order. A ``Source`` decides what "obtain"
means: download it (a run), look it up (a dry run) or read what was stored (a report). So
a dry run lists exactly the requests a run would make for the same documents.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Protocol

from weekly_intel.spike_a.plan import (
    Filing,
    Gap,
    PlannedRequest,
    Submissions,
    SupplementPlan,
    Window,
    companyfacts_request,
    dependency_requests,
    filing_requests,
    index_request,
    latest_reports,
    needs_older_page,
    page_request,
    parse_index,
    parse_submissions,
    parse_submissions_page,
    plan_supplement,
    select_window,
    submissions_request,
)
from weekly_intel.spike_a.probe import Forecast, Sample, forecast, rounds
from weekly_intel.spike_a.scope import SPIKE_A, Scope, SpikeCompany, SupplementTarget


class Source(Protocol):
    def plan(self, phase: str, requests: Sequence[PlannedRequest], gaps: Sequence[Gap]) -> None:
        """Note what a phase needs. Nothing is obtained yet."""
        ...

    def obtain(self, requests: Sequence[PlannedRequest]) -> None: ...

    def document(self, request: PlannedRequest) -> bytes | None:
        """The document, or None if it is not there."""
        ...

    def missing(self, request: PlannedRequest) -> bool:
        """Whether SEC answered that the document does not exist."""
        ...

    def weigh(self, forecast: Forecast, *, last: bool) -> bool:
        """Whether the whole plan can still fit, by the filings sampled so far. If it cannot,
        a run looks at more of them, and stops once there are none (``last``)."""
        ...


def walk(scope: Scope, as_of: date, source: Source) -> dict[str, Window]:
    """Go through every phase. Returns the window of each company that has one.

    What depends on a download that failed is left out, so that a later session can plan it.
    What depends on a document SEC does not have is planned as a gap.
    """
    roots = {c.ticker: submissions_request(c) for c in scope.companies}
    for ticker, request in roots.items():
        source.plan(f"R1:{ticker}", [request], [])
    source.obtain(list(roots.values()))

    windows: dict[str, Window] = {}

    def more(filings: Sequence[Filing]) -> bool:
        return needs_older_page(filings, scope, as_of)

    for company in scope.companies:
        filings = _all_filings(company, roots[company.ticker], more, source)
        if filings is not None:
            windows[company.ticker] = select_window(filings, company, scope, as_of)

    facts = [companyfacts_request(c) for c in scope.companies]
    for request in facts:
        source.plan(f"R2:{request.ticker}", [request], [])
    collection = _Collection(scope, windows, source)
    source.obtain(facts)
    _probe(collection)
    collection.collect({t: w.filings for t, w in windows.items()})
    return windows


@dataclass
class _Collection:
    """The filings of the windows, and the files planned for each. A filing is looked at once
    per session, by the probe or with the rest, so nothing is asked for twice."""

    scope: Scope
    windows: Mapping[str, Window]
    source: Source
    listings: dict[str, PlannedRequest] = field(default_factory=dict[str, PlannedRequest])
    files: dict[str, tuple[PlannedRequest, ...]] = field(
        default_factory=dict[str, tuple[PlannedRequest, ...]]
    )

    def __post_init__(self) -> None:
        for ticker, window in self.windows.items():
            company = self.scope.company(ticker)
            requests = [index_request(company, f) for f in window.filings]
            self.source.plan(f"R3:{ticker}", requests, window.gaps)
            self.listings |= {str(r.accession): r for r in requests}

    def look_at(self, chosen: Mapping[str, Sequence[Filing]]) -> None:
        """Obtain the listings and schemas of these filings, and plan all their files.

        The schemas come one company at a time, and what they ask for is planned at once. So
        the budget check, which precedes every download, knows it as early as possible.
        """
        new = {t: [f for f in own if f.accession not in self.files] for t, own in chosen.items()}
        self.source.obtain([self.listings[f.accession] for own in new.values() for f in own])
        for ticker, filings in new.items():
            latest = latest_reports(self.windows[ticker])
            for filing in filings:
                self.files[filing.accession] = _plan_files(
                    self.scope.company(ticker),
                    filing,
                    self.listings[filing.accession],
                    self.source,
                    linkbases=filing.accession in latest,
                )
        for ticker, filings in new.items():
            own = [r for f in filings for r in self.files[f.accession]]
            self.source.obtain([r for r in own if r.kind == "schema"])
            for filing in filings:
                self._plan_dependencies(self.scope.company(ticker), filing)

    def collect(self, chosen: Mapping[str, Sequence[Filing]]) -> None:
        """Look at what the probe left. Then the whole plan is known, and it meets the budget
        check once more before the large files are asked for."""
        self.look_at(chosen)
        planned = [r for own in chosen.values() for f in own for r in self.files[f.accession]]
        self.source.obtain([r for r in planned if r.kind != "schema"])

    def sample(self, ticker: str, filing: Filing) -> Sample | None:
        """The filing as a sample, unless its listing or one of its schemas is not at hand."""
        company = self.scope.company(ticker)
        listing = self.source.document(self.listings[filing.accession])
        schemas = self._schemas(filing)
        if listing is None or None in schemas.values():
            return None
        names = parse_index(listing, company, filing.accession)
        held = {str(r.filename): d for r, d in schemas.items() if d is not None}
        return Sample(company, filing, names, held)

    def _schemas(self, filing: Filing) -> dict[PlannedRequest, bytes | None]:
        asked = [r for r in self.files[filing.accession] if r.kind == "schema"]
        return {r: self.source.document(r) for r in asked}

    def _plan_dependencies(self, company: SpikeCompany, filing: Filing) -> None:
        """What the schemas ask for beyond the names. Most filings ask for nothing more."""
        data = self.source.document(self.listings[filing.accession])
        schemas, files = self._schemas(filing), self.files[filing.accession]
        if data is None or any(
            d is None and not self.source.missing(r) for r, d in schemas.items()
        ):
            return  # a later session has them all, and plans this once
        requests, gaps = dependency_requests(
            company,
            filing.accession,
            parse_index(data, company, filing.accession),
            {str(r.filename): d for r, d in schemas.items() if d is not None},
            frozenset(str(r.filename) for r in files),
        )
        if requests or gaps:
            self.source.plan(f"dependencies:{filing.accession}", requests, gaps)
            self.files[filing.accession] = (*files, *requests)


def _probe(collection: _Collection) -> None:
    """Look at a few filings of each company first, and let the source weigh what they say
    about the rest (``probe``). They are ordinary filings of the plan, only taken earlier."""
    picked = {t: rounds(w) for t, w in collection.windows.items()}
    looked_at: dict[str, list[Sample | None]] = {t: [] for t in picked}
    for number in (0, 1):
        chosen = {t: own[number] for t, own in picked.items()}
        collection.look_at(chosen)
        for ticker, filings in chosen.items():
            looked_at[ticker] += [collection.sample(ticker, f) for f in filings]
        if collection.source.weigh(forecast(collection.windows, looked_at), last=number == 1):
            return


def walk_supplement(
    target: SupplementTarget,
    *,
    cutoff: date,
    collected: frozenset[str],
    reaches: str | None,
    as_of: date,
    source: Source,
) -> SupplementPlan:
    """The plan of a supplemental run: a new filing list, then only what the target needs.

    ``cutoff`` and ``collected`` describe stage 1 (see ``plan_supplement``). ``reaches`` is
    an accession of stage 1 that the list must go back to, so that nothing in between is
    overlooked. Each filing needs its listing (R3) and its instance (R4), nothing else.
    """
    company = SPIKE_A.company(target.ticker)
    root = submissions_request(company)
    source.plan(f"R1:{company.ticker}", [root], [])
    source.obtain([root])

    def more(filings: Sequence[Filing]) -> bool:
        return reaches is not None and all(f.accession != reaches for f in filings)

    listed = _all_filings(company, root, more, source)
    if listed is None:
        return SupplementPlan(None, (), ())
    plan = plan_supplement(listed, target, cutoff=cutoff, collected=collected, as_of=as_of)
    listings = tuple(index_request(company, f) for f in plan.filings)
    source.plan(f"R3:{company.ticker}", listings, plan.gaps)
    source.obtain(listings)
    files: list[PlannedRequest] = []
    for filing, listing in zip(plan.filings, listings, strict=True):
        files += _plan_files(company, filing, listing, source, instance_only=True)
    source.obtain(files)
    return replace(plan, listed=listed)


def _all_filings(
    company: SpikeCompany,
    root: PlannedRequest,
    more: Callable[[Sequence[Filing]], bool],
    source: Source,
) -> tuple[Filing, ...] | None:
    """The company's filings, with older pages for as long as ``more`` asks for them."""
    data = source.document(root)
    if data is None:
        if source.missing(root):
            gap = Gap(company.ticker, None, "submissions_missing", "no filing can be listed")
            source.plan(f"R3:{company.ticker}", [], [gap])
        return None
    submissions: Submissions = parse_submissions(data, company)
    filings = submissions.filings
    for name in submissions.pages:
        if not more(filings):
            break
        request = page_request(company, name)
        source.plan(request.id, [request], [])
        source.obtain([request])
        page = source.document(request)
        if page is not None:
            filings += parse_submissions_page(page)
        elif not source.missing(request):
            return None
    return filings


def _plan_files(
    company: SpikeCompany,
    filing: Filing,
    listing: PlannedRequest,
    source: Source,
    *,
    linkbases: bool = False,
    instance_only: bool = False,
) -> tuple[PlannedRequest, ...]:
    phase = f"files:{filing.accession}"
    data = source.document(listing)
    if data is None:
        if source.missing(listing):
            gap = Gap(company.ticker, filing.accession, "index_missing", "no directory listing")
            source.plan(phase, [], [gap])
        return ()
    names = parse_index(data, company, filing.accession)
    requests, gaps = filing_requests(
        company, filing.accession, names, linkbases=linkbases, instance_only=instance_only
    )
    source.plan(phase, requests, gaps)
    return requests


class AtHand:
    """A ``Source`` of documents already at hand, by URL. It has no way to send anything."""

    def __init__(self, documents: Mapping[str, bytes]) -> None:
        self._documents = documents
        self.requests: list[PlannedRequest] = []
        self.gaps: list[Gap] = []

    def plan(self, phase: str, requests: Sequence[PlannedRequest], gaps: Sequence[Gap]) -> None:
        self.requests += requests
        self.gaps += gaps

    def obtain(self, requests: Sequence[PlannedRequest]) -> None: ...

    def document(self, request: PlannedRequest) -> bytes | None:
        return self._documents.get(request.url)

    def missing(self, request: PlannedRequest) -> bool:
        return request.url not in self._documents

    def weigh(self, forecast: Forecast, *, last: bool) -> bool:
        return True  # nothing is sent, so nothing can be saved by stopping


class DryRun(AtHand):
    """The plan of a primary run, from documents at hand."""

    def __init__(self, scope: Scope, as_of: date, documents: Mapping[str, bytes]) -> None:
        super().__init__(documents)
        self.windows = walk(scope, as_of, self)
