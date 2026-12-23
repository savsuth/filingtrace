"""A fictional dataset: invented companies, invented numbers, real file formats.

It exists so that the whole pipeline can run before any SEC access. Nothing in it is, or
resembles on purpose, a real company's data. Every layer keeps it apart from research:
- its CIKs start with 99999999, which the database turns into ``company.is_synthetic``;
- every name says "(synthetic)", and every file carries a banner;
- its packages say ``origin: synthetic`` and have no retrievals (``ingest.filings``);
- it has its own configuration directory, and ``wi synthetic`` refuses a database that
  already holds a real company.

The six companies are built to exercise the hard cases: a 52-week year, non-calendar years,
fourth quarters that are never reported, a restatement, a missing tag, a filing that cannot
be read, and a bank.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import yaml

BANNER = "<!-- SYNTHETIC weekly-intel data. Invented company, invented numbers. Not SEC data. -->"
_DAY = timedelta(days=1)

STANDARD_TAGS = {
    "revenue": "Revenues",
    "cost_of_revenue": "CostOfRevenue",
    "research_and_development": "ResearchAndDevelopmentExpense",
    "operating_income": "OperatingIncomeLoss",
    "net_income": "NetIncomeLoss",
    "operating_cash_flow": "NetCashProvidedByUsedInOperatingActivities",
    "capital_expenditure": "PaymentsToAcquirePropertyPlantAndEquipment",
}
STANDARD_BALANCES = {
    "total_assets": "Assets",
    "cash_and_equivalents": "CashAndCashEquivalentsAtCarryingValue",
    "long_term_debt": "LongTermDebtNoncurrent",
    "stockholders_equity": "StockholdersEquity",
}
BANK_TAGS = {
    "revenue": "Revenues",
    "net_interest_income": "InterestIncomeExpenseNet",
    "noninterest_expense": "NoninterestExpense",
    "credit_loss_provision": "ProvisionForLoanLeaseAndOtherLosses",
    "net_income": "NetIncomeLoss",
}
BANK_BALANCES = {
    "total_assets": "Assets",
    "deposits": "Deposits",
    "stockholders_equity": "StockholdersEquity",
}
_CASH_FLOW = {"operating_cash_flow", "capital_expenditure"}  # a 10-Q gives only year to date


@dataclass(frozen=True)
class SyntheticCompany:
    ticker: str
    name: str
    serial: int
    archetype: str
    group: str
    first_year: int  # label of the first fiscal year, shown only as comparatives
    first_start: date
    week_based: bool
    filing_lag: int  # days from quarter end to a 10-Q; a 10-K takes 14 more
    revenue: tuple[int, ...]  # USD millions, one per fiscal quarter
    ratios: Mapping[str, tuple[int, int]]  # percent of revenue in the first and last quarter
    balances: Mapping[str, tuple[int, int]]  # percent of revenue in the first and last quarter
    omitted: frozenset[str] = frozenset()
    restated: Mapping[int, tuple[int, int]] = field(default_factory=lambda: {})
    """Quarter index: (first filing index that shows it, change in revenue and income)."""
    unreadable: frozenset[int] = frozenset()  # filings using a namespace nobody knows

    @property
    def cik(self) -> str:
        return f"99999999{self.serial:02d}"

    def bounds(self, index: int) -> tuple[date, date]:
        """First and last day of fiscal quarter ``index``."""
        if self.week_based:
            start = self.first_start + timedelta(weeks=13 * index)
            return start, start + timedelta(weeks=13) - _DAY
        return _add_months(self.first_start, 3 * index), _add_months(
            self.first_start, 3 * index + 3
        ) - _DAY

    def values(self, index: int, filing: int) -> dict[str, int]:
        """The quarter's income and cash flow, as the filing for quarter ``filing`` shows it."""
        revenue = self.revenue[index]
        result = {"revenue": revenue, **self._shares(self.ratios, index)}
        shown_from, change = self.restated.get(index, (0, 0))
        if change and filing >= shown_from:
            for key in ("revenue", "operating_income", "net_income"):
                result[key] += change
        return {k: v for k, v in result.items() if k not in self.omitted}

    def balance(self, index: int) -> dict[str, int]:
        return self._shares(self.balances, index)

    def _shares(self, shares: Mapping[str, tuple[int, int]], index: int) -> dict[str, int]:
        last = len(self.revenue) - 1
        return {
            key: self.revenue[index] * (first * (last - index) + final * index) // (100 * last)
            for key, (first, final) in shares.items()
        }


def _add_months(day: date, months: int) -> date:
    total = day.year * 12 + day.month - 1 + months
    return date(total // 12, total % 12 + 1, day.day)


COMPANIES: tuple[SyntheticCompany, ...] = (
    SyntheticCompany(
        "ZALDR", "Alder Devices (synthetic)", 1, "standard", "synthetic_chips",
        2024, date(2024, 1, 1), False, 38,
        (4000, 4150, 4400, 4700, 5000, 5400, 6000, 6700, 7500, 8500, 9900),
        {
            "cost_of_revenue": (42, 36), "research_and_development": (18, 14),
            "operating_income": (28, 39), "net_income": (23, 32),
            "operating_cash_flow": (30, 38), "capital_expenditure": (6, 11),
        },
        {
            "total_assets": (520, 480), "cash_and_equivalents": (90, 110),
            "long_term_debt": (60, 30), "stockholders_equity": (330, 350),
        },
    ),
    SyntheticCompany(
        "ZBRCH", "Birch Silicon (synthetic)", 2, "standard", "synthetic_chips",
        2025, date(2024, 2, 4), True, 45,
        (9000, 9300, 9500, 10100, 10300, 10600, 10700, 11200, 11300, 11350, 11200),
        {
            "cost_of_revenue": (45, 50), "research_and_development": (12, 15),
            "operating_income": (32, 24), "net_income": (26, 19),
            "operating_cash_flow": (35, 27), "capital_expenditure": (9, 14),
        },
        {
            "total_assets": (610, 640), "cash_and_equivalents": (120, 70),
            "long_term_debt": (110, 150), "stockholders_equity": (340, 320),
        },
    ),
    SyntheticCompany(
        "ZCEDR", "Cedar Chips (synthetic)", 3, "standard", "synthetic_chips",
        2024, date(2024, 1, 1), False, 41,
        (2100, 2080, 2050, 2200, 2150, 2160, 2180, 2350, 2300, 2330, 2400),
        {
            "cost_of_revenue": (55, 54), "research_and_development": (16, 15),
            "operating_income": (14, 17), "net_income": (10, 13),
            "operating_cash_flow": (18, 20), "capital_expenditure": (8, 7),
        },
        {
            "total_assets": (700, 680), "cash_and_equivalents": (60, 75),
            "long_term_debt": (180, 160), "stockholders_equity": (300, 320),
        },
        restated={5: (9, -40)},
    ),
    SyntheticCompany(
        "ZDOGW", "Dogwood Software (synthetic)", 4, "standard", "synthetic_software",
        2025, date(2024, 7, 1), False, 36,
        (6000, 6250, 6400, 6700, 6900, 7150, 7300, 7650, 7900),
        {
            "cost_of_revenue": (28, 27), "research_and_development": (20, 21),
            "operating_income": (30, 33), "net_income": (24, 26),
            "operating_cash_flow": (36, 40), "capital_expenditure": (5, 12),
        },
        {
            "total_assets": (450, 500), "cash_and_equivalents": (100, 80),
            "long_term_debt": (90, 120), "stockholders_equity": (260, 270),
        },
    ),
    SyntheticCompany(
        "ZELMS", "Elm Systems (synthetic)", 5, "standard", "synthetic_software",
        2025, date(2024, 2, 1), False, 47,
        (3000, 3100, 3180, 3400, 3420, 3500, 3560, 3750, 3800, 3820, 3990),
        {
            "cost_of_revenue": (24, 25), "research_and_development": (17, 16),
            "operating_income": (18, 21), "net_income": (13, 16),
            "operating_cash_flow": (25, 28), "capital_expenditure": (3, 3),
        },
        {
            "total_assets": (560, 540), "cash_and_equivalents": (80, 95),
            "long_term_debt": (70, 60), "stockholders_equity": (330, 340),
        },
        omitted=frozenset({"research_and_development"}),
        unreadable=frozenset({9}),
    ),
    SyntheticCompany(
        "ZFIRB", "Fir Bank (synthetic)", 6, "bank", "synthetic_banks",
        2024, date(2024, 1, 1), False, 34,
        (5000, 5050, 5100, 5150, 5200, 5260, 5300, 5350, 5400, 5420, 5450),
        {
            "net_interest_income": (58, 55), "noninterest_expense": (56, 59),
            "credit_loss_provision": (6, 10), "net_income": (28, 23),
        },
        {
            "total_assets": (9000, 9300), "deposits": (6300, 6200),
            "stockholders_equity": (850, 860),
        },
    ),
)  # fmt: skip

GROUPS = {
    "synthetic_chips": ("Synthetic chips", "Invented chip makers, for tests and demonstrations."),
    "synthetic_software": ("Synthetic software", "Invented software companies."),
    "synthetic_banks": ("Synthetic banks", "One invented bank."),
}

HYPOTHESES = [
    {
        "slug": "alder-growth-persists",
        "ticker": "ZALDR",
        "statement": "Alder Devices (synthetic) keeps growing revenue by more than 30% a year.",
        "mechanism": "Invented for the synthetic dataset. Not a research claim.",
        "metric": "revenue_growth_yoy",
        "comparison": "above",
        "threshold": "0.30",
        "since": date(2025, 7, 1),
    },
    {
        "slug": "birch-margin-holds",
        "ticker": "ZBRCH",
        "statement": "Birch Silicon (synthetic) keeps its operating margin above 28%.",
        "mechanism": "Invented for the synthetic dataset. Not a research claim.",
        "metric": "operating_margin",
        "comparison": "above",
        "threshold": "0.28",
        "since": date(2025, 2, 1),
    },
]


@dataclass(frozen=True)
class _Fact:
    tag: str
    start: date | None
    end: date
    millions: int


def _filing_facts(company: SyntheticCompany, index: int) -> list[_Fact]:
    """What the 10-Q or 10-K for quarter ``index`` reports, comparatives included."""
    quarter = index % 4
    tags, balances = (
        (BANK_TAGS, BANK_BALANCES)
        if company.archetype == "bank"
        else (STANDARD_TAGS, STANDARD_BALANCES)
    )
    facts: list[_Fact] = []

    def span(first: int, last: int, keys: set[str]) -> None:
        start, end = company.bounds(first)[0], company.bounds(last)[1]
        rows = [company.values(i, index) for i in range(first, last + 1)]
        facts.extend(
            _Fact(tags[key], start, end, sum(row[key] for row in rows))
            for key in rows[0]
            if key in keys
        )

    everything = set(tags)
    for year_back in (0, 4):
        last = index - year_back
        first = last - quarter
        if first < 0:
            continue
        span(first, last, everything)
        if 0 < quarter < 3:  # a 10-Q shows the quarter beside the year to date
            span(last, last, everything - _CASH_FLOW)
    for at in {index, index - quarter - 1}:
        if at >= 0:
            end = company.bounds(at)[1]
            facts += [_Fact(balances[k], None, end, v) for k, v in company.balance(at).items()]
    return sorted(facts, key=lambda f: (f.tag, f.start or date.min, f.end))


def _instance(company: SyntheticCompany, index: int, facts: Sequence[_Fact]) -> bytes:
    prefix = company.ticker.lower()
    start, end = company.bounds(index - index % 4)[0], company.bounds(index)[1]
    spans = sorted({(f.start or date.min, f.end) for f in facts} | {(start, end)})
    names = {span: f"c{n}" for n, span in enumerate(spans, start=1)}

    def period(first: date, last: date) -> str:
        if first == date.min:
            return f"<xbrli:instant>{last}</xbrli:instant>"
        return f"<xbrli:startDate>{first}</xbrli:startDate><xbrli:endDate>{last}</xbrli:endDate>"

    contexts = [
        f'<xbrli:context id="{name}"><xbrli:entity><xbrli:identifier '
        f'scheme="http://www.sec.gov/CIK">{company.cik}</xbrli:identifier></xbrli:entity>'
        f"<xbrli:period>{period(*span)}</xbrli:period></xbrli:context>"
        for span, name in names.items()
    ]
    cover = names[start, end]
    annual = index % 4 == 3
    labels = {
        "DocumentType": "10-K" if annual else "10-Q",
        "DocumentPeriodEndDate": end.isoformat(),
        "DocumentFiscalYearFocus": str(company.first_year + index // 4),
        "DocumentFiscalPeriodFocus": "FY" if annual else f"Q{index % 4 + 1}",
        "EntityRegistrantName": company.name,
    }
    rows = [f'<dei:{k} contextRef="{cover}">{v}</dei:{k}>' for k, v in labels.items()]
    for fact in facts:
        rows.append(
            f'<us-gaap:{fact.tag} contextRef="{names[fact.start or date.min, fact.end]}" '
            f'unitRef="usd" decimals="-6">{fact.millions}000000</us-gaap:{fact.tag}>'
        )
        if fact.tag == "NetIncomeLoss":  # reported twice, as income and in the cash flow
            rows.append(rows[-1])
    if index in company.unreadable:
        rows.append(
            f'<new:Invented xmlns:new="http://synthetic.example/unknown/2026" '
            f'contextRef="{cover}" unitRef="usd" decimals="-6">1000000</new:Invented>'
        )
    release = end.year
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n{BANNER}\n'
        '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:link="http://www.xbrl.org/2003/linkbase" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" '
        'xmlns:iso4217="http://www.xbrl.org/2003/iso4217" '
        f'xmlns:us-gaap="http://fasb.org/us-gaap/{release}" '
        f'xmlns:dei="http://xbrl.sec.gov/dei/{release}">\n'
        f'<link:schemaRef xlink:type="simple" xlink:href="{prefix}-{end:%Y%m%d}.xsd"/>\n'
        + "\n".join(contexts)
        + '\n<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>\n'
        + "\n".join(rows)
        + "\n</xbrli:xbrl>\n"
    ).encode()


def _schema(company: SyntheticCompany, end: date) -> bytes:
    prefix = company.ticker.lower()
    namespace = f"http://synthetic.example/{prefix}/{end:%Y%m%d}"
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n{BANNER}\n'
        '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" '
        f'targetNamespace="{namespace}" elementFormDefault="qualified"/>\n'
    ).encode()


def _accepted(company: SyntheticCompany, index: int) -> datetime:
    lag = company.filing_lag + (14 if index % 4 == 3 else 0)
    day = company.bounds(index)[1] + timedelta(days=lag)
    while day.weekday() > 4:
        day += _DAY
    return datetime.combine(day, time(21, 5), UTC)


def _write_filing(company: SyntheticCompany, index: int, root: Path) -> None:
    prefix, end = company.ticker.lower(), company.bounds(index)[1]
    stem = f"{prefix}-{end:%Y%m%d}"
    accepted = _accepted(company, index)
    form = "10-K" if index % 4 == 3 else "10-Q"
    accession = f"{company.cik}-{accepted:%y}-{index + 1:06d}"
    cover_page = (
        f"<!DOCTYPE html>\n{BANNER}\n<title>{company.name} {form}</title>\n"
        f"<p>SYNTHETIC {form} of {company.name} for the period ended {end}.</p>\n"
    ).encode()
    files = {
        f"{stem}.htm": (form, cover_page),
        f"{stem}.xsd": ("EX-101.SCH", _schema(company, end)),
        f"{stem}_htm.xml": ("XML", _instance(company, index, _filing_facts(company, index))),
    }
    directory = root / company.cik / accession
    directory.mkdir(parents=True)
    for name, (_, data) in files.items():
        (directory / name).write_bytes(data)
    metadata = {
        "origin": "synthetic",
        "cik": company.cik,
        "accession_no": accession,
        "form": form,
        "filed_at": accepted.date().isoformat(),
        "accepted_at": accepted.isoformat(),
        "period_of_report": end.isoformat(),
        "primary_document": f"{stem}.htm",
        "is_xbrl": True,
        "is_inline_xbrl": True,
        "files": [
            {"filename": n, "sec_type": t, "sha256": hashlib.sha256(d).hexdigest()}
            for n, (t, d) in files.items()
        ],
    }
    (directory / "filing.json").write_text(json.dumps(metadata, indent=2) + "\n", "utf-8")


def write_config(out: Path, metrics_file: Path) -> None:
    """The synthetic universe and hypotheses, with the product's own metric definitions."""
    out.mkdir(parents=True)
    note = "# SYNTHETIC: invented companies, written by `wi synthetic write`.\n"
    documents = {
        "peer_groups.yaml": {
            "peer_groups": [
                {"slug": slug, "name": name, "description": description}
                for slug, (name, description) in GROUPS.items()
            ]
        },
        "universe.yaml": {
            "companies": [
                {
                    "ticker": c.ticker,
                    "name": c.name,
                    "cik": c.cik,
                    "archetype": c.archetype,
                    "peer_groups": [c.group],
                }
                for c in COMPANIES
            ]
        },
        "hypotheses.yaml": {"hypotheses": HYPOTHESES},
    }
    for name, document in documents.items():
        (out / name).write_text(note + yaml.safe_dump(document, sort_keys=False), "utf-8")
    metrics = yaml.safe_load(metrics_file.read_text("utf-8"))
    metrics["concept_overrides"] = {}  # they name companies of the real universe
    (out / "metrics.yaml").write_text(note + yaml.safe_dump(metrics, sort_keys=False), "utf-8")


def write_dataset(out: Path, metrics_file: Path) -> int:
    """Write ``config/`` and ``filings/`` under ``out``; return the number of filings.

    ``out`` must be new, or an earlier dataset, which is replaced.
    """
    marker = out / "SYNTHETIC.txt"
    if out.exists():
        if not marker.is_file():
            raise FileExistsError(f"{out} exists and is not a synthetic dataset")
        shutil.rmtree(out)
    out.mkdir(parents=True)
    marker.write_text("Invented companies and numbers. Not SEC data. See wi synthetic.\n", "utf-8")
    write_config(out / "config", metrics_file)
    count = 0
    for company in COMPANIES:
        for index in range(4, len(company.revenue)):  # year one appears only as comparatives
            _write_filing(company, index, out / "filings")
            count += 1
    return count
