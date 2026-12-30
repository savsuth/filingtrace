"""Segment growth, from one filing's own dimensional facts.

A report repeats last year's segment figures beside this year's, on this year's basis. Both
sides of a growth rate are therefore read from the same filing, so a reorganisation of the
segments between two years cannot pass for growth. The figures are used only if

* they carry one dimension, the standard segment axis, and nothing else but the standard mark
  of an operating segment;
* the segments are the same in both periods;
* they add up to the consolidated amount of that filing in both periods, within rounding.

Anything else is reported as withheld, with the reason. Nothing is estimated: a fourth
quarter is not derived, so a 10-K gives growth over the full year.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

from weekly_intel.db.concepts import COMPANY_CONCEPTS
from weekly_intel.extract.intervals import Derived
from weekly_intel.publish.format import format_value
from weekly_intel.validate.crosscheck import breakdown

SEGMENT_AXIS = "us-gaap:StatementBusinessSegmentsAxis"
_YEAR = timedelta(days=364)
_SLACK = timedelta(days=8)  # a 53-week year moves the comparative period by a week

_FACTS = f"""
SELECT f.id, x.taxonomy || ':' || x.local_name AS concept, f.unit, f.value, f.value_low,
  f.value_high, p.start_date, p.end_date,
  (SELECT count(*) FROM dimension_set_member d WHERE d.dimension_set_id = f.dimension_set_id) AS n,
  EXISTS (SELECT FROM dimension_set_member d
    JOIN xbrl_concept a ON a.id = d.axis_concept_id
    JOIN xbrl_concept m ON m.id = d.member_concept_id
    WHERE d.dimension_set_id = f.dimension_set_id
    AND a.taxonomy || ':' || a.local_name = 'srt:ConsolidationItemsAxis'
    AND m.taxonomy || ':' || m.local_name = 'us-gaap:OperatingSegmentsMember') AS marked,
  (SELECT min(m.local_name) FROM dimension_set_member d
    JOIN xbrl_concept a ON a.id = d.axis_concept_id
    JOIN xbrl_concept m ON m.id = d.member_concept_id
    WHERE d.dimension_set_id = f.dimension_set_id
    AND a.taxonomy || ':' || a.local_name = :axis) AS member
FROM fact f JOIN fact_extraction e ON e.id = f.extraction_id AND e.status = 'succeeded'
  AND e.ended_change_set_id IS NULL
JOIN fiscal_period p ON p.id = f.period_id JOIN xbrl_concept x ON x.id = f.concept_id
WHERE e.filing_id = :filing AND p.start_date IS NOT NULL
  AND f.concept_id IN (SELECT x.concept_id FROM {COMPANY_CONCEPTS} x
    WHERE x.company_id = f.company_id AND x.key = 'revenue')
"""  # noqa: S608 - fixed text


@dataclass(frozen=True)
class _Amount:
    fact_id: int
    value: Decimal
    low: Decimal
    high: Decimal


def segment_growth(connection: Connection, filing_id: int) -> dict[str, Any] | None:
    """Revenue growth of each segment over a year, or why it is withheld. None if the filing
    reports no revenue by segment."""
    rows = [
        dict(r)
        for r in connection.execute(
            text(_FACTS), {"filing": filing_id, "axis": SEGMENT_AXIS}
        ).mappings()
    ]
    segments = [r for r in rows if is_segment(r)]
    if not segments:
        return None
    end = max(r["end_date"] for r in segments)
    # The shortest period that ends the report: the quarter of a 10-Q, the year of a 10-K.
    start = max(r["start_date"] for r in segments if r["end_date"] == end)
    result: dict[str, Any] = {
        "filing": f"F{filing_id}",
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "segments": [],
        "withheld": None,
    }
    earlier = _earlier(segments, start, end)
    if earlier is None:
        return {**result, "withheld": "the report shows no segment figures for a year earlier"}
    if abs((end - start) - (earlier[1] - earlier[0])) >= timedelta(days=7):
        return {**result, "withheld": "one of the two periods is a week longer than the other"}
    concepts = {(r["concept"], r["unit"]) for r in segments if r["end_date"] == end}
    if len(concepts) != 1:
        return {**result, "withheld": "segment revenue is reported under more than one tag"}
    concept = concepts.pop()
    now, total_now = _side(rows, concept, (start, end))
    before, total_before = _side(rows, concept, earlier)
    if set(now) != set(before):
        changed = ", ".join(sorted(set(now) ^ set(before)))
        return {**result, "withheld": f"the segments differ between the two years ({changed})"}
    for parts, total, when in ((now, total_now, "this"), (before, total_before, "last")):
        problem = _add_up(parts, total)
        if problem:
            return {**result, "withheld": f"{when} year's reported segments {problem}"}
    result["segments"] = sorted(
        (_growth(name, now[name], before[name]) for name in now),
        key=lambda s: (-Decimal(s["revenue"]), s["segment"]),
    )
    _add_profit(connection, filing_id, (start, end), result["segments"])
    return result


def _add_profit(
    connection: Connection,
    filing_id: int,
    period: tuple[date, date],
    segments: list[dict[str, Any]],
) -> None:
    """Each segment's operating income over the same period, where the report tags it so.

    A company measures its segments' profit its own way and leaves corporate costs outside
    them, so a segment's margin is not the company's operating margin.
    """
    profits = {
        member.split(":", 1)[1].removesuffix("Member"): stored
        for (axis, member, span), stored in breakdown(
            connection, filing_id, "operating_income"
        ).items()
        if axis == SEGMENT_AXIS and span == period
    }
    for segment in segments:
        profit = profits.get(segment["segment"])
        revenue = Decimal(segment["revenue"])
        segment["shown_operating_income"] = format_value(profit[0], "USD") if profit else None
        segment["shown_margin"] = (
            format_value(profit[0] / revenue, "ratio") if profit and revenue > 0 else None
        )
        if profit:
            segment["evidence"].append(profit[1])


def is_segment(row: Mapping[str, Any]) -> bool:
    return row["member"] is not None and row["n"] == (2 if row["marked"] else 1)


def _earlier(segments: list[dict[str, Any]], start: date, end: date) -> tuple[date, date] | None:
    found = {
        (r["start_date"], r["end_date"])
        for r in segments
        if abs((end - r["end_date"]) - _YEAR) <= _SLACK
        and abs((start - r["start_date"]) - _YEAR) <= _SLACK
    }
    return found.pop() if len(found) == 1 else None


def _side(
    rows: list[dict[str, Any]], concept: tuple[str, str], period: tuple[date, date]
) -> tuple[dict[str, _Amount], _Amount | None]:
    parts: dict[str, _Amount] = {}
    total = None
    for r in rows:
        if (r["concept"], r["unit"]) != concept or (r["start_date"], r["end_date"]) != period:
            continue
        amount = _Amount(int(r["id"]), r["value"], r["value_low"], r["value_high"])
        if r["n"] == 0:
            total = amount
        elif is_segment(r):
            parts[r["member"]] = amount
    return parts, total


def _add_up(parts: Mapping[str, _Amount], total: _Amount | None) -> str | None:
    if total is None:
        return "cannot be verified, because no consolidated amount is available"
    low, high = sum(p.low for p in parts.values()), sum(p.high for p in parts.values())
    if low <= total.high and total.low <= high:
        return None
    whole = sum((p.value for p in parts.values()), Decimal())
    return (
        f"total {format_value(whole, 'USD')}, which does not match reported revenue of "
        f"{format_value(total.value, 'USD')}"
    )


def spaced(name: str) -> str:
    """``ComputeAndNetworking`` as words. The tag is the only name a filing's data gives."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return re.sub(r"\bAnd\b", "and", words)


def _growth(name: str, now: _Amount, before: _Amount) -> dict[str, Any]:
    growth = None
    if before.low > 0 and now.low >= 0:
        growth = Derived(
            now.value / before.value - 1, now.low / before.high - 1, now.high / before.low - 1
        )
    return {
        "segment": name.removesuffix("Member"),
        "name": spaced(name.removesuffix("Member").removesuffix("Segment")),
        "revenue": format(now.value, "f"),
        "shown_revenue": format_value(now.value, "USD"),
        "growth": format(growth.value, "f") if growth else None,
        "growth_low": format(growth.low, "f") if growth else None,
        "growth_high": format(growth.high, "f") if growth else None,
        "shown_growth": format_value(growth.value, "ratio") if growth else None,
        "evidence": [f"X{now.fact_id}", f"X{before.fact_id}"],
    }
