"""One company across all its stored filings: what was reported, what it adds up to, what the
filings say about it, and what to watch.

Code writes every number in the tables and the calculated statements from the database. What a
filing says in words is not stored there, so it comes from a notes file
(``config/notes/<ticker>.yaml``) that names a document, a page and a few of its words for each
note. A note is printed only if those words are on that page and every number in it stands on
a cited page or is a stored figure it names. That proves where a number comes from. It does not
prove that a sentence reads the page rightly: that takes a person.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from itertools import groupby
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import Connection, text

from weekly_intel.analyze.comparison import ComparisonConfig
from weekly_intel.analyze.config import MetricsConfig
from weekly_intel.db.concepts import COMPANY_CONCEPTS
from weekly_intel.db.vintage import restatements
from weekly_intel.publish.claims import Statement, count_of
from weekly_intel.publish.crosscompany import Move, moves_at, tensions_of
from weekly_intel.publish.editorial import sentences, style_problems
from weekly_intel.publish.factsheet import hypothesis_states, metric_values, next_report
from weekly_intel.publish.format import format_change, format_value
from weekly_intel.publish.segments import segment_growth, spaced
from weekly_intel.publish.words import clause, day, sentence, status
from weekly_intel.publish.words import filed as filed_as
from weekly_intel.publish.words import span as from_to
from weekly_intel.reason.synthesis import ADVICE, CERTAIN, NUMBER_WORDS, numbers
from weekly_intel.validate.config import Evidence, ValidationRules
from weekly_intel.validate.crosscheck import (
    METRICS,
    QUARTERS,
    CrossCheck,
    breakdown,
    cross_check,
)

SECTIONS = {
    1: "Company overview",
    2: "Revenue and segment trends",
    3: "Profitability and margin trends",
    4: "Cash flow and capital expenditure",
    5: "Balance-sheet position",
    6: "Management commentary and guidance",
    7: "Important developments across the filings",
    8: "Risks and uncertainties",
    9: "Restatements and changes in previously reported figures",
    10: "What to monitor next",
}
# The rows of each section's table: figures as filed or calculated for a quarter, and metrics.
_TABLES: dict[int, tuple[str, ...]] = {
    2: ("revenue", "revenue_growth_yoy", "revenue_growth_qoq"),
    3: (
        "net_interest_income",
        "net_interest_income_growth_yoy",
        "credit_loss_provision",
        "credit_cost_ratio",
        "noninterest_expense",
        "efficiency_ratio",
        "gross_profit",
        "gross_margin",
        "research_and_development",
        "rnd_intensity",
        "operating_income",
        "operating_margin",
        "net_income",
        "net_margin",
        "eps_diluted",
    ),
    4: (
        "operating_cash_flow",
        "capital_expenditure",
        "free_cash_flow",
        "free_cash_flow_margin",
        "free_cash_flow_margin_ttm",
        "capex_intensity",
        "cash_conversion_ttm",
    ),
    5: (
        "cash_and_equivalents",
        "receivables",
        "inventory",
        "current_assets",
        "current_liabilities",
        "current_ratio",
        "total_assets",
        "deposits",
        "long_term_debt",
        "total_debt",
        "stockholders_equity",
        "receivables_growth_gap_yoy",
        "inventory_growth_gap_yoy",
    ),
}
# What the calculated statements of each section are about.
_SPOKEN = {
    2: ("revenue",),
    3: (
        "net_interest_income",
        "efficiency_ratio",
        "credit_cost_ratio",
        "gross_margin",
        "operating_margin",
        "net_margin",
        "rnd_intensity",
    ),
    4: ("operating_cash_flow", "capital_expenditure", "free_cash_flow"),
    5: ("receivables", "inventory", "deposits", "long_term_debt", "total_debt"),
}
# Why a section is short, for a company whose filings nobody has read in words.
_UNREAD = {
    6: "Management commentary is not covered, because the text of these filings has not been "
    "analyzed.",
    8: "The risk factors in the filings are not covered, because their text has not been analyzed.",
}
_EMPTY = {
    4: "Operating cash flow and capital expenditure are not meaningful measures for a bank.",
    7: "No change in a measure exceeded the threshold in the latest quarter.",
    9: "No amount was restated in a later filing.",
}
_ANNUAL = (
    "revenue",
    "net_interest_income",
    "credit_loss_provision",
    "noninterest_expense",
    "gross_profit",
    "operating_income",
    "net_income",
    "eps_diluted",
    "research_and_development",
    "operating_cash_flow",
    "capital_expenditure",
)
_QUARTERS_SHOWN = 9
_REVIEW = "REQUIRES REVIEW"
_ABSENT = "\u2013"


class NotesError(ValueError):
    """A note that its sources do not bear out. Nothing is published."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Document(_Model):
    """A page source beside the filings that were transcribed, or one of those."""

    title: str
    accession_no: str | None = None
    file: str | None = None
    sha256: str | None = None
    url: str | None = None

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.accession_no is None) == (self.file is None or self.sha256 is None):
            raise ValueError("give an accession number, or a file and its sha256")
        return self


class Cite(_Model):
    document: str
    page: int = Field(ge=1)
    find: str = Field(min_length=8, max_length=90)
    """A few words of the page, as printed: the place the note rests on."""


class Note(_Model):
    section: int = Field(ge=1, le=10)
    label: Literal["fact", "interpretation", "hypothesis"]
    text: str
    cites: tuple[Cite, ...] = ()
    figures: tuple[str, ...] = ()
    """Stored figures it rests on, as ``gross_margin Q3 FY2027``."""
    confidence: Literal["low", "medium", "high"] | None = None
    lead: bool = False
    """It opens its section: what the section is about, and what matters most in it."""

    @model_validator(mode="after")
    def _supported(self) -> Self:
        if self.label == "fact" and not self.cites:
            raise ValueError("a fact cites a page")
        if not self.cites and not self.figures:
            raise ValueError("a note cites a page or a stored figure")
        if (self.label == "fact") != (self.confidence is None):
            raise ValueError("an interpretation or hypothesis states its confidence, a fact none")
        return self


class CompanyNotes(_Model):
    ticker: str
    written_by: str
    documents: dict[str, Document]
    notes: tuple[Note, ...]


class ReportCell(_Model):
    shown: str
    evidence: str | None = None


class ReportRow(_Model):
    name: str
    cells: tuple[ReportCell, ...]


class ReportTable(_Model):
    caption: str | None
    header: tuple[str, ...]
    """The first names what the rows are, the others the cells."""
    rows: tuple[ReportRow, ...]
    cited: bool
    """Whether the Markdown lists the evidence beside each row."""

    def lines(self) -> list[str]:
        rows = [
            (r.name, *(c.shown for c in r.cells))
            + ((" ".join(c.evidence for c in r.cells if c.evidence),) if self.cited else ())
            for r in self.rows
        ]
        header = (*self.header, "evidence") if self.cited else self.header
        return [*((self.caption, "") if self.caption else ()), *_table(header, rows)]


class ReportStatement(_Model):
    label: Literal["fact", "calculated", "interpretation", "hypothesis"]
    text: str
    evidence: tuple[str, ...]
    """Ids of stored values, and places such as ``10-K FY2026 p.5``."""
    confidence: Literal["low", "medium", "high"] | None
    author: Literal["code", "model"]


class ReportSection(_Model):
    number: int
    title: str
    tables: tuple[ReportTable, ...]
    statements: tuple[ReportStatement, ...]
    missing: str | None = None
    """What the section does not hold, and why."""


class ReportWarning(_Model):
    title: str
    text: str


class ReportDocument(_Model):
    key: str
    title: str
    accession_no: str | None
    url: str | None


class WrittenReport(_Model):
    """The report as data, for the pages that show it. ``report.md`` says the same."""

    ticker: str
    title: str
    latest: str
    warnings: tuple[ReportWarning, ...]
    sections: tuple[ReportSection, ...]
    documents: tuple[ReportDocument, ...]
    filings: tuple[str, ...]
    """The accession numbers it was written from."""
    interpreted_by: str | None = None
    """The model asked with ``--ai``, after its claims passed the validator."""


@dataclass(frozen=True)
class Interpretation:
    statements: tuple[Statement, ...]
    model: str
    dropped: int
    simulated: bool


Interpret = Callable[[WrittenReport], Interpretation]


def load_notes(config_dir: Path, ticker: str) -> CompanyNotes | None:
    path = config_dir / "notes" / f"{ticker}.yaml"
    if not path.exists():
        return None
    try:
        notes = CompanyNotes.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (ValidationError, yaml.YAMLError) as exc:
        raise NotesError(f"{path}: {exc}") from exc
    if notes.ticker != ticker:
        raise NotesError(f"{path} is about {notes.ticker}")
    return notes


# --- What is stored ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Cell:
    value: Decimal
    unit: str
    evidence: str

    @property
    def shown(self) -> str:
        return format_value(self.value, self.unit)


@dataclass(frozen=True)
class Company:
    id: int
    ticker: str
    name: str
    filings: tuple[Mapping[str, Any], ...]
    quarters: tuple[str, ...]
    cells: Mapping[tuple[str, str], Cell]  # by figure or metric, and quarter
    names: Mapping[str, str]
    standing: Mapping[str, str]  # the last conclusion on each figure
    inputs: Mapping[str, tuple[str, ...]]  # the figures behind each metric
    checks: tuple[CrossCheck, ...]
    printed: frozenset[str]
    """The evidence ids whose amounts a transcribed statement prints, or that are calculated
    from such amounts only."""

    def usable(self, key: str) -> str | None:
        """Why the figure may not be shown, or None."""
        behind = self.inputs.get(key, (key,))
        if wrong := [k for k in behind if self.standing.get(k) == "contradicted"]:
            return f"{_REVIEW}: {', '.join(wrong)} contradicted by a printed statement"
        return None


_FILINGS = """
SELECT f.id, f.accession_no, f.form, f.period_of_report, f.accepted_at, e.fact_count,
  e.nil_count, e.duplicate_count, e.non_numeric_count, e.rejected_count, e.pending_checks,
  t.status AS taxonomy
FROM filing f JOIN fact_extraction e ON e.filing_id = f.id AND e.status = 'succeeded'
  AND e.ended_change_set_id IS NULL
LEFT JOIN taxonomy_resolution t ON t.extraction_id = e.id
WHERE f.company_id = :c ORDER BY f.accepted_at
"""


_SPANS_BEHIND = """
SELECT DISTINCT 'C' || i.calculation_id, k.key, i.input_start, i.input_end, NULL
FROM calculation_input i JOIN coverage_current c ON c.calculation_id = i.calculation_id
JOIN canonical_concept k ON k.id = c.canonical_concept_id
WHERE i.company_id = :c AND c.ended_change_set_id IS NULL
"""
_VALUES_BEHIND = """
SELECT DISTINCT 'M' || i.metric_value_id, NULL, NULL::date, NULL::date,
  coalesce('X' || i.fact_id, 'C' || i.calculation_id)
FROM metric_input i JOIN metric_value m ON m.id = i.metric_value_id
WHERE i.company_id = :c AND m.ended_change_set_id IS NULL AND m.value IS NOT NULL
  AND coalesce(i.fact_id, i.calculation_id) IS NOT NULL
"""


def read_company(
    connection: Connection,
    ticker: str,
    config: MetricsConfig,
    rules: ValidationRules,
    expected: Evidence | None,
    pages: Mapping[str, str],
) -> Company:
    row = connection.execute(
        text("SELECT id, name FROM company WHERE ticker = :t"), {"t": ticker}
    ).one_or_none()
    if row is None:
        raise NotesError(f"{ticker} is not stored")
    company_id, name = row
    filings = [dict(r) for r in connection.execute(text(_FILINGS), {"c": company_id}).mappings()]
    if not filings:
        raise NotesError(f"no filing of {ticker} was read")
    units = {
        c.key: {"monetary": "USD", "per_share": "USD/share", "shares": "shares"}[c.unit_kind]
        for c in config.canonical_concepts
    }
    units |= {m.key: m.shown_unit for m in config.metrics}
    names = {c.key: c.name for c in config.canonical_concepts}
    names |= {m.key: m.name for m in config.metrics}
    cells: dict[tuple[str, str], Cell] = {}
    ends: dict[str, date] = {}
    transcribed = {
        (v.figure, v.span) for f in (expected.filings if expected else ()) for v in f.values
    }
    printed: set[str] = set()
    for sql in (QUARTERS, METRICS):
        for r in connection.execute(text(sql), {"c": company_id}).mappings():
            quarter = f"Q{r['fiscal_quarter']} FY{r['fiscal_year']}"
            cells[r["name"], quarter] = Cell(r["value"], units[r["name"]], r["evidence"])
            ends[quarter] = r["end_date"]
            if (r["name"], (r["start_date"], r["end_date"])) in transcribed:
                printed.add(r["evidence"])
    for sql in (_SPANS_BEHIND, _VALUES_BEHIND):  # calculated quarters first: metrics use them
        inputs: dict[str, list[bool]] = {}
        for identity, key, start, end, source in connection.execute(text(sql), {"c": company_id}):
            found = (key, (start, end)) in transcribed if source is None else source in printed
            inputs.setdefault(identity, []).append(found)
        printed |= {identity for identity, found in inputs.items() if all(found)}
    concluded = connection.execute(
        text(
            "SELECT DISTINCT ON (figure) figure, status FROM metric_validation "
            "WHERE company_id = :c ORDER BY figure, id DESC"
        ),
        {"c": company_id},
    )
    standing: dict[str, str] = {r.figure: r.status for r in concluded}
    concepts = {c.key for c in config.canonical_concepts}
    checks = [
        check
        for filing in (expected.filings if expected else ())
        for check in cross_check(
            connection, company_id, ticker, filing.accession_no, pages[filing.accession_no], rules
        )
    ]
    return Company(
        company_id,
        ticker,
        name,
        tuple(filings),
        tuple(sorted(ends, key=lambda q: ends[q])[-_QUARTERS_SHOWN:]),
        cells,
        names,
        standing,
        {
            m.key: tuple(sorted({w for w in re.findall(r"[a-z_]+", m.formula) if w in concepts}))
            for m in config.metrics
        },
        tuple(checks),
        frozenset(printed),
    )


def read_pages(
    root: Path, notes: CompanyNotes | None, expected: Evidence | None
) -> tuple[dict[str, str], dict[str, str]]:
    """The text of each transcribed filing by accession number, and of each cited document."""

    def content(file: str, sha256: str) -> str:
        try:
            data = (root / file).read_bytes()
        except OSError as exc:
            raise NotesError(f"{file} is not at hand") from exc
        if hashlib.sha256(data).hexdigest() != sha256:
            raise NotesError(f"{file} does not match its sha256")
        return data.decode("utf-8")

    filed = {
        f.accession_no: content(f.source.file, f.source.sha256)
        for f in (expected.filings if expected else ())
        if f.source.file.endswith(".txt")
    }
    cited: dict[str, str] = {}
    for key, document in (notes.documents if notes else {}).items():
        if document.file is not None and document.sha256 is not None:
            cited[key] = content(document.file, document.sha256)
        elif document.accession_no in filed:
            cited[key] = filed[document.accession_no]
        else:
            raise NotesError(f"no printed page of {document.accession_no} is at hand")
    return filed, cited


# --- The notes against their pages -------------------------------------------------------------


def _flat(value: str) -> str:
    straight = value.replace("\u2019", "'").replace("\u2018", "'")
    return " ".join(straight.replace("\u201c", '"').replace("\u201d", '"').split())


def _numbers(value: str) -> set[str]:
    close = re.sub(r"(?<=\$) (?=\d)|(?<=\d) (?=%)", "", value)  # "$ 1.76" and "195 %" in tables
    return {re.sub(r",(?!\d)", "", n) for n in numbers(close)}


_PERIOD = re.compile(r"\bQ([1-4]) FY(\d{4})\b")
_ORDINAL = {"1": "first", "2": "second", "3": "third", "4": "fourth"}
_AMOUNT = re.compile(r"\$(\d[\d,]*(?:\.\d+)?) (million|billion)", re.IGNORECASE)
_SCALE = {"million": 6, "billion": 9}


def _in_scale(amount: str, page: str) -> bool:
    """Whether "$65.5 billion" is the 65,528 of a page that prints its amounts in millions. Only
    amounts of three digits or more count: a short one could be any number of the page."""
    match = _AMOUNT.fullmatch(amount)
    if match is None:
        return False
    written = Decimal(match[1].replace(",", ""))
    if len(written.as_tuple().digits) < 3:
        return False
    half = Decimal(1).scaleb(int(written.as_tuple().exponent)) / 2
    units = {u.lower() for u in re.findall(r"\bin (million|billion)s\b", page, re.IGNORECASE)}
    printed = [
        Decimal(n.replace(",", ""))
        for n in re.findall(
            r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?![\d.,])|(?<![\d.,])\d{3}(?![\d,])"
            r"(?:\.\d+)?",
            page,
        )
    ]
    return any(
        abs(value.scaleb(_SCALE[unit] - _SCALE[match[2].lower()]) - written) <= half
        for unit in units
        for value in printed
    )


def _names_period(quarter: str, year: str, page: str) -> bool:
    words = (
        rf"{_ORDINAL[quarter]} quarter (?:and first \w+ months )?of (?:fiscal )?(?:year )?{year}"
    )
    return re.search(words, page, re.IGNORECASE) is not None


def check_note(note: Note, pages: Mapping[str, str], company: Company) -> tuple[str, ...]:
    """The evidence ids and places of a note. Raises unless its sources bear out its numbers."""
    problem = f"section {note.section}, {note.text[:60]!r}"
    allowed: set[str] = set()
    words: set[str] = set()
    evidence: list[str] = []
    cited: list[str] = []
    periods = {(q, y) for named in note.figures for q, y in _PERIOD.findall(named)}
    for cite in note.cites:
        if cite.document not in pages:
            raise NotesError(f"{problem}: no document {cite.document!r}")
        printed = pages[cite.document].split("\f")
        page = _flat(printed[cite.page - 1]) if cite.page <= len(printed) else ""
        if _flat(cite.find) not in page:
            raise NotesError(
                f"{problem}: {cite.find!r} is not on page {cite.page} of {cite.document}"
            )
        found = _numbers(page)
        allowed |= found | {n.lstrip("$") for n in found}  # a table prints its unit apart
        words |= {w.casefold() for w in NUMBER_WORDS.findall(page)}
        evidence.append(f"{cite.document} p.{cite.page}")
        cited.append(page)
        periods |= set(_PERIOD.findall(cite.document))
    for named in note.figures:
        key, _, quarter = named.partition(" ")
        cell = company.cells.get((key, quarter))
        if cell is None or company.usable(key) is not None:
            raise NotesError(f"{problem}: {named!r} is not a usable stored figure")
        allowed |= _numbers(cell.shown) | _numbers(quarter)
        evidence.append(cell.evidence)
    for quarter, year in _PERIOD.findall(note.text):
        if (quarter, year) not in periods and not any(
            _names_period(quarter, year, page) for page in cited
        ):
            raise NotesError(f"{problem}: its sources do not speak of Q{quarter} FY{year}")
    stated = _PERIOD.sub(" ", note.text)
    invented = sorted(
        n for n in _numbers(stated) - allowed if not any(_in_scale(n, page) for page in cited)
    )
    if invented:
        raise NotesError(f"{problem}: its sources do not show {', '.join(invented)}")
    if unknown := {w.casefold() for w in NUMBER_WORDS.findall(_AMOUNT.sub(" ", stated))} - words:
        raise NotesError(f"{problem}: its sources do not say {', '.join(sorted(unknown))}")
    if note.label != "fact":
        for pattern, what in ((CERTAIN, "as certain"), (ADVICE, "as investment advice")):
            if match := pattern.search(note.text):
                raise NotesError(f"{problem}: it reads {what} ({match.group()!r})")
    return tuple(dict.fromkeys(evidence))


def check_writing(notes: CompanyNotes) -> list[str]:
    """Where the notes fall short of the editorial standard."""
    found: list[str] = []
    seen: set[str] = set()
    for note in notes.notes:
        where = f"section {note.section}, {note.text[:60]!r}"
        found += [f"{where}: {p}" for p in style_problems(note.text, note.label)]
        for said in sentences(note.text):
            if said in seen:
                found.append(f"{where}: {said[:60]!r} is said twice")
            seen.add(said)
    for section in sorted({n.section for n in notes.notes}):
        if (leads := sum(n.lead for n in notes.notes if n.section == section)) != 1:
            found.append(f"section {section} has {leads} notes marked `lead`, and needs one")
    return found


# --- What code writes --------------------------------------------------------------------------


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    return [
        "| " + " | ".join(header) + " |",
        "|---" + "|---:" * (len(header) - 1) + "|",
        *("| " + " | ".join(row) + " |" for row in rows),
        "",
    ]


def _shown(company: Company, key: str, quarter: str) -> ReportCell:
    cell = company.cells.get((key, quarter))
    if cell is None:
        return ReportCell(shown=_ABSENT)
    if company.usable(key) is not None:
        return ReportCell(shown=_REVIEW)
    shown = cell.shown.replace(" percentage points", " pp")  # a table has no room for the words
    return ReportCell(shown=shown, evidence=cell.evidence)


def _kept(company: Company, keys: Sequence[str]) -> list[str]:
    """Long-term debt stands in where the filings do not add up to a total."""
    whole = any(("total_debt", q) in company.cells for q in company.quarters)
    return [k for k in keys if not (whole and k == "long_term_debt")]


def _quarter_table(company: Company, keys: Sequence[str]) -> ReportTable:
    return ReportTable(
        caption=None,
        header=("", *company.quarters),
        rows=tuple(
            ReportRow(
                name=company.names[k], cells=tuple(_shown(company, k, q) for q in company.quarters)
            )
            for k in _kept(company, keys)
            if any((k, q) in company.cells for q in company.quarters)
        ),
        cited=False,
    )


def compared(moves: Sequence[tuple[int, str]]) -> str:
    """ ", up 20.4% from the previous quarter ($96.2 billion) and 103.2% from ..."."""
    verb = {1: "up ", -1: "down ", 0: "broadly unchanged from "}
    said = ""
    for i, (way, move) in enumerate(moves):
        same = i > 0 and moves[i - 1][0] == way
        joint = ", " if i == 0 else " and " if same or 0 in (way, moves[i - 1][0]) else " but "
        said += joint + ("" if same else verb[way]) + move
    return said


def _spoken(company: Company, section: int) -> list[Statement]:
    """How the latest quarter compares with the one before and the one a year earlier."""
    found: list[Statement] = []
    latest = company.quarters[-1]
    for key in _kept(company, _SPOKEN.get(section, ())):
        now = company.cells.get((key, latest))
        if now is None or company.usable(key) is not None:
            continue
        moves: list[tuple[int, str]] = []
        absent: list[str] = []
        evidence = [now.evidence]
        for back, when in ((2, "the previous quarter"), (5, "a year earlier")):
            if len(company.quarters) < back:
                continue
            before = company.cells.get((key, company.quarters[-back]))
            if before is None:
                absent.append(when)
                continue
            evidence.append(before.evidence)
            change = now.value - before.value
            if now.unit == "ratio":
                size = format_change(change, "ratio")
            elif before.value > 0 and now.value >= 0:
                size = format_value(abs(change) / before.value, "ratio")
            else:
                size = format_change(change, now.unit)
            way = (change > 0) - (change < 0)
            if not re.search("[1-9]", size) or (change and before.shown == now.shown):
                moves.append((0, f"{when} ({before.shown})"))  # the same at the precision shown
                continue
            moves.append((way, f"{size} from {when} ({before.shown})" if way else when))
        verb = "were" if key == "deposits" else "was"
        found.append(
            Statement(
                section,
                "calculated",
                f"{company.names[key]} {verb} {now.shown} in {latest}{compared(moves)}."
                + (f" No figure is stored for {' or '.join(absent)}." if absent else ""),
                tuple(evidence),
            )
        )
    return found


def _breakdowns(
    connection: Connection, company: Company, rules: ValidationRules, filing: Mapping[str, Any]
) -> list[ReportTable]:
    """The filing's own split of revenue, this period beside a year earlier. An amount that no
    printed table confirmed is not shown."""
    amounts = breakdown(connection, filing["id"], "revenue")
    agreed = {
        (c.name, c.span)
        for c in company.checks
        if c.accession_no == filing["accession_no"] and c.status == "agrees"
    }
    end = filing["period_of_report"]
    tables: list[ReportTable] = []
    for axis, members in rules.companies[company.ticker].breakdowns.items():
        spans = [s for a, _, s in amounts if a == axis and s[1] == end and s[0] is not None]
        if not spans:
            continue
        now = max(spans, key=lambda s: s[0] or date.min)
        length = (now[1] - (now[0] or now[1])).days
        before = next(
            (
                s
                for a, _, s in amounts
                if a == axis
                and s[0] is not None
                and abs((now[1] - s[1]).days - 364) <= 8
                and abs((s[1] - s[0]).days - length) <= 8
            ),
            None,
        )
        rows: list[ReportRow] = []
        for member, label in members.items():
            sides: list[ReportCell] = []
            values: list[Decimal] = []
            for span in (now, before):
                amount = amounts.get((axis, member, span)) if span else None
                if amount is None:
                    sides.append(ReportCell(shown=_ABSENT))
                elif (f"revenue of {label}", span) not in agreed:
                    sides.append(ReportCell(shown=_REVIEW))
                else:
                    shown = format_value(amount[0], "USD")
                    sides.append(ReportCell(shown=shown, evidence=amount[1]))
                    values.append(amount[0])
            if all(s.shown == _ABSENT for s in sides):
                continue
            growth = (
                format_value(values[0] / values[1] - 1, "ratio")
                if len(values) == 2 and values[1] > 0
                else _ABSENT
            )
            rows.append(ReportRow(name=label, cells=(*sides, ReportCell(shown=growth))))
        title = axis.partition(":")[2].removesuffix("Axis")
        by = {
            "StatementBusinessSegments": "segment",
            "ProductOrService": "market",
            "StatementGeographical": "customer headquarters",
        }.get(title, title)
        year = from_to(before[0] or before[1], before[1]) if before else "a year earlier"
        tables.append(
            ReportTable(
                caption=f"Revenue by {by}, from the {filing['form']} for the period ended "
                f"{day(end)}:",
                header=(by, from_to(now[0] or now[1], now[1]), year, "growth"),
                rows=tuple(rows),
                cited=True,
            )
        )
    return tables


_YEARS = f"""
SELECT x.key, f.id, f.value, p.start_date, p.end_date FROM fact f
JOIN fact_extraction e ON e.id = f.extraction_id AND e.status = 'succeeded'
  AND e.ended_change_set_id IS NULL
JOIN fiscal_period p ON p.id = f.period_id
JOIN {COMPANY_CONCEPTS} x ON x.concept_id = f.concept_id AND x.company_id = f.company_id
WHERE e.filing_id = :filing AND f.dimension_set_id = 0
  AND p.end_date - p.start_date BETWEEN 350 AND 380
ORDER BY x.priority DESC, f.id
"""  # noqa: S608 - fixed text


def _annual(connection: Connection, company: Company, config: MetricsConfig) -> ReportTable | None:
    """The fiscal years of the latest annual report, all on that report's basis."""
    annual = [f for f in company.filings if f["form"].startswith("10-K")]
    if not annual:
        return None
    units = {c.key: c.unit_kind for c in config.canonical_concepts}
    values: dict[tuple[str, date], tuple[Decimal, int]] = {}
    for r in connection.execute(text(_YEARS), {"filing": annual[-1]["id"]}).mappings():
        values[r["key"], r["end_date"]] = (r["value"], r["id"])
    years = sorted({end for _, end in values})
    rows: list[ReportRow] = []
    for key in _ANNUAL:
        cells: list[ReportCell] = []
        for year in years:
            found = values.get((key, year))
            if found is None:
                cells.append(ReportCell(shown=_ABSENT))
                continue
            unit = "USD/share" if units[key] == "per_share" else "USD"
            shown = _REVIEW if company.usable(key) else Cell(found[0], unit, "").shown
            cells.append(ReportCell(shown=shown, evidence=f"X{found[1]}"))
        if any(c.evidence for c in cells):
            rows.append(ReportRow(name=company.names[key], cells=tuple(cells)))
    free: list[ReportCell] = []
    for year in years:
        flow = values.get(("operating_cash_flow", year))
        spent = values.get(("capital_expenditure", year))
        shown = format_value(flow[0] - spent[0], "USD") if flow and spent else _ABSENT
        free.append(ReportCell(shown=shown))
    title = "Free cash flow (calculated: the two rows above)"
    if any(c.shown != _ABSENT for c in free):
        rows.append(ReportRow(name=title, cells=tuple(free)))
    last = annual[-1]
    return ReportTable(
        caption=f"Fiscal years, from the {last['form']} for the year ended "
        f"{day(last['period_of_report'])}:",
        header=("year ended", *(day(y) for y in years)),
        rows=tuple(rows),
        cited=True,
    )


def _filed(value: Decimal, unit: str, *, is_rate: bool) -> str:
    """An amount as statements print it: "$1,363 million", or as filed if it is no dollar amount.
    A rate is filed as a fraction and printed as a percentage."""
    if unit == "xbrli:pure" and is_rate:
        return f"{(value * 100).normalize():f}%"
    if unit != "iso4217:USD":
        name = {"xbrli:pure": "", "xbrli:shares": " shares"}.get(unit, f" ({unit})")
        return f"{value:,f}{name}"
    return f"{'-' if value < 0 else ''}${abs(value) / 1_000_000:,.0f} million"


@dataclass(frozen=True)
class _Changed:
    concept: str
    size: Decimal
    only_sign: bool
    said: str
    evidence: tuple[str, str]


_MANY = 3
"""More changes of one kind than this are counted, and only the largest is quoted."""


def _changes(connection: Connection, company: Company) -> tuple[list[_Changed], bool]:
    """Every amount that a later filing states differently, and whether a table uses one."""
    filing = {f["id"]: f for f in company.filings}
    found: list[_Changed] = []
    everything = (datetime(1990, 1, 1, tzinfo=UTC), datetime(2200, 1, 1, tzinfo=UTC))
    touched: list[int] = []
    for r in sorted(
        restatements(connection, company.id, *everything),
        key=lambda r: (r.concept_id, r.period_id, r.after.fact_id),
    ):
        touched.append(r.concept_id)
        concept, start, end, unit = connection.execute(
            text(
                "SELECT x.local_name, p.start_date, p.end_date, f.unit FROM fact f "
                "JOIN xbrl_concept x ON x.id = f.concept_id "
                "JOIN fiscal_period p ON p.id = f.period_id WHERE f.id = :f"
            ),
            {"f": r.after.fact_id},
        ).one()
        old, new = filing[r.before.filing_id], filing[r.after.filing_id]
        words = spaced(concept).lower()
        when = f"for {from_to(start, end)}" if start else f"at {day(end)}"
        is_rate = re.search(r"Rate|Percent", concept) is not None
        before, after = (_filed(v.value, unit, is_rate=is_rate) for v in (r.before, r.after))
        found.append(
            _Changed(
                f'"{words[0].upper()}{words[1:]}"',
                abs(r.after.value - r.before.value),
                r.before.value == -r.after.value,
                f"{when} was {before} in the {old['form']} for the period ended "
                f"{day(old['period_of_report'])} and {after} in the {new['form']} for the period "
                f"ended {day(new['period_of_report'])}.",
                (f"X{r.before.fact_id}", f"X{r.after.fact_id}"),
            )
        )
    used = connection.execute(
        text(
            f"SELECT count(*) FROM {COMPANY_CONCEPTS} x "  # noqa: S608 - fixed text
            "WHERE x.company_id = :c AND x.concept_id = ANY(:ids)"
        ),
        {"c": company.id, "ids": touched},
    ).scalar_one()
    return found, bool(used)


def _restated(changes: Sequence[_Changed], *, used: bool) -> list[Statement]:
    found: list[Statement] = []
    signs = [c for c in changes if c.only_sign]
    if len(signs) > _MANY:
        example = max(signs, key=lambda c: c.size)
        found.append(
            Statement(
                9,
                "calculated",
                f"{len(signs)} amounts are the same in two filings and only their sign differs. "
                f"The largest: {example.concept} {example.said}",
                example.evidence,
            )
        )
        changes = [c for c in changes if not c.only_sign]
    for concept in dict.fromkeys(c.concept for c in changes):
        group = [c for c in changes if c.concept == concept]
        if len(group) > _MANY:
            largest = max(group, key=lambda c: c.size)
            found.append(
                Statement(
                    9,
                    "calculated",
                    f"{concept}: later filings changed {len(group)} amounts. In the largest "
                    f"change, the amount {largest.said}",
                    largest.evidence,
                )
            )
            continue
        found += [
            Statement(
                9,
                "fact",
                f"{concept} {c.said}"
                + (" The amount is identical and only the sign differs." if c.only_sign else ""),
                c.evidence,
            )
            for c in group
        ]
    if found and not used:
        found.insert(
            0,
            Statement(
                9,
                "calculated",
                "None of these changes affects a figure in the tables of this report. "
                "Where a later filing repeats an amount used in those tables, the amount is the "
                "same. The comparison covers company totals only, not breakdowns or amounts "
                "quoted from the text of the filings.",
                tuple(e for s in found for e in s.evidence),
            ),
        )
    return found


# --- What the figures alone show, where nobody has read the text --------------------------------


def _segments(
    connection: Connection, filing: Mapping[str, Any]
) -> tuple[ReportTable | None, str | None]:
    """Revenue by segment as the filing tags it, or why it is not shown."""
    found = segment_growth(connection, filing["id"])
    if found is None:
        return None, None
    if found["withheld"]:
        return None, f"Revenue by segment is not shown: {found['withheld']}."
    period = found["period"]
    rows: list[ReportRow] = []
    for s in found["segments"]:
        now, before, *profit = s["evidence"]
        rows.append(
            ReportRow(
                name=s["name"],
                cells=(
                    ReportCell(shown=s["shown_revenue"], evidence=now),
                    ReportCell(shown=s["shown_growth"] or _ABSENT, evidence=before),
                    ReportCell(
                        shown=s["shown_operating_income"] or _ABSENT,
                        evidence=profit[0] if profit else None,
                    ),
                    ReportCell(shown=s["shown_margin"] or _ABSENT),
                ),
            )
        )
    table = ReportTable(
        caption=f"Revenue by segment, from the {filing['form']} for the period "
        f"ended {day(filing['period_of_report'])}:",
        header=(
            "segment",
            from_to(period["start"], period["end"]),
            "growth",
            "operating income",
            "margin",
        ),
        rows=tuple(rows),
        cited=True,
    )
    return table, None


def _observed(
    connection: Connection,
    company: Company,
    config: MetricsConfig,
    comparison: ComparisonConfig | None,
) -> list[Statement]:
    """Moves past a threshold, figures that pull against each other, and what comes next."""
    now = datetime(2200, 1, 1, tzinfo=UTC)
    series = metric_values(connection, now).get(company.ticker, {})
    moves = moves_at(company.ticker, series, max(series), config) if series else {}
    moves = {k: m for k, m in moves.items() if company.usable(k) is None}

    def behind(found: Sequence[Move]) -> tuple[str, ...]:
        return tuple(s.evidence for m in found for s in (m.now, m.before) if s)

    found: list[Statement] = []
    for move in sorted(moves.values(), key=lambda m: (-Decimal(m.materiality), m.metric_key)):
        if move.moved != "flat":
            said = f"{sentence(clause(move.model_dump()))}."
            found.append(Statement(7, "calculated", said, behind([move])))
    for tension in tensions_of(comparison, company.ticker, moves) if comparison else ():
        found.append(Statement(8, "calculated", tension.text, behind(tension.moves)))
    for h in hypothesis_states(connection, config, now, now):
        near = {company.ticker} & {h["ticker"], *(b["ticker"] for b in (*h["for"], *h["against"]))}
        if near and h["status"] not in ("confirmed", "rejected", "inconclusive"):
            counted = h["supporting"] + h["contradicting"] + h["neutral"]
            said = (
                f"{h['statement']} The test is {h['test']} at "
                f"{h['company']}. "
                f"Status: {status(h['status'])}, with {counted or 'no'} "
                f"{'quarter' if counted == 1 else 'quarters'} counted to date. "
                f"{sentence(count_of(h['reject_after'] - h['contradicting'], 'more quarter'))} "
                "failing the test would disprove it."
            )
            found.append(Statement(10, "hypothesis", said, (h["evidence"],), None, h["confidence"]))
    if due := next_report(connection, company.ticker):
        found.append(Statement(10, "calculated", due[0], (due[1],)))
    return found


# --- The report --------------------------------------------------------------------------------


@dataclass(frozen=True)
class CompanyReport:
    markdown: str
    written: WrittenReport
    evidence: str
    checks: tuple[CrossCheck, ...]


def company_report(
    connection: Connection,
    ticker: str,
    *,
    config: MetricsConfig,
    rules: ValidationRules,
    expected: Evidence | None,
    notes: CompanyNotes | None,
    root: Path,
    interpret: Interpret | None = None,
    comparison: ComparisonConfig | None = None,
) -> CompanyReport:
    """The same database, notes and pages give the same bytes."""
    if ticker not in rules.companies:
        raise NotesError(f"{ticker} is not in validation.yaml")
    filed, cited = read_pages(root, notes, expected)
    company = read_company(connection, ticker, config, rules, expected, filed)
    if not company.quarters:
        raise NotesError(f"{ticker}: no quarter was calculated; run wi compute")
    statements = [s for section in SECTIONS for s in _spoken(company, section)]
    changes, used = _changes(connection, company)
    statements += _restated(changes, used=used)
    if notes is None:
        statements += _observed(connection, company, config, comparison)
    leads: list[Statement] = []
    problems = check_writing(notes) if notes else []
    for note in notes.notes if notes else ():
        try:
            evidence = check_note(note, cited, company)
        except NotesError as exc:
            problems.append(str(exc))
            continue
        (leads if note.lead else statements).append(
            Statement(
                note.section, note.label, note.text, evidence, ticker, note.confidence, "model"
            )
        )
    if problems:
        raise NotesError("\n".join(problems))
    statements = leads + statements
    latest = company.filings[-1]
    annual = [f for f in company.filings if f["form"].startswith("10-K")]
    sections: list[ReportSection] = []
    for section, title in SECTIONS.items():
        tables: list[ReportTable] = []
        missing: list[str] = [_UNREAD[section]] if notes is None and section in _UNREAD else []
        if section == 1 and (years := _annual(connection, company, config)):
            tables.append(years)
        if section in _TABLES and (quarters := _quarter_table(company, _TABLES[section])).rows:
            tables.append(quarters)
        if section == 2:
            tables += _breakdowns(connection, company, rules, latest)
            if annual and annual[-1] is not latest:
                tables += _breakdowns(connection, company, rules, annual[-1])
            if not rules.companies[ticker].breakdowns:
                split, why = _segments(connection, latest)
                tables += [split] if split else []
                missing += [why] if why else []
        mine = tuple(
            ReportStatement(
                label=s.label,
                text=s.text,
                evidence=s.evidence,
                confidence=s.confidence,
                author=s.author,
            )
            for s in statements
            if s.section == section
        )
        sections.append(
            ReportSection(
                number=section,
                title=title,
                tables=tuple(tables),
                statements=mine,
                missing=" ".join(missing)
                or (
                    None if mine or tables else _EMPTY.get(section, "This section does not apply.")
                ),
            )
        )
    written = WrittenReport(
        ticker=ticker,
        title=f"{company.name} ({ticker}): report based on {len(company.filings)} filings",
        latest=f"The latest is the {filed_as(latest['form'])} for the period ended "
        f"{day(latest['period_of_report'])}, filed on {day(latest['accepted_at'].date())}.",
        warnings=tuple(_warnings(company)),
        sections=tuple(sections),
        documents=tuple(
            ReportDocument(key=key, title=d.title, accession_no=d.accession_no, url=d.url)
            for key, d in (notes.documents.items() if notes else ())
        ),
        filings=tuple(f["accession_no"] for f in company.filings),
    )
    if interpret is not None:
        written = _interpreted(written, interpret(written))
    return CompanyReport(
        _markdown(written, company, notes),
        written,
        _evidence(connection, company, changes),
        company.checks,
    )


def _interpreted(report: WrittenReport, reading: Interpretation) -> WrittenReport:
    """The report with a model's claims at the end of their sections."""
    sections = [
        section.model_copy(
            update={
                "statements": (
                    *section.statements,
                    *(
                        ReportStatement(
                            label=s.label,
                            text=s.text,
                            evidence=s.evidence,
                            confidence=s.confidence,
                            author="model",
                        )
                        for s in reading.statements
                        if s.section == section.number
                    ),
                )
            }
        )
        for section in report.sections
    ]
    notice = ReportWarning(
        title="Simulated model output.",
        text="The added interpretations come from a test double, not from a model.",
    )
    return report.model_copy(
        update={
            "sections": tuple(sections),
            "interpreted_by": reading.model,
            "warnings": (*report.warnings, *((notice,) if reading.simulated else ())),
        }
    )


def _markdown(report: WrittenReport, company: Company, notes: CompanyNotes | None) -> str:
    lines = [f"# {report.title}", "", report.latest, ""]
    for warning in report.warnings:
        lines += [f"> **{warning.title}** {warning.text}", ""]
    lines += [_LABELS, ""]
    for section in report.sections:
        lines += [f"## {section.number}. {section.title}", ""]
        if section.number == 1 and not section.tables:
            lines += ["No annual report is stored.", ""]
        for table in section.tables:
            lines += table.lines()
        for s in section.statements:
            sure = f", {s.confidence} confidence" if s.confidence else ""
            lines.append(f"- [{s.label}{sure}] {s.text} ({', '.join(s.evidence)})")
        if section.missing:
            lines += [*([""] if section.statements else []), section.missing]
        lines.append("")
    lines += _rests_on(company, notes)
    if report.interpreted_by is not None:
        lines += ["", f"Further interpretations by {report.interpreted_by}, under the validator."]
    return "\n".join(lines) + "\n"


_LABELS = (
    "Each statement carries a label. A fact is stated directly in a filing. A calculated "
    "value is derived "
    "from reported figures. An interpretation is a conclusion drawn from the evidence that no "
    "filing states. A hypothesis is a proposition that later evidence may confirm or disprove. "
    "Evidence is given in parentheses: X is a filed fact, C a quarter calculated from two filed "
    "amounts and M a metric, all listed in evidence.md; the others are pages of the documents "
    "listed at the end. A dash indicates that the filings on record do not contain the value."
)


def _warnings(company: Company) -> list[ReportWarning]:
    counts = {
        status: sorted(k for k, s in company.standing.items() if s == status)
        for status in ("validated", "provisional", "contradicted", "awaiting_evidence")
    }
    found: list[ReportWarning] = []
    if counts["contradicted"]:
        text = f"Contradicted: {', '.join(counts['contradicted'])}."
        found.append(ReportWarning(title=f"{_REVIEW}.", text=text))
    if not counts["validated"] and not counts["provisional"]:
        text = "No figure has been compared with a printed statement."
        found.append(ReportWarning(title="Not checked.", text=text))
    return found


_TALLY = {
    "agrees": "agree",
    "last digits": "differ by one or two in the last digit",
    "not stored": "are not stored",
    "DIFFERS": "DIFFER",
}


def _rests_on(company: Company, notes: CompanyNotes | None) -> list[str]:
    lines = ["## Sources and coverage", ""]
    lines += _table(
        ("filing", "form", "period", "facts used", "excluded", "taxonomy"),
        [
            (
                f["accession_no"],
                f["form"],
                f["period_of_report"].isoformat(),
                str(f["fact_count"]),
                str(set_aside(f["pending_checks"])),
                f["taxonomy"] or "none",
            )
            for f in company.filings
        ],
    )
    tally = {
        status: len(list(group))
        for status, group in groupby(sorted(c.status for c in company.checks))
    }
    lines += [
        "Excluded facts have typed dimensions, which are not supported. No figure, "
        "calculation or statement in this report uses them.",
        "",
        "Margins, breakdowns and calculated quarters compared with printed tables: "
        + (", ".join(f"{n} {_TALLY[status]}" for status, n in tally.items()) or "none was read")
        + " (cross-checks.md).",
        "",
    ]
    if notes is not None:
        lines += [
            "Facts taken from the text of the filings, interpretations and hypotheses were "
            f"written by {notes.written_by}.",
            "",
            "Documents:",
            "",
        ]
        for key, d in notes.documents.items():
            source = f"accession {d.accession_no}" if d.accession_no else f"{d.url or d.file}"
            lines.append(f"- {key}: {d.title} ({source})")
        lines.append("")
    lines += ["This report does not provide investment advice."]
    return lines


def set_aside(pending: Sequence[str]) -> int:
    """Facts of a filing that the reader left unread, by its own count."""
    found = [int(m[1]) for p in pending if (m := re.search(r"not supported: (\d+) facts", p))]
    return found[0] if found else 0


def _by_id(item: tuple[tuple[str, str], Cell]) -> tuple[str, int]:
    return item[1].evidence[0], int(item[1].evidence[1:])


def _evidence(connection: Connection, company: Company, changes: Sequence[_Changed]) -> str:
    """Every stored value behind the tables, with where it comes from."""
    ids = {c.evidence for c in company.cells.values()}

    def numbers_of(kind: str) -> list[int]:
        return sorted(int(i[1:]) for i in ids if i[0] == kind)

    calculations = connection.execute(
        text(
            "SELECT i.calculation_id, a.formula, array_agg('X' || i.fact_id ORDER BY i.role) "
            "AS inputs FROM calculation_input i JOIN calculation a ON a.id = i.calculation_id "
            "WHERE a.id = ANY(:ids) GROUP BY 1, 2"
        ),
        {"ids": numbers_of("C")},
    ).all()
    source = {f"C{i}": f"{formula} of {', '.join(inputs)}" for i, formula, inputs in calculations}
    needed = {x for _, _, inputs in calculations for x in inputs}
    metrics = connection.execute(
        text(
            "SELECT metric_value_id, array_agg(DISTINCT coalesce('X' || fact_id, "
            "'C' || calculation_id)) FROM metric_input WHERE metric_value_id = ANY(:ids) "
            "AND coalesce(fact_id, calculation_id) IS NOT NULL GROUP BY 1"
        ),
        {"ids": numbers_of("M")},
    )
    source |= {f"M{i}": f"from {', '.join(sorted(inputs))}" for i, inputs in metrics}
    facts = sorted({*numbers_of("X"), *(int(x[1:]) for x in needed)})
    filed = connection.execute(
        text(
            "SELECT f.id, x.taxonomy || ':' || x.local_name, p.start_date, p.end_date, f.value, "
            "g.accession_no FROM fact f JOIN xbrl_concept x ON x.id = f.concept_id "
            "JOIN fiscal_period p ON p.id = f.period_id JOIN filing g ON g.id = f.filing_id "
            "WHERE f.id = ANY(:ids) ORDER BY f.id"
        ),
        {"ids": facts},
    )
    lines = [f"# Evidence behind the tables on {company.name}", "", "Calculated values:", ""]
    lines += _table(
        ("id", "figure", "quarter", "exact value", "source"),
        [
            (c.evidence, company.names[key], quarter, format(c.value, "f")[:24], source[c.evidence])
            for (key, quarter), c in sorted(company.cells.items(), key=_by_id)
            if c.evidence in source
        ],
    )
    lines += ["Facts as filed:", ""]
    lines += _table(
        ("id", "tag", "period", "value", "filing"),
        [
            (f"X{i}", tag, f"{start} to {end}" if start else f"at {end}", format(v, "f"), accession)
            for i, tag, start, end, v, accession in filed
        ],
    )
    if changes:
        lines += ["Amounts that a later filing states differently:", ""]
        lines += [f"- {c.concept} {c.said} ({', '.join(c.evidence)})" for c in changes]
        lines.append("")
    if apart := sorted(ids - company.printed, key=lambda i: (i[0], int(i[1:]))):
        lines += [f"On no printed statement that was compared: {', '.join(apart)}."]
    return "\n".join(lines) + "\n"
