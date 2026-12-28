"""A third origin of the values a figure is checked against: read from the page by a program.

``validated`` still needs evidence of origin ``manual`` (validated_needs_evidence is unchanged).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = "ck_metric_validation_evidence_origin"


def upgrade() -> None:
    op.drop_constraint(op.f(_NAME), "metric_validation", type_="check")
    op.create_check_constraint(
        "evidence_origin",
        "metric_validation",
        "evidence_origin IN ('manual', 'automated', 'synthetic')",
    )


def downgrade() -> None:
    """Refused by the constraint while a conclusion rests on automated evidence."""
    op.drop_constraint(op.f(_NAME), "metric_validation", type_="check")
    op.create_check_constraint(
        "evidence_origin", "metric_validation", "evidence_origin IN ('manual', 'synthetic')"
    )
