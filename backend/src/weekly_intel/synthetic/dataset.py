"""A fictional dataset: invented companies, invented numbers, real file formats.

It exists so that the whole pipeline can run before any SEC access. Nothing in it is, or
resembles on purpose, a real company's data. Every layer keeps it apart from research:
- its CIKs start with 99999999, which the database turns into ``company.is_synthetic``;
- every name says "(synthetic)", and every file carries a banner;
- its packages say ``origin: synthetic`` and have no retrievals (``ingest.filings``);
- it has its own configuration directory, and ``wi synthetic`` refuses a database that
  already holds a real company.

The six companies are built to exercise the hard cases: a 52-week year, non-calendar years,
fourth quarters that are never reported, a restatement, missing tags, a filing that cannot be
read, one that lacks its label linkbase, segment figures, an extension concept, and a bank.

Each filing has its own schema and linkbases, over stand-ins for the standard taxonomies
(``synthetic.taxonomy``), and prints its statements in the primary document. The expected
values under ``config/validation`` say what that page prints; they come from the numbers
below, so they test the program and say nothing about any real filing.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import yaml

from weekly_intel.synthetic.taxonomy import (
    ARCROLE,
    BANNER,
    CORE,
    DIMENSION_ARCROLE,
    DIMENSIONS,
    XBRLDT,
    XBRLI,
    Arc,
    Element,
    dei,
    link,
    linkbase,
    schema,
    standard_documents,
    us_gaap,
    write_library,
)
from weekly_intel.validate.config import load_rules

_DAY = timedelta(days=1)

STANDARD_TAGS = {
    "revenue": "Revenues",
    "cost_of_revenue": "CostOfRevenue",
    "gross_profit": "GrossProfit",
    "research_and_development": "ResearchAndDevelopmentExpense",
    "operating_expenses": "OperatingExpenses",
    "operating_income": "OperatingIncomeLoss",
    "net_income": "NetIncomeLoss",
    "eps_diluted": "EarningsPerShareDiluted",
    "diluted_shares": "WeightedAverageNumberOfDilutedSharesOutstanding",
    "operating_cash_flow": "NetCashProvidedByUsedInOperatingActivities",
    "capital_expenditure": "PaymentsToAcquirePropertyPlantAndEquipment",
}
STANDARD_BALANCES = {
    "total_assets": "Assets",
    "cash_and_equivalents": "CashAndCashEquivalentsAtCarryingValue",
    "debt_current": "DebtCurrent",
    "long_term_debt": "LongTermDebtNoncurrent",
    "stockholders_equity": "StockholdersEquity",
    "current_assets": "AssetsCurrent",
    "current_liabilities": "LiabilitiesCurrent",
    "receivables": "AccountsReceivableNetCurrent",
    "inventory": "InventoryNet",
}
BANK_TAGS = {
    "revenue": "Revenues",
    "net_interest_income": "InterestIncomeExpenseNet",
    "noninterest_expense": "NoninterestExpense",
    "credit_loss_provision": "ProvisionForLoanLeaseAndOtherLosses",
    "net_income": "NetIncomeLoss",
    "eps_diluted": "EarningsPerShareDiluted",
    "diluted_shares": "WeightedAverageNumberOfDilutedSharesOutstanding",
}
BANK_BALANCES = {
    "total_assets": "Assets",
    "deposits": "Deposits",
    "stockholders_equity": "StockholdersEquity",
}
LABELS = {
    "revenue": "Total revenue",
    "cost_of_revenue": "Cost of revenue",
    "gross_profit": "Gross margin",
    "research_and_development": "Research and development",
    "operating_expenses": "Total operating expenses",
    "operating_income": "Operating income",
    "net_income": "Net income",
    "eps_diluted": "Diluted earnings per share",
    "diluted_shares": "Weighted average diluted shares",
    "operating_cash_flow": "Net cash provided by operating activities",
    "capital_expenditure": "Purchases of property and equipment",
    "total_assets": "Total assets",
    "cash_and_equivalents": "Cash and cash equivalents",
    "debt_current": "Short-term debt and current portion of long-term debt",
    "long_term_debt": "Long-term debt",
    "stockholders_equity": "Total stockholders' equity",
    "current_assets": "Total current assets",
    "current_liabilities": "Total current liabilities",
    "receivables": "Accounts receivable, net",
    "inventory": "Inventories",
    "net_interest_income": "Net interest income",
    "noninterest_expense": "Total noninterest expense",
    "credit_loss_provision": "Provision for credit losses",
    "deposits": "Total deposits",
}
_AXIS = "StatementBusinessSegmentsAxis"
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
    shares: int  # diluted, in millions, in the first quarter
    revenue: tuple[int, ...]  # USD millions, one per fiscal quarter
    ratios: Mapping[str, tuple[int, int]]  # percent of revenue in the first and last quarter
    balances: Mapping[str, tuple[int, int]]  # percent of revenue in the first and last quarter
    omitted: frozenset[str] = frozenset()
    restated: Mapping[int, tuple[int, int]] = field(default_factory=lambda: {})
    """Quarter index: (first filing index that shows it, change in revenue and income)."""
    unreadable: frozenset[int] = frozenset()  # filings using a namespace nobody knows
    unlabelled: frozenset[int] = frozenset()  # filings whose label linkbase is not at hand
    segments: Mapping[str, tuple[int, int]] = field(default_factory=lambda: {})
    """Extension member: its percent of revenue in the first and last quarter. The last member
    has what the others leave."""
    share_drift: int = 0  # tenths of a percent a quarter: buybacks below zero, dilution above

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
        if "cost_of_revenue" in result:
            result["gross_profit"] = result["revenue"] - result["cost_of_revenue"]
            result["operating_expenses"] = result["gross_profit"] - result["operating_income"]
        return {k: v for k, v in result.items() if k not in self.omitted}

    def shares_at(self, index: int) -> int:
        return self.shares + self.shares * self.share_drift * index // 1000

    def segment_revenue(self, index: int, filing: int) -> dict[str, int]:
        whole = self.values(index, filing)["revenue"]
        last = len(self.revenue) - 1
        *others, rest = self.segments
        found = {
            m: whole * (a * (last - index) + b * index) // (100 * last)
            for m, (a, b) in self.segments.items()
            if m in others
        }
        return {**found, rest: whole - sum(found.values())}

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
        2024, date(2024, 1, 1), False, 38, 1200,
        (4000, 4150, 4400, 4700, 5000, 5400, 6000, 6700, 7500, 8500, 9900),
        {
            "cost_of_revenue": (42, 36), "research_and_development": (18, 14),
            "operating_income": (28, 39), "net_income": (23, 32),
            "operating_cash_flow": (30, 38), "capital_expenditure": (6, 11),
        },
        {
            "total_assets": (520, 480), "cash_and_equivalents": (90, 110), "debt_current": (9, 6),
            "long_term_debt": (60, 30), "stockholders_equity": (330, 350),
            "current_assets": (210, 230), "current_liabilities": (100, 95),
            "receivables": (55, 58), "inventory": (40, 41),
        },
        segments={"ComputeMember": (62, 78), "DevicesMember": (38, 22)},
        share_drift=-5,
    ),
    SyntheticCompany(
        "ZBRCH", "Birch Silicon (synthetic)", 2, "standard", "synthetic_chips",
        2025, date(2024, 2, 4), True, 45, 2450,
        (9000, 9300, 9500, 10100, 10300, 10600, 10700, 11200, 11300, 11350, 11200),
        {
            "cost_of_revenue": (45, 50), "research_and_development": (12, 15),
            "operating_income": (32, 24), "net_income": (26, 19),
            "operating_cash_flow": (35, 27), "capital_expenditure": (9, 14),
        },
        {
            "total_assets": (610, 640), "cash_and_equivalents": (120, 70), "debt_current": (14, 22),
            "long_term_debt": (110, 150), "stockholders_equity": (340, 320),
            "current_assets": (240, 250), "current_liabilities": (110, 140),
            "receivables": (50, 66), "inventory": (45, 85),
        },
        unlabelled=frozenset({8}),
    ),
    SyntheticCompany(
        "ZCEDR", "Cedar Chips (synthetic)", 3, "standard", "synthetic_chips",
        2024, date(2024, 1, 1), False, 41, 610,
        (2100, 2080, 2050, 2200, 2150, 2160, 2180, 2350, 2300, 2330, 2400),
        {
            "cost_of_revenue": (55, 54), "research_and_development": (16, 15),
            "operating_income": (14, 17), "net_income": (10, 13),
            "operating_cash_flow": (18, 20), "capital_expenditure": (8, 7),
        },
        {
            "total_assets": (700, 680), "cash_and_equivalents": (60, 75), "debt_current": (20, 17),
            "long_term_debt": (180, 160), "stockholders_equity": (300, 320),
            "current_assets": (200, 205), "current_liabilities": (120, 118),
            "receivables": (60, 60), "inventory": (70, 88),
        },
        restated={5: (9, -40)},
    ),
    SyntheticCompany(
        "ZDOGW", "Dogwood Software (synthetic)", 4, "standard", "synthetic_software",
        2025, date(2024, 7, 1), False, 36, 1580,
        (6000, 6250, 6400, 6700, 6900, 7150, 7300, 7650, 7900),
        {
            "cost_of_revenue": (28, 27), "research_and_development": (20, 21),
            "operating_income": (30, 33), "net_income": (24, 26),
            "operating_cash_flow": (36, 40), "capital_expenditure": (5, 12),
        },
        {
            "total_assets": (450, 500), "cash_and_equivalents": (100, 80), "debt_current": (11, 16),
            "long_term_debt": (90, 120), "stockholders_equity": (260, 270),
            "current_assets": (180, 170), "current_liabilities": (105, 120),
            "receivables": (70, 72),
        },
        omitted=frozenset({"gross_profit"}),
    ),
    SyntheticCompany(
        "ZELMS", "Elm Systems (synthetic)", 5, "standard", "synthetic_software",
        2025, date(2024, 2, 1), False, 47, 930,
        (3000, 3100, 3180, 3400, 3420, 3500, 3560, 3750, 3800, 3820, 3990),
        {
            "cost_of_revenue": (24, 25), "research_and_development": (17, 16),
            "operating_income": (18, 21), "net_income": (13, 16),
            "operating_cash_flow": (25, 28), "capital_expenditure": (3, 3),
        },
        {
            "total_assets": (560, 540), "cash_and_equivalents": (80, 95), "debt_current": (5, 5),
            "long_term_debt": (70, 60), "stockholders_equity": (330, 340),
            "current_assets": (170, 175), "current_liabilities": (90, 92),
            "receivables": (65, 66),
        },
        share_drift=9,
        omitted=frozenset({"research_and_development"}),
        unreadable=frozenset({9}),
    ),
    SyntheticCompany(
        "ZFIRB", "Fir Bank (synthetic)", 6, "bank", "synthetic_banks",
        2024, date(2024, 1, 1), False, 34, 470,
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

_INVENTED = "Invented for the synthetic dataset. Not a research claim."
HYPOTHESES = [  # one for each way a hypothesis can go
    {
        "slug": "alder-growth-persists",
        "ticker": "ZALDR",
        "statement": "Alder Devices (synthetic) keeps growing revenue by more than 30% a year.",
        "mechanism": _INVENTED,
        "metric": "revenue_growth_yoy",
        "comparison": "above",
        "threshold": "0.30",
        "identified_on": date(2025, 7, 1),
        "since": date(2025, 1, 1),
        "resolution": {"confirm_after": 8, "reject_after": 3, "by": date(2027, 12, 31)},
        "indicators": [
            {"metric": "capex_growth_gap_yoy", "comparison": "above", "threshold": "0.25",
             "bearing": "contradicts"},
        ],
    },
    {
        "slug": "birch-margin-holds",
        "ticker": "ZBRCH",
        "statement": "Birch Silicon (synthetic) keeps its operating margin above 28%.",
        "mechanism": _INVENTED,
        "metric": "operating_margin",
        "comparison": "above",
        "threshold": "0.28",
        "identified_on": date(2025, 3, 1),
        "since": date(2025, 1, 1),
        "resolution": {"confirm_after": 8, "reject_after": 6, "by": date(2027, 12, 31)},
        "indicators": [
            {"metric": "inventory_growth_gap_yoy", "comparison": "below", "threshold": "0.10"},
            {"ticker": "ZALDR", "metric": "operating_margin", "comparison": "above",
             "threshold": "0.30"},
        ],
    },
    {
        "slug": "cedar-growth-returns",
        "ticker": "ZCEDR",
        "statement": "Cedar Chips (synthetic) grows revenue by more than 3% a year.",
        "mechanism": _INVENTED,
        "metric": "revenue_growth_yoy",
        "comparison": "above",
        "threshold": "0.03",
        "identified_on": date(2025, 4, 1),
        "since": date(2025, 1, 1),
        "resolution": {"confirm_after": 6, "reject_after": 4, "by": date(2027, 12, 31)},
    },
    {
        "slug": "dogwood-margin-widens",
        "ticker": "ZDOGW",
        "statement": "Dogwood Software (synthetic) earns an operating margin above 31%.",
        "mechanism": _INVENTED,
        "metric": "operating_margin",
        "comparison": "above",
        "threshold": "0.31",
        "identified_on": date(2025, 10, 1),
        "since": date(2025, 7, 1),
        "resolution": {"confirm_after": 3, "reject_after": 3, "by": date(2027, 6, 30)},
    },
    {
        "slug": "elm-margin-doubles",
        "ticker": "ZELMS",
        "statement": "Elm Systems (synthetic) earns an operating margin above 40%.",
        "mechanism": _INVENTED,
        "metric": "operating_margin",
        "comparison": "above",
        "threshold": "0.40",
        "identified_on": date(2025, 7, 1),
        "since": date(2025, 7, 1),
        "resolution": {"confirm_after": 3, "reject_after": 3, "by": date(2026, 12, 31)},
    },
    {
        "slug": "fir-costs-fall",
        "ticker": "ZFIRB",
        "statement": "Fir Bank (synthetic) brings its efficiency ratio below 57%.",
        "mechanism": _INVENTED,
        "metric": "efficiency_ratio",
        "comparison": "below",
        "threshold": "0.57",
        "identified_on": date(2025, 4, 1),
        "since": date(2025, 1, 1),
        "resolution": {"confirm_after": 5, "reject_after": 5, "by": date(2025, 12, 31)},
    },
]  # fmt: skip


@dataclass(frozen=True)
class _Fact:
    key: str
    tag: str
    start: date | None
    end: date
    value: Decimal  # USD millions, or USD per share
    member: str | None = None

    @property
    def per_share(self) -> bool:
        return self.key == "eps_diluted"

    @property
    def unit(self) -> str:
        """The id of its unit in the instance."""
        return {"eps_diluted": "usdPerShare", "diluted_shares": "shares"}.get(self.key, "usd")

    @property
    def lexical(self) -> str:
        return str(self.value) if self.per_share else f"{self.value}000000"

    @property
    def printed(self) -> str:
        """As the statement prints it: an outflow in parentheses."""
        shown = str(self.value) if self.per_share else f"{self.value:,}"
        return f"({shown})" if self.key == "capital_expenditure" else shown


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
        totals = {key: Decimal(sum(row[key] for row in rows)) for key in rows[0]}
        average = Decimal(sum(map(company.shares_at, range(first, last + 1)))) / (last + 1 - first)
        totals["diluted_shares"] = Decimal(round(average))
        totals["eps_diluted"] = round(totals["net_income"] / totals["diluted_shares"], 2)
        facts.extend(_Fact(k, tags[k], start, end, v) for k, v in totals.items() if k in keys)
        if company.segments:  # this year and, as filings do, the same months a year before
            parts = [company.segment_revenue(i, index) for i in range(first, last + 1)]
            facts.extend(
                _Fact("revenue", tags["revenue"], start, end, Decimal(sum(p[m] for p in parts)), m)
                for m in company.segments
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
            facts += [
                _Fact(k, balances[k], None, end, Decimal(v)) for k, v in company.balance(at).items()
            ]
    return sorted(facts, key=lambda f: (f.tag, f.start or date.min, f.end, f.member or ""))


def _names(company: SyntheticCompany, end: date) -> tuple[str, str, str]:
    """A filing's file stem, extension prefix and extension namespace."""
    prefix = company.ticker.lower()
    return (
        f"{prefix}-{end:%Y%m%d}",
        prefix,
        f"http://synthetic.example/{prefix}/{end:%Y%m%d}",
    )


def _instance(company: SyntheticCompany, index: int, facts: Sequence[_Fact]) -> bytes:
    start, end = company.bounds(index - index % 4)[0], company.bounds(index)[1]
    stem, prefix, namespace = _names(company, end)
    keys = {(f.start or date.min, f.end, f.member or "") for f in facts} | {(start, end, "")}
    names = {key: f"c{n}" for n, key in enumerate(sorted(keys), start=1)}

    def segment(member: str) -> str:
        if not member:
            return ""
        return (
            f'<xbrli:segment><xbrldi:explicitMember dimension="us-gaap:{_AXIS}">'
            f"{prefix}:{member}</xbrldi:explicitMember></xbrli:segment>"
        )

    def period(first: date, last: date) -> str:
        if first == date.min:
            return f"<xbrli:instant>{last}</xbrli:instant>"
        return f"<xbrli:startDate>{first}</xbrli:startDate><xbrli:endDate>{last}</xbrli:endDate>"

    contexts = [
        f'<xbrli:context id="{name}"><xbrli:entity><xbrli:identifier '
        f'scheme="http://www.sec.gov/CIK">{company.cik}</xbrli:identifier>{segment(member)}'
        f"</xbrli:entity><xbrli:period>{period(first, last)}</xbrli:period></xbrli:context>"
        for (first, last, member), name in names.items()
    ]
    cover = names[start, end, ""]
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
        unit, decimals = fact.unit, "2" if fact.per_share else "-6"
        context = names[fact.start or date.min, fact.end, fact.member or ""]
        rows.append(
            f'<us-gaap:{fact.tag} contextRef="{context}" '
            f'unitRef="{unit}" decimals="{decimals}">{fact.lexical}</us-gaap:{fact.tag}>'
        )
        if fact.tag == "NetIncomeLoss":  # reported twice, as income and in the cash flow
            rows.append(rows[-1])
    if company.segments:  # a measure of the company's own, in its extension
        rows.append(
            f'<{prefix}:AdjustedIncome contextRef="{cover}" unitRef="usd" decimals="-6">'
            f"{company.revenue[index]}000000</{prefix}:AdjustedIncome>"
        )
    if index in company.unreadable:
        rows.append(
            f'<new:Invented xmlns:new="http://synthetic.example/unknown/2026" '
            f'contextRef="{cover}" unitRef="usd" decimals="-6">1000000</new:Invented>'
        )
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n{BANNER}\n'
        '<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        'xmlns:link="http://www.xbrl.org/2003/linkbase" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" '
        'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
        'xmlns:iso4217="http://www.xbrl.org/2003/iso4217" '
        f'xmlns:us-gaap="{us_gaap(end.year)[0]}" xmlns:dei="{dei(end.year)[0]}" '
        f'xmlns:{prefix}="{namespace}">\n'
        f'<link:schemaRef xlink:type="simple" xlink:href="{stem}.xsd"/>\n'
        + "\n".join(contexts)
        + '\n<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>\n'
        '<xbrli:unit id="usdPerShare"><xbrli:divide><xbrli:unitNumerator>'
        "<xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unitNumerator><xbrli:unitDenominator>"
        "<xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator></xbrli:divide>"
        "</xbrli:unit>\n"
        '<xbrli:unit id="shares"><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unit>\n'
        + "\n".join(rows)
        + "\n</xbrli:xbrl>\n"
    ).encode()


_LINKBASES = {"def": "definition", "pre": "presentation", "cal": "calculation", "lab": "label"}
_SUBTOTALS = {  # as the invented statements add up
    "GrossProfit": (("Revenues", 1), ("CostOfRevenue", -1)),
    "OperatingIncomeLoss": (("GrossProfit", 1), ("OperatingExpenses", -1)),
}


def _taxonomy(
    company: SyntheticCompany, end: date, facts: Sequence[_Fact]
) -> dict[str, tuple[str, bytes]]:
    """The filing's own schema and linkbases: name to SEC type and bytes."""
    stem, prefix, namespace = _names(company, end)
    base = us_gaap(end.year)[1]
    keys = {f.tag: f.key for f in facts}

    def standard(name: str) -> str:
        return f"{base}#us-gaap_{name}"

    def dimensional(name: str, source: str, target: str) -> Arc:
        return Arc(DIMENSION_ARCROLE + name, source, target)

    axis, domain = standard(_AXIS), standard("SegmentDomain")
    arcs = {
        "definition": [
            dimensional("all", standard("StatementLineItems"), standard("StatementTable")),
            dimensional("hypercube-dimension", standard("StatementTable"), axis),
            dimensional("dimension-domain", axis, domain),
            dimensional("dimension-default", axis, domain),
            *(
                dimensional("domain-member", domain, f"{stem}.xsd#{prefix}_{member}")
                for member in company.segments
            ),
        ],
        "presentation": [
            Arc(f"{ARCROLE}parent-child", standard("StatementLineItems"), standard(tag))
            for tag in keys
        ],
        "calculation": [
            Arc(f"{ARCROLE}summation-item", standard(total), standard(part), f'weight="{sign}.0"')
            for total, parts in _SUBTOTALS.items()
            if {total, *(tag for tag, _ in parts)} <= set(keys)
            for part, sign in parts
        ],
        "label": [
            Arc(f"{ARCROLE}concept-label", standard(tag), LABELS[key]) for tag, key in keys.items()
        ],
    }
    links = {
        suffix: linkbase(link(kind, "http://synthetic.example/role/Statements", arcs[kind]))
        for suffix, kind in _LINKBASES.items()
    }
    own = [Element(name, type="string", abstract=True) for name in company.segments]
    if own:
        own.append(Element("AdjustedIncome", balance="credit"))
    own_schema = schema(
        namespace,
        prefix,
        own,
        imports=[(XBRLI, CORE), (XBRLDT, DIMENSIONS), us_gaap(end.year), dei(end.year)],
        linkbases=[(f"{stem}_{suffix}.xml", kind) for suffix, kind in _LINKBASES.items()],
    )
    return {
        f"{stem}.xsd": ("EX-101.SCH", own_schema),
        **{f"{stem}_{k}.xml": (f"EX-101.{k.upper()}", data) for k, data in links.items()},
    }


def _statement(company: SyntheticCompany, form: str, end: date, facts: Sequence[_Fact]) -> bytes:
    """The page a person would read: one table row per line item, one column per period."""
    shown = [f for f in facts if f.member is None]
    columns = sorted({(f.start or date.min, f.end) for f in shown})

    def heading(first: date, last: date) -> str:
        return f"As of {last}" if first == date.min else f"{first} to {last}"

    head = "".join(f"<th>{heading(*c)}</th>" for c in columns)
    body: list[str] = []
    for key in dict.fromkeys(f.key for f in shown):
        cells = {(f.start or date.min, f.end): f.printed for f in shown if f.key == key}
        row = "".join(f"<td>{cells.get(c, '')}</td>" for c in columns)
        body.append(f"<tr><td>{LABELS[key]}</td>{row}</tr>")
    rows = "\n".join(body)
    return (
        f"<!DOCTYPE html>\n{BANNER}\n<title>{company.name} {form}</title>\n"
        f"<p>SYNTHETIC {form} of {company.name} for the period ended {end}. "
        "In millions of US dollars and of shares, except per share.</p>\n"
        f"<table>\n<tr><th></th>{head}</tr>\n{rows}\n</table>\n"
    ).encode()


def _accepted(company: SyntheticCompany, index: int) -> datetime:
    lag = company.filing_lag + (14 if index % 4 == 3 else 0)
    day = company.bounds(index)[1] + timedelta(days=lag)
    while day.weekday() > 4:
        day += _DAY
    return datetime.combine(day, time(21, 5), UTC)


def _write_filing(
    company: SyntheticCompany, index: int, root: Path, figures: Collection[str] = ()
) -> dict[str, object]:
    """Write one package; return what its printed statement says of ``figures``."""
    end = company.bounds(index)[1]
    stem = _names(company, end)[0]
    accepted = _accepted(company, index)
    form = "10-K" if index % 4 == 3 else "10-Q"
    accession = f"{company.cik}-{accepted:%y}-{index + 1:06d}"
    facts = _filing_facts(company, index)
    statement = _statement(company, form, end, facts)
    files = {
        f"{stem}.htm": (form, statement),
        **_taxonomy(company, end, facts),
        f"{stem}_htm.xml": ("XML", _instance(company, index, facts)),
    }
    if index in company.unlabelled:
        del files[f"{stem}_lab.xml"]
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
    return {
        "accession_no": accession,
        "source": {
            "file": f"{company.cik}/{accession}/{stem}.htm",
            "sha256": hashlib.sha256(statement).hexdigest(),
        },
        "values": [
            {
                "figure": f.key,
                "label": LABELS[f.key],
                "printed": f.printed,
                "scale": 1 if f.per_share else 1_000_000,
                "unit": {"usdPerShare": "USD/share", "shares": "shares"}.get(f.unit, "USD"),
                "outflow": f.key == "capital_expenditure",
                "start": f.start,
                "end": f.end,
            }
            for f in facts
            if f.member is None and f.key in figures
        ],
    }


def _validation(rules_file: Path) -> dict[str, object]:
    """The product's rules for each figure, over the invented companies."""
    rules = yaml.safe_load(rules_file.read_text("utf-8"))
    # A 52-week year ends a day or two earlier each time.
    year_ends = {c.ticker: sorted(f"{c.bounds(i)[1]:%m%d}" for i in (3, 7, 11)) for c in COMPANIES}
    rules["companies"] = {
        c.ticker: {
            "fiscal_year_end": {
                "from": year_ends[c.ticker][0],
                "to": year_ends[c.ticker][-1],
                "week_based": c.week_based,
            },
            "first_period_end": c.bounds(4)[1],
            "last_period_end": c.bounds(len(c.revenue) - 1)[1],
            "notes": ["Invented company."],
        }
        for c in COMPANIES
    }
    return rules


def _comparison(rules_file: Path) -> dict[str, object]:
    """The product's comparison, with every theme over the invented companies. The limits name
    how real companies print their statements, so only the bank's are taken over."""
    rules = yaml.safe_load(rules_file.read_text("utf-8"))
    standard = [c.ticker for c in COMPANIES if c.archetype == "standard"]
    banks = [c.ticker for c in COMPANIES if c.archetype == "bank"]
    return {
        **rules,
        "slug": "synthetic_core",
        "name": "Synthetic companies",
        "description": "Invented companies, for tests and demonstrations.",
        "companies": [c.ticker for c in COMPANIES],
        "limits": [
            {**limit, "companies": banks}
            for limit in rules["limits"]
            if limit["companies"] == ["JPM"]
        ],
        "business_lines": [],
        "themes": [
            {k: v for k, v in {**theme, "companies": standard}.items() if v is not None}
            for theme in rules["themes"]
        ],
    }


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
        "validation.yaml": _validation(metrics_file.with_name("validation.yaml")),
        "comparison.yaml": _comparison(metrics_file.with_name("comparison.yaml")),
    }
    for name, document in documents.items():
        (out / name).write_text(note + yaml.safe_dump(document, sort_keys=False), "utf-8")
    metrics = yaml.safe_load(metrics_file.read_text("utf-8"))
    metrics["concept_overrides"] = {}  # they name companies of the real universe
    (out / "metrics.yaml").write_text(note + yaml.safe_dump(metrics, sort_keys=False), "utf-8")


def write_dataset(out: Path, metrics_file: Path) -> int:
    """Write ``config/``, ``taxonomies/`` and ``filings/`` under ``out``; return the number of
    filings.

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
    (out / "config" / "validation").mkdir()
    rules = load_rules(out / "config")
    figures = {f.key for f in rules.figures if f.concept is not None}
    count, releases = 0, set[int]()
    for company in COMPANIES:
        expected: list[dict[str, object]] = []
        for index in range(4, len(company.revenue)):  # year one appears only as comparatives
            expected.append(_write_filing(company, index, out / "filings", figures))
            releases.add(company.bounds(index)[1].year)
            count += 1
        document = {
            "ticker": company.ticker,
            "origin": "synthetic",
            "prepared_by": "wi synthetic write",
            "filings": expected,
        }
        text = "# SYNTHETIC: what the invented statements print.\n" + yaml.safe_dump(
            document, sort_keys=False
        )
        (out / "config" / "validation" / f"{company.ticker}.yaml").write_text(text, "utf-8")
    write_library(out / "taxonomies", standard_documents(releases))
    return count
