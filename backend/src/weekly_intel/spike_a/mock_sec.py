"""A deterministic, synthetic SEC for offline runs. Nothing here is evidence about SEC.

``synthetic_corpus`` builds, for the six approved companies, documents shaped like the ones
Spike A asks for: submissions lists, Company Facts, directory listings, instances,
extension schemas and linkbases. Every number is invented, every accession number starts
with ``0009999`` and every document says it is synthetic. The corpus contains one case of
most things the observations look for (a typed member, a changed extension declaration, a
14-week quarter, an amendment, an older submissions page).

``MockSec`` answers from such a corpus. It is the innermost transport of a real
``SecGateway``, so a run against it passes the same identity, host, lock, rate, pause and
retry rules as real traffic would. ``VirtualClock`` makes the waiting instant.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx2

from weekly_intel.collect.boot_clock import BootClock, BootTime
from weekly_intel.collect.campaign import CampaignGuard, Exclusive
from weekly_intel.collect.sec import SecBudget, SecGateway, SecIdentity
from weekly_intel.spike_a.scope import (
    SPIKE_A,
    SpikeCompany,
    archive_directory,
    archive_url,
    companyfacts_url,
    submissions_page_url,
    submissions_url,
)

MOCK_IDENTITY = "weekly-intel-spike-a-mock offline@weekly-intel.test"
MOCK_BOOT = "mock:virtual-clock"
CORPUS_AS_OF = date(2026, 12, 1)
# After NVIDIA's synthetic fiscal 2027 10-K, which this corpus dates 2027-03-22.
STAGE_2_AS_OF = date(2027, 4, 1)
_BANNER = "<!-- SYNTHETIC document of the Spike A mock. Not SEC data. -->"
_CHUNK = 64 * 1024
_LINKBASES = ("cal", "def", "lab", "pre")

Handler = Callable[[httpx2.Request], httpx2.Response | None]


class VirtualClock:
    """A clock that ``sleep`` moves forward at once."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.slept += seconds


class ChunkedBody(httpx2.SyncByteStream):
    """A body that arrives in pieces, as from a network."""

    def __init__(self, chunks: Iterable[bytes]) -> None:
        self._chunks = chunks

    def __iter__(self) -> Iterator[bytes]:
        yield from self._chunks


def answer(status: int, body: bytes = b"", headers: Mapping[str, str] | None = None) -> Any:
    chunks = [body[i : i + _CHUNK] for i in range(0, len(body), _CHUNK)]
    return httpx2.Response(
        status,
        headers={"Content-Length": str(len(body)), **(headers or {})},
        stream=ChunkedBody(chunks),
    )


class MockSec(httpx2.BaseTransport):
    """Serves ``documents`` by URL, and 404 for anything else.

    ``intercept`` may answer a request instead (or raise), which is how the tests inject
    refusals, redirects and broken downloads.
    """

    def __init__(self, documents: Mapping[str, bytes], intercept: Handler | None = None) -> None:
        self.documents = documents
        self.intercept = intercept
        self.clock = VirtualClock()
        self.seen: list[str] = []

    @property
    def fingerprint(self) -> str:
        hasher = hashlib.sha256()
        for url, body in sorted(self.documents.items()):
            hasher.update(url.encode() + b"\0" + hashlib.sha256(body).digest())
        return hasher.hexdigest()

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        self.seen.append(str(request.url))
        if self.intercept is not None and (given := self.intercept(request)) is not None:
            return given
        body = self.documents.get(str(request.url))
        return answer(404, b"not found") if body is None else answer(200, body)

    mode = "mock"

    def gateway(
        self, identity: str, guard: CampaignGuard | None = None
    ) -> SecGateway[_SoleProcess]:
        """A real gateway whose only way out is this object."""
        return SecGateway(
            SecIdentity.parse(identity),
            _SoleProcess(),
            budget=SecBudget(clock=self.clock, sleep=self.clock.sleep),
            inner_factory=lambda **_: self,
            guard=guard,
        )

    @contextmanager
    def session(self, identity: str, guard: CampaignGuard) -> Generator[SecGateway[Any]]:
        yield self.gateway(identity, guard)

    def ledger_directory(self, root: Path) -> Path:
        """A mock run keeps its own SEC ledger with its runs, apart from the real one."""
        return root / "ledger"

    def sleep(self, seconds: float) -> None:
        self.clock.sleep(seconds)

    def wall(self, start: float) -> Callable[[], float]:
        """Wall-clock seconds from ``start``, moving with the virtual clock."""
        origin = self.clock.now
        return lambda: start + self.clock.now - origin

    def boot(self, start: float) -> BootClock:
        """The virtual clock as one boot that never ends: its seconds are the mock's wall."""
        wall = self.wall(start)
        return lambda: BootTime(MOCK_BOOT, wall())

    def ledger_exclusive(self) -> Exclusive | None:
        """A mock ledger belongs to one run root on one machine: ``flock`` is enough."""
        return None

    def run_exclusive(self, name: str) -> AbstractContextManager[object]:
        """Mock runs are held by ``flock`` alone, on one machine."""
        return nullcontext()


class _SoleProcess:
    """The cross-process lock for a run that has no one to compete with: it sends nothing."""

    def assert_held(self) -> None: ...


# The corpus -------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Quarter:
    year: int
    quarter: int
    start: date
    end: date
    year_start: date

    @property
    def form(self) -> str:
        return "10-K" if self.quarter == 4 else "10-Q"

    @property
    def filed(self) -> date:
        return self.end + timedelta(days=50 if self.quarter == 4 else 30)


def _month_end(year: int, month: int) -> date:
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


def _month_based(end_month: int, years: range) -> list[_Quarter]:
    quarters: list[_Quarter] = []
    for year in years:
        start = _month_end(year - 1, end_month) + timedelta(days=1)
        previous = start
        for number in (1, 2, 3, 4):
            end = _month_end(year - 1, end_month + 3 * number)
            quarters.append(_Quarter(year, number, previous, end, start))
            previous = end + timedelta(days=1)
    return quarters


def _week_based(first_start: date, years: range, long_quarter: tuple[int, int]) -> list[_Quarter]:
    quarters: list[_Quarter] = []
    start = first_start
    for year in years:
        year_start = start
        for number in (1, 2, 3, 4):
            weeks = 14 if (year, number) == long_quarter else 13
            end = start + timedelta(weeks=weeks) - timedelta(days=1)
            quarters.append(_Quarter(year, number, start, end, year_start))
            start = end + timedelta(days=1)
    return quarters


def _quarters(company: SpikeCompany, as_of: date, long_quarter: int) -> list[_Quarter]:
    """18 quarters filed before ``CORPUS_AS_OF``, and whatever was filed from then on.

    So a later ``as_of`` only adds filings: every earlier one keeps its number and bytes.
    """
    if company.week_based:  # years ending on the last Sunday of January: FY2027 has 53 weeks
        found = _week_based(date(2022, 1, 31), range(2023, 2029), (2027, long_quarter))
    else:
        month = int(company.year_end_window[1][:2])
        found = _month_based(month, range(2022, 2029))
    first = [q for q in found if q.filed < CORPUS_AS_OF][-18:]
    later = [q for q in found if q.filed >= CORPUS_AS_OF]
    return [q for q in (*first, *later) if q.filed < as_of]


def _accession(company: SpikeCompany, serial: int) -> str:
    index = [c.ticker for c in SPIKE_A.companies].index(company.ticker) + 1
    return f"0009999{index:03d}-26-{serial:06d}"


def _json(document: object) -> bytes:
    return json.dumps(document, sort_keys=True).encode()


def _extension(company: SpikeCompany, end: date) -> tuple[str, str]:
    prefix = company.ticker.lower()
    return prefix, f"http://synthetic.example/{prefix}/{end:%Y%m%d}"


def _facts(company: SpikeCompany, q: _Quarter, n: int) -> list[tuple[str, str, str, str, str]]:
    """(concept, context, unit, decimals, value). Values only need to differ."""
    base = (n + 1) * 1000
    facts = [
        ("us-gaap:Revenues", "quarter", "usd", "-6", f"{base}000000"),
        ("us-gaap:NetIncomeLoss", "quarter", "usd", "-6", f"{base // 4}000000"),
        ("us-gaap:Revenues", "segment", "usd", "-6", f"{base // 2}000000"),
        ("us-gaap:Assets", "instant", "usd", "-6", f"{base * 7}000000"),
        ("us-gaap:EarningsPerShareBasic", "quarter", "usdPerShare", "2", f"{n + 1}.25"),
        ("ext:SyntheticMeasure", "quarter", "usd", "-6", f"{base * 3}000000"),
    ]
    if q.quarter > 1:
        facts.append(("us-gaap:Revenues", "ytd", "usd", "-6", f"{base * q.quarter}000000"))
    if company.ticker == "JPM":
        facts += [
            ("us-gaap:InterestIncomeExpenseNet", "quarter", "usd", "-6", f"{base // 2}000000"),
            ("us-gaap:NoninterestIncome", "quarter", "usd", "-6", f"{base // 2}000000"),
            (
                "us-gaap:ProvisionForLoanLeaseAndOtherLosses",
                "quarter",
                "usd",
                "-6",
                f"{base // 9}000000",
            ),
        ]
    return facts


def _instance(company: SpikeCompany, q: _Quarter, n: int) -> bytes:
    prefix, namespace = _extension(company, q.end)
    entity = f'<xbrli:identifier scheme="http://www.sec.gov/CIK">{company.cik}</xbrli:identifier>'
    axis = "srt:ConsolidatedEntitiesAxis" if company.ticker == "CAT" else "srt:ProductOrServiceAxis"
    member = (
        f"{prefix}:MachineryEnergyTransportationMember"
        if company.ticker == "CAT"
        else f"{prefix}:SyntheticSegmentMember"
    )

    def context(cid: str, period: str, segment: str = "") -> str:
        inner = f"<xbrli:segment>{segment}</xbrli:segment>" if segment else ""
        return (
            f'<xbrli:context id="{cid}"><xbrli:entity>{entity}{inner}</xbrli:entity>'
            f"<xbrli:period>{period}</xbrli:period></xbrli:context>"
        )

    def duration(start: date) -> str:
        return f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{q.end}</xbrli:endDate>"

    explicit = f'<xbrldi:explicitMember dimension="{axis}">{member}</xbrldi:explicitMember>'
    typed = (
        f'<xbrldi:typedMember dimension="{prefix}:SyntheticTypedAxis">'
        f"<{prefix}:domain>x</{prefix}:domain></xbrldi:typedMember>"
    )
    contexts = [
        context("quarter", duration(q.start)),
        context("ytd", duration(q.year_start)),
        context("instant", f"<xbrli:instant>{q.end}</xbrli:instant>"),
        context("segment", duration(q.start), explicit),
    ]
    facts = _facts(company, q, n)
    if company.ticker == "MSFT" and n == 5:
        contexts.append(context("typed", duration(q.start), typed))
        facts.append(("us-gaap:Revenues", "typed", "usd", "-6", "1000000"))
    focus = "FY" if q.quarter == 4 else f"Q{q.quarter}"
    dei = {
        "DocumentType": q.form,
        "DocumentPeriodEndDate": str(q.end),
        "DocumentFiscalYearFocus": str(q.year),
        "DocumentFiscalPeriodFocus": focus,
        "CurrentFiscalYearEndDate": f"--{company.year_end_window[1][:2]}-"
        f"{company.year_end_window[1][2:]}",
    }
    lines = [
        *contexts,
        '<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>',
        '<xbrli:unit id="usdPerShare"><xbrli:divide><xbrli:unitNumerator>'
        "<xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unitNumerator><xbrli:unitDenominator>"
        "<xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator></xbrli:divide>"
        "</xbrli:unit>",
        *(f'<dei:{k} contextRef="ytd">{v}</dei:{k}>' for k, v in dei.items()),
    ]
    for concept, cid, unit, decimals, value in facts:
        name = concept.replace("ext:", f"{prefix}:")
        lines.append(
            f'<{name} contextRef="{cid}" unitRef="{unit}" decimals="{decimals}">{value}</{name}>'
        )
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n{_BANNER}\n'
        '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:link="http://www.xbrl.org/2003/linkbase" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" '
        'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
        'xmlns:iso4217="http://www.xbrl.org/2003/iso4217" '
        f'xmlns:us-gaap="http://fasb.org/us-gaap/{q.end.year}" '
        f'xmlns:srt="http://fasb.org/srt/{q.end.year}" '
        f'xmlns:dei="http://xbrl.sec.gov/dei/{q.end.year}" xmlns:{prefix}="{namespace}">\n'
        f'<link:schemaRef xlink:type="simple" xlink:href="{prefix}-{q.end:%Y%m%d}.xsd"/>\n'
        + "\n".join(lines)
        + "\n</xbrli:xbrl>\n"
    ).encode()


def _embeds_definitions(company: SpikeCompany, n: int) -> bool:
    """One filing holds its definitions in the schema, and lists no definition linkbase."""
    return company.ticker == "ORCL" and n == 6


def _linkbase_kinds(company: SpikeCompany, n: int) -> tuple[str, ...]:
    return ("cal", "lab", "pre") if _embeds_definitions(company, n) else _LINKBASES


def _linkbase_refs(company: SpikeCompany, q: _Quarter, n: int) -> str:
    """What the schema refers to. One filing does not say what each linkbase is for."""
    names = {"cal": "calculation", "def": "definition", "lab": "label", "pre": "presentation"}
    refs = ""
    for kind in _linkbase_kinds(company, n):
        role = f'xlink:role="http://www.xbrl.org/2003/role/{names[kind]}LinkbaseRef" '
        refs += (
            f'<link:linkbaseRef xlink:type="simple" xlink:href="{_stem(company, q)}_{kind}.xml" '
            f"{'' if company.ticker == 'CAT' and n == 7 else role}"
            'xlink:arcrole="http://www.w3.org/1999/xlink/properties/linkbase"/>\n'
        )
    if _embeds_definitions(company, n):
        refs += _linkbase(company, q, "def").decode().partition(f"{_BANNER}\n")[2]
    return refs


def _schema(company: SpikeCompany, q: _Quarter, n: int) -> bytes:
    prefix, namespace = _extension(company, q.end)
    # One company changes a declaration between filings, for O10.
    balance = "debit" if company.ticker == "ORCL" and n < 6 else "credit"
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n{_BANNER}\n'
        '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" '
        'xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:link="http://www.xbrl.org/2003/linkbase" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'xmlns:{prefix}="{namespace}" targetNamespace="{namespace}" '
        'elementFormDefault="qualified">\n'
        f"<xs:annotation><xs:appinfo>\n{_linkbase_refs(company, q, n)}</xs:appinfo>"
        "</xs:annotation>\n"
        f'<xs:element name="SyntheticMeasure" id="{prefix}_SyntheticMeasure" '
        'type="xbrli:monetaryItemType" substitutionGroup="xbrli:item" nillable="true" '
        f'xbrli:periodType="duration" xbrli:balance="{balance}"/>\n'
        f'<xs:element name="SyntheticSegmentMember" id="{prefix}_SyntheticSegmentMember" '
        'type="xbrli:stringItemType" substitutionGroup="xbrli:item" abstract="true" '
        'xbrli:periodType="duration"/>\n</xs:schema>\n'
    ).encode()


def _linkbase(company: SpikeCompany, q: _Quarter, kind: str) -> bytes:
    prefix, _ = _extension(company, q.end)
    standard = f"http://xbrl.fasb.org/srt/{q.end.year}/elts/srt-{q.end.year}.xsd"
    schema = f"{prefix}-{q.end:%Y%m%d}.xsd"
    element, arc, arcrole, source, target = {
        "def": (
            "definitionLink",
            "definitionArc",
            "http://xbrl.org/int/dim/arcrole/dimension-default",
            f"{standard}#srt_ProductOrServiceAxis",
            f"{standard}#srt_ProductsAndServicesDomain",
        ),
        "cal": (
            "calculationLink",
            "calculationArc",
            "http://www.xbrl.org/2003/arcrole/summation-item",
            f"{schema}#{prefix}_SyntheticMeasure",
            f"{schema}#{prefix}_SyntheticMeasure",
        ),
        "pre": (
            "presentationLink",
            "presentationArc",
            "http://www.xbrl.org/2003/arcrole/parent-child",
            f"{schema}#{prefix}_SyntheticMeasure",
            f"{schema}#{prefix}_SyntheticSegmentMember",
        ),
        "lab": ("labelLink", "", "", f"{schema}#{prefix}_SyntheticMeasure", ""),
    }[kind]
    parts = [f'<link:loc xlink:type="locator" xlink:label="a" xlink:href="{source}"/>']
    if arc:
        weight = ' weight="1.0" order="1"' if kind == "cal" else ' order="1"'
        parts += [
            f'<link:loc xlink:type="locator" xlink:label="b" xlink:href="{target}"/>',
            f'<link:{arc} xlink:type="arc" xlink:arcrole="{arcrole}" xlink:from="a" '
            f'xlink:to="b"{weight}/>',
        ]
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n{_BANNER}\n'
        '<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" '
        'xmlns:xlink="http://www.w3.org/1999/xlink">\n'
        f'<link:{element} xlink:type="extended" '
        'xlink:role="http://www.xbrl.org/2003/role/link">'
        + "".join(parts)
        + f"</link:{element}>\n</link:linkbase>\n"
    ).encode()


def _company_facts(company: SpikeCompany, rows: list[tuple[str, _Quarter, int]]) -> bytes:
    """The undimensioned standard facts, one of them with a different value (for O11)."""
    concepts: dict[str, dict[str, list[dict[str, Any]]]] = {}
    labels = {"usd": "USD", "usdPerShare": "USD/shares"}
    for accession, q, n in rows:
        starts = {"quarter": q.start, "ytd": q.year_start}
        for concept, cid, unit, _, value in _facts(company, q, n):
            if cid == "segment" or concept.startswith("ext:"):
                continue
            wrong = company.ticker == "AMZN" and n == 5 and concept == "us-gaap:NetIncomeLoss"
            number = float(value) if "." in value else int(value)
            entry: dict[str, Any] = {
                "end": str(q.end),
                "val": number + 1000000 if wrong else number,
                "accn": accession,
                "form": q.form,
            }
            if cid in starts:
                entry["start"] = str(starts[cid])
            local = concept.split(":")[1]
            concepts.setdefault(local, {}).setdefault(labels[unit], []).append(entry)
    facts = {"us-gaap": {name: {"units": units} for name, units in concepts.items()}}
    return _json({"synthetic": True, "cik": int(company.cik), "facts": facts})


def _submission_columns(rows: list[tuple[str, str, date, date, str]]) -> dict[str, list[str]]:
    newest_first = sorted(rows, key=lambda r: (r[2], r[0]), reverse=True)
    return {
        "accessionNumber": [r[0] for r in newest_first],
        "form": [r[1] for r in newest_first],
        "filingDate": [str(r[2]) for r in newest_first],
        "reportDate": [str(r[3]) for r in newest_first],
        "acceptanceDateTime": [f"{r[2]}T21:05:00.000Z" for r in newest_first],
        "primaryDocument": [r[4] for r in newest_first],
    }


def _stem(company: SpikeCompany, q: _Quarter) -> str:
    return f"{company.ticker.lower()}-{q.end:%Y%m%d}"


def _filing(company: SpikeCompany, accession: str, q: _Quarter, n: int) -> dict[str, bytes]:
    stem = _stem(company, q)
    files = {
        f"{stem}_htm.xml": _instance(company, q, n),
        f"{stem}.xsd": _schema(company, q, n),
        **{f"{stem}_{k}.xml": _linkbase(company, q, k) for k in _linkbase_kinds(company, n)},
        "FilingSummary.xml": f"{_BANNER}\n<FilingSummary/>\n".encode(),
    }
    names = [f"{stem}.htm", "R1.htm", *files]
    listing = {
        "synthetic": True,
        "directory": {
            "name": archive_directory(company.cik, accession),
            "item": [{"name": name, "type": "text.gif", "size": ""} for name in names],
        },
    }
    files["index.json"] = _json(listing)
    return {archive_url(company.cik, accession, name): body for name, body in files.items()}


def synthetic_corpus(
    companies: Iterable[SpikeCompany] = SPIKE_A.companies,
    *,
    as_of: date = CORPUS_AS_OF,
    long_quarter: int = 4,
) -> dict[str, bytes]:
    """Every document of the mock, by URL. The same call always gives the same bytes.

    ``as_of`` is the day the synthetic SEC is looked at: filings made later are not there.
    ``long_quarter`` is the invented 14-week quarter of NVIDIA's fiscal 2027.
    """
    documents: dict[str, bytes] = {}
    for company in companies:
        quarters = _quarters(company, as_of, long_quarter)
        filings = [(_accession(company, i + 1), q, i) for i, q in enumerate(quarters)]
        rows: list[tuple[str, str, date, date, str]] = []
        for accession, q, n in filings:
            documents |= _filing(company, accession, q, n)
            rows.append((accession, q.form, q.filed, q.end, f"{_stem(company, q)}.htm"))
        if company.ticker == "AMZN":  # an amendment of the latest annual report
            first = [f for f in filings if f[1].filed < CORPUS_AS_OF]
            _, q, n = [f for f in first if f[1].quarter == 4][-1]
            accession = _accession(company, 900)
            documents |= _filing(company, accession, q, n)
            filed = q.filed + timedelta(days=60)
            rows.append((accession, "10-K/A", filed, q.end, f"{_stem(company, q)}.htm"))
        rows.append((_accession(company, 950), "8-K", date(2026, 9, 9), date(2026, 9, 9), "x.htm"))
        pages: list[dict[str, Any]] = []
        if company.ticker == "JPM":  # a prolific filer: older filings are on a second page
            older = [r for r in rows if r[2] < date(2025, 1, 1)]
            rows = [r for r in rows if r not in older]
            name = f"CIK{company.cik}-submissions-001.json"
            documents[submissions_page_url(company.cik, name)] = _json(_submission_columns(older))
            span = sorted(r[2] for r in older)
            pages = [{"name": name, "filingFrom": str(span[0]), "filingTo": str(span[-1])}]
        documents[submissions_url(company.cik)] = _json(
            {
                "synthetic": True,
                "cik": company.cik,
                "filings": {"recent": _submission_columns(rows), "files": pages},
            }
        )
        documents[companyfacts_url(company.cik)] = _company_facts(company, filings)
    return documents
