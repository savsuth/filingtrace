"""Read-only queries behind the endpoints. A value comes from the database or from the module
that calculates it, never from here."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Connection, text

from weekly_intel.analyze.comparison import FILE as COMPARISON_FILE
from weekly_intel.analyze.comparison import ComparisonConfig, parse_comparison
from weekly_intel.analyze.config import Metric, MetricsConfig, parse_metrics
from weekly_intel.api import schemas
from weekly_intel.db.vintage import histories, vintage
from weekly_intel.publish.basis import describe, missing_quarters, warnings
from weekly_intel.publish.claims import outline
from weekly_intel.publish.company import WrittenReport, set_aside
from weekly_intel.publish.crosscompany import CrossCompany, cross_company
from weekly_intel.publish.factsheet import median, metric_values, next_report
from weekly_intel.publish.format import format_value
from weekly_intel.publish.segments import segment_growth
from weekly_intel.publish.words import in_prose, possessive, sentence
from weekly_intel.reason.hypotheses import as_shown, bearing, explained, limit, outlook
from weekly_intel.validate.crosscheck import QUARTERS

Row = Mapping[str, Any]


CHOSEN = {
    "slug": "chosen",
    "name": "Selected companies",
    "description": "The companies selected for this comparison.",
}


def known(connection: Connection, tickers: list[str]) -> bool:
    return set(tickers) <= {c.ticker for c in companies(connection)}


def _rows(connection: Connection, sql: str, **params: object) -> list[Row]:
    return [dict(row) for row in connection.execute(text(sql), params).mappings()]


def _quarter(row: Row) -> str:
    return f"Q{row['fiscal_quarter']} FY{row['fiscal_year']}"


def _exact(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _snapshot(connection: Connection, path: str, run_id: int | None = None) -> str | None:
    """A configuration file as a run used it (default: the latest metrics run)."""
    return connection.execute(
        text(
            "SELECT f.content FROM run r JOIN config_snapshot_file f "
            "ON f.snapshot_id = r.config_snapshot_id AND f.path = :path "
            "WHERE r.id = coalesce(:run, (SELECT max(id) FROM run "
            "WHERE stage = 'metrics' AND status = 'succeeded'))"
        ),
        {"path": path, "run": run_id},
    ).scalar_one_or_none()


def metrics_config(connection: Connection, run_id: int | None = None) -> MetricsConfig | None:
    content = _snapshot(connection, "metrics.yaml", run_id)
    return None if content is None else parse_metrics(content)


def comparison_config(connection: Connection, metrics: MetricsConfig) -> ComparisonConfig | None:
    content = _snapshot(connection, COMPARISON_FILE)
    return None if content is None else parse_comparison(content, metrics)


def comparison(connection: Connection, chosen: list[str]) -> CrossCompany | None:
    """The core companies, or those that the reader chose, side by side as of now. None before
    `wi compute` read its rules."""
    metrics = metrics_config(connection)
    config = metrics and comparison_config(connection, metrics)
    if metrics is None or config is None:
        return None
    if chosen:
        # A theme names its own companies, whoever is chosen.
        picked = {**CHOSEN, "companies": tuple(chosen), "themes": ()}
        config = config.model_copy(update=picked)
    return cross_company(connection, config, metrics, metric_values(connection, datetime.now(UTC)))


def definition(metric: Metric) -> schemas.MetricDefinition:
    return schemas.MetricDefinition(
        key=metric.key,
        name=metric.name,
        category=metric.category,
        unit=metric.shown_unit,
        formula=metric.formula,
    )


def status(connection: Connection) -> schemas.Status:
    row = _rows(
        connection,
        "SELECT (SELECT coalesce(bool_or(is_synthetic), false) FROM company) AS is_synthetic, "
        "(SELECT count(*) FROM company WHERE enabled) AS companies, "
        "(SELECT count(DISTINCT company_id) FROM fact_extraction e JOIN filing f "
        " ON f.id = e.filing_id WHERE e.status = 'succeeded' AND e.ended_change_set_id IS NULL) "
        " AS companies_with_data, (SELECT count(*) FROM filing) AS filings, "
        "(SELECT max(week_start) FROM briefing) AS latest_briefing_week",
    )[0]
    return schemas.Status(**row)


_COMPANIES = """
SELECT c.id, c.ticker, c.name, c.cik, c.archetype, c.is_synthetic,
  coalesce((SELECT array_agg(g.slug ORDER BY g.slug) FROM company_peer_group m
    JOIN peer_group g ON g.id = m.peer_group_id
    WHERE m.company_id = c.id AND m.valid_to IS NULL), '{}') AS peer_groups,
  (SELECT count(*) FROM filing f WHERE f.company_id = c.id) AS filings,
  (SELECT max(f.accepted_at) FROM filing f WHERE f.company_id = c.id) AS latest_filing,
  (SELECT 'Q' || p.fiscal_quarter || ' FY' || p.fiscal_year FROM metric_value m
    JOIN fiscal_period p ON p.id = m.period_id
    WHERE m.company_id = c.id AND m.ended_change_set_id IS NULL AND m.state = 'present'
    ORDER BY p.end_date DESC LIMIT 1) AS latest_quarter
FROM company c WHERE c.enabled
"""


def companies(connection: Connection) -> list[schemas.Company]:
    rows = _rows(connection, f"{_COMPANIES} ORDER BY c.ticker")
    return [schemas.Company.model_validate(row) for row in rows]


def company(connection: Connection, ticker: str) -> schemas.CompanyDetail | None:
    found = _rows(connection, _COMPANIES + " AND c.ticker = :t", t=ticker.upper())
    if not found:
        return None
    filings = _filings(connection, "c.id = :c ORDER BY f.accepted_at DESC", c=found[0]["id"])
    return schemas.CompanyDetail.model_validate({**found[0], "filing_list": filings})


def _filings(connection: Connection, where: str, **params: object) -> list[schemas.Filing]:
    rows = _rows(
        connection,
        "SELECT f.id, c.ticker, c.cik, c.is_synthetic, f.form, f.accession_no, "  # noqa: S608
        "f.period_of_report, f.accepted_at, e.status, e.error "
        "FROM filing f JOIN company c ON c.id = f.company_id LEFT JOIN LATERAL ("
        "  SELECT status, error FROM fact_extraction WHERE filing_id = f.id "
        f"  ORDER BY id DESC LIMIT 1) e ON true WHERE {where}",
        **params,
    )
    return [
        schemas.Filing(
            evidence_id=f"F{row['id']}",
            ticker=row["ticker"],
            form=row["form"],
            accession_no=row["accession_no"],
            period_end=row["period_of_report"],
            accepted_at=row["accepted_at"],
            extraction=row["status"] or "not extracted",
            error=row["error"],
            url=None
            if row["is_synthetic"]
            else "https://www.sec.gov/Archives/edgar/data/"
            f"{int(row['cik'])}/{row['accession_no'].replace('-', '')}/"
            f"{row['accession_no']}-index.htm",
        )
        for row in rows
    ]


_POINT = (
    "m.id, m.state, m.reason, m.value, m.value_low, m.value_high, m.unit, p.fiscal_year, "
    "p.fiscal_quarter, p.end_date, p.calendar_quarter"
)


def _point(row: Row, metric: Metric) -> schemas.MetricPoint:
    return schemas.MetricPoint(
        quarter=_quarter(row),
        period_end=row["end_date"],
        calendar_quarter=row["calendar_quarter"],
        state=row["state"],
        reason=row["reason"],
        value=_exact(row["value"]),
        value_low=_exact(row["value_low"]),
        value_high=_exact(row["value_high"]),
        shown=None if row["value"] is None else format_value(row["value"], metric.shown_unit),
        evidence_id=f"M{row['id']}",
    )


def metric_series(connection: Connection, ticker: str) -> list[schemas.MetricSeries]:
    config = metrics_config(connection)
    if config is None:
        return []
    rows = _rows(
        connection,
        f"SELECT m.metric_key, {_POINT} FROM metric_value m "  # noqa: S608 (fixed text)
        "JOIN company c ON c.id = m.company_id JOIN fiscal_period p ON p.id = m.period_id "
        "WHERE c.ticker = :t AND m.ended_change_set_id IS NULL AND m.state <> 'not_applicable' "
        "ORDER BY p.end_date",
        t=ticker.upper(),
    )
    known = {m.key: m for m in config.metrics}
    points: dict[str, list[schemas.MetricPoint]] = {}
    for row in rows:
        if row["metric_key"] in known:
            point = _point(row, known[row["metric_key"]])
            points.setdefault(row["metric_key"], []).append(point)
    return [
        schemas.MetricSeries(metric=definition(m), points=points[m.key])
        for m in config.metrics
        if m.key in points
    ]


def metric_definitions(connection: Connection) -> list[schemas.MetricDefinition]:
    config = metrics_config(connection)
    return [] if config is None else [definition(m) for m in config.metrics]


def peer_groups(connection: Connection) -> list[schemas.PeerGroup]:
    rows = _rows(
        connection,
        "SELECT g.slug, g.name, g.description, array_agg(c.ticker ORDER BY c.ticker) AS tickers "
        "FROM peer_group g JOIN company_peer_group m ON m.peer_group_id = g.id "
        "AND m.valid_to IS NULL JOIN company c ON c.id = m.company_id AND c.enabled "
        "GROUP BY g.id ORDER BY g.name",
    )
    groups = [schemas.PeerGroup.model_validate(row) for row in rows]
    metrics = metrics_config(connection)
    core = metrics and comparison_config(connection, metrics)
    if core is None:
        return groups
    first = schemas.PeerGroup(
        slug=core.slug,
        name=core.name,
        description=core.description,
        tickers=list(core.companies),
    )
    return [first, *groups]


def compare(
    connection: Connection,
    slug: str,
    metric_key: str,
    calendar_quarter: str | None,
    chosen: list[str],
) -> schemas.PeerComparison | None:
    """One metric across a group, or across the companies that the reader chose, for the fiscal
    quarters nearest one calendar quarter."""
    if chosen:
        group = schemas.PeerGroup.model_validate({**CHOSEN, "tickers": chosen})
    else:
        group = next((g for g in peer_groups(connection) if g.slug == slug), None)
    config = metrics_config(connection)
    metric = next((m for m in config.metrics if m.key == metric_key), None) if config else None
    if group is None or metric is None:
        return None
    rows = _rows(
        connection,
        f"SELECT c.ticker, {_POINT} FROM metric_value m "  # noqa: S608 (fixed text)
        "JOIN company c ON c.id = m.company_id JOIN fiscal_period p ON p.id = m.period_id "
        "WHERE c.ticker = ANY(:tickers) AND m.metric_key = :k AND m.ended_change_set_id IS NULL "
        "AND p.calendar_quarter IS NOT NULL",
        tickers=group.tickers,
        k=metric_key,
    )
    present: dict[str, int] = {}
    for row in rows:
        present.setdefault(row["calendar_quarter"], 0)
        present[row["calendar_quarter"]] += row["state"] == "present"
    quarters = sorted(present, reverse=True)
    # The latest quarter in which a comparison is possible, unless one was asked for.
    quarter = calendar_quarter or next(
        (q for q in quarters if present[q] > 1), quarters[0] if quarters else None
    )
    at_quarter = {row["ticker"]: row for row in rows if row["calendar_quarter"] == quarter}
    rules = comparison_config(connection, config) if config else None
    limits = {t: rules.limit(t, metric_key) if rules else None for t in group.tickers}
    ranked = {t for t, limit in limits.items() if limit is None or limit.use != "excluded"}
    values = [r["value"] for t, r in at_quarter.items() if r["state"] == "present" and t in ranked]
    shown = sorted(q for q in quarters if quarter is not None and q <= quarter)[-8:]
    at = {(row["ticker"], row["calendar_quarter"]): row for row in rows}
    middle = median(values) if len(values) > 1 else None
    names = {c.ticker: c.name for c in companies(connection)}
    ordered = sorted(
        group.tickers,
        key=lambda t: (
            (0 if t in ranked else 1, -at_quarter[t]["value"], t)
            if t in at_quarter and at_quarter[t]["state"] == "present"
            else (2, Decimal(0), t)
        ),
    )
    return schemas.PeerComparison(
        group=group,
        metric=definition(metric),
        calendar_quarter=quarter,
        quarters=quarters,
        median=_exact(middle),
        shown_median=None if middle is None else format_value(middle, metric.shown_unit),
        rows=[
            schemas.PeerRow(
                ticker=t,
                name=names[t],
                point=_point(at_quarter[t], metric) if t in at_quarter else None,
                limit=limit.why if (limit := limits[t]) else None,
                ranked=t in ranked,
            )
            for t in ordered
        ],
        history_quarters=shown,
        history=[
            schemas.PeerHistory(
                ticker=t,
                points=[_point(at[t, q], metric) if (t, q) in at else None for q in shown],
            )
            for t in ordered
        ],
    )


_CHECK = """CASE
  WHEN v.status = 'contradicted' THEN 'unresolved'
  WHEN v.status = 'validated' THEN 'human_reviewed'
  WHEN v.expected_count = 0 THEN 'not_checked'
  WHEN v.matched_count = v.expected_count THEN 'programmatically_matched'
  WHEN v.matched_count > 0 THEN 'partially_matched'
  ELSE 'unresolved' END"""
"""One word for each figure. A printed value that no stored value matches is unresolved."""


def coverage(connection: Connection) -> list[schemas.CoverageRow]:
    rows = _rows(
        connection,
        "SELECT c.id, c.ticker, c.name, "  # noqa: S608 (fixed text)
        "(SELECT count(*) FROM filing f WHERE f.company_id = c.id) AS filings, "
        "(SELECT count(*) FROM filing f WHERE f.company_id = c.id AND "
        "  (f.collection_status = 'failed' OR (SELECT e.status FROM fact_extraction e "
        "   WHERE e.filing_id = f.id "
        "   ORDER BY e.id DESC LIMIT 1) = 'failed')) AS unreadable_filings, "
        "(SELECT coalesce(jsonb_object_agg(state, n), '{}') FROM (SELECT state, count(*) AS n "
        "  FROM coverage_current v WHERE v.company_id = c.id GROUP BY state) s) AS cells, "
        "(SELECT coalesce(jsonb_object_agg(latest.check, n), '{}') FROM ("
        f"  SELECT {_CHECK} AS check, count(*) AS n "
        "  FROM (SELECT DISTINCT ON (v.figure) v.* FROM metric_validation v "
        "        WHERE v.company_id = c.id ORDER BY v.figure, v.id DESC) v "
        "  WHERE v.status <> 'unsupported' GROUP BY 1) latest) AS checks "
        "FROM company c WHERE c.enabled ORDER BY c.ticker",
    )
    found: list[schemas.CoverageRow] = []
    for row in rows:
        quarters = _rows(
            connection,
            "SELECT DISTINCT p.fiscal_year, p.fiscal_quarter FROM metric_value m "
            "JOIN fiscal_period p ON p.id = m.period_id WHERE m.company_id = :c "
            "AND m.ended_change_set_id IS NULL AND m.state = 'present' "
            "ORDER BY p.fiscal_year, p.fiscal_quarter",
            c=row["id"],
        )
        filings = _rows(
            connection,
            "SELECT f.company_id, f.period_of_report, e.fact_count, e.pending_checks "
            "FROM filing f LEFT JOIN LATERAL (SELECT * FROM fact_extraction x "
            "WHERE x.filing_id = f.id ORDER BY x.id DESC LIMIT 1) e ON true "
            "WHERE f.company_id = :c",
            c=row["id"],
        )
        found.append(
            schemas.CoverageRow.model_validate(
                {
                    **row,
                    "first_quarter": _quarter(quarters[0]) if quarters else None,
                    "latest_quarter": _quarter(quarters[-1]) if quarters else None,
                    "quarters": len(quarters),
                    "missing_quarters": missing_quarters(connection, filings) if filings else [],
                    "facts": sum(f["fact_count"] or 0 for f in filings),
                    "unsupported_facts": sum(set_aside(f["pending_checks"] or ()) for f in filings),
                }
            )
        )
    return found


_BRIEFINGS = """
SELECT DISTINCT ON (b.week_start) b.id, b.week_start, b.revision, b.mode, b.is_synthetic,
  b.is_provisional, b.published_at, b.knowledge_seq, b.dropped_claims, b.llm_call_id, b.markdown,
  b.fact_sheet->'basis' AS basis,
  (SELECT count(*) FROM claim c WHERE c.briefing_id = b.id) AS claims
FROM briefing b
"""


def briefings(connection: Connection) -> list[schemas.BriefingSummary]:
    """The latest revision of every week, newest week first."""
    rows = _rows(connection, _BRIEFINGS + " ORDER BY b.week_start DESC, b.revision DESC")
    return [schemas.BriefingSummary.model_validate(row) for row in rows]


def _latest_briefing(connection: Connection, week: object) -> Row | None:
    found = _rows(
        connection,
        _BRIEFINGS + " WHERE b.week_start = :w ORDER BY b.week_start DESC, b.revision DESC",
        w=week,
    )
    return found[0] if found else None


def briefing_markdown(connection: Connection, week: object) -> str | None:
    row = _latest_briefing(connection, week)
    return None if row is None else row["markdown"]


def briefing(connection: Connection, week: object) -> schemas.Briefing | None:
    row = _latest_briefing(connection, week)
    if row is None:
        return None
    claims = _rows(
        connection,
        "SELECT c.id, c.section, c.label, c.author, c.confidence, o.ticker, c.text, "
        "(SELECT array_agg(coalesce('M' || e.metric_value_id, 'F' || e.filing_id, "
        "  'H' || e.hypothesis_event_id, 'X' || e.fact_id) ORDER BY e.position) "
        "  FROM claim_evidence e WHERE e.claim_id = c.id) AS evidence_ids "
        "FROM claim c LEFT JOIN company o ON o.id = c.company_id "
        "WHERE c.briefing_id = :b ORDER BY c.section, c.position",
        b=row["id"],
    )
    calls = _rows(
        connection,
        "SELECT model_requested, model_returned, prompt_version, simulated FROM llm_call "
        "WHERE id = :i",
        i=row["llm_call_id"],
    )
    sheet = connection.execute(
        text("SELECT fact_sheet FROM briefing WHERE id = :b"), {"b": row["id"]}
    ).scalar_one()
    return schemas.Briefing.model_validate(
        {
            **row,
            "warnings": warnings(row["basis"]) if row["basis"] else [],
            "basis": describe(row["basis"]) if row["basis"] else [],
            "model_call": calls[0] if calls else None,
            "sections": [
                {
                    "number": number,
                    "title": title,
                    "empty_text": empty,
                    "claims": [c for c in claims if c["section"] == number],
                }
                for number, title, empty in outline(sheet)
            ],
        }
    )


def segments(connection: Connection, ticker: str) -> list[schemas.SegmentReport]:
    """One entry per report that gives revenue by segment, newest first."""
    found: list[schemas.SegmentReport] = []
    where = (
        "c.ticker = :t AND e.status = 'succeeded' AND f.form IN ('10-K', '10-Q') "
        "ORDER BY f.accepted_at DESC"
    )
    for filing in _filings(connection, where, t=ticker.upper()):
        report = segment_growth(connection, int(filing.evidence_id[1:]))
        if report is not None:
            found.append(
                schemas.SegmentReport(
                    filing=filing,
                    period_start=report["period"]["start"],
                    period_end=report["period"]["end"],
                    withheld=report["withheld"],
                    segments=[schemas.SegmentGrowth.model_validate(s) for s in report["segments"]],
                )
            )
    return found


def _citations(connection: Connection, column: str, ids: Iterable[int]) -> list[schemas.Citation]:
    """Where the latest revision of any briefing rests on one of these rows."""
    rows = _rows(
        connection,
        "SELECT DISTINCT b.week_start, c.section, c.position, c.text FROM claim_evidence e "  # noqa: S608 (fixed column names)
        "JOIN claim c ON c.id = e.claim_id JOIN briefing b ON b.id = c.briefing_id "
        f"WHERE e.{column} = ANY(:ids) AND b.revision = (SELECT max(revision) FROM briefing o "
        "  WHERE o.week_start = b.week_start) ORDER BY b.week_start DESC, c.section, c.position",
        ids=sorted(ids),
    )
    return [schemas.Citation.model_validate(row) for row in rows]


def hypotheses(connection: Connection, event_id: int | None = None) -> list[schemas.Hypothesis]:
    """Every hypothesis with its events, or only the one that ``event_id`` belongs to."""
    rows = _rows(
        connection,
        "SELECT h.id, h.slug, c.ticker, h.statement, h.mechanism, h.test, h.identified_on, "
        "h.resolve_by, e.id AS event_id, e.kind, e.from_status, e.to_status, e.judgment, "
        "e.explanation, e.reason, e.confidence, e.supporting, e.contradicting, e.neutral, "
        "e.observed_at, e.metric_value_id, m.metric_key, m.value, o.ticker AS metric_ticker, "
        "o.name AS metric_company, c.name, p.fiscal_year, p.fiscal_quarter, "
        "ARRAY(SELECT DISTINCT f.filing_id FROM metric_input i LEFT JOIN calculation_input ci "
        "  ON ci.calculation_id = i.calculation_id JOIN fact f "
        "  ON f.id = coalesce(i.fact_id, ci.fact_id) "
        "  WHERE i.metric_value_id = e.metric_value_id ORDER BY f.filing_id) AS filings "
        "FROM hypothesis h "
        "JOIN company c ON c.id = h.company_id JOIN hypothesis_event e ON e.hypothesis_id = h.id "
        "LEFT JOIN metric_value m ON m.id = e.metric_value_id "
        "LEFT JOIN fiscal_period p ON p.id = m.period_id "
        "LEFT JOIN company o ON o.id = m.company_id "
        "WHERE CAST(:e AS bigint) IS NULL OR h.id = "
        "  (SELECT hypothesis_id FROM hypothesis_event WHERE id = :e) ORDER BY h.id, e.id",
        e=event_id,
    )
    config = metrics_config(connection)
    measures = {m.key: m for m in config.metrics} if config else {}
    grouped: dict[int, list[Row]] = {}
    for row in rows:
        said = explained(row, measures.get(row["metric_key"]))
        grouped.setdefault(row["id"], []).append({**row, "explanation": said})
    return [_hypothesis(connection, config, events) for events in grouped.values()]


def _hypothesis(
    connection: Connection, config: MetricsConfig | None, events: list[Row]
) -> schemas.Hypothesis:
    first, last = events[0], events[-1]
    test: dict[str, Any] = first["test"]
    resolution: dict[str, Any] = test.get("resolution", {})

    def words(rule: Mapping[str, Any]) -> str:
        known = config.metrics if config else ()
        metric = next((m for m in known if m.key == rule["metric"]), None)
        if metric is None:
            return f"{rule['metric']} {rule['comparison']} {rule['threshold']}"
        held = limit(Decimal(rule["threshold"]), metric.shown_unit)
        return f"{in_prose(metric.name)} {rule['comparison']} {held}"

    supporting, contradicting = bearing(events)
    is_open = last["to_status"] not in ("confirmed", "rejected", "inconclusive")
    more, fewer = (
        outlook(test, last["supporting"] or 0, last["contradicting"] or 0)
        if is_open and resolution
        else (None, None)
    )
    report = next_report(connection, first["ticker"])
    names = {r["ticker"]: r["name"] for r in _rows(connection, "SELECT ticker, name FROM company")}
    return schemas.Hypothesis(
        supporting=[schemas.Bearing.model_validate(b) for b in supporting],
        contradicting=[schemas.Bearing.model_validate(b) for b in contradicting],
        strengthened_by=more,
        invalidated_by=fewer,
        next_observation=report[0] if is_open and report else None,
        slug=first["slug"],
        ticker=first["ticker"],
        statement=first["statement"],
        mechanism=first["mechanism"],
        status=last["to_status"],
        confidence=last["confidence"],
        identified_on=first["identified_on"],
        resolve_by=first["resolve_by"],
        metric_key=test["metric"],
        test=sentence(words(test)),
        confirm_after=resolution.get("confirm_after"),
        reject_after=resolution.get("reject_after"),
        indicators=[
            f"{possessive(names.get(i['ticker'], first['name']))} {words(i)} {i['bearing']} it"
            for i in test.get("indicators", ())
        ],
        events=[
            schemas.HypothesisEvent(
                evidence_id=f"H{e['event_id']}",
                kind=e["kind"],
                from_status=e["from_status"],
                status=e["to_status"],
                judgment=e["judgment"],
                explanation=as_shown(e["explanation"]),
                reason=as_shown(e["reason"]),
                confidence=e["confidence"],
                supporting=e["supporting"],
                contradicting=e["contradicting"],
                neutral=e["neutral"],
                observed_at=e["observed_at"],
                metric_evidence_id=f"M{e['metric_value_id']}" if e["metric_value_id"] else None,
                filing_ids=[f"F{i}" for i in e["filings"]],
            )
            for e in events
        ],
        cited_by=_citations(connection, "hypothesis_event_id", {e["event_id"] for e in events}),
    )


def evidence(connection: Connection, kind: str, identity: int) -> schemas.Evidence | None:
    synthetic = status(connection).is_synthetic
    label = f"{kind}{identity}"
    if kind == "F":
        found = _filings(connection, "f.id = :i", i=identity)
        return (
            schemas.Evidence(id=label, is_synthetic=synthetic, filing=found[0]) if found else None
        )
    if kind == "H":
        ledger = hypotheses(connection, identity)
        return (
            schemas.Evidence(id=label, is_synthetic=synthetic, hypothesis=ledger[0])
            if ledger
            else None
        )
    if kind == "X":
        fact = _fact_evidence(connection, identity)
        return fact and schemas.Evidence(id=label, is_synthetic=synthetic, fact=fact)
    if kind == "C":
        calculation = _calculation_evidence(connection, identity)
        return calculation and schemas.Evidence(
            id=label, is_synthetic=synthetic, calculation=calculation
        )
    metric = _metric_evidence(connection, identity)
    return metric and schemas.Evidence(id=label, is_synthetic=synthetic, metric=metric)


_FACT = (
    "x.taxonomy, x.local_name, f.id, f.company_id, f.concept_id, f.period_id, "
    "f.dimension_set_id, f.value, f.decimals_lexical, f.unit, fp.start_date, fp.end_date, "
    "f.filing_id"
)


def _source_facts(connection: Connection, facts: list[Row]) -> list[schemas.SourceFact]:
    """Facts of one company as filed, each with the version it replaced."""
    if not facts:
        return []
    filed = histories(connection, facts[0]["company_id"])
    first = {
        f["id"]: vintage(filed[f["concept_id"], f["period_id"], f["unit"]])
        for f in facts
        if f["dimension_set_id"] == 0
        and (f["concept_id"], f["period_id"], f["unit"]) in filed  # its extraction may have ended
    }
    filings = _filing_index(
        connection,
        {f["filing_id"] for f in facts} | {v.first.filing_id for v in first.values()},
    )
    found: list[schemas.SourceFact] = []
    for f in facts:
        history = first.get(f["id"])
        restated = history is not None and history.restated is not None
        found.append(
            schemas.SourceFact(
                role=f.get("role", "reported"),
                concept=f"{f['taxonomy']}:{f['local_name']}",
                value=format(f["value"], "f"),
                shown=_filed(f["value"], f["unit"]),
                decimals=f["decimals_lexical"],
                unit=f["unit"],
                period_start=f["start_date"],
                period_end=f["end_date"],
                filing=filings[f["filing_id"]],
                original=schemas.FiledValue(
                    value=format(history.first.value, "f"),
                    shown=_filed(history.first.value, f["unit"]),
                    filing=filings[history.first.filing_id],
                )
                if history is not None and restated and history.first.value != f["value"]
                else None,
            )
        )
    return found


_FILED_UNITS = {
    "iso4217:USD": "USD",
    "iso4217:USD/xbrli:shares": "USD/share",
    "xbrli:shares": "shares",
}


def _filed(value: Decimal, unit: str) -> str:
    """An amount in the unit it was filed in. One without a format of its own stays as it is."""
    if unit in _FILED_UNITS:
        return format_value(value, _FILED_UNITS[unit])
    name = unit.rpartition(":")[2]
    return f"{value:f}" if name == "pure" else f"{value:f} {name}"


def _fact_evidence(connection: Connection, identity: int) -> schemas.FactEvidence | None:
    rows = _rows(
        connection,
        f"SELECT {_FACT}, c.ticker, e.ended_change_set_id IS NOT NULL AS ended, "  # noqa: S608 (fixed text)
        "(SELECT string_agg(m.local_name, ', ' ORDER BY m.local_name) "
        "  FROM dimension_set_member d JOIN xbrl_concept m ON m.id = d.member_concept_id "
        "  WHERE d.dimension_set_id = f.dimension_set_id) AS members FROM fact f "
        "JOIN company c ON c.id = f.company_id JOIN fact_extraction e ON e.id = f.extraction_id "
        "JOIN xbrl_concept x ON x.id = f.concept_id JOIN fiscal_period fp ON fp.id = f.period_id "
        "WHERE f.id = :i",
        i=identity,
    )
    if not rows:
        return None
    row = rows[0]
    limits: list[str] = []
    if row["ended"]:
        limits.append("The filing was read again since. This is the earlier reading.")
    if row["members"]:
        limits.append("A part of the consolidated amount.")
    return schemas.FactEvidence(
        ticker=row["ticker"],
        fact=_source_facts(connection, rows)[0],
        segment=row["members"],
        limitations=limits,
        cited_by=_citations(connection, "fact_id", {identity}),
    )


def _calculation_evidence(
    connection: Connection, identity: int
) -> schemas.CalculationEvidence | None:
    rows = _rows(
        connection,
        "SELECT c.ticker, k.key, a.value, s.unit, p.fiscal_year, p.fiscal_quarter, "
        "p.start_date, p.end_date, a.ended_change_set_id IS NULL AS is_current "
        "FROM calculation a JOIN calculation_subject s ON s.id = a.subject_id "
        "JOIN company c ON c.id = a.company_id JOIN fiscal_period p ON p.id = a.period_id "
        "JOIN concept_map x ON x.concept_id = s.concept_id "
        "JOIN canonical_concept k ON k.id = x.canonical_concept_id WHERE a.id = :i",
        i=identity,
    )
    if not rows:
        return None
    row = rows[0]
    facts = _rows(
        connection,
        f"SELECT i.role, {_FACT} FROM calculation_input i "  # noqa: S608 (fixed text)
        "JOIN fact f ON f.id = i.fact_id JOIN xbrl_concept x ON x.id = f.concept_id "
        "JOIN fiscal_period fp ON fp.id = f.period_id "
        "WHERE i.calculation_id = :i ORDER BY i.role",
        i=identity,
    )
    config, key = metrics_config(connection), str(row["key"])
    concepts = config.canonical_concepts if config else ()
    return schemas.CalculationEvidence(
        ticker=row["ticker"],
        name=next((c.name for c in concepts if c.key == key), key),
        quarter=_quarter(row),
        period_start=row["start_date"],
        period_end=row["end_date"],
        value=format(row["value"], "f"),
        shown=_filed(row["value"], row["unit"]),
        is_current=row["is_current"],
        validation=validations(connection, row["ticker"]).get(key),
        facts=_source_facts(connection, facts),
    )


def validations(connection: Connection, ticker: str) -> dict[str, schemas.FigureValidation]:
    rows = _rows(
        connection,
        "SELECT DISTINCT ON (v.figure) v.figure, v.status, v.reason, v.evidence_origin AS origin, "  # noqa: S608 (fixed)
        f"{_CHECK} AS check, v.status <> 'unsupported' AS applies, "
        "v.expected_count AS compared, v.matched_count AS matched "
        "FROM metric_validation v JOIN company c ON c.id = v.company_id AND c.ticker = :t "
        "ORDER BY v.figure, v.id DESC",
        t=ticker,
    )
    return {row["figure"]: schemas.FigureValidation.model_validate(row) for row in rows}


_UNITS: Mapping[str, Literal["USD", "USD/share", "shares"]] = {
    "monetary": "USD",
    "per_share": "USD/share",
    "shares": "shares",
}


def figures(connection: Connection, ticker: str) -> list[schemas.FigureSeries]:
    """In the order of the configuration, oldest quarter first."""
    config = metrics_config(connection)
    company_id = connection.execute(
        text("SELECT id FROM company WHERE ticker = :t"), {"t": ticker}
    ).scalar_one()
    rows = sorted(_rows(connection, QUARTERS, c=company_id), key=lambda r: r["end_date"])
    found: list[schemas.FigureSeries] = []
    for concept in config.canonical_concepts if config else ():
        unit = _UNITS.get(concept.unit_kind)
        points = [
            schemas.FigurePoint(
                quarter=_quarter(r),
                period_end=r["end_date"],
                value=format(r["value"], "f"),
                shown=format_value(r["value"], unit),
                evidence_id=r["evidence"],
            )
            for r in rows
            if r["name"] == concept.key and unit is not None
        ]
        if points and unit is not None:
            found.append(
                schemas.FigureSeries(key=concept.key, name=concept.name, unit=unit, points=points)
            )
    return found


def report(connection: Connection, directory: Path, ticker: str) -> schemas.CompanyReport | None:
    path = directory / ticker.lower() / "report.json"
    if not path.is_file():
        return None
    written = WrittenReport.model_validate_json(path.read_bytes())
    read = _rows(
        connection,
        "SELECT f.accession_no FROM filing f JOIN company c ON c.id = f.company_id "
        "AND c.ticker = :t JOIN fact_extraction e ON e.filing_id = f.id "
        "AND e.status = 'succeeded' AND e.ended_change_set_id IS NULL",
        t=ticker,
    )
    current = {r["accession_no"] for r in read} == set(written.filings)
    return schemas.CompanyReport(is_current=current, report=written)


def _metric_evidence(connection: Connection, identity: int) -> schemas.MetricEvidence | None:
    """A metric back to the facts it came from, whether or not it is still current."""
    found = _rows(
        connection,
        f"SELECT c.ticker, m.metric_key, m.run_id, m.engine_version, "  # noqa: S608 (fixed text)
        f"m.ended_change_set_id IS NULL AS is_current, {_POINT}, "
        "coalesce((SELECT array_agg(g.slug ORDER BY g.slug) FROM company_peer_group n "
        "  JOIN peer_group g ON g.id = n.peer_group_id "
        "  WHERE n.company_id = c.id AND n.valid_to IS NULL), '{}') AS peer_groups, "
        "'captive_finance' = ANY(c.flags) AS captive_finance FROM metric_value m "
        "JOIN company c ON c.id = m.company_id JOIN fiscal_period p ON p.id = m.period_id "
        "WHERE m.id = :m",
        m=identity,
    )
    if not found:
        return None
    row = found[0]
    config = metrics_config(connection, row["run_id"])
    if config is None:  # impossible while a metrics run needs a snapshot
        raise LookupError(f"metric value {identity} has no configuration")
    metric = config.metric(row["metric_key"])
    inputs = _rows(
        connection,
        "SELECT i.alias, k.key AS concept, k.unit_kind, i.value, i.fact_id, i.calculation_id, "
        "p.fiscal_year, p.fiscal_quarter FROM metric_input i "
        "JOIN canonical_concept k ON k.id = i.canonical_concept_id "
        "JOIN fiscal_period p ON p.id = i.period_id WHERE i.metric_value_id = :m "
        "ORDER BY p.end_date DESC, i.alias",
        m=identity,
    )
    facts = _rows(
        connection,
        f"SELECT i.alias, coalesce(ci.role, 'reported') AS role, {_FACT} "  # noqa: S608 (fixed text)
        "FROM metric_input i LEFT JOIN calculation_input ci "
        "ON ci.calculation_id = i.calculation_id "
        "JOIN fact f ON f.id = coalesce(i.fact_id, ci.fact_id) "
        "JOIN xbrl_concept x ON x.id = f.concept_id JOIN fiscal_period fp ON fp.id = f.period_id "
        "WHERE i.metric_value_id = :m ORDER BY ci.role",
        m=identity,
    )
    sources: dict[str, list[schemas.SourceFact]] = {}
    for fact, source in zip(facts, _source_facts(connection, facts), strict=True):
        sources.setdefault(fact["alias"], []).append(source)
    names = {c.key: c.name for c in config.canonical_concepts}
    checked = validations(connection, row["ticker"])
    return schemas.MetricEvidence(
        ticker=row["ticker"],
        metric=definition(metric),
        point=_point(row, metric),
        engine_version=row["engine_version"],
        is_current=row["is_current"],
        validation=checked.get(row["metric_key"]),
        limitations=_limitations(row, inputs, sources, checked),
        peer_groups=row["peer_groups"],
        cited_by=_citations(connection, "metric_value_id", {identity}),
        inputs=[
            schemas.MetricInput(
                alias=item["alias"],
                concept=names[item["concept"]],
                validation=checked.get(item["concept"]),
                quarter=_quarter(item),
                source="calculated" if item["calculation_id"] else "reported",
                value=format(item["value"], "f"),
                shown=format_value(
                    item["value"], "shares" if item["unit_kind"] == "shares" else "USD"
                ),
                facts=sources[item["alias"]],
            )
            for item in inputs
        ],
    )


def _matched(validation: schemas.FigureValidation | None) -> bool:
    return (
        validation is not None
        and validation.origin != "synthetic"
        and validation.check in ("human_reviewed", "programmatically_matched")
    )


def _limitations(
    row: Row,
    inputs: list[Row],
    sources: Mapping[str, list[schemas.SourceFact]],
    checked: Mapping[str, schemas.FigureValidation],
) -> list[str]:
    """What a reader should know before relying on the value."""
    found: list[str] = []
    if not row["is_current"]:
        found.append("Superseded: an input was restated or the calculation rule was revised.")
    if row["captive_finance"]:
        found.append(
            "The consolidated accounts include a financing business, which distorts comparisons "
            "of debt, cash flow and margins with other companies."
        )
    unchecked = sorted(
        {i["concept"].replace("_", " ") for i in inputs if not _matched(checked.get(i["concept"]))}
    )
    if unchecked:
        found.append(f"Not matched to a printed filing: {', '.join(unchecked)}.")

    def named(chosen: Iterable[Row]) -> str:
        quarters: dict[str, list[str]] = {}
        for i in chosen:
            quarters.setdefault(i["concept"].replace("_", " "), []).append(_quarter(i))
        return ", ".join(f"{concept} ({', '.join(q)})" for concept, q in quarters.items())

    if derived := [i for i in inputs if i["calculation_id"]]:
        found.append(
            "Calculated as the difference between two reported periods, because the quarter is not "
            f"reported separately: {named(derived)}."
        )
    if restated := [i for i in inputs if any(f.original for f in sources[i["alias"]])]:
        found.append(
            f"Based on restated amounts, which differ from those first reported: {named(restated)}."
        )
    return found


def _filing_index(connection: Connection, ids: Iterable[int]) -> dict[int, schemas.Filing]:
    found = _filings(connection, "f.id = ANY(:ids)", ids=sorted(ids))
    return {int(f.evidence_id[1:]): f for f in found}
