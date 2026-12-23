"""Deterministic planning: which requests Spike A makes, from the documents it has.

The fixed part of the plan is R1 and R2 for each company. The rest is derived, in this
order, only from downloaded documents: the submissions list gives the filings (R3), and
each filing's directory listing gives its files (R4 to R6). The same documents always give
the same requests, in the same order.

What cannot be planned is recorded as a ``Gap``. It is never replaced by another file,
filing or company.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from weekly_intel.extract.linkbase_needs import linkbase_references, needed_linkbases
from weekly_intel.extract.locations import is_url
from weekly_intel.spike_a.scope import (
    AMENDED_FORMS,
    ORIGINAL_FORMS,
    SPIKE_A,
    Scope,
    ScopeError,
    SpikeCompany,
    SupplementTarget,
    archive_directory,
    archive_url,
    companyfacts_url,
    submissions_page_url,
    submissions_url,
)

Kind = Literal[
    "submissions",
    "submissions_page",
    "companyfacts",
    "index",
    "instance",
    "schema",
    "linkbase",
    "filing_summary",
]
# The longest plausible distance between two consecutive quarter ends: 14 weeks plus slack.
_MAX_QUARTER_STEP = timedelta(days=100)
# Reaches back to a fiscal year's first quarter end, but not to the year end before it.
_WITHIN_YEAR = timedelta(days=350)
_LINKBASE = re.compile(r"_(cal|def|lab|pre)\.xml$")
_LINKBASE_KINDS = ("cal", "def", "lab", "pre")
DEFINITION = "_def.xml"
_RENDERED = re.compile(r"^R[0-9]+\.xml$")


class ResponseInvalidError(ValueError):
    """A complete response that is not the document it should be."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


@dataclass(frozen=True)
class PlannedRequest:
    id: str
    kind: Kind
    ticker: str
    cik: str
    url: str
    accession: str | None = None
    filename: str | None = None

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Gap:
    """Something the scope asks for that is not there, or cannot be chosen."""

    ticker: str
    accession: str | None
    code: str
    detail: str

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Filing:
    accession: str
    form: str
    filing_date: date
    report_date: date
    accepted_at: datetime
    primary_document: str

    @property
    def amended(self) -> bool:
        return self.form in AMENDED_FORMS


@dataclass(frozen=True)
class Submissions:
    filings: tuple[Filing, ...]
    pages: tuple[str, ...]  # older pages, newest first


@dataclass(frozen=True)
class Window:
    filings: tuple[Filing, ...]  # by acceptance time
    quarters_found: int
    gaps: tuple[Gap, ...]


@dataclass(frozen=True)
class InstanceChoice:
    candidates: tuple[str, ...]
    chosen: str | None
    rule: str


class _Columns(BaseModel):
    """SEC's column arrays. Rows of forms outside the scope are never interpreted."""

    model_config = ConfigDict(extra="ignore")

    accessionNumber: list[str]  # noqa: N815 - SEC's names
    filingDate: list[str]  # noqa: N815
    reportDate: list[str]  # noqa: N815
    acceptanceDateTime: list[str]  # noqa: N815
    form: list[str]
    primaryDocument: list[str]  # noqa: N815

    @model_validator(mode="after")
    def _same_length(self) -> _Columns:
        if len({len(column) for _, column in self}) != 1:
            raise ValueError("the filing columns have different lengths")
        return self


class _Page(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    filingTo: date  # noqa: N815


class _Filings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    recent: _Columns
    files: list[_Page]


class _Submissions(BaseModel):
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)

    cik: str
    filings: _Filings


class _Item(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str


class _Directory(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    item: list[_Item] = Field(min_length=1)


class _Index(BaseModel):
    model_config = ConfigDict(extra="ignore")

    directory: _Directory


def _parse[T: BaseModel](model: type[T], data: bytes, what: str) -> T:
    try:
        return model.model_validate_json(data)
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_url=False)[0]
        where = ".".join(str(part) for part in first["loc"])
        raise ResponseInvalidError(f"invalid_{what}", f"{where} {first['msg']}".strip()) from None


def _filings(columns: _Columns) -> tuple[Filing, ...]:
    rows = zip(
        columns.accessionNumber,
        columns.form,
        columns.filingDate,
        columns.reportDate,
        columns.acceptanceDateTime,
        columns.primaryDocument,
        strict=True,
    )
    found: list[Filing] = []
    for accession, form, filed, report, accepted, primary in rows:
        if form not in (*ORIGINAL_FORMS, *AMENDED_FORMS):
            continue
        try:
            accepted_at = datetime.fromisoformat(accepted)
            if accepted_at.tzinfo is None:
                raise ValueError("no time zone")
            archive_directory("1", accession)
            filing = Filing(
                accession,
                form,
                date.fromisoformat(filed),
                date.fromisoformat(report),
                accepted_at,
                primary,
            )
        except ValueError as exc:
            raise ResponseInvalidError("invalid_submissions", f"{accession}: {exc}") from None
        found.append(filing)
    return tuple(found)


def parse_submissions(data: bytes, company: SpikeCompany) -> Submissions:
    document = _parse(_Submissions, data, "submissions")
    if document.cik.zfill(10) != company.cik:
        raise ResponseInvalidError("wrong_company", f"CIK {document.cik} is not {company.cik}")
    pages = sorted(document.filings.files, key=lambda p: (p.filingTo, p.name), reverse=True)
    try:
        for page in pages:
            submissions_page_url(company.cik, page.name)
    except ScopeError as exc:
        raise ResponseInvalidError("invalid_submissions", str(exc)) from None
    return Submissions(_filings(document.filings.recent), tuple(p.name for p in pages))


def parse_submissions_page(data: bytes) -> tuple[Filing, ...]:
    """An older page. It names no company, so only its URL ties it to one."""
    return _filings(_parse(_Columns, data, "submissions"))


def parse_index(data: bytes, company: SpikeCompany, accession: str) -> tuple[str, ...]:
    """The file names in a filing's directory listing, sorted."""
    directory = _parse(_Index, data, "index").directory
    if directory.name.rstrip("/") != archive_directory(company.cik, accession):
        raise ResponseInvalidError("wrong_filing", f"the listing is for {directory.name!r}")
    return tuple(sorted({item.name for item in directory.item}))


def _quarter_ends(filings: Sequence[Filing], as_of: date) -> list[date]:
    ends = {f.report_date for f in filings if not f.amended and f.filing_date < as_of}
    return sorted(ends, reverse=True)


def needs_older_page(filings: Sequence[Filing], scope: Scope, as_of: date) -> bool:
    return len(_quarter_ends(filings, as_of)) < scope.quarters


def select_window(
    filings: Sequence[Filing], company: SpikeCompany, scope: Scope, as_of: date
) -> Window:
    """The filings of the last ``scope.quarters`` quarters before ``as_of`` (spec section 3).

    The quarters are the report dates of the 10-K and 10-Q filings. The window starts when
    the oldest of those was accepted; every amendment accepted since then is included,
    whatever period it amends.
    """
    unique = {f.accession: f for f in filings}
    ends = _quarter_ends(tuple(unique.values()), as_of)[: scope.quarters]
    gaps: list[Gap] = []
    if len(ends) < scope.quarters:
        gaps.append(
            Gap(
                company.ticker,
                None,
                "quarters_missing",
                f"{len(ends)} quarters found, {scope.quarters} expected",
            )
        )
    gaps += [
        Gap(company.ticker, None, "quarter_gap", f"no 10-K or 10-Q between {older} and {newer}")
        for newer, older in itertools.pairwise(ends)
        if newer - older > _MAX_QUARTER_STEP
    ]
    originals = [
        f
        for f in unique.values()
        if not f.amended and f.report_date in ends and f.filing_date < as_of
    ]
    if not originals:
        return Window((), 0, tuple(gaps))
    start = min(f.accepted_at for f in originals)
    amendments = [
        f for f in unique.values() if f.amended and f.accepted_at >= start and f.filing_date < as_of
    ]
    chosen = sorted([*originals, *amendments], key=lambda f: (f.accepted_at, f.accession))
    return Window(tuple(chosen), len(ends), tuple(gaps))


def latest_reports(window: Window) -> frozenset[str]:
    """Accessions of the latest original 10-K and 10-Q, for which R6 asks for every linkbase."""
    latest = {f.form: f.accession for f in window.filings if not f.amended}
    return frozenset(latest.values())


def is_target(filing: Filing, target: SupplementTarget) -> bool:
    """Whether EDGAR's list describes ``filing`` as the awaited annual report.

    NVIDIA names a fiscal year after the January it ends in. The filing itself must confirm
    this later (``observe``); a list entry only says where to look.
    """
    low, high = SPIKE_A.company(target.ticker).year_end_window
    return (
        filing.form == target.form
        and filing.report_date.year == target.fiscal_year
        and low <= f"{filing.report_date:%m%d}" <= high
    )


@dataclass(frozen=True)
class SupplementPlan:
    target: Filing | None
    filings: tuple[Filing, ...]  # to collect, by acceptance time; empty without a target
    gaps: tuple[Gap, ...]
    listed: tuple[Filing, ...] = ()  # everything EDGAR listed at that moment, in scope


def plan_supplement(
    listed: Sequence[Filing],
    target: SupplementTarget,
    *,
    cutoff: date,
    collected: frozenset[str],
    as_of: date,
) -> SupplementPlan:
    """The awaited 10-K, and the 10-Qs of its fiscal year that stage 1 does not have.

    ``cutoff`` is stage 1's window cutoff and ``collected`` the filings whose instance it
    holds. Only filings listed before ``as_of`` count. Without exactly one match nothing is
    collected, and the gap says why.
    """
    known = {f.accession: f for f in listed if f.filing_date < as_of}
    annual = sorted(
        (f for f in known.values() if f.form == target.form and f.filing_date >= cutoff),
        key=lambda f: (f.accepted_at, f.accession),
    )
    matches = [f for f in annual if is_target(f, target)]

    def nothing(code: str, detail: str) -> SupplementPlan:
        return SupplementPlan(None, (), (Gap(target.ticker, None, code, detail),))

    name = f"the {target.form} for fiscal {target.fiscal_year}"
    if not annual:
        return nothing("target_not_filed", f"{name} is not listed before {as_of}")
    if not matches:
        seen = ", ".join(f"{f.accession} for {f.report_date}" for f in annual)
        return nothing("target_period_unexpected", f"{name} is not among {seen}")
    if len(matches) > 1:
        return nothing("target_ambiguous", ", ".join(f.accession for f in matches))
    [found] = matches
    quarters = [
        f
        for f in known.values()
        if f.form == "10-Q"
        and found.report_date - _WITHIN_YEAR < f.report_date < found.report_date
        and f.accession not in collected
    ]
    chosen = sorted([found, *quarters], key=lambda f: (f.accepted_at, f.accession))
    return SupplementPlan(found, tuple(chosen), ())


def choose_instance(names: Sequence[str]) -> InstanceChoice:
    """D3's provisional rule on file names alone: the listing does not give document types.

    ``*_htm.xml`` when there is one. Otherwise the single ``.xml`` file that is not a known
    linkbase, rendering or summary file. None or several means no choice is made.
    """
    inline = tuple(n for n in names if n.endswith("_htm.xml"))
    if inline:
        return InstanceChoice(inline, inline[0] if len(inline) == 1 else None, "*_htm.xml")
    other = tuple(
        n
        for n in names
        if n.endswith(".xml")
        and not _LINKBASE.search(n)
        and not _RENDERED.match(n)
        and n != "FilingSummary.xml"
    )
    return InstanceChoice(other, other[0] if len(other) == 1 else None, "single other .xml")


def submissions_request(company: SpikeCompany) -> PlannedRequest:
    c = company
    return PlannedRequest(f"R1:{c.ticker}", "submissions", c.ticker, c.cik, submissions_url(c.cik))


def page_request(company: SpikeCompany, name: str) -> PlannedRequest:
    return PlannedRequest(
        f"R1:{company.ticker}:{name}",
        "submissions_page",
        company.ticker,
        company.cik,
        submissions_page_url(company.cik, name),
        filename=name,
    )


def companyfacts_request(company: SpikeCompany) -> PlannedRequest:
    c = company
    return PlannedRequest(
        f"R2:{c.ticker}", "companyfacts", c.ticker, c.cik, companyfacts_url(c.cik)
    )


def _archive_request(
    rid: str, kind: Kind, company: SpikeCompany, accession: str, filename: str
) -> PlannedRequest:
    return PlannedRequest(
        f"{rid}:{company.ticker}:{accession}:{filename}",
        kind,
        company.ticker,
        company.cik,
        archive_url(company.cik, accession, filename),
        accession,
        filename,
    )


def index_request(company: SpikeCompany, filing: Filing) -> PlannedRequest:
    return _archive_request("R3", "index", company, filing.accession, "index.json")


def filing_requests(
    company: SpikeCompany,
    accession: str,
    names: Sequence[str],
    *,
    linkbases: bool,
    instance_only: bool = False,
) -> tuple[tuple[PlannedRequest, ...], tuple[Gap, ...]]:
    """R4 to R6 for one filing, from its directory listing.

    Facts cannot be used without the definition linkbase, so R6 asks for it whenever one is
    listed. ``linkbases`` adds the other kinds and the summary, which only observations read.
    A filing that lists no definition linkbase may not need one: ``dependency_requests``.
    """
    requests: list[PlannedRequest] = []
    gaps: list[Gap] = []

    def gap(code: str, detail: str) -> None:
        gaps.append(Gap(company.ticker, accession, code, detail))

    def add(rid: str, kind: Kind, filename: str) -> None:
        try:
            requests.append(_archive_request(rid, kind, company, accession, filename))
        except ScopeError as exc:
            gap("unusable_file_name", str(exc))

    choice = choose_instance(names)
    if choice.chosen is not None:
        add("R4", "instance", choice.chosen)
    elif choice.candidates:
        gap("instance_ambiguous", ", ".join(choice.candidates))
    else:
        gap("instance_not_listed", "no candidate file in the directory listing")
    if instance_only:
        return tuple(requests), tuple(gaps)
    schemas = [n for n in names if n.endswith(".xsd")]
    for name in schemas:
        add("R5", "schema", name)
    if not schemas:
        gap("schema_not_listed", "no .xsd in the directory listing")
    if linkbases:
        for kind in _LINKBASE_KINDS:
            found = [n for n in names if n.endswith(f"_{kind}.xml")]
            for name in found:
                add("R6", "linkbase", name)
            if not found:
                gap("linkbase_not_listed", f"no _{kind}.xml in the directory listing")
        if "FilingSummary.xml" in names:
            add("R6", "filing_summary", "FilingSummary.xml")
        else:
            gap("filing_summary_not_listed", "no FilingSummary.xml in the directory listing")
    else:
        for name in names:
            if name.endswith(DEFINITION):
                add("R6", "linkbase", name)
    return tuple(requests), tuple(gaps)


def in_filing(url: str, company: SpikeCompany, accession: str) -> bool:
    """Whether a URL leads into this filing's own directory. The resolution matches names
    exactly, so such a file is not found among the filing's files."""
    return f"{archive_directory(company.cik, accession)}/" in url


def _is_xml(name: str) -> bool:
    return name.lower().endswith(".xml")


def may_be_needed(names: Sequence[str], planned: frozenset[str]) -> tuple[str, ...]:
    """Every file ``dependency_requests`` could still ask for, whatever the schemas say: each
    listed ``.xml`` file that is not planned. The upper bound of the budget counts these."""
    return tuple(n for n in names if _is_xml(n) and n not in planned)


def dependency_requests(
    company: SpikeCompany,
    accession: str,
    names: Sequence[str],
    schemas: Mapping[str, bytes],
    planned: frozenset[str],
) -> tuple[tuple[PlannedRequest, ...], tuple[Gap, ...]]:
    """R6 completed for one filing: the linkbases its schemas need and the names did not show.

    A definition linkbase usually ends in ``_def.xml`` and is in ``planned`` already. One with
    another name, or a reference without a role, is only known from the schema. Standard
    documents are elsewhere and are supplied by a person, never requested. A reference the
    taxonomy resolution will refuse, whatever is collected, is a gap too, and so is a file that
    is not ``.xml``: no linkbase is, and ``may_be_needed`` relies on it.
    """
    requests: list[PlannedRequest] = []
    gaps: list[Gap] = []
    for ref in linkbase_references(schemas):
        if ref.target is None:
            detail = f"{ref.schema} refers to {ref.href!r}, which is no document"
            gaps.append(Gap(company.ticker, accession, "linkbase_reference_invalid", detail))
    for name in needed_linkbases(schemas):
        if name in planned:
            continue
        if is_url(name):
            if in_filing(name, company, accession):
                detail = f"{name}: a file of this filing, needed, but named by a URL"
                gaps.append(Gap(company.ticker, accession, "needed_linkbase_by_url", detail))
            continue
        if name not in names:
            detail = f"{name}, which the schema needs, is not in the directory listing"
            gaps.append(Gap(company.ticker, accession, "needed_linkbase_not_listed", detail))
            continue
        if not _is_xml(name):
            detail = f"{name}, which the schema refers to as a linkbase, is no .xml file"
            gaps.append(Gap(company.ticker, accession, "needed_linkbase_not_xml", detail))
            continue
        try:
            requests.append(_archive_request("R6", "linkbase", company, accession, name))
        except ScopeError as exc:
            gaps.append(Gap(company.ticker, accession, "unusable_file_name", str(exc)))
    return tuple(requests), tuple(gaps)
