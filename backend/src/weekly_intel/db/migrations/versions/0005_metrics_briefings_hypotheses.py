"""Metrics with lineage, the model-call ledger, briefings, and hypotheses.

PLAN.md sections 5.2, 5.6 and 6 (M2 to M5). A metric rests directly on facts and derived
quarters, never on another metric, so its lineage is one step deep and has no cycles.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


PIPELINE = "weekly_intel_pipeline"

COMPONENTS_0002 = (
    "component IN ('extractor', 'taxonomy_registry', 'formulas', 'config_loader', "
    "'coverage_rules', 'edgartools')"
)
COMPONENTS = COMPONENTS_0002.replace("'edgartools')", "'edgartools', 'metrics', 'briefing')")

DEPENDENTS_0004 = """
CREATE OR REPLACE VIEW current_fact_dependent AS
SELECT 'calculation'::text AS dependent_kind, c.id AS dependent_id, i.fact_id
FROM calculation_input i JOIN calculation c ON c.id = i.calculation_id
WHERE c.ended_change_set_id IS NULL
UNION ALL
SELECT 'coverage'::text, id, fact_id FROM coverage
WHERE ended_change_set_id IS NULL AND fact_id IS NOT NULL;

CREATE OR REPLACE VIEW current_calculation_dependent AS
SELECT 'coverage'::text AS dependent_kind, id AS dependent_id, calculation_id FROM coverage
WHERE ended_change_set_id IS NULL AND calculation_id IS NOT NULL;
"""

FUNCTIONS = r"""
CREATE OR REPLACE VIEW current_fact_dependent AS
SELECT 'calculation'::text AS dependent_kind, c.id AS dependent_id, i.fact_id
FROM calculation_input i JOIN calculation c ON c.id = i.calculation_id
WHERE c.ended_change_set_id IS NULL
UNION ALL
SELECT 'coverage'::text, id, fact_id FROM coverage
WHERE ended_change_set_id IS NULL AND fact_id IS NOT NULL
UNION ALL
SELECT 'metric_value'::text, m.id, i.fact_id
FROM metric_input i JOIN metric_value m ON m.id = i.metric_value_id
WHERE m.ended_change_set_id IS NULL AND i.fact_id IS NOT NULL;

CREATE OR REPLACE VIEW current_calculation_dependent AS
SELECT 'coverage'::text AS dependent_kind, id AS dependent_id, calculation_id FROM coverage
WHERE ended_change_set_id IS NULL AND calculation_id IS NOT NULL
UNION ALL
SELECT 'metric_value'::text, m.id, i.calculation_id
FROM metric_input i JOIN metric_value m ON m.id = i.metric_value_id
WHERE m.ended_change_set_id IS NULL AND i.calculation_id IS NOT NULL;

-- Deferred, at COMMIT under the clock lock (ADR 2.3).
CREATE FUNCTION metric_inputs_eligible() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.state <> 'present' OR NOT EXISTS (
    SELECT 1 FROM metric_value WHERE id = NEW.id AND ended_change_set_id IS NULL) THEN
    RETURN NULL;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM metric_input WHERE metric_value_id = NEW.id) OR EXISTS (
    SELECT 1 FROM metric_input i
    LEFT JOIN fact f ON f.id = i.fact_id
    LEFT JOIN calculation c ON c.id = i.calculation_id
    WHERE i.metric_value_id = NEW.id
      AND (i.value IS DISTINCT FROM coalesce(f.value, c.value)
           OR fact_displaced_by(f.id) IS NOT NULL
           OR c.ended_change_set_id IS NOT NULL)) THEN
    RAISE EXCEPTION 'metric value %: its inputs are missing, not current or miscopied', NEW.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;
"""

OWN_CHANGE_SET = {
    "metric_value": "'created_change_set_id'",
    "metric_input": "'metric_value_id', 'metric_value', 'created_change_set_id'",
    "hypothesis": "'created_change_set_id'",
    "hypothesis_event": "'created_change_set_id'",
}
FULLY_IMMUTABLE = (
    "metric_input",
    "llm_call",
    "briefing",
    "claim",
    "claim_evidence",
    "hypothesis",
    "hypothesis_event",
)
TABLES = ("metric_value", *FULLY_IMMUTABLE)


def _guards() -> None:
    op.execute(FUNCTIONS)
    for table, args in OWN_CHANGE_SET.items():
        op.execute(
            f"CREATE TRIGGER require_own_open_change_set BEFORE INSERT ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION require_own_open_change_set({args})"
        )
    op.execute(
        "CREATE TRIGGER require_own_open_change_set_at_end BEFORE UPDATE ON metric_value "
        "FOR EACH ROW EXECUTE FUNCTION require_own_open_change_set('ended_change_set_id')"
    )
    op.execute(
        "CREATE TRIGGER immutable_except_end AFTER UPDATE ON metric_value "
        "FOR EACH ROW EXECUTE FUNCTION immutable_except_end()"
    )
    op.execute(
        "CREATE TRIGGER forbid_delete BEFORE DELETE ON metric_value "
        "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
    )
    for table in FULLY_IMMUTABLE:
        op.execute(
            f"CREATE TRIGGER forbid_change BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
        )
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER forbid_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()"
        )
    op.execute(
        "CREATE CONSTRAINT TRIGGER metric_inputs_eligible AFTER INSERT ON metric_value "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION metric_inputs_eligible()"
    )
    op.execute(f"GRANT UPDATE (ended_change_set_id, ended_reason) ON metric_value TO {PIPELINE}")


def _components(condition: str) -> None:
    op.drop_constraint(op.f("ck_run_component_component"), "run_component", type_="check")
    op.create_check_constraint(op.f("ck_run_component_component"), "run_component", condition)


def _refuse_if_present() -> None:
    checks = {table: f"SELECT count(*) FROM {table}" for table in TABLES}
    checks["run_component"] = (
        "SELECT count(*) FROM run_component WHERE component IN ('metrics', 'briefing')"
    )
    bind = op.get_bind()
    present = [
        f"{table} ({n} rows)"
        for table, sql in checks.items()
        if (n := bind.execute(sa.text(sql)).scalar_one())
    ]
    if present:
        raise RuntimeError(
            "migration 0005 downgrade refused: data present in " + ", ".join(present) + ". "
            "Restore the backup taken before the upgrade, or write a forward migration "
            "(ADR 0001 decision D6)."
        )


def upgrade() -> None:
    _components(COMPONENTS)
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table(
        "llm_call",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("cache_key", sa.Text(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("model_requested", sa.Text(), nullable=False),
        sa.Column("model_returned", sa.Text(), nullable=False),
        sa.Column("request", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("response", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("stop_reason", sa.Text(), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column(
            "simulated",
            sa.Boolean(),
            nullable=False,
            comment="True when a test double answered, not a model",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "cache_key ~ '^[0-9a-f]{64}$'", name=op.f("ck_llm_call_cache_key_format")
        ),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0", name=op.f("ck_llm_call_tokens_non_negative")
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_llm_call_run_id_run")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_call")),
        sa.UniqueConstraint("cache_key", name=op.f("uq_llm_call_cache_key")),
    )
    op.create_table(
        "briefing",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("revision", sa.SmallInteger(), nullable=False),
        sa.Column("knowledge_seq", sa.BigInteger(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("is_synthetic", sa.Boolean(), nullable=False),
        sa.Column(
            "is_provisional",
            sa.Boolean(),
            nullable=False,
            comment="Cites data from unapproved rules or an unverified build",
        ),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("llm_call_id", sa.BigInteger(), nullable=True),
        sa.Column("fact_sheet", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column("markdown", sa.Text(), nullable=False),
        sa.Column("dropped_claims", sa.Integer(), nullable=False),
        sa.Column(
            "published_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(mode = 'ai') = (llm_call_id IS NOT NULL)", name=op.f("ck_briefing_ai_has_call")
        ),
        sa.CheckConstraint("mode IN ('deterministic', 'ai')", name=op.f("ck_briefing_mode")),
        sa.CheckConstraint("dropped_claims >= 0", name=op.f("ck_briefing_dropped_claims")),
        sa.CheckConstraint(
            "extract(isodow FROM week_start) = 1", name=op.f("ck_briefing_week_starts_on_monday")
        ),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_briefing_revision")),
        sa.ForeignKeyConstraint(
            ["llm_call_id"], ["llm_call.id"], name=op.f("fk_briefing_llm_call_id_llm_call")
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_briefing_run_id_run")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_briefing")),
        sa.UniqueConstraint(
            "week_start", "content_sha256", name=op.f("uq_briefing_week_start_content_sha256")
        ),
        sa.UniqueConstraint("week_start", "revision", name=op.f("uq_briefing_week_start_revision")),
    )
    op.create_table(
        "hypothesis",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("mechanism", sa.Text(), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=False),
        sa.Column("test", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id"], ["company.id"], name=op.f("fk_hypothesis_company_id_company")
        ),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_hypothesis_created_change_set_id_change_set"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hypothesis")),
        sa.UniqueConstraint("slug", name=op.f("uq_hypothesis_slug")),
    )
    op.create_table(
        "metric_value",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=False),
        sa.Column("period_id", sa.BigInteger(), nullable=False),
        sa.Column("metric_key", sa.Text(), nullable=False),
        sa.Column("definition_sha256", sa.Text(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False, comment="'ratio', or a canonical unit"),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("value", sa.Numeric(), nullable=True),
        sa.Column("value_low", sa.Numeric(), nullable=True),
        sa.Column("value_high", sa.Numeric(), nullable=True),
        sa.Column("input_hash", sa.Text(), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("engine_version", sa.Text(), nullable=False),
        sa.Column(
            "metric_component",
            sa.Text(),
            sa.Computed("'metrics'::text", persisted=True),
            nullable=False,
        ),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.Column("ended_change_set_id", sa.BigInteger(), nullable=True),
        sa.Column("ended_reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(state = 'present') = (reason IS NULL)", name=op.f("ck_metric_value_reason_iff_absent")
        ),
        sa.CheckConstraint(
            "CASE WHEN state = 'present' THEN num_nonnulls(value, value_low, value_high) = 3 "
            "ELSE num_nonnulls(value, value_low, value_high) = 0 END",
            name=op.f("ck_metric_value_value_iff_present"),
        ),
        sa.CheckConstraint(
            "ended_reason IN ('recomputed', 'inputs_ended')",
            name=op.f("ck_metric_value_ended_reason"),
        ),
        sa.CheckConstraint(
            "state IN ('present', 'not_applicable', 'missing_input', 'needs_review', "
            "'not_meaningful')",
            name=op.f("ck_metric_value_state"),
        ),
        sa.CheckConstraint(
            "(ended_change_set_id IS NULL) = (ended_reason IS NULL)",
            name=op.f("ck_metric_value_end_complete"),
        ),
        sa.CheckConstraint(
            "ended_change_set_id IS DISTINCT FROM created_change_set_id",
            name=op.f("ck_metric_value_end_after_creation"),
        ),
        sa.CheckConstraint(
            "value_low <= value AND value <= value_high", name=op.f("ck_metric_value_interval")
        ),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_metric_value_created_change_set_id_change_set"),
        ),
        sa.ForeignKeyConstraint(
            ["ended_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_metric_value_ended_change_set_id_change_set"),
        ),
        sa.ForeignKeyConstraint(
            ["period_id", "company_id"],
            ["fiscal_period.id", "fiscal_period.company_id"],
            name=op.f("fk_metric_value_period_id_fiscal_period"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "metric_component", "engine_version"],
            ["run_component.run_id", "run_component.component", "run_component.version"],
            name=op.f("fk_metric_value_run_id_run_component"),
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_metric_value_run_id_run")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_metric_value")),
        sa.UniqueConstraint("id", "company_id", name=op.f("uq_metric_value_id_company_id")),
    )
    op.create_index(
        "uq_metric_value_current",
        "metric_value",
        ["company_id", "period_id", "metric_key"],
        unique=True,
        postgresql_where=sa.text("ended_change_set_id IS NULL"),
    )
    op.create_table(
        "claim",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("briefing_id", sa.BigInteger(), nullable=False),
        sa.Column("section", sa.SmallInteger(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("author", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=True),
        sa.Column("company_id", sa.BigInteger(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "(label IN ('interpretation', 'hypothesis')) = (confidence IS NOT NULL)",
            name=op.f("ck_claim_confidence_iff_judgment"),
        ),
        sa.CheckConstraint(
            "author = 'code' OR label IN ('interpretation', 'hypothesis')",
            name=op.f("ck_claim_model_only_interprets"),
        ),
        sa.CheckConstraint("author IN ('code', 'model')", name=op.f("ck_claim_author")),
        sa.CheckConstraint(
            "confidence IN ('low', 'medium', 'high')", name=op.f("ck_claim_confidence")
        ),
        sa.CheckConstraint(
            "label IN ('fact', 'calculated', 'interpretation', 'hypothesis')",
            name=op.f("ck_claim_label"),
        ),
        sa.CheckConstraint("section BETWEEN 1 AND 9", name=op.f("ck_claim_section")),
        sa.ForeignKeyConstraint(
            ["briefing_id"], ["briefing.id"], name=op.f("fk_claim_briefing_id_briefing")
        ),
        sa.ForeignKeyConstraint(
            ["company_id"], ["company.id"], name=op.f("fk_claim_company_id_company")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_claim")),
        sa.UniqueConstraint(
            "briefing_id", "section", "position", name=op.f("uq_claim_briefing_id_section_position")
        ),
    )
    op.create_table(
        "hypothesis_event",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("hypothesis_id", sa.BigInteger(), nullable=False),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("judgment", sa.Text(), nullable=True),
        sa.Column("metric_value_id", sa.BigInteger(), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "judgment IN ('supports', 'contradicts', 'neutral')",
            name=op.f("ck_hypothesis_event_judgment"),
        ),
        sa.CheckConstraint(
            "to_status IN ('emerging', 'strengthening', 'weakening', 'supported', "
            "'unsupported', 'reversed')",
            name=op.f("ck_hypothesis_event_to_status"),
        ),
        sa.CheckConstraint(
            "(judgment IS NULL) = (metric_value_id IS NULL)",
            name=op.f("ck_hypothesis_event_judgment_has_evidence"),
        ),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_hypothesis_event_created_change_set_id_change_set"),
        ),
        sa.ForeignKeyConstraint(
            ["hypothesis_id"],
            ["hypothesis.id"],
            name=op.f("fk_hypothesis_event_hypothesis_id_hypothesis"),
        ),
        sa.ForeignKeyConstraint(
            ["metric_value_id"],
            ["metric_value.id"],
            name=op.f("fk_hypothesis_event_metric_value_id_metric_value"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hypothesis_event")),
        sa.UniqueConstraint(
            "hypothesis_id",
            "metric_value_id",
            name=op.f("uq_hypothesis_event_hypothesis_id_metric_value_id"),
        ),
    )
    op.create_table(
        "claim_evidence",
        sa.Column("claim_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("metric_value_id", sa.BigInteger(), nullable=True),
        sa.Column("fact_id", sa.BigInteger(), nullable=True),
        sa.Column("filing_id", sa.BigInteger(), nullable=True),
        sa.Column("hypothesis_event_id", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            "num_nonnulls(metric_value_id, fact_id, filing_id, hypothesis_event_id) = 1",
            name=op.f("ck_claim_evidence_one_target"),
        ),
        sa.ForeignKeyConstraint(
            ["claim_id"], ["claim.id"], name=op.f("fk_claim_evidence_claim_id_claim")
        ),
        sa.ForeignKeyConstraint(
            ["fact_id"], ["fact.id"], name=op.f("fk_claim_evidence_fact_id_fact")
        ),
        sa.ForeignKeyConstraint(
            ["filing_id"], ["filing.id"], name=op.f("fk_claim_evidence_filing_id_filing")
        ),
        sa.ForeignKeyConstraint(
            ["hypothesis_event_id"],
            ["hypothesis_event.id"],
            name=op.f("fk_claim_evidence_hypothesis_event_id_hypothesis_event"),
        ),
        sa.ForeignKeyConstraint(
            ["metric_value_id"],
            ["metric_value.id"],
            name=op.f("fk_claim_evidence_metric_value_id_metric_value"),
        ),
        sa.PrimaryKeyConstraint("claim_id", "position", name=op.f("pk_claim_evidence")),
    )
    op.create_table(
        "metric_input",
        sa.Column("metric_value_id", sa.BigInteger(), nullable=False),
        sa.Column("alias", sa.Text(), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=False),
        sa.Column("period_id", sa.BigInteger(), nullable=False),
        sa.Column("canonical_concept_id", sa.BigInteger(), nullable=False),
        sa.Column("fact_id", sa.BigInteger(), nullable=True),
        sa.Column("dimension_set_id", sa.BigInteger(), nullable=True),
        sa.Column("calculation_id", sa.BigInteger(), nullable=True),
        sa.Column("value", sa.Numeric(), nullable=False),
        sa.CheckConstraint(
            "(dimension_set_id = 0) IS NOT DISTINCT FROM "
            "(CASE WHEN fact_id IS NOT NULL THEN true END)",
            name=op.f("ck_metric_input_consolidated_fact"),
        ),
        sa.CheckConstraint(
            "num_nonnulls(fact_id, calculation_id) = 1", name=op.f("ck_metric_input_one_source")
        ),
        sa.ForeignKeyConstraint(
            ["calculation_id", "company_id", "period_id"],
            ["calculation.id", "calculation.company_id", "calculation.period_id"],
            name=op.f("fk_metric_input_calculation_id_calculation"),
        ),
        sa.ForeignKeyConstraint(
            ["canonical_concept_id"],
            ["canonical_concept.id"],
            name=op.f("fk_metric_input_canonical_concept_id_canonical_concept"),
        ),
        sa.ForeignKeyConstraint(
            ["fact_id", "company_id", "period_id", "dimension_set_id"],
            ["fact.id", "fact.company_id", "fact.period_id", "fact.dimension_set_id"],
            name=op.f("fk_metric_input_fact_id_fact"),
        ),
        sa.ForeignKeyConstraint(
            ["metric_value_id", "company_id"],
            ["metric_value.id", "metric_value.company_id"],
            name=op.f("fk_metric_input_metric_value_id_metric_value"),
        ),
        sa.PrimaryKeyConstraint("metric_value_id", "alias", name=op.f("pk_metric_input")),
    )
    op.create_index(
        "ix_metric_input_calculation_id", "metric_input", ["calculation_id"], unique=False
    )
    op.create_index("ix_metric_input_fact_id", "metric_input", ["fact_id"], unique=False)
    # ### end Alembic commands ###
    _guards()


def downgrade() -> None:
    _refuse_if_present()
    op.execute("DROP TRIGGER metric_inputs_eligible ON metric_value")
    op.execute("DROP FUNCTION metric_inputs_eligible()")
    op.execute(DEPENDENTS_0004)
    _components(COMPONENTS_0002)
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index("ix_metric_input_fact_id", table_name="metric_input")
    op.drop_index("ix_metric_input_calculation_id", table_name="metric_input")
    op.drop_table("metric_input")
    op.drop_table("claim_evidence")
    op.drop_table("hypothesis_event")
    op.drop_table("claim")
    op.drop_index(
        "uq_metric_value_current",
        table_name="metric_value",
        postgresql_where=sa.text("ended_change_set_id IS NULL"),
    )
    op.drop_table("metric_value")
    op.drop_table("hypothesis")
    op.drop_table("briefing")
    op.drop_table("llm_call")
    # ### end Alembic commands ###
