"""Store extracted claims, and end every current row a new claim displaces.

Facts are immutable (ADR 0001, 5.3). Which claim is current is decided when reading: the
one from the latest filing whose extraction has not ended. What rests on a displaced claim
(derived quarters, coverage, metrics) ends in the same change set; the database refuses the
commit otherwise (7.5).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Connection, text

from weekly_intel.db.knowledge import ChangeSet
from weekly_intel.extract.calendar import Cover, build_calendar
from weekly_intel.extract.facts import ClaimKey, ConceptRef, ExtractedInstance, ExtractionError
from weekly_intel.extract.filing_taxonomy import RESOLVER_VERSION, FilingTaxonomy
from weekly_intel.extract.intervals import Reported
from weekly_intel.extract.periods import (
    FiscalCalendar,
    InvalidCalendarError,
    ResolvedPeriod,
    UnresolvablePeriodError,
    resolve_duration,
    resolve_instant,
)


@dataclass(frozen=True)
class FilingDocumentRef:
    """The filing and the instance document an extraction reads."""

    filing_id: int
    company_id: int
    filed_at: datetime  # SEC acceptance time
    filename: str
    document_id: int


@dataclass(frozen=True)
class ExtractionVersions:
    run_id: int
    extractor: str
    taxonomy_registry: str


# --- Concepts and dimensions -------------------------------------------------------------


def concept_ids(
    connection: Connection, change_set_id: int, company_id: int, concepts: Iterable[ConceptRef]
) -> dict[ConceptRef, tuple[int, int]]:
    """``(id, owner_key)`` of every concept, inserting the new ones."""
    wanted = sorted(set(concepts))
    if not wanted:
        return {}
    connection.execute(
        text(
            "INSERT INTO xbrl_concept (taxonomy, company_id, local_name, created_change_set_id) "
            "VALUES (:t, :c, :n, :cs) ON CONFLICT (taxonomy, owner_key, local_name) DO NOTHING"
        ),
        [
            {
                "t": c.taxonomy,
                "c": company_id if c.extension else None,
                "n": c.local_name,
                "cs": change_set_id,
            }
            for c in wanted
        ],
    )
    rows = connection.execute(
        text(
            "SELECT taxonomy, local_name, owner_key, id FROM xbrl_concept "
            "WHERE owner_key IN (0, :c) AND local_name = ANY(:names)"
        ),
        {"c": company_id, "names": [c.local_name for c in wanted]},
    )
    found = {(t, n, owner != 0): (int(i), int(owner)) for t, n, owner, i in rows}
    return {c: found[(c.taxonomy, c.local_name, c.extension)] for c in wanted}


def _dimension_key(dimensions: Sequence[tuple[ConceptRef, ConceptRef]]) -> str:
    return "|".join(f"{axis}={member}" for axis, member in dimensions)


def _dimension_sets(
    connection: Connection,
    change_set_id: int,
    company_id: int,
    sets: Iterable[tuple[tuple[ConceptRef, ConceptRef], ...]],
    concepts: Mapping[ConceptRef, tuple[int, int]],
) -> dict[tuple[tuple[ConceptRef, ConceptRef], ...], tuple[int, int]]:
    ids: dict[tuple[tuple[ConceptRef, ConceptRef], ...], tuple[int, int]] = {(): (0, 0)}
    for dimensions in sorted(set(sets) - {()}):
        key = _dimension_key(dimensions)
        # S3: the owner is the company exactly when an axis or member is an extension.
        owner = company_id if any(c.extension for pair in dimensions for c in pair) else 0
        new = connection.execute(
            text(
                "INSERT INTO dimension_set (key, owner_key, created_change_set_id) "
                "VALUES (:k, :o, :cs) ON CONFLICT (key) DO NOTHING RETURNING id"
            ),
            {"k": key, "o": owner, "cs": change_set_id},
        ).scalar_one_or_none()
        if new is None:
            new = connection.execute(
                text("SELECT id FROM dimension_set WHERE key = :k"), {"k": key}
            ).scalar_one()
        else:
            for axis, member in dimensions:
                connection.execute(
                    text(
                        "INSERT INTO dimension_set_member (dimension_set_id, set_owner_key, "
                        "axis_concept_id, axis_owner_key, member_concept_id, member_owner_key) "
                        "VALUES (:d, :o, :a, :ao, :m, :mo)"
                    ),
                    {
                        "d": new,
                        "o": owner,
                        "a": concepts[axis][0],
                        "ao": concepts[axis][1],
                        "m": concepts[member][0],
                        "mo": concepts[member][1],
                    },
                )
        ids[dimensions] = (int(new), owner)
    return ids


# --- Periods -----------------------------------------------------------------------------


def _resolve(
    calendar: FiscalCalendar | None, start: date | None, end: date
) -> ResolvedPeriod | None:
    if calendar is None:
        return None
    try:
        if start is None:
            return resolve_instant(calendar, end)
        return resolve_duration(calendar, start, end)
    except UnresolvablePeriodError:
        return None


def _labels(resolved: ResolvedPeriod | None) -> dict[str, Any]:
    if resolved is None:  # dates the calendar does not know stay unlabelled, never guessed
        return {"kind": "other", "fy": None, "fq": None, "weeks": None, "cq": None}
    return {
        "kind": resolved.kind,
        "fy": resolved.fiscal_year,
        "fq": resolved.fiscal_quarter,
        "weeks": resolved.weeks,
        "cq": resolved.calendar_quarter,
    }


def period_ids(
    connection: Connection,
    company_id: int,
    calendar: FiscalCalendar | None,
    dates: Iterable[tuple[date | None, date]],
) -> dict[tuple[date | None, date], int]:
    rows = [
        {"c": company_id, "s": start, "e": end, **_labels(_resolve(calendar, start, end))}
        for start, end in set(dates)
    ]
    if rows:
        connection.execute(
            text(
                "INSERT INTO fiscal_period (company_id, kind, fiscal_year, fiscal_quarter, "
                "start_date, end_date, weeks, calendar_quarter) "
                "VALUES (:c, :kind, :fy, :fq, :s, :e, :weeks, :cq) "
                "ON CONFLICT (company_id, start_date, end_date) DO NOTHING"
            ),
            rows,
        )
    found = connection.execute(
        text("SELECT start_date, end_date, id FROM fiscal_period WHERE company_id = :c"),
        {"c": company_id},
    )
    return {(start, end): int(i) for start, end, i in found}


def label_periods(connection: Connection, company_id: int, calendar: FiscalCalendar) -> int:
    """Label ``other`` periods the calendar now covers; return how many."""
    rows = connection.execute(
        text(
            "SELECT id, start_date, end_date FROM fiscal_period "
            "WHERE company_id = :c AND kind = 'other'"
        ),
        {"c": company_id},
    ).all()
    updates = [
        {"id": i, **_labels(resolved)}
        for i, start, end in rows
        if (resolved := _resolve(calendar, start, end)) is not None
    ]
    if updates:
        connection.execute(
            text(
                "UPDATE fiscal_period SET kind = :kind, fiscal_year = :fy, fiscal_quarter = :fq, "
                "weeks = :weeks, calendar_quarter = :cq WHERE id = :id"
            ),
            updates,
        )
    return len(updates)


def _cover_json(cover: Cover) -> dict[str, Any]:
    stated = cover.stated_fiscal_year
    return {
        "fiscal_year": cover.fiscal_year,
        "quarter": cover.quarter,
        "start": cover.start.isoformat(),
        "end": cover.end.isoformat(),
        "durations": [[s.isoformat(), e.isoformat()] for s, e in cover.durations],
        **({} if stated is None else {"stated_fiscal_year": stated}),
    }


def stored_covers(connection: Connection, company_id: int) -> list[Cover]:
    """The cover evidence of every current extraction of the company."""
    rows = connection.execute(
        text(
            "SELECT e.cover FROM fact_extraction e JOIN filing f ON f.id = e.filing_id "
            "WHERE f.company_id = :c AND e.status = 'succeeded' "
            "AND e.ended_change_set_id IS NULL ORDER BY f.accepted_at, f.accession_no"
        ),
        {"c": company_id},
    ).scalars()
    return [
        Cover(
            fiscal_year=int(row["fiscal_year"]),
            quarter=row["quarter"],
            start=date.fromisoformat(row["start"]),
            end=date.fromisoformat(row["end"]),
            durations=tuple(
                (date.fromisoformat(s), date.fromisoformat(e)) for s, e in row["durations"]
            ),
        )
        for row in rows
    ]


def company_calendar(connection: Connection, company_id: int) -> FiscalCalendar | None:
    covers = stored_covers(connection, company_id)
    return build_calendar(covers) if covers else None


# --- Extractions -------------------------------------------------------------------------


def store_failure(
    change_set: ChangeSet,
    source: FilingDocumentRef,
    versions: ExtractionVersions,
    started_at: datetime,
    error: str,
    taxonomy: FilingTaxonomy | None = None,
) -> int:
    """Record that a filing could not be read. A previous good extraction stays current."""
    extraction_id = _insert_extraction(
        change_set,
        source,
        versions,
        started_at,
        {"status": "failed", "error": error},
    )
    if taxonomy is not None:
        _insert_taxonomy(change_set, extraction_id, versions, taxonomy)
    return extraction_id


def _insert_taxonomy(
    change_set: ChangeSet, extraction_id: int, versions: ExtractionVersions, found: FilingTaxonomy
) -> None:
    """How far the filing's taxonomy resolved, from which documents, and what was found."""
    change_set.connection.execute(
        text(
            "INSERT INTO taxonomy_resolution (extraction_id, run_id, resolver_version, status, "
            "entry_point, fingerprint, documents, findings, relationships, defaults, "
            "created_change_set_id) VALUES (:e, :run, :version, :status, :entry, :fingerprint, "
            "CAST(:documents AS jsonb), CAST(:findings AS jsonb), CAST(:relationships AS jsonb), "
            "CAST(:defaults AS jsonb), :cs)"
        ),
        {
            "e": extraction_id,
            "run": versions.run_id,
            "version": RESOLVER_VERSION,
            "status": found.status,
            "entry": found.entry_point,
            "fingerprint": found.fingerprint,
            "documents": json.dumps([d.as_json() for d in found.documents]),
            "findings": json.dumps([f.as_json() for f in found.findings]),
            "relationships": json.dumps(dict(found.relationships)),
            "defaults": json.dumps(dict(found.defaults)),
            "cs": change_set.id,
        },
    )


def store_extraction(
    change_set: ChangeSet,
    source: FilingDocumentRef,
    versions: ExtractionVersions,
    started_at: datetime,
    instance: ExtractedInstance,
) -> int:
    """Store a read instance, replace the filing's previous extraction, end dependents."""
    connection = change_set.connection
    try:
        calendar = build_calendar([*stored_covers(connection, source.company_id), instance.cover])
    except InvalidCalendarError as exc:
        raise ExtractionError("calendar_conflict", str(exc)) from exc
    previous = connection.execute(
        text(
            "SELECT id FROM fact_extraction WHERE filing_id = :f AND status = 'succeeded' "
            "AND ended_change_set_id IS NULL"
        ),
        {"f": source.filing_id},
    ).scalar_one_or_none()
    new_id = int(
        connection.execute(
            text("SELECT nextval(pg_get_serial_sequence('fact_extraction', 'id'))")
        ).scalar_one()
    )
    if previous is not None:
        connection.execute(
            text(
                "UPDATE fact_extraction SET ended_change_set_id = :cs, "
                "ended_reason = 'superseded', superseded_by = :new WHERE id = :old"
            ),
            {"cs": change_set.id, "new": new_id, "old": previous},
        )
    _insert_extraction(
        change_set,
        source,
        versions,
        started_at,
        {
            "id": new_id,
            "status": "succeeded",
            "fact_count": len(instance.facts),
            "nil_count": instance.nil_count,
            "duplicate_count": instance.duplicate_count,
            "non_numeric_count": instance.non_numeric_count,
            "rejected_count": len(instance.rejections),
            "pending_checks": list(instance.pending_checks),
            "cover": _cover_json(instance.cover),
        },
    )
    _insert_taxonomy(change_set, new_id, versions, instance.taxonomy)
    keys = [f.key for f in instance.facts] + [r.key for r in instance.rejections]
    columns = _claim_columns(change_set, source, calendar, new_id, keys)
    if instance.facts:
        connection.execute(
            text(
                f"INSERT INTO fact ({_CLAIM_COLUMNS}, value_lexical, value, decimals_lexical, "  # noqa: S608
                f"decimals, value_low, value_high) VALUES ({_CLAIM_PARAMS}, :value_lexical, "
                ":value, :decimals_lexical, :decimals, :value_low, :value_high)"
            ),
            [
                {
                    **columns[f.key],
                    "context_ref": f.context_ref,
                    "value_lexical": f.value_lexical,
                    "value": f.value,
                    "decimals_lexical": f.decimals_lexical,
                    "decimals": f.decimals,
                    "value_low": Reported(f.value, f.decimals).low,
                    "value_high": Reported(f.value, f.decimals).high,
                }
                for f in instance.facts
            ],
        )
    if instance.rejections:
        connection.execute(
            text(
                f"INSERT INTO fact_rejection ({_CLAIM_COLUMNS}, reason) "  # noqa: S608
                f"VALUES ({_CLAIM_PARAMS}, :reason)"
            ),
            [
                {**columns[r.key], "context_ref": r.context_ref, "reason": r.reason}
                for r in instance.rejections
            ],
        )
    connection.execute(
        text(
            "INSERT INTO filing_namespace (filing_id, namespace_uri, taxonomy, release, "
            "created_change_set_id) VALUES (:f, :uri, :t, :r, :cs) ON CONFLICT DO NOTHING"
        ),
        [
            {"f": source.filing_id, "uri": uri, "t": t.id, "r": t.release, "cs": change_set.id}
            for uri, t in sorted(instance.namespaces.items())
        ],
    )
    label_periods(connection, source.company_id, calendar)
    end_displaced(change_set, source.company_id)
    return new_id


_CLAIM_COLUMNS = (
    "extraction_id, filing_id, company_id, filed_at, period_id, concept_id, concept_owner_key, "
    "dimension_set_id, dimension_owner_key, unit, context_ref"
)
_CLAIM_PARAMS = ", ".join(f":{name}" for name in _CLAIM_COLUMNS.split(", "))


def _claim_columns(
    change_set: ChangeSet,
    source: FilingDocumentRef,
    calendar: FiscalCalendar,
    extraction_id: int,
    keys: Sequence[ClaimKey],
) -> dict[ClaimKey, dict[str, Any]]:
    connection = change_set.connection
    concepts = concept_ids(
        connection,
        change_set.id,
        source.company_id,
        [k.concept for k in keys] + [c for k in keys for pair in k.dimensions for c in pair],
    )
    sets = _dimension_sets(
        connection, change_set.id, source.company_id, [k.dimensions for k in keys], concepts
    )
    periods = period_ids(connection, source.company_id, calendar, [(k.start, k.end) for k in keys])
    return {
        key: {
            "extraction_id": extraction_id,
            "filing_id": source.filing_id,
            "company_id": source.company_id,
            "filed_at": source.filed_at,
            "period_id": periods[(key.start, key.end)],
            "concept_id": concepts[key.concept][0],
            "concept_owner_key": concepts[key.concept][1],
            "dimension_set_id": sets[key.dimensions][0],
            "dimension_owner_key": sets[key.dimensions][1],
            "unit": key.unit,
        }
        for key in keys
    }


def _insert_extraction(
    change_set: ChangeSet,
    source: FilingDocumentRef,
    versions: ExtractionVersions,
    started_at: datetime,
    values: Mapping[str, Any],
) -> int:
    connection = change_set.connection
    extraction_id = (
        values.get("id")
        or connection.execute(
            text("SELECT nextval(pg_get_serial_sequence('fact_extraction', 'id'))")
        ).scalar_one()
    )
    cover = values.get("cover")
    connection.execute(
        text(
            "INSERT INTO fact_extraction (id, run_id, filing_id, filename, document_id, "
            "extraction_version, taxonomy_registry_version, status, error, started_at, "
            "finished_at, fact_count, nil_count, duplicate_count, non_numeric_count, "
            "rejected_count, pending_checks, cover, created_change_set_id) "
            "OVERRIDING SYSTEM VALUE VALUES (:id, :run, :filing, :filename, :document, "
            ":extractor, :registry, :status, :error, :started, :finished, :facts, :nils, "
            ":duplicates, :non_numeric, :rejected, :pending, CAST(:cover AS jsonb), :cs)"
        ),
        {
            "id": extraction_id,
            "run": versions.run_id,
            "filing": source.filing_id,
            "filename": source.filename,
            "document": source.document_id,
            "extractor": versions.extractor,
            "registry": versions.taxonomy_registry,
            "status": values["status"],
            "error": values.get("error"),
            "started": started_at,
            # The host's clock for both ends: the database's can be behind it.
            "finished": max(started_at, datetime.now(UTC)),
            "facts": values.get("fact_count", 0),
            "nils": values.get("nil_count", 0),
            "duplicates": values.get("duplicate_count", 0),
            "non_numeric": values.get("non_numeric_count", 0),
            "rejected": values.get("rejected_count", 0),
            "pending": values.get("pending_checks", []),
            "cover": None if cover is None else json.dumps(cover),
            "cs": change_set.id,
        },
    )
    return int(extraction_id)


# --- Dependents (ADR 7.5) ----------------------------------------------------------------


def end_displaced(change_set: ChangeSet, company_id: int) -> None:
    """End every current row of the company that rests on a claim no longer current.

    Coverage cells re-open as ``pending``, so nothing stale is current at the commit; the
    coverage and compute stages fill them again.
    """
    connection = change_set.connection
    params = {"cs": change_set.id, "c": company_id}
    connection.execute(
        text(
            "UPDATE calculation c SET ended_change_set_id = :cs, ended_reason = d.reason "
            "FROM (SELECT i.calculation_id, min(fact_displaced_by(i.fact_id)) AS reason "
            "      FROM calculation_input i JOIN calculation k ON k.id = i.calculation_id "
            "      WHERE k.company_id = :c AND k.ended_change_set_id IS NULL "
            "      GROUP BY i.calculation_id) d "
            "WHERE d.calculation_id = c.id AND d.reason IS NOT NULL"
        ),
        params,
    )
    closed = connection.execute(
        text(
            "UPDATE coverage v SET ended_change_set_id = :cs "
            "WHERE v.company_id = :c AND v.ended_change_set_id IS NULL AND ("
            " fact_displaced_by(v.fact_id) IS NOT NULL OR rejection_displaced(v.rejection_id) "
            " OR EXISTS (SELECT 1 FROM calculation k WHERE k.id = v.calculation_id "
            "            AND k.ended_change_set_id IS NOT NULL)) "
            "RETURNING v.period_id, v.canonical_concept_id, v.run_id, "
            "coalesce('fact:' || v.fact_id, 'calculation:' || v.calculation_id, "
            "         'rejection:' || v.rejection_id) AS target"
        ),
        params,
    ).all()
    if closed:
        connection.execute(
            text(
                "INSERT INTO coverage (company_id, period_id, canonical_concept_id, state, "
                "reason, run_id, created_change_set_id) SELECT :c, :p, :k, 'pending', :reason, "
                "run_id, id FROM change_set WHERE id = :cs"
            ),
            [
                {"p": p, "k": k, "reason": f"input_displaced:{target}", **params}
                for p, k, _, target in closed
            ],
        )
    connection.execute(
        text(
            "UPDATE metric_value m SET ended_change_set_id = :cs, ended_reason = 'inputs_ended' "
            "WHERE m.company_id = :c AND m.ended_change_set_id IS NULL AND EXISTS ("
            " SELECT 1 FROM metric_input i LEFT JOIN calculation k ON k.id = i.calculation_id "
            " WHERE i.metric_value_id = m.id AND (fact_displaced_by(i.fact_id) IS NOT NULL "
            "       OR k.ended_change_set_id IS NOT NULL))"
        ),
        params,
    )


# --- Reading claims (ADR 10.1) -----------------------------------------------------------

CLAIMS_AS_OF = """
SELECT DISTINCT ON (c.company_id, c.period_id, c.concept_id, c.dimension_set_id, c.unit) c.*
FROM fact_claim c
JOIN fact_extraction e ON e.id = c.extraction_id
JOIN change_set made ON made.id = e.created_change_set_id
LEFT JOIN change_set ended ON ended.id = e.ended_change_set_id
JOIN filing g ON g.id = c.filing_id
WHERE c.company_id = :company
  AND made.seq <= :known_seq AND (e.ended_change_set_id IS NULL OR ended.seq > :known_seq)
  AND c.filed_at <= coalesce(CAST(:filed_by AS timestamptz), 'infinity')
ORDER BY c.company_id, c.period_id, c.concept_id, c.dimension_set_id, c.unit,
         c.filed_at DESC, g.accession_no COLLATE "C" DESC
"""


def claims_as_of(
    connection: Connection, company_id: int, *, known_seq: int, filed_by: datetime | None = None
) -> list[Mapping[str, Any]]:
    """The claim that answers each key, as this database knew it at ``known_seq``.

    A key whose latest claim is a rejection is returned as that rejection: an older value
    never shows through (5.6, D44).
    """
    rows = connection.execute(
        text(CLAIMS_AS_OF),
        {"company": company_id, "known_seq": known_seq, "filed_by": filed_by},
    )
    return [dict(row) for row in rows.mappings()]
