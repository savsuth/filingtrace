"""The fact sheet: everything one week's briefing may say, chosen and computed by code.

Each item that can be cited has an evidence id: ``F<filing id>``, ``M<metric value id>`` or
``H<hypothesis event id>``. The deterministic briefing is written from this sheet, and a
model, when one is used, sees nothing else.

A company's quarter is the one its latest filing by the end of the week covers. Values are
the ones known when the briefing is made, so a briefing written late can show a figure that
a later filing restated; ``later_filings`` counts those, and the briefing says so.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

from weekly_intel.analyze.config import MetricsConfig
from weekly_intel.publish.basis import evidence_basis
from weekly_intel.publish.format import format_change, format_value

WEEK = timedelta(days=7)
_AHEAD = timedelta(days=28)
_YEAR = timedelta(days=364)  # the same weekday a year later

Row = Mapping[str, Any]


def _rows(connection: Connection, sql: str, **params: object) -> list[Row]:
    return [dict(row) for row in connection.execute(text(sql), params).mappings()]


def build_fact_sheet(
    connection: Connection, config: MetricsConfig, week_start: date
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
        "  WHERE e.filing_id = f.id ORDER BY e.id DESC LIMIT 1) END AS extraction "
        "FROM filing f JOIN company c ON c.id = f.company_id "
        "WHERE c.enabled AND f.accepted_at >= :start AND f.accepted_at < :end "
        "ORDER BY f.accepted_at, f.accession_no",
        start=start,
        end=end,
    )
    values = _metric_values(connection, end)
    reported = sorted({f["ticker"] for f in filings if f["extraction"] == "succeeded"})
    names = {m.key: m for m in config.metrics}
    companies: list[dict[str, Any]] = []
    signals: list[dict[str, Any]] = []
    for ticker in reported:
        series = values.get(ticker)
        if series is None:
            continue
        latest = max(series)
        companies.append(
            {
                "ticker": ticker,
                "name": next(f["name"] for f in filings if f["ticker"] == ticker),
                "quarter": _quarter_label(latest),
                "metrics": [
                    _shown(series[latest][m.key], m.name, m.unit)
                    for m in config.metrics
                    if m.key in series[latest] and series[latest][m.key]["state"] == "present"
                ],
                "gaps": [
                    {"metric": names[key].name, "state": row["state"], "reason": row["reason"]}
                    for key, row in sorted(series[latest].items())
                    if row["state"] in ("missing_input", "needs_review", "not_meaningful")
                    and key in names
                ],
            }
        )
        signals += _signals(ticker, series, latest, config)
    signals.sort(key=lambda s: (-Decimal(s["materiality"]), s["ticker"], s["metric_key"]))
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
            text("SELECT count(*) FROM company WHERE enabled")
        ).scalar_one(),
        "companies_with_data": len(values),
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
        "peers": _peers(connection, values, config, set(reported)),
        "review": _review(connection, reported),
        "upcoming": _upcoming(connection, week_start + WEEK),
        "hypotheses": _hypotheses(connection),
        "basis": evidence_basis(connection, end),
    }


def _metric_values(
    connection: Connection, end: datetime
) -> dict[str, dict[tuple[int, int], dict[str, Row]]]:
    """Current metrics by ticker, (fiscal year, quarter) and key, up to the last quarter that
    a filing accepted before ``end`` covers."""
    rows = _rows(
        connection,
        "SELECT m.id, c.ticker, m.metric_key, m.state, m.reason, m.value, p.fiscal_year, "
        "p.fiscal_quarter, p.calendar_quarter FROM metric_value m "
        "JOIN company c ON c.id = m.company_id AND c.enabled "
        "JOIN fiscal_period p ON p.id = m.period_id "
        "WHERE m.ended_change_set_id IS NULL AND p.end_date <= ("
        "  SELECT max((e.cover->>'end')::date) FROM fact_extraction e "
        "  JOIN filing f ON f.id = e.filing_id WHERE f.company_id = c.id "
        "  AND e.status = 'succeeded' AND e.ended_change_set_id IS NULL "
        "  AND f.accepted_at < :end)",
        end=end,
    )
    values: dict[str, dict[tuple[int, int], dict[str, Row]]] = {}
    for row in rows:
        quarter = (row["fiscal_year"], row["fiscal_quarter"])
        values.setdefault(row["ticker"], {}).setdefault(quarter, {})[row["metric_key"]] = row
    return values


def _quarter_label(quarter: tuple[int, int]) -> str:
    return f"Q{quarter[1]} FY{quarter[0]}"


def _back(quarter: tuple[int, int], count: int) -> tuple[int, int]:
    index = quarter[0] * 4 + quarter[1] - 1 - count
    return index // 4, index % 4 + 1


def _shown(row: Row, name: str, unit: str) -> dict[str, Any]:
    return {
        "evidence": f"M{row['id']}",
        "metric_key": row["metric_key"],
        "name": name,
        "quarter": _quarter_label((row["fiscal_year"], row["fiscal_quarter"])),
        "value": format(row["value"], "f"),
        "shown": format_value(row["value"], unit),
    }


def _signals(
    ticker: str,
    series: Mapping[tuple[int, int], Mapping[str, Row]],
    latest: tuple[int, int],
    config: MetricsConfig,
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for rule in config.signals:
        earlier = _back(latest, 1 if rule.against == "previous_quarter" else 4)
        now, before = series[latest].get(rule.metric), series.get(earlier, {}).get(rule.metric)
        if not now or not before or {now["state"], before["state"]} != {"present"}:
            continue
        change = now["value"] - before["value"]
        if abs(change) < rule.threshold:
            continue
        metric = config.metric(rule.metric)
        better = {"up": change > 0, "down": change < 0}.get(metric.direction)
        found.append(
            {
                "ticker": ticker,
                "metric_key": rule.metric,
                "name": metric.name,
                "direction": "rose" if change > 0 else "fell",
                "tone": "neutral" if better is None else "positive" if better else "negative",
                "change": format(change, "f"),
                "shown_change": format_change(change, metric.unit),
                "against": rule.against,
                "materiality": str(round(abs(change) / rule.threshold, 2)),
                "now": _shown(now, metric.name, metric.unit),
                "before": _shown(before, metric.name, metric.unit),
            }
        )
    return found


def median(values: Sequence[Decimal]) -> Decimal:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _peers(
    connection: Connection,
    values: Mapping[str, Mapping[tuple[int, int], Mapping[str, Row]]],
    config: MetricsConfig,
    reported: set[str],
) -> list[dict[str, Any]]:
    """Each group's latest calendar quarter with two or more members, one table per metric.

    Only groups a company reported in this week. Members that lack the value are named, so
    a table never looks complete when it is not.
    """
    groups = _rows(
        connection,
        "SELECT g.slug, g.name, array_agg(c.ticker ORDER BY c.ticker) AS tickers "
        "FROM peer_group g JOIN company_peer_group m ON m.peer_group_id = g.id "
        "AND m.valid_to IS NULL JOIN company c ON c.id = m.company_id AND c.enabled "
        "GROUP BY g.id ORDER BY g.slug",
    )
    tables: list[dict[str, Any]] = []
    for group in groups:
        if not reported & set(group["tickers"]):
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
                    "shown_median": format_value(middle, metric.unit),
                    "rows": [
                        {"ticker": r["ticker"], **_shown(r, metric.name, metric.unit)} for r in rows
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


def _review(connection: Connection, reported: Sequence[str]) -> list[dict[str, Any]]:
    """Inputs that code refused to use, for the companies that reported this week."""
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
            "quarter": _quarter_label((r["fiscal_year"], r["fiscal_quarter"])),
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


def _hypotheses(connection: Connection) -> list[dict[str, Any]]:
    rows = _rows(
        connection,
        "SELECT DISTINCT ON (h.id) h.slug, h.statement, c.ticker, e.id, e.to_status, "
        "e.judgment, e.explanation FROM hypothesis h JOIN company c ON c.id = h.company_id "
        "JOIN hypothesis_event e ON e.hypothesis_id = h.id ORDER BY h.id, e.id DESC",
    )
    return [
        {
            "evidence": f"H{r['id']}",
            "slug": r["slug"],
            "ticker": r["ticker"],
            "statement": r["statement"],
            "status": r["to_status"],
            "judgment": r["judgment"],
            "explanation": r["explanation"],
        }
        for r in rows
    ]
