"""Canonical concepts, their XBRL maps, and the coverage matrix with history.

ADR 0001 sections 6.3, 9 and 12.1 (provisional decisions D4, D5, D12, D16). Differences:

- validity columns are named ``created_change_set_id`` and ``ended_change_set_id``, as on
  every other table with history, so they share its guards;
- ``concept_map`` names its own change set: a snapshot is captured at run start, before the
  concepts it maps are known;
- ``segment`` and the ``run_company`` lifecycle wait until something uses them.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


PIPELINE = "weekly_intel_pipeline"

FUNCTIONS = r"""
CREATE VIEW coverage_current AS SELECT * FROM coverage WHERE ended_change_set_id IS NULL;

CREATE OR REPLACE VIEW current_fact_dependent AS
SELECT 'calculation'::text AS dependent_kind, c.id AS dependent_id, i.fact_id
FROM calculation_input i JOIN calculation c ON c.id = i.calculation_id
WHERE c.ended_change_set_id IS NULL
UNION ALL
SELECT 'coverage'::text, id, fact_id FROM coverage
WHERE ended_change_set_id IS NULL AND fact_id IS NOT NULL;

CREATE VIEW current_calculation_dependent AS
SELECT 'coverage'::text AS dependent_kind, id AS dependent_id, calculation_id FROM coverage
WHERE ended_change_set_id IS NULL AND calculation_id IS NOT NULL;

-- A rejection stops being the current claim as soon as any later live claim exists.
CREATE FUNCTION rejection_displaced(bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
SELECT e.ended_change_set_id IS NOT NULL OR EXISTS (
  SELECT 1 FROM fact_claim n
  JOIN fact_extraction ne ON ne.id = n.extraction_id AND ne.ended_change_set_id IS NULL
  JOIN filing ng ON ng.id = n.filing_id
  WHERE (n.company_id, n.period_id, n.concept_id, n.dimension_set_id, n.unit)
      = (r.company_id, r.period_id, r.concept_id, r.dimension_set_id, r.unit)
    AND (n.filed_at, ng.accession_no COLLATE "C") > (r.filed_at, g.accession_no COLLATE "C"))
FROM fact_rejection r
JOIN fact_extraction e ON e.id = r.extraction_id
JOIN filing g ON g.id = r.filing_id
WHERE r.id = $1
$$;

-- Cross-transaction checks: deferred, at COMMIT under the clock lock (ADR 2.3).
CREATE FUNCTION coverage_target_eligible() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM coverage WHERE id = NEW.id AND ended_change_set_id IS NULL) THEN
    RETURN NULL;
  END IF;
  IF (NEW.fact_id IS NOT NULL AND fact_displaced_by(NEW.fact_id) IS NOT NULL)
     OR (NEW.rejection_id IS NOT NULL AND rejection_displaced(NEW.rejection_id))
     OR (NEW.calculation_id IS NOT NULL AND NOT EXISTS (
           SELECT 1 FROM calculation
           WHERE id = NEW.calculation_id AND ended_change_set_id IS NULL)) THEN
    RAISE EXCEPTION 'coverage %: its target is not current', NEW.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION calculation_end_dependents() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE d record;
BEGIN
  SELECT * INTO d FROM current_calculation_dependent
    WHERE calculation_id = NEW.id AND NEW.ended_change_set_id IS NOT NULL LIMIT 1;
  IF FOUND THEN
    RAISE EXCEPTION 'calculation % ended but current % % still rests on it', NEW.id,
      d.dependent_kind, d.dependent_id USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION coverage_rejection_dependents() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM coverage v JOIN fact_rejection r ON r.id = v.rejection_id
    JOIN filing g ON g.id = NEW.filing_id AND g.company_id = v.company_id
    WHERE v.ended_change_set_id IS NULL AND rejection_displaced(r.id)) THEN
    RAISE EXCEPTION 'extraction % displaces a rejection that current coverage still cites',
      NEW.id USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;
"""

# The 0003 form, restored by the downgrade.
FACT_DEPENDENT_0003 = """
CREATE VIEW current_fact_dependent AS
SELECT 'calculation'::text AS dependent_kind, c.id AS dependent_id, i.fact_id
FROM calculation_input i JOIN calculation c ON c.id = i.calculation_id
WHERE c.ended_change_set_id IS NULL
"""

DEFERRED = {
    "coverage_target_eligible": "INSERT ON coverage",
    "calculation_end_dependents": "UPDATE ON calculation",
    "coverage_rejection_dependents": "INSERT OR UPDATE ON fact_extraction",
}


def _guards() -> None:
    op.execute(FUNCTIONS)
    for table in ("concept_map", "coverage"):
        op.execute(
            f"CREATE TRIGGER require_own_open_change_set BEFORE INSERT ON {table} FOR EACH ROW "
            "EXECUTE FUNCTION require_own_open_change_set('created_change_set_id')"
        )
    op.execute(
        "CREATE TRIGGER require_own_open_change_set_at_end BEFORE UPDATE ON coverage "
        "FOR EACH ROW EXECUTE FUNCTION require_own_open_change_set('ended_change_set_id')"
    )
    op.execute(
        "CREATE TRIGGER immutable_except_end AFTER UPDATE ON coverage "
        "FOR EACH ROW EXECUTE FUNCTION immutable_except_end()"
    )
    for table in ("canonical_concept", "concept_map"):
        op.execute(
            f"CREATE TRIGGER forbid_change BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
        )
    op.execute(
        "CREATE TRIGGER forbid_delete BEFORE DELETE ON coverage "
        "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
    )
    for table in ("canonical_concept", "concept_map", "coverage"):
        op.execute(
            f"CREATE TRIGGER forbid_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()"
        )
    for name, event in DEFERRED.items():
        op.execute(
            f"CREATE CONSTRAINT TRIGGER {name} AFTER {event} DEFERRABLE INITIALLY DEFERRED "
            f"FOR EACH ROW EXECUTE FUNCTION {name}()"
        )
    op.execute(f"GRANT UPDATE (ended_change_set_id) ON coverage TO {PIPELINE}")


def _refuse_if_present() -> None:
    present = [
        f"{table} ({n} rows)"
        for table in ("canonical_concept", "concept_map", "coverage")
        if (n := op.get_bind().execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one())
    ]
    if present:
        raise RuntimeError(
            "migration 0004 downgrade refused: data present in " + ", ".join(present) + ". "
            "Restore the backup taken before the upgrade, or write a forward migration "
            "(ADR 0001 decision D6)."
        )


def upgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table(
        "canonical_concept",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("period_type", sa.Text(), nullable=False),
        sa.Column("unit_kind", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "period_type IN ('duration', 'instant')", name=op.f("ck_canonical_concept_period_type")
        ),
        sa.CheckConstraint(
            "unit_kind IN ('monetary', 'per_share', 'shares', 'pure')",
            name=op.f("ck_canonical_concept_unit_kind"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_canonical_concept")),
        sa.UniqueConstraint("key", name=op.f("uq_canonical_concept_key")),
    )
    op.create_table(
        "concept_map",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("canonical_concept_id", sa.BigInteger(), nullable=False),
        sa.Column("scope_archetype", sa.Text(), nullable=True),
        sa.Column("scope_company_id", sa.BigInteger(), nullable=True),
        sa.Column("priority", sa.SmallInteger(), nullable=False),
        sa.Column("concept_id", sa.BigInteger(), nullable=False),
        sa.Column("concept_owner_key", sa.BigInteger(), nullable=False),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "concept_owner_key = 0 OR concept_owner_key IS NOT DISTINCT FROM scope_company_id",
            name=op.f("ck_concept_map_extension_only_for_its_company"),
        ),
        sa.CheckConstraint(
            "num_nonnulls(scope_archetype, scope_company_id) = 1",
            name=op.f("ck_concept_map_one_scope"),
        ),
        sa.CheckConstraint("priority >= 1", name=op.f("ck_concept_map_priority")),
        sa.ForeignKeyConstraint(
            ["canonical_concept_id"],
            ["canonical_concept.id"],
            name=op.f("fk_concept_map_canonical_concept_id_canonical_concept"),
        ),
        sa.ForeignKeyConstraint(
            ["concept_id", "concept_owner_key"],
            ["xbrl_concept.id", "xbrl_concept.owner_key"],
            name=op.f("fk_concept_map_concept_id_xbrl_concept"),
        ),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_concept_map_created_change_set_id_change_set"),
        ),
        sa.ForeignKeyConstraint(
            ["scope_company_id"],
            ["company.id"],
            name=op.f("fk_concept_map_scope_company_id_company"),
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["config_snapshot.id"],
            name=op.f("fk_concept_map_snapshot_id_config_snapshot"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_concept_map")),
        sa.UniqueConstraint(
            "snapshot_id",
            "canonical_concept_id",
            "scope_archetype",
            "scope_company_id",
            "concept_id",
            name="uq_concept_map_concept",
            postgresql_nulls_not_distinct=True,
        ),
        sa.UniqueConstraint(
            "snapshot_id",
            "canonical_concept_id",
            "scope_archetype",
            "scope_company_id",
            "priority",
            name="uq_concept_map_priority",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_table(
        "coverage",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=False),
        sa.Column("period_id", sa.BigInteger(), nullable=False),
        sa.Column("canonical_concept_id", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("fact_id", sa.BigInteger(), nullable=True),
        sa.Column("rejection_id", sa.BigInteger(), nullable=True),
        sa.Column("dimension_set_id", sa.BigInteger(), nullable=True),
        sa.Column("calculation_id", sa.BigInteger(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.Column("ended_change_set_id", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            "rejection_id IS NULL OR state = 'needs_review'",
            name=op.f("ck_coverage_rejection_state"),
        ),
        sa.CheckConstraint(
            "state <> 'present' OR num_nonnulls(fact_id, calculation_id) = 1",
            name=op.f("ck_coverage_present_has_target"),
        ),
        sa.CheckConstraint(
            "state IN ('not_applicable', 'failed', 'pending', 'needs_review', 'present', "
            "'not_reported')",
            name=op.f("ck_coverage_state"),
        ),
        sa.CheckConstraint(
            "state IN ('present', 'needs_review') "
            "OR num_nonnulls(fact_id, calculation_id, rejection_id) = 0",
            name=op.f("ck_coverage_target_only_when_read"),
        ),
        sa.CheckConstraint(
            "state IN ('present', 'pending') OR (reason IS NOT NULL AND btrim(reason) <> '')",
            name=op.f("ck_coverage_reason"),
        ),
        sa.CheckConstraint(
            "(dimension_set_id = 0) IS NOT DISTINCT FROM "
            "(CASE WHEN num_nonnulls(fact_id, rejection_id) = 1 THEN true END)",
            name=op.f("ck_coverage_consolidated_target"),
        ),
        sa.CheckConstraint(
            "ended_change_set_id IS DISTINCT FROM created_change_set_id",
            name=op.f("ck_coverage_end_after_creation"),
        ),
        sa.CheckConstraint(
            "num_nonnulls(fact_id, calculation_id, rejection_id) <= 1",
            name=op.f("ck_coverage_one_target"),
        ),
        sa.ForeignKeyConstraint(
            ["calculation_id", "company_id", "period_id"],
            ["calculation.id", "calculation.company_id", "calculation.period_id"],
            name=op.f("fk_coverage_calculation_id_calculation"),
        ),
        sa.ForeignKeyConstraint(
            ["canonical_concept_id"],
            ["canonical_concept.id"],
            name=op.f("fk_coverage_canonical_concept_id_canonical_concept"),
        ),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_coverage_created_change_set_id_change_set"),
        ),
        sa.ForeignKeyConstraint(
            ["ended_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_coverage_ended_change_set_id_change_set"),
        ),
        sa.ForeignKeyConstraint(
            ["fact_id", "company_id", "period_id", "dimension_set_id"],
            ["fact.id", "fact.company_id", "fact.period_id", "fact.dimension_set_id"],
            name=op.f("fk_coverage_fact_id_fact"),
        ),
        sa.ForeignKeyConstraint(
            ["period_id", "company_id"],
            ["fiscal_period.id", "fiscal_period.company_id"],
            name=op.f("fk_coverage_period_id_fiscal_period"),
        ),
        sa.ForeignKeyConstraint(
            ["rejection_id", "company_id", "period_id", "dimension_set_id"],
            [
                "fact_rejection.id",
                "fact_rejection.company_id",
                "fact_rejection.period_id",
                "fact_rejection.dimension_set_id",
            ],
            name=op.f("fk_coverage_rejection_id_fact_rejection"),
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_coverage_run_id_run")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_coverage")),
    )
    op.create_index("ix_coverage_calculation_id", "coverage", ["calculation_id"], unique=False)
    op.create_index("ix_coverage_fact_id", "coverage", ["fact_id"], unique=False)
    op.create_index(
        "uq_coverage_current",
        "coverage",
        ["company_id", "period_id", "canonical_concept_id"],
        unique=True,
        postgresql_where=sa.text("ended_change_set_id IS NULL"),
    )
    # ### end Alembic commands ###
    _guards()


def downgrade() -> None:
    _refuse_if_present()
    for name, event in DEFERRED.items():
        op.execute(f"DROP TRIGGER {name} ON {event.rsplit(' ', 1)[1]}")
        op.execute(f"DROP FUNCTION {name}()")
    op.execute("DROP FUNCTION rejection_displaced(bigint)")
    for view in ("coverage_current", "current_calculation_dependent", "current_fact_dependent"):
        op.execute(f"DROP VIEW {view}")
    op.execute(FACT_DEPENDENT_0003)
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index(
        "uq_coverage_current",
        table_name="coverage",
        postgresql_where=sa.text("ended_change_set_id IS NULL"),
    )
    op.drop_index("ix_coverage_fact_id", table_name="coverage")
    op.drop_index("ix_coverage_calculation_id", table_name="coverage")
    op.drop_table("coverage")
    op.drop_table("concept_map")
    op.drop_table("canonical_concept")
    # ### end Alembic commands ###
