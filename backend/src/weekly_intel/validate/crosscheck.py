"""Margins, breakdowns and calculated quarters against the tables a filing prints.

The primary statements (``printed.py``) print neither a margin nor a fourth quarter, and revenue
by segment stands in the notes. A report prints all of them elsewhere: its tables of items as a
percentage of revenue, of the last three quarters, and of revenue by segment, market and
region. This module reads every table whose heading states its periods, takes the rows whose
wording ``validation.yaml`` knows, and holds them against what is stored.

A table that cannot be read without a guess is left out, so a figure without a line here was
not checked; it was not found right.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

from weekly_intel.db.concepts import COMPANY_CONCEPTS
from weekly_intel.validate.config import ValidationRules
from weekly_intel.validate.evidence import text_row
from weekly_intel.validate.printed import (
    DATE,
    LENGTH,
    SCALES,
    Column,
    PrintedError,
    columns_of,
    date_of,
    months_of,
    span_of,
)
from weekly_intel.validate.template import Span

SEGMENTS = "us-gaap:StatementBusinessSegmentsAxis"
CONSOLIDATION = "srt:ConsolidationItemsAxis"
OPERATING_SEGMENTS = "us-gaap:OperatingSegmentsMember"
# A figure as a share of revenue, where a table states one, and the metric it is.
MARGINS = {
    "gross_profit": "gross_margin",
    "operating_income": "operating_margin",
    "net_income": "net_margin",
    "research_and_development": "rnd_intensity",
}
_SCALE = re.compile(r"\bin (thousands|millions|billions)\b", re.IGNORECASE)
# What a heading holds beside its dates and period lengths.
_NOISE = re.compile(r"Quarter-over-Quarter|Year-over-Year|Change|[$%:()]|\s", re.IGNORECASE)


_REVENUE = ("revenue", "revenues", "total revenue", "total revenues", "net revenue")
_FOOTNOTE = re.compile(r"(\s*\(\d\))+$")


@dataclass(frozen=True)
class TableRow:
    label: str
    cells: tuple[str, ...]
    columns: tuple[Column, ...]
    scale: int | None
    page: int
    table: int


@dataclass(frozen=True)
class CrossCheck:
    accession_no: str
    name: str
    span: Span
    printed: str
    reported: Decimal
    stored: Decimal | None
    unit: str
    page: int
    evidence: str | None  # the stored value's id, as a report cites it

    @property
    def status(self) -> str:
        if self.stored is None:
            return "not stored"
        places = len(self.printed.strip("()").partition(".")[2])
        one = Decimal(1).scaleb(-places) * {"ratio": Decimal("0.01"), "USD": 1_000_000}.get(
            self.unit, 1
        )
        off = abs(self.stored - self.reported)
        if off <= one / 2:
            return "agrees"
        # A column of percentages may be made to add up: the operating margin is then the
        # rounded gross margin less the rounded expenses, one or two last digits off.
        return "last digits" if self.unit == "ratio" and off < 2 * one else "DIFFERS"


def table_rows(printed: str) -> Iterator[TableRow]:
    """The rows of every table headed by period lengths and dates."""
    table = 0
    for number, page in enumerate(printed.split("\f"), start=1):
        months: list[int] = []
        columns: tuple[Column, ...] = ()
        exact = True
        scale: int | None = None
        for line in page.splitlines():
            if not line.strip():
                continue
            if (stated := _SCALE.search(line)) is not None and len(line.split()) < 12:
                scale = SCALES[stated[1].lower()]
                continue
            dates = DATE.findall(line)
            lengths = months_of(line)
            if (dates or lengths) and not _NOISE.sub("", LENGTH.sub("", DATE.sub("", line))):
                if lengths:
                    months, columns, table = lengths, (), table + 1
                    if not dates:
                        scale = None
                else:  # dates alone after another heading's dates: balances, not periods
                    columns = ()
                if dates and months:
                    # A column between the dates would shift the amounts of every row.
                    between = "change" in line[: line.rfind(dates[-1])].casefold()
                    exact = "change" not in line.casefold()
                    try:
                        found = columns_of([date_of(d) for d in dates], months)
                        columns = () if between else found
                    except PrintedError:
                        columns = ()
                    months = []
                continue
            row = text_row(line)
            if row is None or not columns:
                continue
            label, *cells = row
            label = _FOOTNOTE.sub("", label)
            if len(columns) == 1 and len(cells) > 1:  # one period, a column for each segment
                yield TableRow(label, tuple(cells), columns, scale, number, table)
            elif len(cells) == len(columns) or (not exact and len(cells) > len(columns)):
                yield TableRow(label, tuple(cells[: len(columns)]), columns, scale, number, table)


# --- What is stored ----------------------------------------------------------------------------

QUARTERS = """
SELECT k.key AS name, p.fiscal_year, p.fiscal_quarter, p.start_date, p.end_date,
  coalesce(f.value, a.value) AS value,
  CASE WHEN f.id IS NOT NULL THEN 'X' || f.id ELSE 'C' || a.id END AS evidence
FROM coverage_current c JOIN canonical_concept k ON k.id = c.canonical_concept_id
JOIN fiscal_period p ON p.id = c.period_id LEFT JOIN fact f ON f.id = c.fact_id
LEFT JOIN calculation a ON a.id = c.calculation_id
WHERE c.company_id = :c AND c.state = 'present' AND c.ended_change_set_id IS NULL
"""
METRICS = """
SELECT m.metric_key AS name, p.fiscal_year, p.fiscal_quarter, p.start_date, p.end_date, m.value,
  'M' || m.id AS evidence
FROM metric_value m JOIN fiscal_period p ON p.id = m.period_id
WHERE m.company_id = :c AND m.ended_change_set_id IS NULL AND m.value IS NOT NULL
"""
_FACTS = f"""
SELECT x.key AS name, f.id, f.value, p.start_date, p.end_date,
  coalesce((SELECT array_agg(ARRAY[a.taxonomy || ':' || a.local_name,
      m.taxonomy || ':' || m.local_name] ORDER BY a.local_name)
    FROM dimension_set_member d JOIN xbrl_concept a ON a.id = d.axis_concept_id
    JOIN xbrl_concept m ON m.id = d.member_concept_id
    WHERE d.dimension_set_id = f.dimension_set_id), '{{}}') AS members
FROM fact f JOIN fact_extraction e ON e.id = f.extraction_id AND e.status = 'succeeded'
  AND e.ended_change_set_id IS NULL
JOIN fiscal_period p ON p.id = f.period_id
JOIN {COMPANY_CONCEPTS} x ON x.concept_id = f.concept_id AND x.company_id = f.company_id
WHERE f.filing_id = :filing AND p.start_date IS NOT NULL ORDER BY x.priority DESC, f.id
"""  # noqa: S608 - fixed text
Stored = tuple[Decimal, str]  # a value and its evidence id


def _member(row: Mapping[Any, Any]) -> tuple[str, str] | None:
    """The one axis and member of a fact; an operating segment is also marked as one."""
    pairs = [tuple(p) for p in row["members"] if tuple(p) != (CONSOLIDATION, OPERATING_SEGMENTS)]
    return (pairs[0][0], pairs[0][1]) if len(pairs) == 1 else None


def breakdown(
    connection: Connection, filing_id: int, figure: str
) -> dict[tuple[str, str, Span], Stored]:
    """One filing's amounts of a figure by axis, member and period."""
    rows = connection.execute(text(_FACTS), {"filing": filing_id}).mappings()
    return {
        (*member, (r["start_date"], r["end_date"])): (r["value"], f"X{r['id']}")
        for r in rows
        if r["name"] == figure and (member := _member(r)) is not None
    }


def cross_check(
    connection: Connection,
    company_id: int,
    ticker: str,
    accession: str,
    printed: str,
    rules: ValidationRules,
) -> list[CrossCheck]:
    """Every readable cell of the filing's tables whose row the rules know."""
    filing_id = connection.execute(
        text("SELECT id FROM filing WHERE accession_no = :a"), {"a": accession}
    ).scalar_one()
    stored: dict[tuple[str, Span], Stored] = {}
    for r in connection.execute(text(_FACTS), {"filing": filing_id}).mappings():
        if not r["members"]:
            stored[r["name"], (r["start_date"], r["end_date"])] = (r["value"], f"X{r['id']}")
    for sql in (QUARTERS, METRICS):
        for r in connection.execute(text(sql), {"c": company_id}).mappings():
            key = (r["name"], (r["start_date"], r["end_date"]))
            stored[key] = (r["value"], r["evidence"])
    spans = {span for _, span in stored}
    figures = {
        " ".join(label.split()).casefold(): f.key for f in rules.figures for label in f.labels
    }
    breakdowns = rules.companies[ticker].breakdowns
    members = {
        label.casefold(): (axis, member)
        for axis, names in breakdowns.items()
        if axis != SEGMENTS
        for member, label in names.items()
    }
    parts = {
        figure: breakdown(connection, filing_id, figure)
        for figure in ("revenue", "operating_income")
    }
    checks: list[CrossCheck] = []
    shares = False  # whether the table is in percent of revenue

    def add(name: str, span: Span, cell: str, unit: str, found: Stored | None, page: int) -> None:
        amount = Decimal(cell.strip("()").replace(",", "").replace("\u2014", "0"))
        if cell.startswith("("):
            amount = -amount
        factor = {"ratio": Decimal("0.01"), "USD": Decimal(1_000_000)}.get(unit, Decimal(1))
        checks.append(
            CrossCheck(
                accession,
                name,
                span,
                cell,
                amount * factor,
                found[0] if found else None,
                unit,
                page,
                found[1] if found else None,
            )
        )

    rows = list(table_rows(printed))
    # The same words head rows of other tables (stock compensation, deferred taxes, other
    # income). Only a table with a row for revenue says what part of revenue a row is.
    about_revenue = {r.table for r in rows if r.label.casefold() in _REVENUE}
    for row in rows:
        if row.table not in about_revenue:
            continue
        label = row.label.casefold()
        figure = figures.get(label)
        if figure == "revenue":
            shares = set(row.cells) == {"100.0"}
        in_millions = row.scale == 1_000_000
        if len(row.cells) != len(row.columns):
            span = span_of(row.columns[0], spans)
            names = breakdowns.get(SEGMENTS, {})
            if span and in_millions and figure in parts and len(row.cells) == len(names) + 1:
                for (member, name), cell in zip(names.items(), row.cells, strict=False):
                    found = parts[figure].get((SEGMENTS, member, span))
                    add(f"{figure} of {name}", span, cell, "USD", found, row.page)
            continue
        for column, cell in zip(row.columns, row.cells, strict=True):
            span = span_of(column, spans)
            if span is None:
                continue
            if label == "gross margin" and "." in cell:  # in dollars it is the gross profit
                add(
                    "gross_margin",
                    span,
                    cell,
                    "ratio",
                    stored.get(("gross_margin", span)),
                    row.page,
                )
            elif shares and figure in MARGINS:
                metric = MARGINS[figure]
                found = stored.get((metric, span)) or _share(stored, figure, span)
                add(metric, span, cell, "ratio", found, row.page)
            elif shares:
                continue
            elif figure == "eps_diluted":
                add(figure, span, cell, "USD/share", stored.get((figure, span)), row.page)
            elif figure is not None and in_millions and figure != "diluted_shares":
                add(figure, span, cell, "USD", stored.get((figure, span)), row.page)
            elif label in members and in_millions:
                found = parts["revenue"].get((*members[label], span))
                add(f"revenue of {row.label}", span, cell, "USD", found, row.page)
    return checks


def _share(stored: Mapping[tuple[str, Span], Stored], figure: str, span: Span) -> Stored | None:
    """A share of revenue over a period that no metric covers: a year, or the year to date."""
    part, whole = stored.get((figure, span)), stored.get(("revenue", span))
    if part is None or whole is None or whole[0] <= 0:
        return None
    return part[0] / whole[0], part[1]


def render_cross_checks(checks: Sequence[CrossCheck]) -> str:
    lines = [
        "# Margins, breakdowns and calculated quarters beside the printed tables",
        "",
        "Read by a program from the text of each filing's PDF. The difference is the stored value "
        "less the printed one; a stored value agrees when it rounds to the printed digits.",
        "",
        "Last digits: a percentage one or two last digits off, because the printed column was "
        "rounded so that it adds up. Not stored: printed, and not tagged in a report that was "
        "read. DIFFERS: needs a person.",
        "",
        "| filing | figure | period | stored | printed | difference | status | page | evidence |",
        "|---|---|---|---|---|---|---|---|---|",
    ]

    def show(value: Decimal | None, unit: str) -> str:
        if value is None:
            return "none"
        return f"{value * 100:.4f}%" if unit == "ratio" else f"{value:,.2f}".removesuffix(".00")

    for c in checks:
        difference = None if c.stored is None else c.stored - c.reported
        lines.append(
            f"| {c.accession_no} | {c.name.replace('_', ' ')} | {c.span[0]} to {c.span[1]} | "
            f"{show(c.stored, c.unit)} | {show(c.reported, c.unit)} | {show(difference, c.unit)} "
            f"| {c.status} | {c.page} | {c.evidence or ''} |"
        )
    return "\n".join(lines) + "\n"
