"""The core companies beside each other: levels, shared and opposite moves, and tensions.

Everything is read from stored values and decided by ``config/comparison.yaml`` and the signal
rules of ``config/metrics.yaml``. Three things never happen here: a company without a value is
never left out silently, a figure that means something else is never ranked with the others,
and one company's move is never called a development of the industry.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Connection, text

from weekly_intel.analyze.comparison import ComparisonConfig, Tension, Theme
from weekly_intel.analyze.config import Metric, MetricsConfig, SignalRule
from weekly_intel.extract.taxonomies import extension_id
from weekly_intel.publish.format import count_of, format_value, joined
from weekly_intel.publish.segments import segment_growth
from weekly_intel.publish.trends import (
    MIN_OBSERVED,
    Quarter,
    Series,
    calendar_quarter,
    movement,
    quarter_label,
)
from weekly_intel.validate.crosscheck import QUARTERS, breakdown

Use = Literal["comparable", "limited", "excluded", "not_applicable", "missing"]
Verdict = Literal["shared", "mixed", "opposite", "single", "too_few", "unknown", "unmeasured"]
_UNIT = {"monetary": "USD", "per_share": "USD/share", "shares": "shares"}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Side(_Model):
    evidence: str
    quarter: str
    shown: str


class Move(_Model):
    ticker: str
    metric_key: str
    name: str
    moved: Literal["up", "down", "flat"]
    direction: Literal["rose", "fell", "did not move"]
    tone: Literal["positive", "negative", "neutral"]
    shown_change: str
    against: Literal["previous_quarter", "year_ago", "zero"]
    materiality: str
    now: Side
    before: Side | None


class Cell(_Model):
    ticker: str
    use: Use
    why: str | None
    quarter: str | None = None
    value: str | None = None
    shown: str | None = None
    evidence: str | None = None


class TableRow(_Model):
    key: str
    name: str
    unit: str
    cells: tuple[Cell, ...]
    highest: str | None
    """The highest of at least two values that may be ranked."""
    shown_median: str | None


class ComparedSection(_Model):
    title: str
    rows: tuple[TableRow, ...]


class Divergence(_Model):
    metric_key: str
    name: str
    text: str
    up: tuple[Move, ...]
    down: tuple[Move, ...]


class Finding(_Model):
    metric_key: str
    name: str
    verdict: Verdict
    text: str
    moves: tuple[Move, ...]
    without_value: tuple[str, ...]


class Concentration(_Model):
    ticker: str
    quarter_end: date
    text: str
    customers: int
    largest: str
    largest_before: str | None
    rising: bool | None
    evidence: tuple[str, ...]


class Development(_Model):
    key: str
    name: str
    verdict: Verdict
    findings: tuple[Finding, ...]
    concentration: tuple[Concentration, ...]
    limit: str | None


class TensionFound(_Model):
    key: str
    ticker: str
    text: str
    moves: tuple[Move, ...]


class BusinessLineResult(_Model):
    name: str
    period_start: date
    period_end: date
    shown_revenue: str
    shown_growth: str | None
    shown_operating_income: str | None
    shown_margin: str | None
    evidence: tuple[str, ...]


class CompanySpecific(_Model):
    ticker: str
    lines: tuple[BusinessLineResult, ...]
    withheld: str | None


class Member(_Model):
    ticker: str
    name: str
    archetype: str
    quarter: str | None
    period_end: date | None
    latest_quarter: str | None
    """Later than ``quarter`` for a company that has reported ahead of the others."""


class CrossCompany(_Model):
    slug: str
    name: str
    description: str
    calendar_quarter: str | None
    members: tuple[Member, ...]
    sections: tuple[ComparedSection, ...]
    divergences: tuple[Divergence, ...]
    developments: tuple[Development, ...]
    tensions: tuple[TensionFound, ...]
    specific: tuple[CompanySpecific, ...]
    limitations: tuple[str, ...]


# --- Which quarter ------------------------------------------------------------------------------


def common_quarter(companies: Sequence[str], values: Mapping[str, Series]) -> str | None:
    """The latest calendar quarter that two thirds of the companies with data have reported,
    or the one most of them have. One early report never moves the comparison on alone."""
    known = [t for t in companies if values.get(t)]
    count = Counter(
        q
        for t in known
        for q in {calendar_quarter(values[t], quarter) for quarter in values[t]}
        if q is not None
    )
    if not count:
        return None
    enough = [q for q, n in count.items() if n * 3 >= len(known) * 2]
    return max(enough) if enough else max(count, key=lambda q: (count[q], q))


def _quarter_at(series: Series, nearest: str | None) -> Quarter | None:
    return next((q for q in series if calendar_quarter(series, q) == nearest), None)


# --- Moves --------------------------------------------------------------------------------------


def moves_at(
    ticker: str, series: Series, quarter: Quarter, config: MetricsConfig
) -> dict[str, Move]:
    found: dict[str, Move] = {}
    for rule in config.signals:
        moved = movement(ticker, series, quarter, rule, config.metric(rule.metric))
        if moved is not None:
            sides = {
                key: None
                if moved[key] is None
                else {k: moved[key][k] for k in ("evidence", "quarter", "shown")}
                for key in ("now", "before")
            }
            kept = {k: v for k, v in moved.items() if k in Move.model_fields}
            found[rule.metric] = Move.model_validate({**kept, **sides})
    return found


def moved(move: Move) -> str:
    """One company's move in a list: the change, or the value where it is itself a change."""
    if move.before is None:
        return f"{move.ticker} {move.now.shown}"
    return f"{move.ticker} {signed(move.direction, move.shown_change)}"


def measured(move: Move) -> str:
    """The metric of a move with its value, or with the two values it moved between."""
    if move.before is None:
        return f"{move.name}: {move.now.shown} in {move.now.quarter}"
    return (
        f"{move.name}: {move.now.shown} in {move.now.quarter}, "
        f"{move.before.shown} in {move.before.quarter}"
    )


def signed(direction: str, size: str) -> str:
    """A size with its sign, unless it rounds to nothing."""
    if size.startswith("0.0"):
        return size
    return {"rose": "+", "fell": "-"}.get(direction, "") + size


def _since(rule: SignalRule) -> str:
    return {
        "previous_quarter": ", change over the quarter before",
        "year_ago": ", change over a year",
        "zero": "",
    }[rule.against]


_POINTS = " percentage points"


def in_a_row(name: str, amounts: Sequence[str]) -> str:
    """ "Operating margin, in percentage points: A +6.1, B +4.2": a shared unit is said once."""
    if amounts and all(a.endswith(_POINTS) for a in amounts):
        name += ", in percentage points"
        amounts = [a.removesuffix(_POINTS) for a in amounts]
    return f"{name}: {', '.join(amounts)}"


def _by_size(moves: Sequence[Move]) -> tuple[Move, ...]:
    return tuple(sorted(moves, key=lambda m: (-Decimal(m.materiality), m.ticker)))


def _divergence(rule: SignalRule, metric: Metric, moves: Sequence[Move]) -> Divergence | None:
    """Companies of the set moving past the threshold in opposite directions."""
    up = _by_size([m for m in moves if m.moved == "up"])
    down = _by_size([m for m in moves if m.moved == "down"])
    if not up or not down:
        return None
    return Divergence(
        metric_key=metric.key,
        name=metric.name,
        text=(
            f"{_against(rule.up, _names(up), rule.down, _names(down))} "
            f"({in_a_row(metric.name + _since(rule), [*map(moved, (*up, *down))])})."
        ),
        up=up,
        down=down,
    )


def _sentence(words: str) -> str:
    return words[:1].upper() + words[1:]


def _against(one: str, there: str, other: str, elsewhere: str) -> str:
    """Two sides in one sentence: "Revenue growth is picking up at A, but slowing at B"."""
    first, second = one.split(), other.split()
    same = next((i for i, (a, b) in enumerate(zip(first, second, strict=False)) if a != b), 0)
    if same and first[same - 1] in ("a", "an", "the"):
        same -= 1
    rest = f"but {' '.join(second[same:])}" if same else f"while {other}"
    return f"{_sentence(one)} at {there}, {rest} at {elsewhere}"


def _names(moves: Sequence[Move]) -> str:
    return joined([m.ticker for m in moves])


# --- Developments -------------------------------------------------------------------------------


_SPLIT = 2
"""Companies needed on each side before a group counts as split. One is only an exception."""


def _finding(
    theme: Theme, rule: SignalRule, metric: Metric, moves: Mapping[str, Mapping[str, Move]]
) -> Finding:
    seen = [moves[t][metric.key] for t in theme.companies if metric.key in moves.get(t, {})]
    up = _by_size([m for m in seen if m.moved == "up"])
    down = _by_size([m for m in seen if m.moved == "down"])
    flat = tuple(m for m in seen if m.moved == "flat")
    without = tuple(t for t in theme.companies if metric.key not in moves.get(t, {}))
    larger, smaller, words = (up, down, rule.up) if len(up) >= len(down) else (down, up, rule.down)
    listed = [moved(m) for m in (*larger, *smaller, *flat)]
    detail = f"({in_a_row(metric.name + _since(rule), listed)})"
    verdict: Verdict
    if not seen:
        verdict, said = "unknown", f"No company has a usable value of {metric.name} yet."
    elif len(seen) == 1:
        verdict = "single"
        what = words if larger else "no move past the threshold"
        said = (
            f"Only {seen[0].ticker} can be read so far: {what} {detail}. One company does not "
            "show a development of the industry."
        )
    elif len(seen) < MIN_OBSERVED:
        verdict = "too_few"
        said = f"{len(seen)} companies can be compared, too few to call a trend {detail}."
    elif len(larger) * 3 >= len(seen) * 2:
        verdict = "shared"
        said = f"{_sentence(words)} at {len(larger)} of {len(seen)} companies {detail}."
    elif min(len(up), len(down)) >= _SPLIT:
        verdict = "opposite"
        said = (
            f"{len(seen)} companies are split: "
            f"{_against(rule.up, _names(up), rule.down, _names(down))} {detail}."
        )
    else:
        verdict = "mixed"
        if smaller:
            sides = _against(rule.up, _names(up), rule.down, _names(down))
            said = f"No common direction among {len(seen)} companies: {sides} {detail}."
        elif larger:
            said = f"{_sentence(words)} at only {len(larger)} of {len(seen)} companies {detail}."
        else:
            said = f"None of {len(seen)} companies moved past the threshold {detail}."
    return Finding(
        metric_key=metric.key,
        name=metric.name,
        verdict=verdict,
        text=said,
        moves=(*larger, *smaller, *flat),
        without_value=without,
    )


_CONCENTRATION = """
SELECT f.id, f.value, p.start_date, p.end_date FROM fact f
JOIN fact_extraction e ON e.id = f.extraction_id AND e.status = 'succeeded'
  AND e.ended_change_set_id IS NULL
JOIN xbrl_concept x ON x.id = f.concept_id AND x.taxonomy = 'us-gaap'
  AND x.local_name IN ('ConcentrationRiskPercentage', 'ConcentrationRiskPercentage1')
JOIN fiscal_period p ON p.id = f.period_id AND p.start_date IS NOT NULL
WHERE f.filing_id = :filing
  AND EXISTS (SELECT FROM dimension_set_member d JOIN xbrl_concept a ON a.id = d.axis_concept_id
    WHERE d.dimension_set_id = f.dimension_set_id AND a.local_name = 'MajorCustomersAxis')
  AND EXISTS (SELECT FROM dimension_set_member d JOIN xbrl_concept m ON m.id = d.member_concept_id
    WHERE d.dimension_set_id = f.dimension_set_id
    AND m.local_name = 'CustomerConcentrationRiskMember')
  AND EXISTS (SELECT FROM dimension_set_member d JOIN xbrl_concept a ON a.id = d.axis_concept_id
    JOIN xbrl_concept m ON m.id = d.member_concept_id
    WHERE d.dimension_set_id = f.dimension_set_id
    AND a.local_name = 'ConcentrationRiskByBenchmarkAxis' AND m.local_name LIKE '%Revenue%')
  AND NOT EXISTS (SELECT FROM dimension_set_member d JOIN xbrl_concept a
    ON a.id = d.axis_concept_id WHERE d.dimension_set_id = f.dimension_set_id
    AND a.local_name = 'StatementGeographicalAxis')
ORDER BY f.value DESC, f.id
"""


def concentration(connection: Connection, ticker: str, filing_id: int) -> Concentration | None:
    """The customers whose share of revenue a report discloses, against a year before.

    Both sides come from the one report. The customers' own names are not disclosed and their
    numbers are not carried over, so only the size of the largest share is compared.
    """
    rows = [
        dict(r) for r in connection.execute(text(_CONCENTRATION), {"filing": filing_id}).mappings()
    ]
    if not rows:
        return None
    end = max(r["end_date"] for r in rows)
    start = max(r["start_date"] for r in rows if r["end_date"] == end)
    now = [r for r in rows if (r["start_date"], r["end_date"]) == (start, end)]
    before = [
        r
        for r in rows
        if abs((end - r["end_date"]).days - 364) <= 8
        and abs((start - r["start_date"]).days - 364) <= 8
    ]
    largest = format_value(now[0]["value"], "ratio")
    earlier = format_value(before[0]["value"], "ratio") if before else None
    rising = now[0]["value"] > before[0]["value"] if before else None
    said = f"{ticker} discloses the revenue share of {count_of(len(now), 'customer')}. The largest "
    said += f"accounts for {largest}" + (f", up from {earlier}" if rising else "")
    said += f", compared with {earlier}" if earlier and not rising else ""
    said += " a year earlier." if earlier else "."
    return Concentration(
        ticker=ticker,
        quarter_end=end,
        text=said,
        customers=len(now),
        largest=largest,
        largest_before=earlier,
        rising=rising,
        evidence=tuple(f"X{r['id']}" for r in (*now, *before[:1])),
    )


def _development(
    theme: Theme,
    config: MetricsConfig,
    moves: Mapping[str, Mapping[str, Move]],
    named: Mapping[str, Concentration],
) -> Development:
    rules = {r.metric: r for r in config.signals}
    findings = tuple(_finding(theme, rules[k], config.metric(k), moves) for k in theme.signals)
    shares = tuple(named[t] for t in theme.companies if t in named) if theme.concentration else ()
    order: tuple[Verdict, ...] = ("shared", "opposite", "mixed", "too_few", "single", "unknown")
    found = min((order.index(f.verdict) for f in findings), default=None)
    verdict: Verdict = "unmeasured" if found is None else order[found]
    if theme.concentration:
        verdict = "unknown" if not shares else "single" if len(shares) == 1 else "mixed"
        if len(shares) >= MIN_OBSERVED and all(s.rising for s in shares):
            verdict = "shared"
    return Development(
        key=theme.key,
        name=theme.name,
        verdict=verdict,
        findings=findings,
        concentration=shares,
        limit=theme.limit,
    )


# --- One company's business lines ---------------------------------------------------------------


def _filings(connection: Connection, companies: Sequence[str]) -> dict[str, dict[date, int]]:
    """The report that covers each quarter, by the end of its period."""
    rows = connection.execute(
        text(
            "SELECT c.ticker, (e.cover->>'end')::date AS covers, max(f.id) AS id FROM filing f "
            "JOIN company c ON c.id = f.company_id JOIN fact_extraction e ON e.filing_id = f.id "
            "AND e.status = 'succeeded' AND e.ended_change_set_id IS NULL "
            "WHERE c.ticker = ANY(:t) AND f.form IN ('10-K', '10-Q') GROUP BY 1, 2"
        ),
        {"t": list(companies)},
    )
    found: dict[str, dict[date, int]] = {}
    for ticker, covers, identity in rows:
        found.setdefault(ticker, {})[covers] = identity
    return found


def _specific(
    connection: Connection, comparison: ComparisonConfig, ticker: str, cik: str, filing: int
) -> CompanySpecific | None:
    """Revenue, growth and operating margin of a company's segments and named lines."""
    segments = segment_growth(connection, filing)
    lines: list[BusinessLineResult] = []
    withheld = None
    if segments:
        withheld = segments["withheld"]
        lines += [
            BusinessLineResult(
                name=s["name"],
                period_start=segments["period"]["start"],
                period_end=segments["period"]["end"],
                shown_revenue=s["shown_revenue"],
                shown_growth=s["shown_growth"],
                shown_operating_income=s["shown_operating_income"],
                shown_margin=s["shown_margin"],
                evidence=s["evidence"],
            )
            for s in segments["segments"]
        ]
    for named in comparison.business_lines:
        if named.company == ticker:
            member = named.member.replace("ext:", f"{extension_id(cik)}:", 1)
            line = _line(connection, filing, named.name, named.axis, member)
            lines += [line] if line else []
    if not lines and withheld is None:
        return None
    return CompanySpecific(ticker=ticker, lines=tuple(lines), withheld=withheld)


def _line(
    connection: Connection, filing: int, name: str, axis: str, member: str
) -> BusinessLineResult | None:
    amounts = {
        (first, last): stored
        for (a, m, (first, last)), stored in breakdown(connection, filing, "revenue").items()
        if (a, m) == (axis, member) and first is not None
    }
    if not amounts:
        return None
    end = max(span[1] for span in amounts)
    start = max(span[0] for span in amounts if span[1] == end)
    value, evidence = amounts[start, end]
    earlier = next(
        (
            stored
            for (first, last), stored in amounts.items()
            if abs((end - last).days - 364) <= 8 and abs((start - first).days - 364) <= 8
        ),
        None,
    )
    growth = value / earlier[0] - 1 if earlier and earlier[0] > 0 else None
    return BusinessLineResult(
        name=name,
        period_start=start,
        period_end=end,
        shown_revenue=format_value(value, "USD"),
        shown_growth=None if growth is None else format_value(growth, "ratio"),
        shown_operating_income=None,
        shown_margin=None,
        evidence=(evidence, *((earlier[1],) if earlier else ())),
    )


# --- The table ----------------------------------------------------------------------------------


def _levels(connection: Connection, company_id: int) -> dict[tuple[Quarter, str], tuple[Any, str]]:
    return {
        ((r["fiscal_year"], r["fiscal_quarter"]), r["name"]): (r["value"], r["evidence"])
        for r in connection.execute(text(QUARTERS), {"c": company_id}).mappings()
    }


_STATES = {
    "missing_input": "An input is not in the filings that were read.",
    "needs_review": "Withheld until it is reviewed.",
    "not_meaningful": "Not meaningful for this quarter.",
}


def _cell(
    comparison: ComparisonConfig,
    member: Mapping[str, Any],
    quarter: Quarter | None,
    key: str,
    applies: bool,
    row: Mapping[str, Any] | None,
    level: tuple[Any, str] | None,
    unit: str,
) -> tuple[Cell, Decimal | None]:
    """A cell, and its value if it may be ranked."""
    ticker = member["ticker"]
    if not applies:
        kind = "bank" if member["archetype"] == "bank" else "company that is not a bank"
        why = f"Not a measure of a {kind}."
        return Cell(ticker=ticker, use="not_applicable", why=why), None
    if quarter is None:
        return Cell(ticker=ticker, use="missing", why="No filing covers this quarter."), None
    label = quarter_label(quarter)
    if row is not None and row["state"] != "present":
        why = _STATES.get(row["state"], row["state"])
        evidence = f"M{row['id']}"
        return Cell(ticker=ticker, use="missing", why=why, quarter=label, evidence=evidence), None
    if row is not None:
        value, evidence = row["value"], f"M{row['id']}"
    elif level is not None:
        value, evidence = level
    else:
        why = "Not in the filings that were read, under the tags this platform knows."
        return Cell(ticker=ticker, use="missing", why=why, quarter=label), None
    limit = comparison.limit(ticker, key)
    cell = Cell(
        ticker=ticker,
        use=limit.use if limit else "comparable",
        why=limit.why if limit else None,
        quarter=label,
        value=format(value, "f"),
        shown=format_value(value, unit),
        evidence=evidence,
    )
    return cell, None if cell.use == "excluded" else value


def _row(
    comparison: ComparisonConfig,
    config: MetricsConfig,
    members: Sequence[Mapping[str, Any]],
    quarters: Mapping[str, Quarter | None],
    values: Mapping[str, Series],
    levels: Mapping[str, Mapping[tuple[Quarter, str], tuple[Any, str]]],
    key: str,
) -> TableRow:
    metric = next((m for m in config.metrics if m.key == key), None)
    concept = next((c for c in config.canonical_concepts if c.key == key), None)
    if metric is not None:
        name, unit, applies_to = metric.name, str(metric.shown_unit), metric.applies_to
    elif concept is not None:
        name, unit, applies_to = concept.name, _UNIT[concept.unit_kind], concept.applies_to
    else:
        raise ValueError(f"unknown measure {key}")
    cells: list[Cell] = []
    ranked: list[tuple[Decimal, str]] = []
    for member in members:
        ticker = member["ticker"]
        quarter = quarters[ticker]
        row = values.get(ticker, {}).get(quarter, {}).get(key) if quarter and metric else None
        cell, value = _cell(
            comparison,
            member,
            quarter,
            key,
            member["archetype"] in applies_to,
            row,
            levels.get(ticker, {}).get((quarter, key)) if quarter and concept else None,
            unit,
        )
        cells.append(cell)
        if value is not None:
            ranked.append((value, ticker))
    ordered = sorted(v for v, _ in ranked)
    middle = len(ordered) // 2
    return TableRow(
        key=key,
        name=name,
        unit=unit,
        cells=tuple(cells),
        highest=max(ranked)[1] if len(ranked) > 1 else None,
        shown_median=format_value(
            ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2,
            unit,
        )
        if len(ordered) > 2 and unit != "USD"
        else None,
    )


# --- All of it ----------------------------------------------------------------------------------


def cross_company(
    connection: Connection,
    comparison: ComparisonConfig,
    config: MetricsConfig,
    values: Mapping[str, Series],
) -> CrossCompany:
    """The core companies as ``values`` (metrics by company, quarter and key) leave them."""
    watched = {*comparison.companies, *(t for x in comparison.themes for t in x.companies)}
    rows = {
        r["ticker"]: dict(r)
        for r in connection.execute(
            text("SELECT id, ticker, name, cik, archetype FROM company WHERE ticker = ANY(:t)"),
            {"t": sorted(watched)},
        ).mappings()
    }
    members = [rows[t] for t in comparison.companies if t in rows]
    nearest = common_quarter(comparison.companies, values)
    quarters = {t: _quarter_at(values[t], nearest) if t in values else None for t in rows}
    levels = {m["ticker"]: _levels(connection, m["id"]) for m in members}
    moves: dict[str, dict[str, Move]] = {}
    for ticker, quarter in quarters.items():
        if quarter is not None:
            found = moves_at(ticker, values[ticker], quarter, config)
            moves[ticker] = _comparable(comparison, ticker, found)
    # What concerns one company needs no common quarter: its newest one counts.
    latest = {
        t: _comparable(comparison, t, moves_at(t, values[t], max(values[t]), config))
        for t in comparison.companies
        if t in rows and values.get(t)
    }
    core = [moves[t] for t in comparison.companies if t in moves]
    divergences = [
        d
        for rule in config.signals
        if (
            d := _divergence(
                rule, config.metric(rule.metric), [m[rule.metric] for m in core if rule.metric in m]
            )
        )
    ]
    divergences.sort(key=lambda d: -max(Decimal(m.materiality) for m in (*d.up, *d.down)))
    covering = _filings(connection, [*rows])
    filing_of = {
        t: covering[t][end]
        for t, quarter in quarters.items()
        if quarter is not None and (end := _period_end(values[t], quarter)) in covering.get(t, {})
    }
    named = {
        t: share
        for t, filing in filing_of.items()
        if (share := concentration(connection, t, filing)) is not None
    }
    specific = [
        s
        for t in comparison.companies
        if t in filing_of
        and (s := _specific(connection, comparison, t, rows[t]["cik"], filing_of[t])) is not None
    ]
    return CrossCompany(
        slug=comparison.slug,
        name=comparison.name,
        description=comparison.description,
        calendar_quarter=nearest,
        members=tuple(_member(m, quarters[m["ticker"]], values) for m in members),
        sections=tuple(
            ComparedSection(
                title=s.title,
                rows=tuple(
                    _row(comparison, config, members, quarters, values, levels, key)
                    for key in s.rows
                ),
            )
            for s in comparison.table
        ),
        divergences=tuple(divergences),
        developments=tuple(_development(t, config, moves, named) for t in comparison.themes),
        tensions=tuple(
            found
            for tension in comparison.tensions
            for ticker in comparison.companies
            if (found := _tension(tension, ticker, latest.get(ticker, {})))
        ),
        specific=tuple(specific),
        limitations=_limitations(comparison, members, quarters, values),
    )


def _comparable(
    comparison: ComparisonConfig, ticker: str, moves: Mapping[str, Move]
) -> dict[str, Move]:
    return {k: m for k, m in moves.items() if not comparison.excluded(ticker, k)}


def tensions_of(
    comparison: ComparisonConfig, ticker: str, moves: Mapping[str, Move]
) -> list[TensionFound]:
    """The figures of one company that pull against each other."""
    kept = _comparable(comparison, ticker, moves)
    return [f for t in comparison.tensions if (f := _tension(t, ticker, kept))]


def _tension(tension: Tension, ticker: str, moves: Mapping[str, Move]) -> TensionFound | None:
    parts = _held(moves, tension.when)
    if len(parts) != len(tension.when):
        return None
    return TensionFound(
        key=tension.key,
        ticker=ticker,
        text=f"{tension.statement}. {'. '.join(map(measured, parts))}.",
        moves=parts,
    )


def _held(moves: Mapping[str, Move], when: Mapping[str, str]) -> tuple[Move, ...]:
    return tuple(moves[k] for k, way in when.items() if k in moves and moves[k].moved == way)


def _period_end(series: Series, quarter: Quarter) -> date:
    return next(iter(series[quarter].values()))["end_date"]


def _member(
    row: Mapping[str, Any], quarter: Quarter | None, values: Mapping[str, Series]
) -> Member:
    series = values.get(row["ticker"], {})
    return Member(
        ticker=row["ticker"],
        name=row["name"],
        archetype=row["archetype"],
        quarter=quarter_label(quarter) if quarter else None,
        period_end=_period_end(series, quarter) if quarter else None,
        latest_quarter=quarter_label(max(series)) if series else None,
    )


def _limitations(
    comparison: ComparisonConfig,
    members: Sequence[Mapping[str, Any]],
    quarters: Mapping[str, Quarter | None],
    values: Mapping[str, Series],
) -> tuple[str, ...]:
    """What a reader must know before setting two columns side by side."""
    out: list[str] = []
    waiting = [m["name"] for m in members if not values.get(m["ticker"])]
    if waiting:
        out.append(f"No filing has been read for {joined(waiting)}, so nothing is said about them.")
    ends = {
        m["ticker"]: _period_end(values[m["ticker"]], q)
        for m in members
        if (q := quarters[m["ticker"]]) is not None
    }
    if len(set(ends.values())) > 1:
        listed = ", ".join(f"{t} {d.day} {d:%B %Y}" for t, d in ends.items())
        out.append(f"The fiscal quarters end on different days: {listed}.")
    for limit in comparison.limits:
        if set(ends) & set(limit.companies):
            out.append(limit.why)
    return tuple(dict.fromkeys(out))
