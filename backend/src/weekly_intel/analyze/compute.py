"""``wi compute``: derived quarters, the coverage matrix, then metrics. No model, no network.

Three stages, each idempotent: a row is written only where its inputs, rules or outcome
changed, so a second run writes nothing.

1. ``derive``: Q2 to Q4 as differences of year-to-date facts (ADR 0001, 7.1).
2. ``coverage``: per company, quarter and canonical concept, the fact or derived quarter
   that answers it, or why none does (ADR 0001, 9).
3. ``metrics``: the formulas of ``config/metrics.yaml`` over the present cells. A metric whose
   inputs belong to different versions of restated accounts is withheld (``db/vintage``), and
   so is growth between quarters of different length.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, Engine, text

from weekly_intel.analyze.config import Metric, MetricsConfig, concept_ref
from weekly_intel.analyze.formula import (
    FORMULA_ENGINE_VERSION,
    Formula,
    Input,
    NotMeaningfulError,
)
from weekly_intel.db.facts import claims_as_of, company_calendar, concept_ids, period_ids
from weekly_intel.db.knowledge import ChangeSet, knowledge_transaction
from weekly_intel.db.vintage import (
    Basis,
    Vintage,
    basis,
    divided,
    histories,
    mixed,
    restatement_dates,
    vintage,
)
from weekly_intel.extract.intervals import Derived, Reported, difference
from weekly_intel.extract.periods import FiscalCalendar, discrete_quarter_inputs
from weekly_intel.universe import Archetype

FORMULA_VERSION = "formulas/1"
COVERAGE_RULES_VERSION = "coverage-rules/4"
_ALL_SEQ = 2**62
_ZERO = Decimal(0)
_WEEK = 7
_UNEQUAL = 4  # days: quarters of whole months differ by less

Dates = tuple[date | None, date]
Claim = Mapping[str, Any]
_Restated = Mapping[tuple[int, str], set[datetime]]

_UNITS = {
    "monetary": re.compile(r"^iso4217:[A-Z]{3}$"),
    "per_share": re.compile(r"^iso4217:[A-Z]{3}/xbrli:shares$"),
    "shares": re.compile(r"^xbrli:shares$"),
    "pure": re.compile(r"^xbrli:pure$"),
}


@dataclass(frozen=True)
class CompanyRow:
    id: int
    cik: str
    ticker: str
    archetype: Archetype


def enabled_companies(engine: Engine) -> list[CompanyRow]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT id, cik, ticker, archetype FROM company WHERE enabled ORDER BY ticker")
        ).all()
    return [CompanyRow(int(i), c, t, a) for i, c, t, a in rows]


def _sha(value: object) -> str:
    return hashlib.sha256(json.dumps(value, default=str, sort_keys=True).encode()).hexdigest()


# --- The concept map of the run's snapshot -------------------------------------------------


@dataclass(frozen=True)
class CompanyMap:
    """Canonical key to XBRL concept ids for one company, best first."""

    canonical_ids: Mapping[str, int]
    concepts: Mapping[str, tuple[int, ...]]  # the list in force
    archetype: Mapping[str, tuple[int, ...]]  # what an override replaced
    names: Mapping[int, str]
    owners: Mapping[int, int]
    additive: frozenset[int]
    """Concepts whose periods add up. A per-share amount or an average share count does not:
    subtracting nine months from a year would give a number nobody reported."""


def store_concept_map(change_set: ChangeSet, config: MetricsConfig, run_id: int) -> None:
    """Record the run's snapshot of the map, once per snapshot."""
    connection = change_set.connection
    connection.execute(
        text(
            "INSERT INTO canonical_concept (key, period_type, unit_kind) "
            "VALUES (:key, :period_type, :unit_kind) ON CONFLICT (key) DO NOTHING"
        ),
        [
            c.model_dump(include={"key", "period_type", "unit_kind"})
            for c in config.canonical_concepts
        ],
    )
    stored = connection.execute(
        text("SELECT key, period_type, unit_kind FROM canonical_concept")
    ).all()
    shapes = {key: (period_type, unit_kind) for key, period_type, unit_kind in stored}
    for concept in config.canonical_concepts:
        if shapes[concept.key] != (concept.period_type, concept.unit_kind):
            raise ValueError(f"{concept.key} changed its shape: give it a new key (ADR 6.3)")
    snapshot_id = connection.execute(
        text("SELECT config_snapshot_id FROM run WHERE id = :r"), {"r": run_id}
    ).scalar_one()
    if snapshot_id is None:
        raise ValueError("a compute run needs a configuration snapshot")
    if connection.execute(
        text("SELECT EXISTS (SELECT 1 FROM concept_map WHERE snapshot_id = :s)"),
        {"s": snapshot_id},
    ).scalar_one():
        return
    scopes: list[tuple[str | None, CompanyRow | None, Mapping[str, tuple[str, ...]]]] = [
        (archetype, None, mapping) for archetype, mapping in config.concept_map.items()
    ]
    for ticker, mapping in config.concept_overrides.items():
        row = connection.execute(
            text("SELECT id, cik, ticker, archetype FROM company WHERE ticker = :t"), {"t": ticker}
        ).one()
        scopes.append((None, CompanyRow(int(row[0]), row[1], row[2], row[3]), mapping))
    for archetype, company, mapping in scopes:
        refs = {
            tag: concept_ref(tag, company.cik if company else "0")
            for tags in mapping.values()
            for tag in tags
        }
        ids = concept_ids(connection, change_set.id, company.id if company else 0, refs.values())
        for key, tags in mapping.items():
            for priority, tag in enumerate(tags, start=1):
                concept_id, owner = ids[refs[tag]]
                connection.execute(
                    text(
                        "INSERT INTO concept_map (snapshot_id, canonical_concept_id, "
                        "scope_archetype, scope_company_id, priority, concept_id, "
                        "concept_owner_key, created_change_set_id) SELECT :s, id, :a, :c, :p, "
                        ":x, :o, :cs FROM canonical_concept WHERE key = :key"
                    ),
                    {
                        "s": snapshot_id,
                        "a": archetype,
                        "c": company.id if company else None,
                        "p": priority,
                        "x": concept_id,
                        "o": owner,
                        "cs": change_set.id,
                        "key": key,
                    },
                )


def company_map(connection: Connection, run_id: int, company: CompanyRow) -> CompanyMap:
    rows = connection.execute(
        text(
            "SELECT k.key, m.scope_company_id, m.concept_id, m.concept_owner_key, "
            "x.taxonomy || ':' || x.local_name AS name, k.unit_kind FROM concept_map m "
            "JOIN run r ON r.config_snapshot_id = m.snapshot_id AND r.id = :r "
            "JOIN canonical_concept k ON k.id = m.canonical_concept_id "
            "JOIN xbrl_concept x ON x.id = m.concept_id "
            "WHERE m.scope_company_id = :c OR m.scope_archetype = :a "
            "ORDER BY k.key, m.priority"
        ),
        {"r": run_id, "c": company.id, "a": company.archetype},
    ).all()
    override: dict[str, tuple[int, ...]] = {}
    archetype: dict[str, tuple[int, ...]] = {}
    for key, scope_company, concept_id, *_ in rows:
        target = archetype if scope_company is None else override
        target[key] = (*target.get(key, ()), int(concept_id))
    canonical = connection.execute(text("SELECT key, id FROM canonical_concept")).all()
    return CompanyMap(
        canonical_ids={key: int(i) for key, i in canonical},
        concepts={**archetype, **override},
        archetype={key: archetype[key] for key in override if key in archetype},
        names={int(row[2]): row[4] for row in rows},
        owners={int(row[2]): int(row[3]) for row in rows},
        additive=frozenset(int(row[2]) for row in rows if row[5] == "monetary"),
    )


# --- One company's current claims ------------------------------------------------------------


@dataclass(frozen=True)
class _CompanyData:
    calendar: FiscalCalendar
    periods: Mapping[int, Dates]
    claims: Mapping[tuple[int, Dates], tuple[Claim, ...]]  # consolidated, by concept and dates


def _company_data(connection: Connection, company_id: int) -> _CompanyData | None:
    calendar = company_calendar(connection, company_id)
    if calendar is None:
        return None
    periods: dict[int, Dates] = {
        int(i): (start, end)
        for i, start, end in connection.execute(
            text("SELECT id, start_date, end_date FROM fiscal_period WHERE company_id = :c"),
            {"c": company_id},
        )
    }
    claims: dict[tuple[int, Dates], tuple[Claim, ...]] = {}
    for claim in claims_as_of(connection, company_id, known_seq=_ALL_SEQ):
        if claim["dimension_set_id"] == 0:
            key = (int(claim["concept_id"]), periods[claim["period_id"]])
            claims[key] = (*claims.get(key, ()), claim)
    return _CompanyData(calendar, periods, claims)


# --- Stage 1: derived quarters ----------------------------------------------------------------


def derive_quarters(engine: Engine, *, run_id: int) -> int:
    """Write the derived quarters that are missing or whose inputs changed; return how many."""
    written = 0
    for company in enabled_companies(engine):
        with knowledge_transaction(engine, run_id=run_id, stage="derive") as change_set:
            data = _company_data(change_set.connection, company.id)
            if data is not None:
                mapping = company_map(change_set.connection, run_id, company)
                written += _derive_company(change_set, company.id, data, mapping, run_id)
    return written


def _derive_company(
    change_set: ChangeSet, company_id: int, data: _CompanyData, mapping: CompanyMap, run_id: int
) -> int:
    mapped = {c for ids in (*mapping.concepts.values(), *mapping.archetype.values()) for c in ids}
    concepts = mapped & mapping.additive
    written = 0
    for year in data.calendar.years:
        for quarter in (2, 3, 4):
            derivation = discrete_quarter_inputs(data.calendar, year.label, quarter)
            if derivation is None:
                continue
            minuend = (derivation.minuend.start_date, derivation.minuend.end_date)
            subtrahend = (derivation.subtrahend.start_date, derivation.subtrahend.end_date)
            target = (derivation.target.start_date, derivation.target.end_date)
            for concept in sorted(concepts):
                later = {c["unit"]: c for c in data.claims.get((concept, minuend), ())}
                for earlier in data.claims.get((concept, subtrahend), ()):
                    whole = later.get(earlier["unit"])
                    if whole is None or "rejection" in (whole["claim_kind"], earlier["claim_kind"]):
                        continue
                    written += _write_calculation(
                        change_set,
                        company_id,
                        run_id,
                        target=target,
                        fy_start=year.start,
                        calendar=data.calendar,
                        concept=(concept, mapping.owners[concept]),
                        inputs={"minuend": whole, "subtrahend": earlier},
                    )
    return written


def _write_calculation(
    change_set: ChangeSet,
    company_id: int,
    run_id: int,
    *,
    target: Dates,
    fy_start: date,
    calendar: FiscalCalendar,
    concept: tuple[int, int],
    inputs: Mapping[str, Claim],
) -> bool:
    connection = change_set.connection
    unit = inputs["minuend"]["unit"]
    # Values and decimals, not fact ids: a later filing that confirms both changes nothing.
    input_hash = _sha(
        [FORMULA_VERSION, *([r, c["value"], c["decimals"]] for r, c in inputs.items())]
    )
    period_id = period_ids(connection, company_id, calendar, [target])[target]
    subject = {
        "c": company_id,
        "p": period_id,
        "ps": target[0],
        "pe": target[1],
        "fy": fy_start,
        "x": concept[0],
        "xo": concept[1],
        "u": unit,
    }
    connection.execute(
        text(
            "INSERT INTO calculation_subject (kind, company_id, period_id, period_start, "
            "period_end, fy_start, concept_id, concept_owner_key, dimension_set_id, "
            "dimension_owner_key, unit) VALUES ('discrete_quarter', :c, :p, :ps, :pe, :fy, :x, "
            ":xo, 0, 0, :u) ON CONFLICT DO NOTHING"
        ),
        subject,
    )
    subject_id = connection.execute(
        text(
            "SELECT id FROM calculation_subject WHERE period_id = :p AND concept_id = :x "
            "AND dimension_set_id = 0 AND unit = :u"
        ),
        subject,
    ).scalar_one()
    current = connection.execute(
        text(
            "SELECT id, input_hash, formula_version FROM calculation "
            "WHERE subject_id = :s AND ended_change_set_id IS NULL"
        ),
        {"s": subject_id},
    ).one_or_none()
    if current is not None and (current[1], current[2]) == (input_hash, FORMULA_VERSION):
        return False
    new_id = connection.execute(
        text("SELECT nextval(pg_get_serial_sequence('calculation', 'id'))")
    ).scalar_one()
    if current is not None:
        connection.execute(
            text(
                "UPDATE calculation SET ended_change_set_id = :cs, ended_reason = 'superseded', "
                "superseded_by = :new WHERE id = :old"
            ),
            {"cs": change_set.id, "new": new_id, "old": current[0]},
        )
    result = difference(
        Reported(inputs["minuend"]["value"], inputs["minuend"]["decimals"]),
        Reported(inputs["subtrahend"]["value"], inputs["subtrahend"]["decimals"]),
    )
    connection.execute(
        text(
            "INSERT INTO calculation (id, subject_id, company_id, period_id, run_id, formula, "
            "formula_version, input_hash, value, value_low, value_high, created_change_set_id) "
            "OVERRIDING SYSTEM VALUE VALUES (:id, :s, :c, :p, :run, 'minuend_minus_subtrahend', "
            ":version, :hash, :value, :low, :high, :cs)"
        ),
        {
            "id": new_id,
            "s": subject_id,
            "c": company_id,
            "p": period_id,
            "run": run_id,
            "version": FORMULA_VERSION,
            "hash": input_hash,
            "value": result.value,
            "low": result.low,
            "high": result.high,
            "cs": change_set.id,
        },
    )
    for role, claim in inputs.items():
        # The input's own columns come from the fact, so the copy cannot differ from it.
        connection.execute(
            text(
                "INSERT INTO calculation_input (calculation_id, role, subject_id, company_id, "
                "concept_id, dimension_set_id, unit, fy_start, period_start, period_end, fact_id, "
                "input_period_id, input_start, input_end, value, decimals_lexical, value_low, "
                "value_high) SELECT :calc, :role, s.id, f.company_id, f.concept_id, "
                "f.dimension_set_id, f.unit, s.fy_start, s.period_start, s.period_end, f.id, p.id, "
                "p.start_date, p.end_date, f.value, f.decimals_lexical, f.value_low, f.value_high "
                "FROM fact f JOIN fiscal_period p ON p.id = f.period_id "
                "JOIN calculation_subject s ON s.id = :subject WHERE f.id = :fact"
            ),
            {"calc": new_id, "role": role, "subject": subject_id, "fact": claim["claim_id"]},
        )
    return True


# --- Stage 2: coverage --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Cell:
    state: str
    fact_id: int | None = None
    calculation_id: int | None = None
    rejection_id: int | None = None
    reason: str | None = None


def cover(engine: Engine, config: MetricsConfig, *, run_id: int) -> int:
    """Write every coverage cell whose answer changed; return how many."""
    written = 0
    for company in enabled_companies(engine):
        with knowledge_transaction(engine, run_id=run_id, stage="coverage") as change_set:
            connection = change_set.connection
            data = _company_data(connection, company.id)
            if data is None:
                continue
            mapping = company_map(connection, run_id, company)
            cells = _company_cells(connection, company, data, mapping, config)
            _end_replaced_quarters(change_set, company.id, data.calendar)
            periods = period_ids(
                connection, company.id, data.calendar, {dates for dates, _ in cells}
            )
            for (dates, key), cell in cells.items():
                written += _write_cell(
                    change_set,
                    run_id,
                    (company.id, periods[dates], mapping.canonical_ids[key]),
                    cell,
                )
    return written


def _end_replaced_quarters(
    change_set: ChangeSet, company_id: int, calendar: FiscalCalendar
) -> None:
    """End what was found for a quarter whose dates later filings have corrected. The same quarter
    is written with its new dates."""
    now = {
        (year.label, quarter): year.quarter_bounds(quarter)
        for year in calendar.years
        for quarter in (1, 2, 3, 4)
    }
    replaced = [
        {"p": i, "cs": change_set.id}
        for i, kind, fiscal_year, quarter, start, end in change_set.connection.execute(
            text(
                "SELECT id, kind, fiscal_year, fiscal_quarter, start_date, end_date "
                "FROM fiscal_period WHERE company_id = :c AND kind IN ('quarter', 'instant')"
            ),
            {"c": company_id},
        ).all()
        if (known := now.get((fiscal_year, quarter))) is not None
        and (known[1] != end or (kind == "quarter" and known[0] != start))
    ]
    if not replaced:
        return
    connection = change_set.connection
    connection.execute(
        text(
            "UPDATE coverage SET ended_change_set_id = :cs "
            "WHERE period_id = :p AND ended_change_set_id IS NULL"
        ),
        replaced,
    )
    connection.execute(
        text(
            "UPDATE metric_value SET ended_change_set_id = :cs, ended_reason = 'inputs_ended' "
            "WHERE period_id = :p AND ended_change_set_id IS NULL"
        ),
        replaced,
    )


def _filed_quarters(connection: Connection, company_id: int) -> dict[date, str]:
    """Quarter ends a 10-K or 10-Q covers: 'extracted', or 'failed' if none was read."""
    rows = connection.execute(
        text(
            "SELECT f.period_of_report, (SELECT e.cover->>'end' FROM fact_extraction e "
            "  WHERE e.filing_id = f.id AND e.status = 'succeeded' "
            "  AND e.ended_change_set_id IS NULL) FROM filing f WHERE f.company_id = :c "
            "AND f.form IN ('10-K', '10-K/A', '10-Q', '10-Q/A') "
            "AND (f.collection_status = 'failed' "
            "  OR EXISTS (SELECT 1 FROM fact_extraction e WHERE e.filing_id = f.id))"
        ),
        {"c": company_id},
    ).all()
    states: dict[date, str] = {}
    for reported, covered in rows:
        if covered is not None:
            states[date.fromisoformat(covered)] = "extracted"
        elif reported is not None:
            states.setdefault(reported, "failed")
    return states


def _doubtful_quarters(connection: Connection, company_id: int) -> tuple[set[int], set[int]]:
    """Derived quarters whose two amounts are not known to be of one version of the accounts.

    The first set subtracts an amount of one version from another. An annual report can leave a
    sold business out of the year while the nine months, last filed before it, still contain it.
    The difference looks like a weak fourth quarter, and no reported one exists to reveal it.

    In the second, the shorter period is known only from a report filed after the last one with
    the longer: the 10-Q that gave the nine months first was not collected, and a later one may
    have restated them unseen. A report that repeats the longer period settles it.
    """
    filed = histories(connection, company_id)
    restated = restatement_dates(filed)
    rows = connection.execute(
        text(
            "SELECT i.calculation_id, i.role, i.concept_id, i.input_period_id, i.unit "
            "FROM calculation_input i JOIN calculation k ON k.id = i.calculation_id "
            "AND k.ended_change_set_id IS NULL WHERE i.company_id = :c"
        ),
        {"c": company_id},
    )
    inputs: dict[tuple[int, int, str], dict[str, Vintage]] = {}
    for calculation, role, concept, period, unit in rows:
        inputs.setdefault((int(calculation), concept, unit), {})[role] = vintage(
            filed[concept, period, unit]
        )
    apart, unseen = set[int](), set[int]()
    for (calculation, concept, unit), amounts in inputs.items():
        bases = {role: b for role, v in amounts.items() if (b := basis([v])) is not None}
        if divided(bases, restated[concept, unit]) is not None:
            apart.add(calculation)
        elif amounts["subtrahend"].first.at > amounts["minuend"].latest.at:
            unseen.add(calculation)
    return apart, unseen


def _company_cells(
    connection: Connection,
    company: CompanyRow,
    data: _CompanyData,
    mapping: CompanyMap,
    config: MetricsConfig,
) -> dict[tuple[Dates, str], _Cell]:
    calculations = {
        (int(concept), (start, end), unit): (int(i), Derived(value, low, high))
        for i, concept, start, end, unit, value, low, high in connection.execute(
            text(
                "SELECT k.id, s.concept_id, s.period_start, s.period_end, s.unit, k.value, "
                "k.value_low, k.value_high FROM calculation k "
                "JOIN calculation_subject s ON s.id = k.subject_id "
                "WHERE k.company_id = :c AND k.ended_change_set_id IS NULL"
            ),
            {"c": company.id},
        )
    }
    divided_quarters, unseen = _doubtful_quarters(connection, company.id)
    reported = {
        int(c["claim_id"]): (c["value_low"], c["value_high"])
        for claims in data.claims.values()
        for c in claims
        if c["claim_kind"] != "rejection"
    }
    derived = {i: (v.low, v.high) for i, v in calculations.values()}

    def interval(cell: _Cell) -> tuple[Decimal, Decimal]:
        if cell.fact_id is not None:
            return reported[cell.fact_id]
        return derived[cell.calculation_id] if cell.calculation_id is not None else (_ZERO, _ZERO)

    filed = _filed_quarters(connection, company.id)
    cells: dict[tuple[Dates, str], _Cell] = {}
    for year in data.calendar.years:
        for quarter in (1, 2, 3, 4):
            start, end = year.quarter_bounds(quarter)
            for concept in config.canonical_concepts:
                dates: Dates = (start, end) if concept.period_type == "duration" else (None, end)
                if company.archetype not in concept.applies_to:
                    if end in filed:
                        cells[dates, concept.key] = _Cell(
                            "not_applicable", reason=f"not used for {company.archetype} companies"
                        )
                    continue
                cell = _resolve_cell(
                    concept.key,
                    _UNITS[concept.unit_kind],
                    dates,
                    year.start,
                    data,
                    mapping,
                    calculations,
                    divided_quarters,
                    filed.get(end),
                )
                if (
                    cell is not None
                    and cell.state == "present"
                    and cell.calculation_id in divided_quarters
                ):
                    cell = _Cell(
                        "needs_review",
                        calculation_id=cell.calculation_id,
                        reason="the accounts were restated after one input was last filed",
                    )
                if cell is not None and cell.state == "present" and cell.calculation_id in unseen:
                    cell = replace(
                        cell,
                        state="needs_review",
                        reason="the shorter period is known only from a later report, which may "
                        "have restated it",
                    )
                if cell is not None and concept.never_negative and interval(cell)[1] < 0:
                    cell = replace(
                        cell, state="needs_review", reason="negative, which this amount never is"
                    )
                if cell is not None:
                    cells[dates, concept.key] = cell
            whole, cost, profit = (
                cells.get(((start, end), key), _Cell("not_reported"))
                for key in ("revenue", "cost_of_revenue", "gross_profit")
            )
            if whole.state == cost.state == profit.state == "present":
                (w, c, p) = (interval(whole), interval(cost), interval(profit))
                if w[1] - c[0] < p[0] or p[1] < w[0] - c[1]:
                    # The tag does not hold all of the cost the company deducts, or more.
                    cells[(start, end), "cost_of_revenue"] = replace(
                        cost,
                        state="needs_review",
                        reason="revenue less this amount is not the reported gross profit",
                    )
    return cells


def _resolve_cell(
    key: str,
    unit: re.Pattern[str],
    dates: Dates,
    fy_start: date,
    data: _CompanyData,
    mapping: CompanyMap,
    calculations: Mapping[tuple[int, Dates, str], tuple[int, Derived]],
    divided_quarters: Collection[int],
    filed: str | None,
) -> _Cell | None:
    """None: no filing covers the quarter and nothing in later filings mentions it."""

    def answer(concepts: tuple[int, ...]) -> _Cell | None:
        for concept in concepts:
            claims = [c for c in data.claims.get((concept, dates), ()) if unit.match(c["unit"])]
            derived = [
                v
                for (x, d, u), v in calculations.items()
                if (x, d) == (concept, dates) and unit.match(u)
            ]
            if len(claims) > 1 or len(derived) > 1:
                return _Cell("needs_review", reason="reported in more than one currency")
            if claims and claims[0]["claim_kind"] == "rejection":
                identity = int(claims[0]["claim_id"])
                return _Cell(
                    "needs_review", rejection_id=identity, reason=f"unsupported_fact:{identity}"
                )
            if claims:
                claim = claims[0]
                fact_id = int(claim["claim_id"])
                # A difference between two versions of the accounts disproves nothing.
                if (
                    derived
                    and derived[0][0] not in divided_quarters
                    and not (
                        claim["value_low"] <= derived[0][1].high
                        and derived[0][1].low <= claim["value_high"]
                    )
                ):
                    return _Cell(
                        "needs_review",
                        fact_id=fact_id,
                        reason=f"identity_mismatch:calculation:{derived[0][0]}",
                    )
                return _Cell("present", fact_id=fact_id)
            if derived:
                return _Cell("present", calculation_id=derived[0][0])
        return None

    concepts = mapping.concepts[key]
    found = answer(concepts)
    if found is not None:
        return found
    if filed is None:
        return None
    if filed == "failed":
        return _Cell("failed", reason="the covering filing could not be collected or read")
    if key in mapping.archetype and answer(mapping.archetype[key]) is not None:
        return _Cell("needs_review", reason="the company's own tag list matched nothing")
    if dates[0] is not None and any(
        (concept, (fy_start, dates[1])) in data.claims for concept in concepts
    ):
        if not set(concepts) <= mapping.additive:
            return _Cell(
                "not_reported", reason="only the year-to-date value, which is not additive"
            )
        return _Cell("pending", reason="only the year-to-date value is known")
    names = ", ".join(mapping.names[c] for c in concepts)
    return _Cell("not_reported", reason=f"no fact for {names}")


def _write_cell(change_set: ChangeSet, run_id: int, key: tuple[int, int, int], cell: _Cell) -> bool:
    connection = change_set.connection
    where = {"c": key[0], "p": key[1], "k": key[2]}
    current = connection.execute(
        text(
            "SELECT state, fact_id, calculation_id, rejection_id, reason FROM coverage "
            "WHERE company_id = :c AND period_id = :p AND canonical_concept_id = :k "
            "AND ended_change_set_id IS NULL"
        ),
        where,
    ).one_or_none()
    if current is not None:
        if _Cell(*current) == cell:
            return False
        connection.execute(
            text(
                "UPDATE coverage SET ended_change_set_id = :cs WHERE company_id = :c "
                "AND period_id = :p AND canonical_concept_id = :k AND ended_change_set_id IS NULL"
            ),
            {**where, "cs": change_set.id},
        )
    connection.execute(
        text(
            "INSERT INTO coverage (company_id, period_id, canonical_concept_id, state, fact_id, "
            "calculation_id, rejection_id, dimension_set_id, reason, run_id, "
            "created_change_set_id) VALUES (:c, :p, :k, :state, :fact, :calc, :rejection, :dims, "
            ":reason, :run, :cs)"
        ),
        {
            **where,
            "state": cell.state,
            "fact": cell.fact_id,
            "calc": cell.calculation_id,
            "rejection": cell.rejection_id,
            "dims": None if cell.fact_id is None and cell.rejection_id is None else 0,
            "reason": cell.reason,
            "run": run_id,
            "cs": change_set.id,
        },
    )
    return True


# --- Stage 3: metrics -----------------------------------------------------------------------------


@dataclass(frozen=True)
class _Source:
    """One coverage cell as a metric reads it."""

    state: str
    period_id: int
    canonical_concept_id: int
    fact_id: int | None
    calculation_id: int | None
    concept_id: int | None
    unit: str | None
    value: Derived | None
    decimals: object
    period_type: str
    days: int  # 1 for a balance
    basis: Basis | None  # of present cells


def compute_metrics(engine: Engine, config: MetricsConfig, *, run_id: int) -> int:
    """Write every metric whose inputs, definition or outcome changed; return how many."""
    written = 0
    for company in enabled_companies(engine):
        with knowledge_transaction(engine, run_id=run_id, stage="metrics") as change_set:
            quarters, sources, restated = _metric_sources(change_set.connection, company.id)
            for index, period_id in quarters.items():
                for metric in config.metrics:
                    applies = company.archetype in metric.applies_to
                    inputs = {
                        item: sources.get((index + item.offset, item.concept))
                        for item in metric.parsed.inputs
                    }
                    state, reason, value = (
                        _outcome(metric, inputs, restated)
                        if applies
                        else ("not_applicable", f"not used for {company.archetype} companies", None)
                    )
                    written += _write_metric(
                        change_set,
                        run_id,
                        (company.id, period_id, metric.key),
                        (metric.sha256, metric.unit),
                        (state, reason, value),
                        {i: s for i, s in inputs.items() if s is not None} if value else {},
                    )
    return written


def _metric_sources(
    connection: Connection, company_id: int
) -> tuple[dict[int, int], dict[tuple[int, str], _Source], _Restated]:
    """Quarter period ids, and cells, by quarter number (fiscal year * 4 + quarter), and when
    each concept was restated."""
    rows = connection.execute(
        text(
            "SELECT p.fiscal_year * 4 + p.fiscal_quarter AS index, p.kind, k.key, v.state, "
            "v.period_id, v.canonical_concept_id, v.fact_id, v.calculation_id, "
            "coalesce(f.concept_id, s.concept_id) AS concept_id, coalesce(f.unit, s.unit) AS unit, "
            "coalesce(f.value, c.value) AS value, coalesce(f.value_low, c.value_low) AS low, "
            "coalesce(f.value_high, c.value_high) AS high, f.decimals, k.period_type, "
            "coalesce(p.end_date - p.start_date, 0) + 1 AS days, "
            "CASE WHEN f.id IS NOT NULL THEN ARRAY[f.period_id] ELSE ARRAY("
            "  SELECT i.input_period_id FROM calculation_input i WHERE i.calculation_id = c.id) "
            "END AS stated_periods "
            "FROM coverage_current v JOIN fiscal_period p ON p.id = v.period_id "
            "JOIN canonical_concept k ON k.id = v.canonical_concept_id "
            "LEFT JOIN fact f ON f.id = v.fact_id "
            "LEFT JOIN calculation c ON c.id = v.calculation_id "
            "LEFT JOIN calculation_subject s ON s.id = c.subject_id "
            "WHERE v.company_id = :c AND p.kind IN ('quarter', 'instant')"
        ),
        {"c": company_id},
    ).mappings()
    filed = histories(connection, company_id)
    quarters: dict[int, int] = {}
    sources: dict[tuple[int, str], _Source] = {}
    for row in rows:
        if row["kind"] == "quarter":
            quarters[row["index"]] = row["period_id"]
        sources[row["index"], row["key"]] = _Source(
            state=row["state"],
            period_id=row["period_id"],
            canonical_concept_id=row["canonical_concept_id"],
            fact_id=row["fact_id"],
            calculation_id=row["calculation_id"],
            concept_id=row["concept_id"],
            unit=row["unit"],
            value=None if row["value"] is None else Derived(row["value"], row["low"], row["high"]),
            decimals=row["decimals"],
            period_type=row["period_type"],
            days=row["days"],
            basis=basis(
                vintage(filed[row["concept_id"], period, row["unit"]])
                for period in row["stated_periods"]
            ),
        )
    return dict(sorted(quarters.items())), sources, restatement_dates(filed)


def _outcome(
    metric: Metric, inputs: Mapping[Input, _Source | None], restated: _Restated
) -> tuple[str, str | None, Derived | None]:
    review = [i.alias for i, s in inputs.items() if s is not None and s.state == "needs_review"]
    if review:
        return "needs_review", "needs review: " + ", ".join(review), None
    missing = [
        f"{i.alias} ({s.state if s else 'no filing'})"
        for i, s in inputs.items()
        if s is None or s.state != "present"
    ]
    if missing:
        return "missing_input", "missing: " + ", ".join(missing), None
    values = {i: s.value for i, s in inputs.items() if s is not None and s.value is not None}
    units = {s.unit for s in inputs.values() if s is not None}
    if len(units) != 1 or (metric.unit == "USD" and units != {"iso4217:USD"}):
        return "needs_review", f"inputs in different units: {sorted(map(str, units))}", None
    concepts: dict[str, set[int | None]] = {}
    for item, source in inputs.items():
        concepts.setdefault(item.concept, set()).add(source.concept_id if source else None)
    changed = [key for key, used in concepts.items() if len(used) > 1]
    if changed:
        return "needs_review", "the reported tag changed for " + ", ".join(changed), None
    # A later filing repeats a quarter's income statement but never its closing balance, so
    # flows are held to flows and balances to balances.
    for kind in ("duration", "instant"):
        found = {
            i.alias: s.basis
            for i, s in inputs.items()
            if s is not None and s.period_type == kind and s.basis is not None
        }
        if (pair := mixed(found)) is not None:
            changed_one, older = pair
            on = found[changed_one].restated_at
            return (
                "needs_review",
                f"different versions of the accounts: {changed_one} was restated on {on:%Y-%m-%d}, "
                f"and {older} was last filed before that",
                None,
            )
    known = {i: s for i, s in inputs.items() if s is not None}
    if (problem := _one_concept(known, restated)) is not None:
        return "needs_review", problem, None
    if (problem := _unequal_quarters(metric.parsed, known)) is not None:
        return "not_meaningful", problem, None
    try:
        return "present", None, metric.parsed.evaluate(values)
    except NotMeaningfulError as exc:
        return "not_meaningful", str(exc), None


def _one_concept(inputs: Mapping[Input, _Source], restated: _Restated) -> str | None:
    """Why quarters of one concept cannot be set side by side, if they cannot."""
    for concept in sorted({i.concept for i in inputs}):
        found = {i.alias: s for i, s in inputs.items() if i.concept == concept}
        bases = {alias: s.basis for alias, s in found.items() if s.basis is not None}
        source = next(iter(found.values()))
        if len(bases) < 2 or source.concept_id is None or source.unit is None:
            continue
        older = divided(bases, restated[source.concept_id, source.unit])
        if older is not None:
            return (
                f"different versions of the accounts: earlier amounts of {concept} were restated "
                f"on {older[1]:%Y-%m-%d}, and {older[0]} was last filed before that"
            )
        newest = max(b.since for b in bases.values())
        if not source.unit.startswith("iso4217:") or "/" in source.unit:
            for alias, b in sorted(bases.items()):
                if b.last_filed < newest:
                    return (
                        f"no report repeats {alias} beside the later figure, so a share split "
                        "between them would not show"
                    )
    return None


def _unequal_quarters(formula: Formula, inputs: Mapping[Input, _Source]) -> str | None:
    """Growth between quarters of 13 and 14 weeks is mostly the extra week, and between quarters of
    87 and 93 days mostly the six days. Averages, such as the share count, and ratios within the
    same quarters are not affected."""
    for sides in formula.ratios:
        above, below = (
            {
                i.offset: i
                for i in side
                if inputs[i].period_type == "duration" and inputs[i].unit != "xbrli:shares"
            }
            for side in sides
        )
        if not above or not below or set(above) == set(below):
            continue
        spans = [sum(inputs[i].days for i in side.values()) for side in (above, below)]
        if abs(spans[0] - spans[1]) >= _UNEQUAL:
            in_weeks = all(days % _WEEK == 0 for days in spans)
            size, unit = (_WEEK, "weeks") if in_weeks else (1, "days")
            names = [" + ".join(i.alias for i in side.values()) for side in (above, below)]
            return (
                f"quarters of different length: {names[0]} covers {spans[0] // size} {unit} and "
                f"{names[1]} {spans[1] // size} {unit}"
            )
    return None


def _write_metric(
    change_set: ChangeSet,
    run_id: int,
    key: tuple[int, int, str],
    definition: tuple[str, str],
    outcome: tuple[str, str | None, Derived | None],
    inputs: Mapping[Input, _Source],
) -> bool:
    connection = change_set.connection
    state, reason, value = outcome
    lineage = [
        [i.alias, s.concept_id, s.value.value, s.value.low, s.value.high]
        for i, s in inputs.items()
        if s.value is not None
    ]
    input_hash = _sha([state, reason, lineage])
    where = {"c": key[0], "p": key[1], "m": key[2]}
    current = connection.execute(
        text(
            "SELECT id, definition_sha256, input_hash FROM metric_value WHERE company_id = :c "
            "AND period_id = :p AND metric_key = :m AND ended_change_set_id IS NULL"
        ),
        where,
    ).one_or_none()
    if current is not None:
        if (current[1], current[2]) == (definition[0], input_hash):
            return False
        connection.execute(
            text(
                "UPDATE metric_value SET ended_change_set_id = :cs, ended_reason = 'recomputed' "
                "WHERE id = :id"
            ),
            {"cs": change_set.id, "id": current[0]},
        )
    metric_id = connection.execute(
        text(
            "INSERT INTO metric_value (company_id, period_id, metric_key, definition_sha256, "
            "unit, state, reason, value, value_low, value_high, input_hash, run_id, "
            "engine_version, created_change_set_id) VALUES (:c, :p, :m, :sha, :unit, :state, "
            ":reason, :value, :low, :high, :hash, :run, :engine, :cs) RETURNING id"
        ),
        {
            **where,
            "sha": definition[0],
            "unit": definition[1],
            "state": state,
            "reason": reason,
            "value": value.value if value else None,
            "low": value.low if value else None,
            "high": value.high if value else None,
            "hash": input_hash,
            "run": run_id,
            "engine": FORMULA_ENGINE_VERSION,
            "cs": change_set.id,
        },
    ).scalar_one()
    if inputs:
        connection.execute(
            text(
                "INSERT INTO metric_input (metric_value_id, alias, company_id, period_id, "
                "canonical_concept_id, fact_id, dimension_set_id, calculation_id, value) VALUES "
                "(:id, :alias, :c, :p, :k, :fact, :dims, :calc, :value)"
            ),
            [
                {
                    "id": metric_id,
                    "alias": item.alias,
                    "c": key[0],
                    "p": source.period_id,
                    "k": source.canonical_concept_id,
                    "fact": source.fact_id,
                    "dims": None if source.fact_id is None else 0,
                    "calc": source.calculation_id,
                    "value": source.value.value if source.value else None,
                }
                for item, source in inputs.items()
            ],
        )
    return True
