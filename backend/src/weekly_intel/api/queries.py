"""Read-only queries behind the endpoints. Nothing here calculates a value."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

from weekly_intel.analyze.config import Metric, MetricsConfig, parse_metrics
from weekly_intel.api import schemas
from weekly_intel.publish.basis import describe, warnings
from weekly_intel.publish.claims import EMPTY, SECTIONS
from weekly_intel.publish.factsheet import median
from weekly_intel.publish.format import format_value

Row = Mapping[str, Any]


def _rows(connection: Connection, sql: str, **params: object) -> list[Row]:
    return [dict(row) for row in connection.execute(text(sql), params).mappings()]


def _quarter(row: Row) -> str:
    return f"Q{row['fiscal_quarter']} FY{row['fiscal_year']}"


def _exact(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def metrics_config(connection: Connection, run_id: int | None = None) -> MetricsConfig | None:
    """The configuration a run used (default: the latest metrics run), from its snapshot."""
    content = connection.execute(
        text(
            "SELECT f.content FROM run r JOIN config_snapshot_file f "
            "ON f.snapshot_id = r.config_snapshot_id AND f.path = 'metrics.yaml' "
            "WHERE r.id = coalesce(:run, (SELECT max(id) FROM run "
            "WHERE stage = 'metrics' AND status = 'succeeded'))"
        ),
        {"run": run_id},
    ).scalar_one_or_none()
    return None if content is None else parse_metrics(content)


def definition(metric: Metric) -> schemas.MetricDefinition:
    return schemas.MetricDefinition(
        key=metric.key,
        name=metric.name,
        category=metric.category,
        unit=metric.unit,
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


def _point(row: Row) -> schemas.MetricPoint:
    return schemas.MetricPoint(
        quarter=_quarter(row),
        period_end=row["end_date"],
        calendar_quarter=row["calendar_quarter"],
        state=row["state"],
        reason=row["reason"],
        value=_exact(row["value"]),
        value_low=_exact(row["value_low"]),
        value_high=_exact(row["value_high"]),
        shown=None if row["value"] is None else format_value(row["value"], row["unit"]),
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
    points: dict[str, list[schemas.MetricPoint]] = {}
    for row in rows:
        points.setdefault(row["metric_key"], []).append(_point(row))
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
    return [schemas.PeerGroup.model_validate(row) for row in rows]


def compare(
    connection: Connection, slug: str, metric_key: str, calendar_quarter: str | None
) -> schemas.PeerComparison | None:
    """One metric across a group, for the fiscal quarters nearest one calendar quarter."""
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
    chosen = {row["ticker"]: row for row in rows if row["calendar_quarter"] == quarter}
    values = [row["value"] for row in chosen.values() if row["state"] == "present"]
    middle = median(values) if len(values) > 1 else None
    names = {c.ticker: c.name for c in companies(connection)}
    ordered = sorted(
        group.tickers,
        key=lambda t: (
            (0, -chosen[t]["value"], t)
            if t in chosen and chosen[t]["state"] == "present"
            else (1, Decimal(0), t)
        ),
    )
    return schemas.PeerComparison(
        group=group,
        metric=definition(metric),
        calendar_quarter=quarter,
        quarters=quarters,
        median=_exact(middle),
        shown_median=None if middle is None else format_value(middle, metric.unit),
        rows=[
            schemas.PeerRow(
                ticker=t, name=names[t], point=_point(chosen[t]) if t in chosen else None
            )
            for t in ordered
        ],
    )


def coverage(connection: Connection) -> list[schemas.CoverageRow]:
    rows = _rows(
        connection,
        "SELECT c.ticker, c.name, "
        "(SELECT count(*) FROM filing f WHERE f.company_id = c.id) AS filings, "
        "(SELECT count(*) FROM filing f WHERE f.company_id = c.id AND "
        "  (f.collection_status = 'failed' OR (SELECT e.status FROM fact_extraction e "
        "   WHERE e.filing_id = f.id "
        "   ORDER BY e.id DESC LIMIT 1) = 'failed')) AS unreadable_filings, "
        "(SELECT coalesce(jsonb_object_agg(state, n), '{}') FROM (SELECT state, count(*) AS n "
        "  FROM coverage_current v WHERE v.company_id = c.id GROUP BY state) s) AS cells "
        "FROM company c WHERE c.enabled ORDER BY c.ticker",
    )
    return [schemas.CoverageRow.model_validate(row) for row in rows]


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
                    "empty_text": EMPTY[number],
                    "claims": [c for c in claims if c["section"] == number],
                }
                for number, title in SECTIONS.items()
            ],
        }
    )


def hypotheses(connection: Connection, event_id: int | None = None) -> list[schemas.Hypothesis]:
    """Every hypothesis with its events, or only the one that ``event_id`` belongs to."""
    rows = _rows(
        connection,
        "SELECT h.id, h.slug, c.ticker, h.statement, h.mechanism, e.id AS event_id, "
        "e.to_status, e.judgment, e.explanation, e.metric_value_id FROM hypothesis h "
        "JOIN company c ON c.id = h.company_id JOIN hypothesis_event e ON e.hypothesis_id = h.id "
        "WHERE CAST(:e AS bigint) IS NULL OR h.id = "
        "  (SELECT hypothesis_id FROM hypothesis_event WHERE id = :e) ORDER BY h.id, e.id",
        e=event_id,
    )
    grouped: dict[int, list[Row]] = {}
    for row in rows:
        grouped.setdefault(row["id"], []).append(row)
    return [
        schemas.Hypothesis(
            slug=events[0]["slug"],
            ticker=events[0]["ticker"],
            statement=events[0]["statement"],
            mechanism=events[0]["mechanism"],
            status=events[-1]["to_status"],
            events=[
                schemas.HypothesisEvent(
                    evidence_id=f"H{e['event_id']}",
                    status=e["to_status"],
                    judgment=e["judgment"],
                    explanation=e["explanation"],
                    metric_evidence_id=f"M{e['metric_value_id']}" if e["metric_value_id"] else None,
                )
                for e in events
            ],
        )
        for events in grouped.values()
    ]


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
    metric = _metric_evidence(connection, identity)
    return metric and schemas.Evidence(id=label, is_synthetic=synthetic, metric=metric)


def _metric_evidence(connection: Connection, identity: int) -> schemas.MetricEvidence | None:
    """A metric back to the facts it came from, whether or not it is still current."""
    found = _rows(
        connection,
        f"SELECT c.ticker, m.metric_key, m.run_id, m.engine_version, "  # noqa: S608 (fixed text)
        f"m.ended_change_set_id IS NULL AS is_current, {_POINT} FROM metric_value m "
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
    inputs = _rows(
        connection,
        "SELECT i.alias, k.key AS concept, i.value, i.fact_id, i.calculation_id, "
        "p.fiscal_year, p.fiscal_quarter FROM metric_input i "
        "JOIN canonical_concept k ON k.id = i.canonical_concept_id "
        "JOIN fiscal_period p ON p.id = i.period_id WHERE i.metric_value_id = :m "
        "ORDER BY p.end_date DESC, i.alias",
        m=identity,
    )
    facts = _rows(
        connection,
        "SELECT i.alias, coalesce(ci.role, 'reported') AS role, x.taxonomy, x.local_name, "
        "f.value, f.decimals_lexical, f.unit, fp.start_date, fp.end_date, f.filing_id "
        "FROM metric_input i LEFT JOIN calculation_input ci "
        "ON ci.calculation_id = i.calculation_id "
        "JOIN fact f ON f.id = coalesce(i.fact_id, ci.fact_id) "
        "JOIN xbrl_concept x ON x.id = f.concept_id JOIN fiscal_period fp ON fp.id = f.period_id "
        "WHERE i.metric_value_id = :m ORDER BY ci.role",
        m=identity,
    )
    filings = _filing_index(connection, {f["filing_id"] for f in facts})
    names = {c.key: c.name for c in config.canonical_concepts}
    return schemas.MetricEvidence(
        ticker=row["ticker"],
        metric=definition(config.metric(row["metric_key"])),
        point=_point(row),
        engine_version=row["engine_version"],
        is_current=row["is_current"],
        inputs=[
            schemas.MetricInput(
                alias=item["alias"],
                concept=names[item["concept"]],
                quarter=_quarter(item),
                source="calculated" if item["calculation_id"] else "reported",
                value=format(item["value"], "f"),
                shown=format_value(item["value"], "USD"),
                facts=[
                    schemas.SourceFact(
                        role=f["role"],
                        concept=f"{f['taxonomy']}:{f['local_name']}",
                        value=format(f["value"], "f"),
                        shown=format_value(f["value"], "USD"),
                        decimals=f["decimals_lexical"],
                        unit=f["unit"],
                        period_start=f["start_date"],
                        period_end=f["end_date"],
                        filing=filings[f["filing_id"]],
                    )
                    for f in facts
                    if f["alias"] == item["alias"]
                ],
            )
            for item in inputs
        ],
    )


def _filing_index(connection: Connection, ids: Iterable[int]) -> dict[int, schemas.Filing]:
    found = _filings(connection, "f.id = ANY(:ids)", ids=sorted(ids))
    return {int(f.evidence_id[1:]): f for f in found}
