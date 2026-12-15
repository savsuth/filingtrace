"""Fact persistence rules shared by every pipeline stage.

Facts are never overwritten or deleted. A restated value is a new row; the previous
row keeps its value and gets ``superseded_by``. The partial unique index
``uq_fact_current`` guarantees at most one current row per company, period, metric
and dimension.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Connection, text


class FactNotCurrentError(ValueError):
    """The fact to supersede does not exist or is already superseded."""


def supersede_fact(
    connection: Connection,
    old_fact_id: int,
    *,
    value: Decimal,
    decimals: int | None,
    source_concept: str,
    document_id: int,
    filed_at: datetime,
) -> int:
    """Record a restated value for the same key as ``old_fact_id``; return the new id.

    Must run inside a transaction: the deferred foreign key on ``superseded_by`` is
    checked at commit, after the new row exists.
    """
    new_id = connection.execute(
        text("SELECT nextval(pg_get_serial_sequence('fact', 'id'))")
    ).scalar_one()
    marked = connection.execute(
        text(
            "UPDATE fact SET superseded_by = :new_id WHERE id = :old_id AND superseded_by IS NULL"
        ),
        {"new_id": new_id, "old_id": old_fact_id},
    )
    if marked.rowcount != 1:
        raise FactNotCurrentError(f"fact {old_fact_id} is missing or already superseded")
    connection.execute(
        text(
            "INSERT INTO fact (id, company_id, period_id, metric_key, dimension, value, unit, "
            "decimals, source_concept, document_id, filed_at) OVERRIDING SYSTEM VALUE "
            "SELECT :new_id, company_id, period_id, metric_key, dimension, :value, unit, "
            ":decimals, :source_concept, :document_id, :filed_at FROM fact WHERE id = :old_id"
        ),
        {
            "new_id": new_id,
            "old_id": old_fact_id,
            "value": value,
            "decimals": decimals,
            "source_concept": source_concept,
            "document_id": document_id,
            "filed_at": filed_at,
        },
    )
    return int(new_id)
