"""When a hypothesis was written, and the evaluation behind each of its events.

Every event now stores what kind of evidence it is and the state it left behind: the status
before and after, the confidence, the count of observations for, against and undecided, the
reason, and when its evidence became public. The rows are the history of evaluations, so
nothing has to be replayed to read it.
Rows written before this revision keep empty columns: what they were based on is not known.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OPEN = "'emerging', 'strengthening', 'weakening', 'supported', 'unsupported', 'reversed'"
_RESOLVED = "'confirmed', 'rejected', 'inconclusive'"


def upgrade() -> None:
    op.add_column("hypothesis", sa.Column("identified_on", sa.Date(), nullable=True))
    op.add_column("hypothesis", sa.Column("resolve_by", sa.Date(), nullable=True))
    op.create_check_constraint("horizon", "hypothesis", "resolve_by > identified_on")
    for column in (
        sa.Column("kind", sa.Text(), nullable=True),
        sa.Column("from_status", sa.Text(), nullable=True),
        sa.Column("confidence", sa.Text(), nullable=True),
        sa.Column("supporting", sa.SmallInteger(), nullable=True),
        sa.Column("contradicting", sa.SmallInteger(), nullable=True),
        sa.Column("neutral", sa.SmallInteger(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=True),
    ):
        op.add_column("hypothesis_event", column)
    op.create_check_constraint(
        "kind",
        "hypothesis_event",
        "kind IN ('opened', 'test', 'background', 'indicator', 'withdrawn', 'deadline')",
    )
    op.create_check_constraint(
        "confidence", "hypothesis_event", "confidence IN ('low', 'medium', 'high')"
    )
    op.create_check_constraint(
        "evaluation_complete",
        "hypothesis_event",
        "num_nonnulls(kind, confidence, supporting, contradicting, neutral, reason, observed_at) "
        "IN (0, 7)",
    )
    op.drop_constraint(op.f("ck_hypothesis_event_to_status"), "hypothesis_event", type_="check")
    op.create_check_constraint(
        "to_status", "hypothesis_event", f"to_status IN ({_OPEN}, {_RESOLVED})"
    )


def downgrade() -> None:
    """Refuses, through the restored constraint, while a resolved hypothesis is stored."""
    op.drop_constraint(op.f("ck_hypothesis_event_to_status"), "hypothesis_event", type_="check")
    op.create_check_constraint("to_status", "hypothesis_event", f"to_status IN ({_OPEN})")
    for name in ("evaluation_complete", "confidence", "kind"):
        op.drop_constraint(op.f(f"ck_hypothesis_event_{name}"), "hypothesis_event", type_="check")
    for column in (
        "observed_at",
        "reason",
        "neutral",
        "contradicting",
        "supporting",
        "confidence",
        "from_status",
        "kind",
    ):
        op.drop_column("hypothesis_event", column)
    op.drop_constraint(op.f("ck_hypothesis_horizon"), "hypothesis", type_="check")
    op.drop_column("hypothesis", "resolve_by")
    op.drop_column("hypothesis", "identified_on")
