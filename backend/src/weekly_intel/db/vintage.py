"""Which amounts a later filing restated, and which version of the accounts a value belongs to.

A filing repeats earlier periods as comparatives. When a repeated amount differs by more than
rounding explains, the accounts of that period were restated on the day of that filing. A
growth rate or a margin is only meaningful if its inputs belong to one version, so an amount
restated on day T must not be set against one that was last filed before T: nobody has said
what that one would be on the new basis.

The same holds for the amounts first filed on day T. A report that restates one earlier period
of a concept states its own period on the new basis too, although nothing marks it as restated.
``divided`` therefore looks at every restatement of the concept, whichever period showed it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from itertools import pairwise

from sqlalchemy import Connection, text

Key = tuple[int, int, str]  # concept, period, unit


@dataclass(frozen=True)
class Filed:
    """One filing's statement of an amount."""

    value: Decimal
    low: Decimal
    high: Decimal
    at: datetime
    filing_id: int
    fact_id: int


@dataclass(frozen=True)
class Vintage:
    first: Filed
    latest: Filed
    restated: Filed | None  # the filing that brought in the version now in force


def changes(filed: Iterable[Filed]) -> list[tuple[Filed, Filed]]:
    """Each restatement of an amount: the last filing of the old version, the first of the new."""
    history = sorted(filed, key=lambda f: (f.at, f.filing_id))
    # Neighbouring values at one precision only touch, so they are different amounts.
    return [
        (before, after)
        for before, after in pairwise(history)
        if after.value != before.value and not (after.low < before.high and before.low < after.high)
    ]


def vintage(filed: Iterable[Filed]) -> Vintage:
    history = sorted(filed, key=lambda f: (f.at, f.filing_id))
    restated = changes(history)
    return Vintage(history[0], history[-1], restated[-1][1] if restated else None)


def histories(connection: Connection, company_id: int) -> dict[Key, list[Filed]]:
    """Every statement of each consolidated amount of a company, in the filings read."""
    rows = connection.execute(
        text(
            "SELECT k.concept_id, k.period_id, k.unit, k.value, k.value_low, k.value_high, "
            "g.accepted_at, k.filing_id, k.id FROM fact k "
            "JOIN fact_extraction e ON e.id = k.extraction_id AND e.status = 'succeeded' "
            "AND e.ended_change_set_id IS NULL JOIN filing g ON g.id = k.filing_id "
            "WHERE k.company_id = :c AND k.dimension_set_id = 0"
        ),
        {"c": company_id},
    )
    found: dict[Key, list[Filed]] = {}
    for concept, period, unit, value, low, high, at, filing, fact in rows:
        found.setdefault((concept, period, unit), []).append(
            Filed(value, low, high, at, int(filing), int(fact))
        )
    return found


def vintages(connection: Connection, company_id: int) -> dict[Key, Vintage]:
    return {key: vintage(filed) for key, filed in histories(connection, company_id).items()}


def restatement_dates(
    filed: Mapping[Key, Iterable[Filed]],
) -> dict[tuple[int, str], set[datetime]]:
    """When any period of a concept, in a unit, was restated."""
    found: dict[tuple[int, str], set[datetime]] = {}
    for (concept, _, unit), history in filed.items():
        found.setdefault((concept, unit), set()).update(after.at for _, after in changes(history))
    return found


def published(connection: Connection, company_id: int) -> dict[int, tuple[datetime, datetime]]:
    """Per current metric value: when its inputs were all first filed, and when the versions
    it uses were (later, if one was restated)."""
    amounts = vintages(connection, company_id)
    rows = connection.execute(
        text(
            "SELECT m.id, f.concept_id, f.period_id, f.unit FROM metric_value m "
            "JOIN metric_input i ON i.metric_value_id = m.id "
            "LEFT JOIN calculation_input ci ON ci.calculation_id = i.calculation_id "
            "JOIN fact f ON f.id = coalesce(i.fact_id, ci.fact_id) "
            "WHERE m.company_id = :c AND m.ended_change_set_id IS NULL"
        ),
        {"c": company_id},
    )
    found: dict[int, tuple[datetime, datetime]] = {}
    for metric, *key in rows:
        amount = amounts[key[0], key[1], key[2]]
        first = amount.first.at
        current = amount.restated.at if amount.restated else first
        before = found.get(metric, (first, current))
        found[metric] = (max(before[0], first), max(before[1], current))
    return found


@dataclass(frozen=True)
class Basis:
    """The version of the accounts that one input of a metric belongs to: its amount was filed
    from ``since`` to ``last_filed``."""

    restated_at: datetime | None
    since: datetime
    last_filed: datetime


def basis(amounts: Iterable[Vintage]) -> Basis | None:
    """Of an input that rests on one amount, or on the two a derived quarter subtracts."""
    known = list(amounts)
    if not known:
        return None
    restated = [v.restated.at for v in known if v.restated is not None]
    return Basis(
        max(restated, default=None),
        max((v.restated or v.first).at for v in known),
        min(v.latest.at for v in known),
    )


def divided(
    inputs: Mapping[str, Basis], restated: Iterable[datetime]
) -> tuple[str, datetime] | None:
    """Amounts of one concept that no single version of the accounts holds: the older one, and
    the day of the restatement between them. An amount repeated unchanged after a restatement
    belongs to both versions."""
    older = min(inputs, key=lambda name: (inputs[name].last_filed, name))
    newest = max(b.since for b in inputs.values())
    day = max((at for at in restated if inputs[older].last_filed < at <= newest), default=None)
    return None if day is None else (older, day)


def mixed(inputs: Mapping[str, Basis]) -> tuple[str, str] | None:
    """Two inputs of different versions: the restated one, and the one filed only before."""
    for name, one in sorted(inputs.items()):
        if one.restated_at is None:
            continue
        for other, two in sorted(inputs.items()):
            if two.last_filed < one.restated_at:
                return name, other
    return None


@dataclass(frozen=True)
class Restatement:
    concept_id: int
    period_id: int
    before: Filed
    after: Filed


def restatements(
    connection: Connection, company_id: int, start: datetime, end: datetime
) -> list[Restatement]:
    """Consolidated amounts that a filing accepted in [start, end) changed."""
    return [
        Restatement(concept, period, before, after)
        for (concept, period, _), history in histories(connection, company_id).items()
        for before, after in changes(history)
        if start <= after.at < end
    ]
