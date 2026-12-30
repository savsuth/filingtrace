"""The fact sheet: everything one week's briefing may say, chosen and computed by code.

Each item that can be cited has an evidence id: ``F<filing id>``, ``M<metric value id>``,
``H<hypothesis event id>`` or ``X<fact id>``. The deterministic briefing is written from this
sheet, and a model, when one is used, sees nothing else.

A company's quarter is the one its latest filing by the end of the week covers. A briefing
written late uses nothing that was not public by then: a value that rests on an amount only a
later filing states is left out. ``later_filings`` counts those filings.

The events of a week are its filings. The figures in them describe fiscal quarters that ended
weeks before. A company's quarter counts as news only in the week of the report that covers it:
an amendment of an older report brings its restatements, not the latest quarter again.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

from weekly_intel.analyze.comparison import ComparisonConfig
from weekly_intel.analyze.config import MetricsConfig
from weekly_intel.db.concepts import COMPANY_CONCEPTS
from weekly_intel.db.vintage import restatements
from weekly_intel.publish.basis import evidence_basis
from weekly_intel.publish.crosscompany import cross_company
from weekly_intel.publish.format import format_value
from weekly_intel.publish.segments import segment_growth
from weekly_intel.publish.trends import (
    Quarter,
    breadth,
    calendar_quarter,
    group_trends,
    movement,
    quarter_label,
    shown,
)
from weekly_intel.publish.words import day, filed, in_prose
from weekly_intel.reason.hypotheses import as_shown, bearing, explained, limit

WEEK = timedelta(days=7)
_AHEAD = timedelta(days=28)
_YEAR = timedelta(days=364)  # the same weekday a year later

Row = Mapping[str, Any]


def _rows(connection: Connection, sql: str, **params: object) -> list[Row]:
    return [dict(row) for row in connection.execute(text(sql), params).mappings()]


def build_fact_sheet(
    connection: Connection,
    config: MetricsConfig,
    week_start: date,
    comparison: ComparisonConfig | None = None,
) -> dict[str, Any]:
    if week_start.isoweekday() != 1:
        raise ValueError(f"{week_start} is not a Monday")
    start = datetime.combine(week_start, time(), UTC)
    end = start + WEEK
    filings = _rows(
        connection,
        "SELECT f.id, c.id AS company_id, c.ticker, c.name, f.form, f.accession_no, "
        "f.period_of_report, f.accepted_at, CASE WHEN f.collection_status = 'failed' "
        "THEN 'failed' ELSE (SELECT e.status FROM fact_extraction e "
        "  WHERE e.filing_id = f.id ORDER BY e.id DESC LIMIT 1) END AS extraction, "
        "(SELECT (e.cover->>'end')::date FROM fact_extraction e WHERE e.filing_id = f.id "
        "  AND e.status = 'succeeded' AND e.ended_change_set_id IS NULL) AS covers "
        "FROM filing f JOIN company c ON c.id = f.company_id "
        "WHERE c.enabled AND f.accepted_at >= :start AND f.accepted_at < :end "
        "ORDER BY f.accepted_at, f.accession_no",
        start=start,
        end=end,
    )
    values = metric_values(connection, end)
    latest = {ticker: max(series) for ticker, series in values.items()}
    reports = {
        f["ticker"]: f
        for f in filings
        if f["ticker"] in latest and f["covers"] == _period_end(values[f["ticker"]])
    }
    reported = sorted(reports)
    metrics = {m.key: m for m in config.metrics}
    groups = _groups(connection)
    companies: list[dict[str, Any]] = []
    signals: list[dict[str, Any]] = []
    for ticker in reported:
        current = values[ticker][latest[ticker]]
        companies.append(
            {
                "ticker": ticker,
                "name": reports[ticker]["name"],
                "quarter": quarter_label(latest[ticker]),
                "quarter_end": reports[ticker]["covers"].isoformat(),
                "metrics": [
                    shown(current[m.key], m.name, m.shown_unit)
                    for m in config.metrics
                    if m.key in current and current[m.key]["state"] == "present"
                ],
                "gaps": [
                    {"metric": metrics[key].name, "state": row["state"], "reason": row["reason"]}
                    for key, row in sorted(current.items())
                    if row["state"] in ("missing_input", "needs_review", "not_meaningful")
                    and key in metrics
                ],
                "segments": segment_growth(connection, reports[ticker]["id"]),
            }
        )
        for rule in config.signals:
            metric = metrics[rule.metric]
            moved = movement(ticker, values[ticker], latest[ticker], rule, metric)
            if moved is None or moved["moved"] == "flat":
                continue
            mine = [g for g in groups if ticker in g["tickers"]]
            spread = [breadth(moved, g, values, latest[ticker], rule, metric) for g in mine]
            signals.append({**moved, "breadth": [b for b in spread if b is not None]})
    signals.sort(key=lambda s: (-Decimal(s["materiality"]), s["ticker"], s["metric_key"]))
    trends, waiting = group_trends(
        groups, values, {t: latest[t] for t in reported}, config.signals, metrics
    )
    return {
        "week_start": week_start.isoformat(),
        "week_end": (week_start + WEEK - timedelta(days=1)).isoformat(),
        "is_synthetic": bool(
            connection.execute(
                text("SELECT coalesce(bool_or(is_synthetic), false) FROM company WHERE enabled")
            ).scalar_one()
        ),
        "is_provisional": _provisional(connection),
        "companies_covered": connection.execute(
            text(
                "SELECT count(*) FROM company c WHERE enabled "
                "AND EXISTS (SELECT FROM filing WHERE company_id = c.id)"
            )
        ).scalar_one(),
        "companies_with_data": len(values),
        "names": dict(
            connection.execute(
                text("SELECT ticker, name FROM company WHERE enabled ORDER BY ticker")
            ).all()
        ),
        "later_filings": connection.execute(
            text(
                "SELECT count(*) FROM filing f JOIN company c ON c.id = f.company_id "
                "WHERE c.enabled AND f.accepted_at >= :end"
            ),
            {"end": end},
        ).scalar_one(),
        "filings": [
            {
                "evidence": f"F{f['id']}",
                "ticker": f["ticker"],
                "name": f["name"],
                "form": f["form"],
                "accession_no": f["accession_no"],
                "period_end": f["period_of_report"].isoformat() if f["period_of_report"] else None,
                "accepted_at": f["accepted_at"].astimezone(UTC).isoformat(),
                "extraction": f["extraction"] or "not extracted",
            }
            for f in filings
        ],
        "companies": companies,
        "signals": signals,
        "trends": trends,
        "trends_waiting": waiting,
        "restatements": _restatements(connection, filings, start, end),
        "peers": _peers(
            groups,
            values,
            config,
            {t: calendar_quarter(values[t], latest[t]) for t in reported},
        ),
        "review": _review(connection, config, reported),
        "upcoming": _upcoming(connection, week_start + WEEK),
        "comparison": _comparison(connection, comparison, config, values),
        "last_filing": _last_filing(connection, end),
        "hypotheses": hypothesis_states(connection, config, start, end),
        "basis": evidence_basis(connection, end),
    }


def _comparison(
    connection: Connection,
    comparison: ComparisonConfig | None,
    config: MetricsConfig,
    values: Mapping[str, Mapping[Quarter, Mapping[str, Row]]],
) -> dict[str, Any] | None:
    """The core companies side by side. Its table of levels stays out: ``peers`` and
    ``companies`` hold the figures of the week, and the website shows the rest."""
    if comparison is None:
        return None
    found = cross_company(connection, comparison, config, values)
    return found.model_dump(mode="json", exclude={"sections"})


def _last_filing(connection: Connection, end: datetime) -> dict[str, Any] | None:
    rows = _rows(
        connection,
        "SELECT f.id, c.ticker, c.name, f.form, f.accepted_at FROM filing f "
        "JOIN company c ON c.id = f.company_id AND c.enabled WHERE f.accepted_at < :end "
        "ORDER BY f.accepted_at DESC, f.id DESC LIMIT 1",
        end=end,
    )
    return next(
        (
            {
                "evidence": f"F{r['id']}",
                "ticker": r["ticker"],
                "name": r["name"],
                "form": r["form"],
                "accepted_at": r["accepted_at"].astimezone(UTC).isoformat(),
            }
            for r in rows
        ),
        None,
    )


_NOT_YET_PUBLIC = """
SELECT DISTINCT i.metric_value_id FROM metric_input i
LEFT JOIN calculation_input ci ON ci.calculation_id = i.calculation_id
JOIN fact f ON f.id = coalesce(i.fact_id, ci.fact_id)
JOIN filing g ON g.id = f.filing_id AND g.accepted_at >= :end
WHERE i.metric_value_id = ANY(:ids) AND NOT EXISTS (
  SELECT FROM fact o JOIN fact_extraction e ON e.id = o.extraction_id
    AND e.status = 'succeeded' AND e.ended_change_set_id IS NULL
  JOIN filing h ON h.id = o.filing_id AND h.accepted_at < :end
  WHERE o.company_id = f.company_id AND o.concept_id = f.concept_id
    AND o.period_id = f.period_id AND o.dimension_set_id = f.dimension_set_id
    AND o.unit = f.unit AND o.value = f.value)
"""
"""Metric values with an input that no filing accepted before the end states."""


def metric_values(
    connection: Connection, end: datetime
) -> dict[str, dict[tuple[int, int], dict[str, Row]]]:
    """Current metrics by ticker, (fiscal year, quarter) and key, up to the last quarter that
    a filing accepted before ``end`` covers. A value that needs a later filing is missing."""
    rows = _rows(
        connection,
        "SELECT m.id, c.ticker, m.metric_key, m.state, m.reason, m.value, p.fiscal_year, "
        "p.fiscal_quarter, p.calendar_quarter, p.end_date FROM metric_value m "
        "JOIN company c ON c.id = m.company_id AND c.enabled "
        "JOIN fiscal_period p ON p.id = m.period_id "
        "WHERE m.ended_change_set_id IS NULL AND p.end_date <= ("
        "  SELECT max((e.cover->>'end')::date) FROM fact_extraction e "
        "  JOIN filing f ON f.id = e.filing_id WHERE f.company_id = c.id "
        "  AND e.status = 'succeeded' AND e.ended_change_set_id IS NULL "
        "  AND f.accepted_at < :end)",
        end=end,
    )
    later = set(
        connection.execute(
            text(_NOT_YET_PUBLIC),
            {"end": end, "ids": [r["id"] for r in rows if r["state"] == "present"]},
        ).scalars()
    )
    values: dict[str, dict[tuple[int, int], dict[str, Row]]] = {}
    missing = {"state": "missing_input", "reason": "an input was first filed later", "value": None}
    for found in rows:
        row: Row = {**found, **missing} if found["id"] in later else found
        quarter = (row["fiscal_year"], row["fiscal_quarter"])
        values.setdefault(row["ticker"], {}).setdefault(quarter, {})[row["metric_key"]] = row
    return values


def median(values: Sequence[Decimal]) -> Decimal:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _period_end(series: Mapping[Quarter, Mapping[str, Row]]) -> date:
    return next(iter(series[max(series)].values()))["end_date"]


def _groups(connection: Connection) -> list[Row]:
    return _rows(
        connection,
        "SELECT g.slug, g.name, array_agg(c.ticker ORDER BY c.ticker) AS tickers "
        "FROM peer_group g JOIN company_peer_group m ON m.peer_group_id = g.id "
        "AND m.valid_to IS NULL JOIN company c ON c.id = m.company_id AND c.enabled "
        "GROUP BY g.id ORDER BY g.slug",
    )


def _restatements(
    connection: Connection, filings: Sequence[Row], start: datetime, end: datetime
) -> list[dict[str, Any]]:
    """Amounts of earlier periods that this week's filings state differently."""
    names = {
        (int(company), int(concept)): key.replace("_", " ")
        for company, concept, key in connection.execute(
            text(
                f"SELECT company_id, concept_id, key FROM {COMPANY_CONCEPTS} x "  # noqa: S608 - fixed text
                "WHERE unit_kind = 'monetary' ORDER BY key DESC"
            )
        )
    }
    by_id = {f["id"]: f for f in filings}
    found: list[dict[str, Any]] = []
    for company_id in sorted({f["company_id"] for f in filings}):
        changed = [
            r
            for r in restatements(connection, company_id, start, end)
            if (company_id, r.concept_id) in names and r.after.filing_id in by_id
        ]
        periods = {
            row["id"]: row
            for row in _rows(
                connection,
                "SELECT id, kind, start_date, end_date FROM fiscal_period WHERE id = ANY(:ids)",
                ids=[r.period_id for r in changed],
            )
        }
        for change in changed:
            filing, period = by_id[change.after.filing_id], periods[change.period_id]
            since = period["start_date"]
            found.append(
                {
                    "evidence": f"F{filing['id']}",
                    "facts": [f"X{change.after.fact_id}", f"X{change.before.fact_id}"],
                    "ticker": filing["ticker"],
                    "name": filing["name"],
                    "form": filing["form"],
                    "concept": names[company_id, change.concept_id],
                    "period": f"for {since} to {period['end_date']}"
                    if since
                    else f"as of {period['end_date']}",
                    "before": _millions(change.before.value),
                    "after": _millions(change.after.value),
                }
            )
    found.sort(key=lambda r: (r["ticker"], r["period"], r["concept"]))
    return found


def _millions(value: Decimal) -> str:
    """Unrounded, so that a small restatement does not look like none."""
    return f"${value / 1_000_000:,f} million".replace("$-", "-$")


def _peers(
    groups: Sequence[Row],
    values: Mapping[str, Mapping[tuple[int, int], Mapping[str, Row]]],
    config: MetricsConfig,
    reported: Mapping[str, str | None],
) -> list[dict[str, Any]]:
    """Each group's latest calendar quarter with two or more members, one table per metric.

    Only for the calendar quarter that a member reported this week. Members that lack the
    value are named, so a table never looks complete when it is not.
    """
    tables: list[dict[str, Any]] = []
    for group in groups:
        this_week = {quarter for t, quarter in reported.items() if t in group["tickers"]}
        if not this_week:
            continue
        for key in config.comparisons:
            metric = config.metric(key)
            by_quarter: dict[str, list[Row]] = {}
            for ticker in group["tickers"]:
                for metrics in values.get(ticker, {}).values():
                    row = metrics.get(key)
                    if row and row["state"] == "present" and row["calendar_quarter"]:
                        by_quarter.setdefault(row["calendar_quarter"], []).append(row)
            shared = [quarter for quarter, rows in by_quarter.items() if len(rows) > 1]
            if not shared:
                continue
            quarter = max(shared)
            if quarter not in this_week:
                continue  # nothing in the table is new
            rows = sorted(by_quarter[quarter], key=lambda r: (-r["value"], r["ticker"]))
            middle = median([r["value"] for r in rows])
            tables.append(
                {
                    "group": group["slug"],
                    "group_name": group["name"],
                    "metric_key": key,
                    "name": metric.name,
                    "calendar_quarter": quarter,
                    "median": format(middle, "f"),
                    "shown_median": format_value(middle, metric.shown_unit),
                    "rows": [
                        {"ticker": r["ticker"], **shown(r, metric.name, metric.shown_unit)}
                        for r in rows
                    ],
                    "without_value": sorted(set(group["tickers"]) - {r["ticker"] for r in rows}),
                }
            )
    return tables


def _provisional(connection: Connection) -> bool:
    """Whether anything rests on a check that is still pending or on an unverified build."""
    return bool(
        connection.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM fact_extraction e JOIN run r ON r.id = e.run_id "
                "WHERE e.status = 'succeeded' AND e.ended_change_set_id IS NULL "
                "AND (cardinality(e.pending_checks) > 0 OR NOT r.production_eligible)) "
                "OR EXISTS (SELECT 1 FROM metric_value m JOIN run r ON r.id = m.run_id "
                "WHERE m.ended_change_set_id IS NULL AND NOT r.production_eligible)"
            )
        ).scalar_one()
    )


def _review(
    connection: Connection, config: MetricsConfig, reported: Sequence[str]
) -> list[dict[str, Any]]:
    """Inputs that code refused to use, for the companies that reported this week."""
    names = {c.key: c.name for c in config.canonical_concepts}
    rows = _rows(
        connection,
        "SELECT c.ticker, k.key, v.reason, p.fiscal_year, p.fiscal_quarter "
        "FROM coverage_current v JOIN company c ON c.id = v.company_id "
        "JOIN fiscal_period p ON p.id = v.period_id "
        "JOIN canonical_concept k ON k.id = v.canonical_concept_id "
        "WHERE v.state = 'needs_review' AND c.ticker = ANY(:tickers) "
        "ORDER BY c.ticker, p.end_date, k.key",
        tickers=list(reported),
    )
    return [
        {
            "ticker": r["ticker"],
            "concept": r["key"],
            "name": names[r["key"]],
            "quarter": quarter_label((r["fiscal_year"], r["fiscal_quarter"])),
            "reason": r["reason"],
        }
        for r in rows
    ]


def _upcoming(connection: Connection, after: date) -> list[dict[str, Any]]:
    """Filing dates estimated from the same report a year earlier. Never an announced date."""
    rows = _rows(
        connection,
        "SELECT c.ticker, c.name, f.id, f.form, f.filed_at FROM filing f "
        "JOIN company c ON c.id = f.company_id AND c.enabled "
        "WHERE f.form IN ('10-K', '10-Q') AND f.filed_at BETWEEN :first AND :last "
        "ORDER BY f.filed_at, c.ticker",
        first=after - _YEAR,
        last=after - _YEAR + _AHEAD,
    )
    return [
        {
            "evidence": f"F{r['id']}",
            "ticker": r["ticker"],
            "name": r["name"],
            "form": r["form"],
            "estimated_date": (r["filed_at"] + _YEAR).isoformat(),
        }
        for r in rows
    ]


def next_report(connection: Connection, ticker: str) -> tuple[str, str] | None:
    """The next report by last year's dates, and last year's filing: 52 weeks after each, the
    first not yet due."""
    rows = _rows(
        connection,
        "SELECT f.id, f.form, c.name, (f.accepted_at AT TIME ZONE 'UTC')::date + 364 AS due "
        "FROM filing f "
        "JOIN company c ON c.id = f.company_id AND c.ticker = :t "
        "WHERE f.form IN ('10-K', '10-Q') AND f.accepted_at + interval '364 days' > ("
        "  SELECT max(accepted_at) + interval '30 days' FROM filing WHERE company_id = c.id) "
        "ORDER BY f.accepted_at LIMIT 1",
        t=ticker,
    )
    if not rows:
        return None
    due: date = rows[0]["due"]
    return (
        f"{rows[0]['name']} is likely to file its next {filed(rows[0]['form'])} around "
        f"{day(due)}, 52 weeks after last year's filing. This date is an estimate and has "
        "not been announced.",
        f"F{rows[0]['id']}",
    )


def hypothesis_states(
    connection: Connection, config: MetricsConfig, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    """Where each hypothesis stood at the end of the week, and what the week did to it. Only
    evidence that was public by then counts, whenever this is run, and a hypothesis written
    later is not in the briefing: it would look like foresight."""
    rows = _rows(
        connection,
        "SELECT h.id AS hypothesis, h.slug, h.statement, h.test, h.identified_on, "
        "h.resolve_by, c.ticker, c.name AS company, e.id, e.kind, e.to_status, e.judgment, "
        "e.explanation, "
        "e.reason, e.confidence, e.supporting, e.contradicting, e.neutral, e.observed_at, "
        "e.id AS event_id, m.metric_key, m.value, o.ticker AS metric_ticker, "
        "o.name AS metric_company, p.fiscal_year, p.fiscal_quarter "
        "FROM hypothesis h JOIN company c ON c.id = h.company_id "
        "JOIN hypothesis_event e ON e.hypothesis_id = h.id "
        "LEFT JOIN metric_value m ON m.id = e.metric_value_id "
        "LEFT JOIN fiscal_period p ON p.id = m.period_id "
        "LEFT JOIN company o ON o.id = m.company_id WHERE e.observed_at < :end "
        "AND h.identified_on < (:end AT TIME ZONE 'UTC')::date ORDER BY h.id, e.id",
        end=end,
    )
    by_hypothesis: dict[int, list[Row]] = {}
    measures = {m.key: m for m in config.metrics}
    for row in rows:
        said = explained(row, measures.get(row["metric_key"]))
        by_hypothesis.setdefault(row["hypothesis"], []).append({**row, "explanation": said})
    found: list[dict[str, Any]] = []
    for events in by_hypothesis.values():
        now = events[-1]
        # What decided the status, not an indicator that arrived after it.
        decided = next(
            (e for e in reversed(events) if e["kind"] not in ("indicator", "background")), now
        )
        week = [e for e in events if e["observed_at"] >= start]
        before = next((e for e in reversed(events) if e["observed_at"] < start), None)
        test = now["test"]
        metric = config.metric(test["metric"])
        for_it, against = bearing(events)
        found.append(
            {
                "evidence": f"H{now['id']}",
                "slug": now["slug"],
                "ticker": now["ticker"],
                "company": now["company"],
                "statement": now["statement"],
                "status": now["to_status"],
                "status_before": before["to_status"] if before else None,
                "judgment": decided["judgment"],
                "explanation": as_shown(decided["explanation"]),
                "reason": as_shown(now["reason"]),
                "confidence": now["confidence"],
                "supporting": now["supporting"],
                "contradicting": now["contradicting"],
                "neutral": now["neutral"],
                "identified_on": now["identified_on"].isoformat(),
                "resolve_by": now["resolve_by"].isoformat(),
                "test": f"{in_prose(metric.name)} {test['comparison']} "
                f"{limit(Decimal(test['threshold']), metric.shown_unit)}",
                "confirm_after": test["resolution"]["confirm_after"],
                "reject_after": test["resolution"]["reject_after"],
                "for": for_it,
                "against": against,
                "this_week": [
                    {
                        "evidence": f"H{e['id']}",
                        "kind": e["kind"],
                        "judgment": e["judgment"],
                        "explanation": as_shown(e["explanation"]),
                    }
                    for e in week
                ],
            }
        )
    return found
