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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from itertools import groupby
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import Connection, text

from weekly_intel.analyze.config import MetricsConfig
from weekly_intel.db.vintage import restatements
from weekly_intel.publish.claims import Statement
from weekly_intel.publish.format import format_change, format_value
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
        "total_debt",
        "stockholders_equity",
        "receivables_growth_gap_yoy",
        "inventory_growth_gap_yoy",
    ),
}
# What the calculated statements of each section are about.
_SPOKEN = {
    2: ("revenue",),
    3: ("gross_margin", "operating_margin", "net_margin", "rnd_intensity"),
    4: ("operating_cash_flow", "capital_expenditure", "free_cash_flow"),
    5: ("receivables", "inventory", "total_debt"),
}
_ANNUAL = (
    "revenue",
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
        if self.unit == "USD/share":
            return f"${self.value:.2f}"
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
    units |= {m.key: m.unit for m in config.metrics}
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


def check_note(note: Note, pages: Mapping[str, str], company: Company) -> tuple[str, ...]:
    """The evidence ids and places of a note. Raises unless its sources bear out its numbers."""
    problem = f"section {note.section}, {note.text[:60]!r}"
    allowed: set[str] = set()
    words: set[str] = set()
    evidence: list[str] = []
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
    for named in note.figures:
        key, _, quarter = named.partition(" ")
        cell = company.cells.get((key, quarter))
        if cell is None or company.usable(key) is not None:
            raise NotesError(f"{problem}: {named!r} is not a usable stored figure")
        allowed |= _numbers(cell.shown) | _numbers(quarter)
        evidence.append(cell.evidence)
    if invented := sorted(_numbers(note.text) - allowed):
        raise NotesError(f"{problem}: its sources do not show {', '.join(invented)}")
    if unknown := {w.casefold() for w in NUMBER_WORDS.findall(note.text)} - words:
        raise NotesError(f"{problem}: its sources do not say {', '.join(sorted(unknown))}")
    if note.label != "fact":
        for pattern, what in ((CERTAIN, "as certain"), (ADVICE, "as investment advice")):
            if match := pattern.search(note.text):
                raise NotesError(f"{problem}: it reads {what} ({match.group()!r})")
    return tuple(evidence)


# --- What code writes --------------------------------------------------------------------------


def _day(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    return [
        "| " + " | ".join(header) + " |",
        "|---" + "|---:" * (len(header) - 1) + "|",
        *("| " + " | ".join(row) + " |" for row in rows),
        "",
    ]


def _shown(company: Company, key: str, quarter: str) -> str:
    cell = company.cells.get((key, quarter))
    if cell is None:
        return "n/a"
    if company.usable(key) is not None:
        return _REVIEW
    return cell.shown + ("" if cell.evidence in company.printed else " (unchecked)")


def _quarter_table(company: Company, keys: Sequence[str]) -> list[str]:
    known = [k for k in keys if any((k, q) in company.cells for q in company.quarters)]
    return _table(
        ("", *company.quarters),
        [(company.names[k], *(_shown(company, k, q) for q in company.quarters)) for k in known],
    )


def _spoken(company: Company, section: int) -> list[Statement]:
    """How the latest quarter compares with the one before and the one a year earlier."""
    found: list[Statement] = []
    latest = company.quarters[-1]
    for key in _SPOKEN.get(section, ()):
        now = company.cells.get((key, latest))
        if now is None or company.usable(key) is not None:
            continue
        sides: list[str] = []
        evidence = [now.evidence]
        for back, when in ((2, "the quarter before"), (5, "a year earlier")):
            if len(company.quarters) < back:
                continue
            before = company.cells.get((key, company.quarters[-back]))
            if before is None:
                sides.append(f"no figure is stored for {when}")
                continue
            evidence.append(before.evidence)
            change = now.value - before.value
            if now.unit == "ratio":
                size = format_change(change, "ratio")
            elif before.value > 0 and now.value >= 0:
                size = format_value(abs(change) / before.value, "ratio")
            else:
                size = format_change(change, now.unit)
            word = "above" if change > 0 else "below"
            sides.append(
                f"{size} {word} {when} ({before.shown})" if change else f"unchanged from {when}"
            )
        found.append(
            Statement(
                section,
                "calculated",
                f"{company.names[key]} was {now.shown} in {latest}: {'; '.join(sides)}.",
                tuple(evidence),
            )
        )
    return found


def _breakdowns(
    connection: Connection, company: Company, rules: ValidationRules, filing: Mapping[str, Any]
) -> list[str]:
    """The filing's own split of revenue, this period beside a year earlier. An amount that no
    printed table confirmed is not shown."""
    amounts = breakdown(connection, filing["id"], "revenue")
    agreed = {
        (c.name, c.span)
        for c in company.checks
        if c.accession_no == filing["accession_no"] and c.status == "agrees"
    }
    end = filing["period_of_report"]
    lines: list[str] = []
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
        rows: list[tuple[str, ...]] = []
        for member, label in members.items():
            sides: list[str] = []
            values: list[Decimal] = []
            ids: list[str] = []
            for span in (now, before):
                amount = amounts.get((axis, member, span)) if span else None
                if amount is None:
                    sides.append("n/a")
                elif (f"revenue of {label}", span) not in agreed:
                    sides.append(_REVIEW)
                else:
                    sides.append(format_value(amount[0], "USD"))
                    values.append(amount[0])
                    ids.append(amount[1])
            if sides == ["n/a", "n/a"]:
                continue
            growth = (
                format_value(values[0] / values[1] - 1, "ratio")
                if len(values) == 2 and values[1] > 0
                else "n/a"
            )
            rows.append((label, *sides, growth, " ".join(ids)))
        title = axis.partition(":")[2].removesuffix("Axis")
        words = {
            "StatementBusinessSegments": "Revenue by segment",
            "ProductOrService": "Revenue by market",
            "StatementGeographical": "Revenue by customer headquarters",
        }.get(title, title)
        year = f"{before[0]} to {before[1]}" if before else "a year earlier"
        lines += [f"{words}, from the {filing['form']} for {_day(end)}:", ""]
        lines += _table((f"{now[0]} to {now[1]}", "now", year, "growth", "evidence"), rows)
    return lines


_YEARS = """
SELECT k.key, f.id, f.value, p.start_date, p.end_date FROM fact f
JOIN fact_extraction e ON e.id = f.extraction_id AND e.status = 'succeeded'
  AND e.ended_change_set_id IS NULL
JOIN fiscal_period p ON p.id = f.period_id JOIN concept_map x ON x.concept_id = f.concept_id
JOIN canonical_concept k ON k.id = x.canonical_concept_id
WHERE f.filing_id = :filing AND f.dimension_set_id = 0
  AND p.end_date - p.start_date BETWEEN 350 AND 380 ORDER BY p.end_date
"""


def _annual(connection: Connection, company: Company, config: MetricsConfig) -> list[str]:
    """The fiscal years of the latest annual report, all on that report's basis."""
    annual = [f for f in company.filings if f["form"].startswith("10-K")]
    if not annual:
        return ["No annual report is stored.", ""]
    units = {c.key: c.unit_kind for c in config.canonical_concepts}
    values: dict[tuple[str, date], tuple[Decimal, int]] = {}
    for r in connection.execute(text(_YEARS), {"filing": annual[-1]["id"]}).mappings():
        values[r["key"], r["end_date"]] = (r["value"], r["id"])
    years = sorted({end for _, end in values})
    rows: list[tuple[str, ...]] = []
    for key in _ANNUAL:
        cells: list[str] = []
        for year in years:
            found = values.get((key, year))
            unit = "USD/share" if units[key] == "per_share" else "USD"
            cells.append(
                "n/a"
                if found is None
                else _REVIEW
                if company.usable(key)
                else Cell(found[0], unit, "").shown
            )
        ids = " ".join(f"X{values[key, y][1]}" for y in years if (key, y) in values)
        rows.append((company.names[key], *cells, ids))
    free: list[str] = []
    for year in years:
        flow = values.get(("operating_cash_flow", year))
        spent = values.get(("capital_expenditure", year))
        free.append(format_value(flow[0] - spent[0], "USD") if flow and spent else "n/a")
    rows.append(("Free cash flow (calculated: the two rows above)", *free, ""))
    return [
        f"Fiscal years, from the {annual[-1]['form']} for {_day(annual[-1]['period_of_report'])}:",
        "",
        *_table(("year ended", *(y.isoformat() for y in years), "evidence"), rows),
    ]


def _restated(connection: Connection, company: Company) -> list[Statement]:
    filing = {f["id"]: f for f in company.filings}
    found: list[Statement] = []
    everything = (datetime(1990, 1, 1, tzinfo=UTC), datetime(2200, 1, 1, tzinfo=UTC))
    touched: list[int] = []
    for r in sorted(
        restatements(connection, company.id, *everything),
        key=lambda r: (r.concept_id, r.period_id, r.after.fact_id),
    ):
        touched.append(r.concept_id)
        concept, start, end = connection.execute(
            text(
                "SELECT x.local_name, p.start_date, p.end_date FROM xbrl_concept x, "
                "fiscal_period p WHERE x.id = :x AND p.id = :p"
            ),
            {"x": r.concept_id, "p": r.period_id},
        ).one()
        old, new = filing[r.before.filing_id], filing[r.after.filing_id]
        words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", concept)
        found.append(
            Statement(
                9,
                "fact",
                f"{words}, {f'{start} to {end}' if start else f'at {end}'}: "
                f"{r.before.value / 1_000_000:,.0f} million in the {old['form']} for "
                f"{old['period_of_report']}, {r.after.value / 1_000_000:,.0f} million in the "
                f"{new['form']} for {new['period_of_report']}.",
                (f"X{r.before.fact_id}", f"X{r.after.fact_id}"),
            )
        )
    used = connection.execute(
        text("SELECT count(*) FROM concept_map WHERE concept_id = ANY(:ids)"), {"ids": touched}
    ).scalar_one()
    if found and not used:
        found.append(
            Statement(
                9,
                "calculated",
                "No tag behind the tables of this report is among these: wherever a later filing "
                "repeats such an amount, it is the same. Only company totals are compared, not "
                "breakdowns or amounts in the notes.",
                tuple(e for s in found for e in s.evidence),
            )
        )
    return found


# --- The report --------------------------------------------------------------------------------


@dataclass(frozen=True)
class CompanyReport:
    markdown: str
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
) -> CompanyReport:
    """The same database, notes and pages give the same bytes."""
    if ticker not in rules.companies:
        raise NotesError(f"{ticker} is not in validation.yaml")
    filed, cited = read_pages(root, notes, expected)
    company = read_company(connection, ticker, config, rules, expected, filed)
    if not company.quarters:
        raise NotesError(f"{ticker}: no quarter was calculated; run wi compute")
    statements = [s for section in SECTIONS for s in _spoken(company, section)]
    statements += _restated(connection, company)
    problems: list[str] = []
    for note in notes.notes if notes else ():
        try:
            evidence = check_note(note, cited, company)
        except NotesError as exc:
            problems.append(str(exc))
            continue
        statements.append(
            Statement(
                note.section, note.label, note.text, evidence, ticker, note.confidence, "model"
            )
        )
    if problems:
        raise NotesError("\n".join(problems))
    latest = company.filings[-1]
    annual = [f for f in company.filings if f["form"].startswith("10-K")]
    lines = [
        f"# {company.name} ({ticker}): what {len(company.filings)} filings show",
        "",
        f"Latest report: {latest['form']} for the period ended "
        f"{_day(latest['period_of_report'])}, accepted {_day(latest['accepted_at'].date())}.",
        "",
        *_warnings(company, notes),
    ]
    for section, title in SECTIONS.items():
        lines += [f"## {section}. {title}", ""]
        if section == 1:
            lines += _annual(connection, company, config)
        if section in _TABLES:
            lines += _quarter_table(company, _TABLES[section])
        if section == 2:
            lines += _breakdowns(connection, company, rules, latest)
            if annual and annual[-1] is not latest:
                lines += _breakdowns(connection, company, rules, annual[-1])
        mine = [s for s in statements if s.section == section]
        for s in mine:
            sure = f", {s.confidence} confidence" if s.confidence else ""
            lines.append(f"- [{s.label}{sure}] {s.text} ({', '.join(s.evidence)})")
        if not mine and section not in _TABLES:
            lines.append("Nothing was written for this section.")
        lines.append("")
    lines += _rests_on(company, notes)
    return CompanyReport("\n".join(lines) + "\n", _evidence(connection, company), company.checks)


def _warnings(company: Company, notes: CompanyNotes | None) -> list[str]:
    counts = {
        status: sorted(k for k, s in company.standing.items() if s == status)
        for status in ("validated", "provisional", "contradicted", "awaiting_evidence")
    }
    lines: list[str] = []
    if counts["contradicted"]:
        lines += [f"> **{_REVIEW}.** Contradicted: {', '.join(counts['contradicted'])}.", ""]
    if not counts["validated"] and not counts["provisional"]:
        lines += [
            "> **Not checked.** No figure was held against a printed statement (wi validate).",
            "",
        ]
    elif not counts["validated"]:
        lines += [
            f"> **Checked by a program, not yet by a person.** {len(counts['provisional'])} "
            "figures were held against the statements printed in the filings' PDFs and agree. "
            "None is validated: that takes two people. A value marked (unchecked) is not on a "
            "printed statement that was read.",
            "",
        ]
    if notes is not None:
        lines += [
            f"> **The notes** (facts read from the filings' text, interpretations, hypotheses) "
            f"were written by {notes.written_by}. A program checked that their numbers and the "
            "words they rest on are on the cited pages. It cannot check how they were read.",
            "",
        ]
    lines += [
        "Labels: a fact is stated by a filing; a calculated value is computed by code from filed "
        "values; an interpretation is a reading no filing states; a hypothesis can turn out "
        "wrong and says what would show it. Evidence: X is a filed fact, C a quarter calculated "
        "from two filed amounts, M a metric (all listed in evidence.md); others are pages of "
        "the documents at the end. n/a: not in the filings that were read.",
        "",
    ]
    return lines


def _rests_on(company: Company, notes: CompanyNotes | None) -> list[str]:
    lines = ["## What this rests on", ""]
    lines += _table(
        ("filing", "form", "period", "facts used", "set aside", "taxonomy"),
        [
            (
                f["accession_no"],
                f["form"],
                f["period_of_report"].isoformat(),
                str(f["fact_count"]),
                _aside(f["pending_checks"]),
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
        "Facts set aside have typed dimensions, which the program does not read. They are in "
        "no figure, calculation or statement here.",
        "",
        "Margins, breakdowns and calculated quarters beside printed tables: "
        + (", ".join(f"{n} {status}" for status, n in tally.items()) or "none was read")
        + " (cross-checks.md).",
        "",
    ]
    if notes is not None:
        lines += ["Documents:", ""]
        for key, d in notes.documents.items():
            source = f"accession {d.accession_no}" if d.accession_no else f"{d.url or d.file}"
            lines.append(f"- {key}: {d.title} ({source})")
        lines.append("")
    lines += ["Not investment advice."]
    return lines


def _aside(pending: Sequence[str]) -> str:
    found = [m[1] for p in pending if (m := re.search(r"not supported: (\d+) facts", p))]
    return found[0] if found else "0"


def _by_id(item: tuple[tuple[str, str], Cell]) -> tuple[str, int]:
    return item[1].evidence[0], int(item[1].evidence[1:])


def _evidence(connection: Connection, company: Company) -> str:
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
    return "\n".join(lines) + "\n"
