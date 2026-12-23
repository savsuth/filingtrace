"""Concepts, point-in-time facts, rejected claims and derived quarters.

ADR 0001 sections 4, 5, 7 and 12.1, built on its provisional decisions (D1, D13, D15, D16,
D20, D21, D23, D44 and the specification-resolved ones); none of them is approved here.
Differences from the ADR text, each with its reason:

- ``fiscal_period`` is unique per pair of dates, not per kind: two rows for the same dates
  would split a claim key. A period outside the calendar is ``other``, without labels, and
  may be labelled once when the calendar grows.
- ``calculation_input`` references ``decimals_lexical`` and not ``decimals``: NULL (INF)
  would switch the whole composite key off.
- ``fact_extraction`` also counts non-numeric facts and lists the checks not performed yet.
- ``company.is_synthetic`` marks fictional companies (CIKs 99999999xx).
- ``concept_label`` and ``segment`` wait until something reads them.

Upgrade refuses if ``fact`` has rows; downgrade refuses whenever it would drop data (D6).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


PIPELINE = "weekly_intel_pipeline"
_MEASURE = r"[a-z0-9.-]+:[A-Za-z_][A-Za-z0-9._-]*"
_MEASURES = rf"{_MEASURE}(\*{_MEASURE})*"
UNIT_CANONICAL = f"unit ~ '^{_MEASURES}(/{_MEASURES})?$'"
_HALF = "0.5 * power(10::numeric, -decimals) END"
VALUE_LOW = f"value_low = CASE WHEN decimals IS NULL THEN value ELSE value - {_HALF}"
VALUE_HIGH = f"value_high = CASE WHEN decimals IS NULL THEN value ELSE value + {_HALF}"

FUNCTIONS = r"""
-- Every claim, readable (fact) or not (fact_rejection), ADR 5.6 D44.
CREATE VIEW fact_claim AS
SELECT 'fact'::text AS claim_kind, id AS claim_id, extraction_id, filing_id, company_id,
       filed_at, period_id, concept_id, dimension_set_id, unit, context_ref,
       value, decimals, value_low, value_high, NULL::text AS rejection_reason
FROM fact
UNION ALL
SELECT 'rejection'::text, id, extraction_id, filing_id, company_id,
       filed_at, period_id, concept_id, dimension_set_id, unit, context_ref,
       NULL::numeric, NULL::integer, NULL::numeric, NULL::numeric, reason
FROM fact_rejection;

-- Why a fact can no longer support a current row (ADR 7.5), or NULL if it still can.
CREATE FUNCTION fact_displaced_by(bigint) RETURNS text LANGUAGE sql STABLE AS $$
SELECT CASE
  WHEN e.ended_change_set_id IS NOT NULL THEN 'inputs_ended'
  WHEN EXISTS (
    SELECT 1 FROM fact_rejection r
    JOIN fact_extraction re ON re.id = r.extraction_id AND re.ended_change_set_id IS NULL
    JOIN filing rg ON rg.id = r.filing_id
    WHERE (r.company_id, r.period_id, r.concept_id, r.dimension_set_id, r.unit)
        = (f.company_id, f.period_id, f.concept_id, f.dimension_set_id, f.unit)
      AND (r.filed_at, rg.accession_no COLLATE "C") > (f.filed_at, g.accession_no COLLATE "C")
  ) THEN 'inputs_unverifiable'
  WHEN EXISTS (
    SELECT 1 FROM fact n
    JOIN fact_extraction ne ON ne.id = n.extraction_id AND ne.ended_change_set_id IS NULL
    JOIN filing ng ON ng.id = n.filing_id
    WHERE (n.company_id, n.period_id, n.concept_id, n.dimension_set_id, n.unit)
        = (f.company_id, f.period_id, f.concept_id, f.dimension_set_id, f.unit)
      AND (n.filed_at, ng.accession_no COLLATE "C") > (f.filed_at, g.accession_no COLLATE "C")
      AND NOT (n.value = f.value AND n.decimals IS NOT DISTINCT FROM f.decimals)
  ) THEN 'inputs_restated'
END
FROM fact f
JOIN fact_extraction e ON e.id = f.extraction_id
JOIN filing g ON g.id = f.filing_id
WHERE f.id = $1
$$;

-- Current rows that rest on a fact. Later migrations add their own dependents.
CREATE VIEW current_fact_dependent AS
SELECT 'calculation'::text AS dependent_kind, c.id AS dependent_id, i.fact_id
FROM calculation_input i JOIN calculation c ON c.id = i.calculation_id
WHERE c.ended_change_set_id IS NULL;

-- AFTER, not BEFORE: generated columns are not computed yet in a BEFORE trigger.
CREATE FUNCTION immutable_except_end() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  ends text[] := ARRAY['ended_change_set_id', 'ended_reason', 'superseded_by'];
BEGIN
  IF OLD.ended_change_set_id IS NOT NULL
     OR (to_jsonb(NEW) - ends) IS DISTINCT FROM (to_jsonb(OLD) - ends) THEN
    RAISE EXCEPTION '% %: only its end can be recorded, once', TG_TABLE_NAME, OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION fiscal_period_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.id, NEW.company_id, NEW.start_date, NEW.end_date)
     IS DISTINCT FROM (OLD.id, OLD.company_id, OLD.start_date, OLD.end_date)
     OR (OLD.kind <> 'other' AND (NEW.kind, NEW.fiscal_year, NEW.fiscal_quarter)
         IS DISTINCT FROM (OLD.kind, OLD.fiscal_year, OLD.fiscal_quarter)) THEN
    RAISE EXCEPTION 'fiscal period %: dates and labels are fixed once resolved', OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION extraction_counts() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.fact_count <> (SELECT count(*) FROM fact WHERE extraction_id = NEW.id)
     OR NEW.rejected_count <> (SELECT count(*) FROM fact_rejection WHERE extraction_id = NEW.id)
  THEN
    RAISE EXCEPTION 'extraction %: its counts do not match its rows', NEW.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION rejection_key_not_stored() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM fact f
    WHERE (f.extraction_id, f.period_id, f.concept_id, f.dimension_set_id, f.unit)
        = (NEW.extraction_id, NEW.period_id, NEW.concept_id, NEW.dimension_set_id, NEW.unit))
  THEN
    RAISE EXCEPTION 'rejection %: the same extraction stores a fact for its key', NEW.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION calculation_inputs_complete() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  n integer; v numeric; lo numeric; hi numeric;
BEGIN
  SELECT count(*), sum(coefficient * value),
         sum(CASE WHEN coefficient = 1 THEN value_low ELSE -value_high END),
         sum(CASE WHEN coefficient = 1 THEN value_high ELSE -value_low END)
    INTO n, v, lo, hi FROM calculation_input WHERE calculation_id = NEW.id;
  IF n <> 2 OR (v, lo, hi) IS DISTINCT FROM (NEW.value, NEW.value_low, NEW.value_high) THEN
    RAISE EXCEPTION 'calculation %: its value does not follow from its two inputs', NEW.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;

-- The checks below read rows other transactions can change. They stay deferred, so they
-- run at COMMIT under the knowledge clock's lock (ADR 2.3).
CREATE FUNCTION calculation_input_eligible() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM calculation
             WHERE id = NEW.calculation_id AND ended_change_set_id IS NULL)
     AND fact_displaced_by(NEW.fact_id) IS NOT NULL THEN
    RAISE EXCEPTION 'calculation %: input fact % is not current (%)', NEW.calculation_id,
      NEW.fact_id, fact_displaced_by(NEW.fact_id)
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION extraction_end_dependents() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE d record;
BEGIN
  SELECT dep.* INTO d FROM fact f JOIN current_fact_dependent dep ON dep.fact_id = f.id
    WHERE f.extraction_id = NEW.id AND NEW.ended_change_set_id IS NOT NULL LIMIT 1;
  IF FOUND THEN
    RAISE EXCEPTION 'extraction % ended but current % % still rests on its fact %', NEW.id,
      d.dependent_kind, d.dependent_id, d.fact_id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION restatement_dependents() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE d record;
BEGIN
  SELECT dep.* INTO d
    FROM fact_claim n
    JOIN fact f ON (f.company_id, f.period_id, f.concept_id, f.dimension_set_id, f.unit)
                 = (n.company_id, n.period_id, n.concept_id, n.dimension_set_id, n.unit)
               AND f.extraction_id <> n.extraction_id
    JOIN current_fact_dependent dep ON dep.fact_id = f.id
    WHERE n.extraction_id = NEW.id AND fact_displaced_by(f.id) IS NOT NULL LIMIT 1;
  IF FOUND THEN
    RAISE EXCEPTION 'extraction % displaces fact % but current % % still rests on it', NEW.id,
      d.fact_id, d.dependent_kind, d.dependent_id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;
"""

FULLY_IMMUTABLE = (
    "filing_namespace",
    "xbrl_concept",
    "dimension_set",
    "dimension_set_member",
    "fact",
    "fact_rejection",
    "calculation_subject",
    "calculation_input",
)
ENDABLE = ("fact_extraction", "calculation")
OWN_CHANGE_SET = {
    "filing_namespace": "'created_change_set_id'",
    "xbrl_concept": "'created_change_set_id'",
    "dimension_set": "'created_change_set_id'",
    "dimension_set_member": "'dimension_set_id', 'dimension_set', 'created_change_set_id'",
    "fact_extraction": "'created_change_set_id'",
    "fact": "'extraction_id', 'fact_extraction', 'created_change_set_id'",
    "fact_rejection": "'extraction_id', 'fact_extraction', 'created_change_set_id'",
    "calculation": "'created_change_set_id'",
    "calculation_input": "'calculation_id', 'calculation', 'created_change_set_id'",
}
# trigger -> (event, table); each calls the function of the same name.
DEFERRED = {
    "extraction_counts": "INSERT ON fact_extraction",
    "rejection_key_not_stored": "INSERT ON fact_rejection",
    "calculation_inputs_complete": "INSERT ON calculation",
    "calculation_input_eligible": "INSERT ON calculation_input",
    "extraction_end_dependents": "UPDATE ON fact_extraction",
    "restatement_dependents": "INSERT ON fact_extraction",
}
DROP_FUNCTIONS = (
    *(f"{name}()" for name in DEFERRED),
    "fiscal_period_identity()",
    "immutable_except_end()",
    "fact_displaced_by(bigint)",
)

DATA_CHECKS = {
    "fact": "SELECT count(*) FROM fact",
    "fact_extraction": "SELECT count(*) FROM fact_extraction",
    "fact_rejection": "SELECT count(*) FROM fact_rejection",
    "filing_namespace": "SELECT count(*) FROM filing_namespace",
    "xbrl_concept": "SELECT count(*) FROM xbrl_concept",
    "dimension_set": "SELECT count(*) FROM dimension_set WHERE id <> 0",
    "calculation_subject": "SELECT count(*) FROM calculation_subject",
    "calculation": "SELECT count(*) FROM calculation",
    "fiscal_period": "SELECT count(*) FROM fiscal_period WHERE kind = 'other'",
}


def _refuse_if_present(what: str, checks: dict[str, str]) -> None:
    bind = op.get_bind()
    present = [
        f"{table} ({n} rows)"
        for table, sql in checks.items()
        if (n := int(bind.execute(sa.text(sql)).scalar_one()))
    ]
    if present:
        raise RuntimeError(
            f"migration 0003 {what} refused: data present in " + ", ".join(present) + ". "
            "Restore the backup taken before the upgrade, or write a forward migration "
            "(ADR 0001 decision D6)."
        )


def _replace_check(name: str, condition: str) -> None:
    op.drop_constraint(op.f(f"ck_fiscal_period_{name}"), "fiscal_period", type_="check")
    op.create_check_constraint(op.f(f"ck_fiscal_period_{name}"), "fiscal_period", condition)


def _guards() -> None:
    op.execute(FUNCTIONS)
    for table, args in OWN_CHANGE_SET.items():
        op.execute(
            f"CREATE TRIGGER require_own_open_change_set BEFORE INSERT ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION require_own_open_change_set({args})"
        )
    for table in FULLY_IMMUTABLE:
        op.execute(
            f"CREATE TRIGGER forbid_change BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
        )
    for table in ENDABLE:
        op.execute(
            f"CREATE TRIGGER require_own_open_change_set_at_end BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION require_own_open_change_set('ended_change_set_id')"
        )
        op.execute(
            f"CREATE TRIGGER immutable_except_end AFTER UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION immutable_except_end()"
        )
        op.execute(
            f"CREATE TRIGGER forbid_delete BEFORE DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
        )
        op.execute(
            f"GRANT UPDATE (ended_change_set_id, ended_reason, superseded_by) ON {table} "
            f"TO {PIPELINE}"
        )
    for table in (*FULLY_IMMUTABLE, *ENDABLE):
        op.execute(
            f"CREATE TRIGGER forbid_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()"
        )
    for name, event in DEFERRED.items():
        op.execute(
            f"CREATE CONSTRAINT TRIGGER {name} AFTER {event} DEFERRABLE INITIALLY DEFERRED "
            f"FOR EACH ROW EXECUTE FUNCTION {name}()"
        )
    op.execute(
        "CREATE TRIGGER fiscal_period_identity BEFORE UPDATE ON fiscal_period "
        "FOR EACH ROW EXECUTE FUNCTION fiscal_period_identity()"
    )
    op.execute(f"GRANT UPDATE (kind, fiscal_year, fiscal_quarter) ON fiscal_period TO {PIPELINE}")


def upgrade() -> None:
    _refuse_if_present("upgrade", {"fact": "SELECT count(*) FROM fact"})
    op.drop_table("fact")
    # First: extractions and calculations reference it.
    op.create_unique_constraint(
        op.f("uq_run_component_run_id_component_version"),
        "run_component",
        ["run_id", "component", "version"],
    )
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table(
        "dimension_set",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("owner_key", sa.BigInteger(), nullable=False),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            "(id = 0) = (created_change_set_id IS NULL)",
            name=op.f("ck_dimension_set_empty_set_only"),
        ),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_dimension_set_created_change_set_id_change_set"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dimension_set")),
        sa.UniqueConstraint("id", "owner_key", name=op.f("uq_dimension_set_id_owner_key")),
        sa.UniqueConstraint("key", name=op.f("uq_dimension_set_key")),
    )
    op.create_table(
        "xbrl_concept",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("taxonomy", sa.Text(), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "owner_key",
            sa.BigInteger(),
            sa.Computed("COALESCE(company_id, 0::bigint)", persisted=True),
            nullable=False,
        ),
        sa.Column("local_name", sa.Text(), nullable=False),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "(taxonomy LIKE 'ext.%%') = (company_id IS NOT NULL)",
            name=op.f("ck_xbrl_concept_extension_has_company"),
        ),
        sa.CheckConstraint(
            "local_name ~ '^[A-Za-z_][A-Za-z0-9._-]*$'", name=op.f("ck_xbrl_concept_local_name")
        ),
        sa.ForeignKeyConstraint(
            ["company_id"], ["company.id"], name=op.f("fk_xbrl_concept_company_id_company")
        ),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_xbrl_concept_created_change_set_id_change_set"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_xbrl_concept")),
        sa.UniqueConstraint("id", "owner_key", name=op.f("uq_xbrl_concept_id_owner_key")),
        sa.UniqueConstraint(
            "taxonomy",
            "owner_key",
            "local_name",
            name=op.f("uq_xbrl_concept_taxonomy_owner_key_local_name"),
        ),
    )
    op.create_table(
        "calculation_subject",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=False),
        sa.Column("period_id", sa.BigInteger(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("fy_start", sa.Date(), nullable=False),
        sa.Column("concept_id", sa.BigInteger(), nullable=False),
        sa.Column("concept_owner_key", sa.BigInteger(), nullable=False),
        sa.Column("dimension_set_id", sa.BigInteger(), nullable=False),
        sa.Column("dimension_owner_key", sa.BigInteger(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('discrete_quarter')", name=op.f("ck_calculation_subject_kind")
        ),
        sa.CheckConstraint(
            "concept_owner_key IN (0, company_id)",
            name=op.f("ck_calculation_subject_concept_owner"),
        ),
        sa.CheckConstraint(
            "dimension_owner_key IN (0, company_id)",
            name=op.f("ck_calculation_subject_dimension_owner"),
        ),
        sa.CheckConstraint(
            "period_start > fy_start", name=op.f("ck_calculation_subject_after_fiscal_year_start")
        ),
        sa.ForeignKeyConstraint(
            ["concept_id", "concept_owner_key"],
            ["xbrl_concept.id", "xbrl_concept.owner_key"],
            name=op.f("fk_calculation_subject_concept_id_xbrl_concept"),
        ),
        sa.ForeignKeyConstraint(
            ["dimension_set_id", "dimension_owner_key"],
            ["dimension_set.id", "dimension_set.owner_key"],
            name=op.f("fk_calculation_subject_dimension_set_id_dimension_set"),
        ),
        sa.ForeignKeyConstraint(
            ["period_id", "company_id", "period_start", "period_end"],
            [
                "fiscal_period.id",
                "fiscal_period.company_id",
                "fiscal_period.start_date",
                "fiscal_period.end_date",
            ],
            name=op.f("fk_calculation_subject_period_id_fiscal_period"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_calculation_subject")),
        sa.UniqueConstraint(
            "id",
            "company_id",
            "concept_id",
            "dimension_set_id",
            "unit",
            "fy_start",
            "period_start",
            "period_end",
            name="uq_calculation_subject_input_target",
        ),
        sa.UniqueConstraint(
            "id",
            "company_id",
            "period_id",
            name=op.f("uq_calculation_subject_id_company_id_period_id"),
        ),
        sa.UniqueConstraint(
            "kind",
            "period_id",
            "concept_id",
            "dimension_set_id",
            "unit",
            name=op.f("uq_calculation_subject_kind_period_id_concept_id_dimension_set_id_unit"),
        ),
    )
    op.create_table(
        "dimension_set_member",
        sa.Column("dimension_set_id", sa.BigInteger(), nullable=False),
        sa.Column("axis_concept_id", sa.BigInteger(), nullable=False),
        sa.Column("set_owner_key", sa.BigInteger(), nullable=False),
        sa.Column("axis_owner_key", sa.BigInteger(), nullable=False),
        sa.Column("member_concept_id", sa.BigInteger(), nullable=False),
        sa.Column("member_owner_key", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "axis_owner_key IN (0, set_owner_key)", name=op.f("ck_dimension_set_member_axis_owner")
        ),
        sa.CheckConstraint(
            "member_owner_key IN (0, set_owner_key)",
            name=op.f("ck_dimension_set_member_member_owner"),
        ),
        sa.ForeignKeyConstraint(
            ["axis_concept_id", "axis_owner_key"],
            ["xbrl_concept.id", "xbrl_concept.owner_key"],
            name=op.f("fk_dimension_set_member_axis_concept_id_xbrl_concept"),
        ),
        sa.ForeignKeyConstraint(
            ["dimension_set_id", "set_owner_key"],
            ["dimension_set.id", "dimension_set.owner_key"],
            name=op.f("fk_dimension_set_member_dimension_set_id_dimension_set"),
        ),
        sa.ForeignKeyConstraint(
            ["member_concept_id", "member_owner_key"],
            ["xbrl_concept.id", "xbrl_concept.owner_key"],
            name=op.f("fk_dimension_set_member_member_concept_id_xbrl_concept"),
        ),
        sa.PrimaryKeyConstraint(
            "dimension_set_id", "axis_concept_id", name=op.f("pk_dimension_set_member")
        ),
    )
    op.create_table(
        "filing_namespace",
        sa.Column("filing_id", sa.BigInteger(), nullable=False),
        sa.Column("namespace_uri", sa.Text(), nullable=False),
        sa.Column("taxonomy", sa.Text(), nullable=False),
        sa.Column("release", sa.Text(), nullable=True),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_filing_namespace_created_change_set_id_change_set"),
        ),
        sa.ForeignKeyConstraint(
            ["filing_id"], ["filing.id"], name=op.f("fk_filing_namespace_filing_id_filing")
        ),
        sa.PrimaryKeyConstraint("filing_id", "namespace_uri", name=op.f("pk_filing_namespace")),
    )
    op.create_table(
        "calculation",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("subject_id", sa.BigInteger(), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=False),
        sa.Column("period_id", sa.BigInteger(), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("formula", sa.Text(), nullable=False),
        sa.Column("formula_version", sa.Text(), nullable=False),
        sa.Column(
            "form_component",
            sa.Text(),
            sa.Computed("'formulas'::text", persisted=True),
            nullable=False,
        ),
        sa.Column("input_hash", sa.Text(), nullable=False),
        sa.Column("value", sa.Numeric(), nullable=False),
        sa.Column("value_low", sa.Numeric(), nullable=False),
        sa.Column("value_high", sa.Numeric(), nullable=False),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.Column("ended_change_set_id", sa.BigInteger(), nullable=True),
        sa.Column("ended_reason", sa.Text(), nullable=True),
        sa.Column("superseded_by", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            "(ended_reason IS NOT DISTINCT FROM 'superseded') = (superseded_by IS NOT NULL)",
            name=op.f("ck_calculation_superseded_has_replacement"),
        ),
        sa.CheckConstraint(
            "ended_reason IN ('superseded', 'inputs_ended', 'inputs_restated', "
            "'inputs_unverifiable')",
            name=op.f("ck_calculation_ended_reason"),
        ),
        sa.CheckConstraint(
            "formula IN ('minuend_minus_subtrahend')", name=op.f("ck_calculation_formula")
        ),
        sa.CheckConstraint(
            "(ended_change_set_id IS NULL) = (ended_reason IS NULL)",
            name=op.f("ck_calculation_end_complete"),
        ),
        sa.CheckConstraint(
            "ended_change_set_id IS DISTINCT FROM created_change_set_id",
            name=op.f("ck_calculation_end_after_creation"),
        ),
        sa.CheckConstraint(
            "superseded_by IS DISTINCT FROM id", name=op.f("ck_calculation_not_self")
        ),
        sa.CheckConstraint(
            "value_low <= value AND value <= value_high", name=op.f("ck_calculation_interval")
        ),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_calculation_created_change_set_id_change_set"),
        ),
        sa.ForeignKeyConstraint(
            ["ended_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_calculation_ended_change_set_id_change_set"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "form_component", "formula_version"],
            ["run_component.run_id", "run_component.component", "run_component.version"],
            name=op.f("fk_calculation_run_id_run_component"),
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_calculation_run_id_run")),
        sa.ForeignKeyConstraint(
            ["subject_id", "company_id", "period_id"],
            [
                "calculation_subject.id",
                "calculation_subject.company_id",
                "calculation_subject.period_id",
            ],
            name=op.f("fk_calculation_subject_id_calculation_subject"),
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by", "subject_id"],
            ["calculation.id", "calculation.subject_id"],
            name=op.f("fk_calculation_superseded_by_calculation"),
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_calculation")),
        sa.UniqueConstraint(
            "id", "company_id", "period_id", name=op.f("uq_calculation_id_company_id_period_id")
        ),
        sa.UniqueConstraint("id", "subject_id", name=op.f("uq_calculation_id_subject_id")),
    )
    op.create_index(
        "uq_calculation_current",
        "calculation",
        ["subject_id"],
        unique=True,
        postgresql_where=sa.text("ended_change_set_id IS NULL"),
    )
    op.create_table(
        "fact_extraction",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("filing_id", sa.BigInteger(), nullable=False),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("document_id", sa.BigInteger(), nullable=False),
        sa.Column("extraction_version", sa.Text(), nullable=False),
        sa.Column(
            "ext_component",
            sa.Text(),
            sa.Computed("'extractor'::text", persisted=True),
            nullable=False,
        ),
        sa.Column("taxonomy_registry_version", sa.Text(), nullable=False),
        sa.Column(
            "tax_component",
            sa.Text(),
            sa.Computed("'taxonomy_registry'::text", persisted=True),
            nullable=False,
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fact_count", sa.Integer(), nullable=False),
        sa.Column("nil_count", sa.Integer(), nullable=False),
        sa.Column("duplicate_count", sa.Integer(), nullable=False),
        sa.Column("non_numeric_count", sa.Integer(), nullable=False),
        sa.Column("rejected_count", sa.Integer(), nullable=False),
        sa.Column(
            "is_complete",
            sa.Boolean(),
            sa.Computed("rejected_count = 0", persisted=True),
            nullable=False,
        ),
        sa.Column(
            "pending_checks",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
            comment="Checks not performed yet (spikes A and B). Not empty: provisional",
        ),
        sa.Column(
            "cover",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
            comment="Cover page dates and labels: the fiscal calendar's evidence",
        ),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.Column("ended_change_set_id", sa.BigInteger(), nullable=True),
        sa.Column("ended_reason", sa.Text(), nullable=True),
        sa.Column("superseded_by", sa.BigInteger(), nullable=True),
        sa.Column(
            "succeeded_marker",
            sa.Text(),
            sa.Computed("'succeeded'::text", persisted=True),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(ended_reason IS NOT DISTINCT FROM 'superseded') = (superseded_by IS NOT NULL)",
            name=op.f("ck_fact_extraction_superseded_has_replacement"),
        ),
        sa.CheckConstraint(
            "(status = 'failed') = (error IS NOT NULL)",
            name=op.f("ck_fact_extraction_error_iff_failed"),
        ),
        sa.CheckConstraint(
            "ended_reason IN ('superseded', 'retracted')",
            name=op.f("ck_fact_extraction_ended_reason"),
        ),
        sa.CheckConstraint(
            "status = 'succeeded' OR (ended_change_set_id IS NULL AND superseded_by IS NULL)",
            name=op.f("ck_fact_extraction_failed_never_ends"),
        ),
        sa.CheckConstraint(
            "status = 'succeeded' OR (fact_count = 0 AND rejected_count = 0)",
            name=op.f("ck_fact_extraction_failed_has_no_facts"),
        ),
        sa.CheckConstraint(
            "status IN ('succeeded', 'failed')", name=op.f("ck_fact_extraction_status")
        ),
        sa.CheckConstraint(
            "(ended_change_set_id IS NULL) = (ended_reason IS NULL)",
            name=op.f("ck_fact_extraction_end_complete"),
        ),
        sa.CheckConstraint(
            "ended_change_set_id IS DISTINCT FROM created_change_set_id",
            name=op.f("ck_fact_extraction_end_after_creation"),
        ),
        sa.CheckConstraint(
            "fact_count >= 0 AND nil_count >= 0 AND duplicate_count >= 0 "
            "AND rejected_count >= 0 AND non_numeric_count >= 0",
            name=op.f("ck_fact_extraction_counts_non_negative"),
        ),
        sa.CheckConstraint(
            "finished_at >= started_at", name=op.f("ck_fact_extraction_finished_after_start")
        ),
        sa.CheckConstraint(
            "superseded_by IS DISTINCT FROM id", name=op.f("ck_fact_extraction_not_self")
        ),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_fact_extraction_created_change_set_id_change_set"),
        ),
        sa.ForeignKeyConstraint(
            ["ended_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_fact_extraction_ended_change_set_id_change_set"),
        ),
        sa.ForeignKeyConstraint(
            ["filing_id", "filename", "document_id"],
            [
                "filing_document.filing_id",
                "filing_document.filename",
                "filing_document.document_id",
            ],
            name=op.f("fk_fact_extraction_filing_id_filing_document"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "ext_component", "extraction_version"],
            ["run_component.run_id", "run_component.component", "run_component.version"],
            name=op.f("fk_fact_extraction_run_id_run_component"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "tax_component", "taxonomy_registry_version"],
            ["run_component.run_id", "run_component.component", "run_component.version"],
            name="fk_fact_extraction_tax_component_run_component",
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_fact_extraction_run_id_run")),
        sa.ForeignKeyConstraint(
            ["superseded_by", "filing_id", "document_id", "succeeded_marker"],
            [
                "fact_extraction.id",
                "fact_extraction.filing_id",
                "fact_extraction.document_id",
                "fact_extraction.status",
            ],
            name=op.f("fk_fact_extraction_superseded_by_fact_extraction"),
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fact_extraction")),
        sa.UniqueConstraint(
            "id",
            "filing_id",
            "document_id",
            "status",
            name=op.f("uq_fact_extraction_id_filing_id_document_id_status"),
        ),
        sa.UniqueConstraint("id", "filing_id", name=op.f("uq_fact_extraction_id_filing_id")),
    )
    op.create_index(
        "uq_fact_extraction_current",
        "fact_extraction",
        ["filing_id"],
        unique=True,
        postgresql_where=sa.text("status = 'succeeded' AND ended_change_set_id IS NULL"),
    )
    op.create_index(
        "uq_fact_extraction_version",
        "fact_extraction",
        ["filing_id", "document_id", "extraction_version"],
        unique=True,
        postgresql_where=sa.text("status = 'succeeded'"),
    )
    op.create_table(
        "fact",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("extraction_id", sa.BigInteger(), nullable=False),
        sa.Column("filing_id", sa.BigInteger(), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=False),
        sa.Column("filed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_id", sa.BigInteger(), nullable=False),
        sa.Column("concept_id", sa.BigInteger(), nullable=False),
        sa.Column("concept_owner_key", sa.BigInteger(), nullable=False),
        sa.Column("dimension_set_id", sa.BigInteger(), nullable=False),
        sa.Column("dimension_owner_key", sa.BigInteger(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.Column("value_lexical", sa.Text(), nullable=False),
        sa.Column("value", sa.Numeric(), nullable=False),
        sa.Column("decimals_lexical", sa.Text(), nullable=False),
        sa.Column("decimals", sa.Integer(), nullable=True),
        sa.Column("value_low", sa.Numeric(), nullable=False),
        sa.Column("value_high", sa.Numeric(), nullable=False),
        sa.Column("context_ref", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "(decimals_lexical = 'INF') = (decimals IS NULL)", name=op.f("ck_fact_decimals_inf")
        ),
        sa.CheckConstraint(
            "decimals_lexical ~ '^(INF|[+-]?[0-9]+)$'", name=op.f("ck_fact_decimals_grammar")
        ),
        sa.CheckConstraint(
            UNIT_CANONICAL,
            name=op.f("ck_fact_unit_canonical"),
        ),
        sa.CheckConstraint(
            "value_lexical ~ '^[+-]?([0-9]+(\\.[0-9]*)?|\\.[0-9]+)$'",
            name=op.f("ck_fact_value_grammar"),
        ),
        sa.CheckConstraint(
            "concept_owner_key IN (0, company_id)", name=op.f("ck_fact_concept_owner")
        ),
        sa.CheckConstraint(
            "decimals IS NULL OR decimals = decimals_lexical::integer",
            name=op.f("ck_fact_decimals_value"),
        ),
        sa.CheckConstraint(
            "decimals IS NULL OR decimals BETWEEN -30 AND 30", name=op.f("ck_fact_decimals_range")
        ),
        sa.CheckConstraint(
            "decimals IS NULL OR value = round(value, decimals)",
            name=op.f("ck_fact_no_excess_digits"),
        ),
        sa.CheckConstraint(
            "dimension_owner_key IN (0, company_id)", name=op.f("ck_fact_dimension_owner")
        ),
        sa.CheckConstraint(
            "value = value_lexical::numeric", name=op.f("ck_fact_value_matches_lexical")
        ),
        sa.CheckConstraint(
            VALUE_HIGH,
            name=op.f("ck_fact_value_high"),
        ),
        sa.CheckConstraint(
            VALUE_LOW,
            name=op.f("ck_fact_value_low"),
        ),
        sa.ForeignKeyConstraint(
            ["concept_id", "concept_owner_key"],
            ["xbrl_concept.id", "xbrl_concept.owner_key"],
            name=op.f("fk_fact_concept_id_xbrl_concept"),
        ),
        sa.ForeignKeyConstraint(
            ["dimension_set_id", "dimension_owner_key"],
            ["dimension_set.id", "dimension_set.owner_key"],
            name=op.f("fk_fact_dimension_set_id_dimension_set"),
        ),
        sa.ForeignKeyConstraint(
            ["extraction_id", "filing_id"],
            ["fact_extraction.id", "fact_extraction.filing_id"],
            name=op.f("fk_fact_extraction_id_fact_extraction"),
        ),
        sa.ForeignKeyConstraint(
            ["filing_id", "company_id", "filed_at"],
            ["filing.id", "filing.company_id", "filing.accepted_at"],
            name=op.f("fk_fact_filing_id_filing"),
        ),
        sa.ForeignKeyConstraint(
            ["period_id", "company_id"],
            ["fiscal_period.id", "fiscal_period.company_id"],
            name=op.f("fk_fact_period_id_fiscal_period"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fact")),
        sa.UniqueConstraint(
            "extraction_id",
            "period_id",
            "concept_id",
            "dimension_set_id",
            "unit",
            name=op.f("uq_fact_extraction_id_period_id_concept_id_dimension_set_id_unit"),
        ),
        sa.UniqueConstraint(
            "id",
            "company_id",
            "concept_id",
            "dimension_set_id",
            "unit",
            "period_id",
            "value",
            "decimals_lexical",
            "value_low",
            "value_high",
            name="uq_fact_calculation_input_target",
        ),
        sa.UniqueConstraint(
            "id",
            "company_id",
            "period_id",
            "dimension_set_id",
            name=op.f("uq_fact_id_company_id_period_id_dimension_set_id"),
        ),
    )
    op.create_index(
        "ix_fact_claim_key",
        "fact",
        ["company_id", "period_id", "concept_id", "dimension_set_id", "unit", "filed_at"],
        unique=False,
    )
    op.create_table(
        "fact_rejection",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("extraction_id", sa.BigInteger(), nullable=False),
        sa.Column("filing_id", sa.BigInteger(), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=False),
        sa.Column("filed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_id", sa.BigInteger(), nullable=False),
        sa.Column("concept_id", sa.BigInteger(), nullable=False),
        sa.Column("concept_owner_key", sa.BigInteger(), nullable=False),
        sa.Column("dimension_set_id", sa.BigInteger(), nullable=False),
        sa.Column("dimension_owner_key", sa.BigInteger(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.Column("context_ref", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "reason IN ('fraction_unsupported')", name=op.f("ck_fact_rejection_reason")
        ),
        sa.CheckConstraint(
            UNIT_CANONICAL,
            name=op.f("ck_fact_rejection_unit_canonical"),
        ),
        sa.CheckConstraint(
            "concept_owner_key IN (0, company_id)", name=op.f("ck_fact_rejection_concept_owner")
        ),
        sa.CheckConstraint(
            "dimension_owner_key IN (0, company_id)", name=op.f("ck_fact_rejection_dimension_owner")
        ),
        sa.ForeignKeyConstraint(
            ["concept_id", "concept_owner_key"],
            ["xbrl_concept.id", "xbrl_concept.owner_key"],
            name=op.f("fk_fact_rejection_concept_id_xbrl_concept"),
        ),
        sa.ForeignKeyConstraint(
            ["dimension_set_id", "dimension_owner_key"],
            ["dimension_set.id", "dimension_set.owner_key"],
            name=op.f("fk_fact_rejection_dimension_set_id_dimension_set"),
        ),
        sa.ForeignKeyConstraint(
            ["extraction_id", "filing_id"],
            ["fact_extraction.id", "fact_extraction.filing_id"],
            name=op.f("fk_fact_rejection_extraction_id_fact_extraction"),
        ),
        sa.ForeignKeyConstraint(
            ["filing_id", "company_id", "filed_at"],
            ["filing.id", "filing.company_id", "filing.accepted_at"],
            name=op.f("fk_fact_rejection_filing_id_filing"),
        ),
        sa.ForeignKeyConstraint(
            ["period_id", "company_id"],
            ["fiscal_period.id", "fiscal_period.company_id"],
            name=op.f("fk_fact_rejection_period_id_fiscal_period"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fact_rejection")),
        sa.UniqueConstraint(
            "extraction_id",
            "period_id",
            "concept_id",
            "dimension_set_id",
            "unit",
            name=op.f("uq_fact_rejection_extraction_id_period_id_concept_id_dimension_set_id_unit"),
        ),
        sa.UniqueConstraint(
            "id",
            "company_id",
            "period_id",
            "dimension_set_id",
            name=op.f("uq_fact_rejection_id_company_id_period_id_dimension_set_id"),
        ),
    )
    op.create_index(
        "ix_fact_rejection_claim_key",
        "fact_rejection",
        ["company_id", "period_id", "concept_id", "dimension_set_id", "unit", "filed_at"],
        unique=False,
    )
    op.create_table(
        "calculation_input",
        sa.Column("calculation_id", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column(
            "coefficient",
            sa.SmallInteger(),
            sa.Computed("CASE role WHEN 'minuend'::text THEN 1 ELSE -1 END", persisted=True),
            nullable=False,
        ),
        sa.Column("subject_id", sa.BigInteger(), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=False),
        sa.Column("concept_id", sa.BigInteger(), nullable=False),
        sa.Column("dimension_set_id", sa.BigInteger(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.Column("fy_start", sa.Date(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("fact_id", sa.BigInteger(), nullable=False),
        sa.Column("input_period_id", sa.BigInteger(), nullable=False),
        sa.Column("input_start", sa.Date(), nullable=False),
        sa.Column("input_end", sa.Date(), nullable=False),
        sa.Column("value", sa.Numeric(), nullable=False),
        sa.Column("decimals_lexical", sa.Text(), nullable=False),
        sa.Column("value_low", sa.Numeric(), nullable=False),
        sa.Column("value_high", sa.Numeric(), nullable=False),
        sa.CheckConstraint(
            "input_end = CASE role WHEN 'minuend' THEN period_end ELSE period_start - 1 END",
            name=op.f("ck_calculation_input_ends_where_role_says"),
        ),
        sa.CheckConstraint(
            "role IN ('minuend', 'subtrahend')", name=op.f("ck_calculation_input_role")
        ),
        sa.CheckConstraint(
            "input_start = fy_start", name=op.f("ck_calculation_input_starts_with_fiscal_year")
        ),
        sa.ForeignKeyConstraint(
            ["calculation_id", "subject_id"],
            ["calculation.id", "calculation.subject_id"],
            name=op.f("fk_calculation_input_calculation_id_calculation"),
        ),
        sa.ForeignKeyConstraint(
            [
                "fact_id",
                "company_id",
                "concept_id",
                "dimension_set_id",
                "unit",
                "input_period_id",
                "value",
                "decimals_lexical",
                "value_low",
                "value_high",
            ],
            [
                "fact.id",
                "fact.company_id",
                "fact.concept_id",
                "fact.dimension_set_id",
                "fact.unit",
                "fact.period_id",
                "fact.value",
                "fact.decimals_lexical",
                "fact.value_low",
                "fact.value_high",
            ],
            name="fk_calculation_input_fact_id_fact",
        ),
        sa.ForeignKeyConstraint(
            ["input_period_id", "company_id", "input_start", "input_end"],
            [
                "fiscal_period.id",
                "fiscal_period.company_id",
                "fiscal_period.start_date",
                "fiscal_period.end_date",
            ],
            name=op.f("fk_calculation_input_input_period_id_fiscal_period"),
        ),
        sa.ForeignKeyConstraint(
            [
                "subject_id",
                "company_id",
                "concept_id",
                "dimension_set_id",
                "unit",
                "fy_start",
                "period_start",
                "period_end",
            ],
            [
                "calculation_subject.id",
                "calculation_subject.company_id",
                "calculation_subject.concept_id",
                "calculation_subject.dimension_set_id",
                "calculation_subject.unit",
                "calculation_subject.fy_start",
                "calculation_subject.period_start",
                "calculation_subject.period_end",
            ],
            name="fk_calculation_input_subject_id_calculation_subject",
        ),
        sa.PrimaryKeyConstraint("calculation_id", "role", name=op.f("pk_calculation_input")),
    )
    op.create_index("ix_calculation_input_fact_id", "calculation_input", ["fact_id"], unique=False)
    op.add_column(
        "company",
        sa.Column(
            "is_synthetic",
            sa.Boolean(),
            sa.Computed("cik ~ '^99999999'", persisted=True),
            nullable=False,
            comment="Fictional company: CIKs 99999999xx are reserved for synthetic data",
        ),
    )
    op.alter_column("fiscal_period", "fiscal_year", existing_type=sa.SMALLINT(), nullable=True)
    op.drop_constraint(
        op.f("uq_fiscal_period_company_id_kind_start_date_end_date"),
        "fiscal_period",
        type_="unique",
    )
    op.create_unique_constraint(
        op.f("uq_fiscal_period_company_id_start_date_end_date"),
        "fiscal_period",
        ["company_id", "start_date", "end_date"],
        postgresql_nulls_not_distinct=True,
    )
    # ### end Alembic commands ###
    _replace_check("kind", "kind IN ('quarter', 'year', 'year_to_date', 'instant', 'other')")
    _replace_check(
        "instant_has_no_start", "kind = 'other' OR (kind = 'instant') = (start_date IS NULL)"
    )
    _replace_check("date_order", "start_date IS NULL OR end_date >= start_date")
    op.create_check_constraint(
        op.f("ck_fiscal_period_other_is_unlabelled"),
        "fiscal_period",
        "(kind = 'other') = (fiscal_year IS NULL) AND (kind <> 'other' OR fiscal_quarter IS NULL)",
    )
    op.execute(
        "INSERT INTO dimension_set (id, key, owner_key) OVERRIDING SYSTEM VALUE VALUES (0, '', 0)"
    )
    _guards()


def downgrade() -> None:
    _refuse_if_present("downgrade", DATA_CHECKS)
    op.execute("DROP VIEW current_fact_dependent")
    op.execute("DROP VIEW fact_claim")
    op.execute("DROP TRIGGER fiscal_period_identity ON fiscal_period")
    op.execute(
        f"REVOKE UPDATE (kind, fiscal_year, fiscal_quarter) ON fiscal_period FROM {PIPELINE}"
    )
    op.drop_constraint(op.f("ck_fiscal_period_other_is_unlabelled"), "fiscal_period", type_="check")
    _replace_check("date_order", "start_date IS NULL OR end_date > start_date")
    _replace_check("instant_has_no_start", "(kind = 'instant') = (start_date IS NULL)")
    _replace_check("kind", "kind IN ('quarter', 'year', 'year_to_date', 'instant')")
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_constraint(
        op.f("uq_fiscal_period_company_id_start_date_end_date"), "fiscal_period", type_="unique"
    )
    op.create_unique_constraint(
        op.f("uq_fiscal_period_company_id_kind_start_date_end_date"),
        "fiscal_period",
        ["company_id", "kind", "start_date", "end_date"],
        postgresql_nulls_not_distinct=True,
    )
    op.alter_column("fiscal_period", "fiscal_year", existing_type=sa.SMALLINT(), nullable=False)
    op.drop_column("company", "is_synthetic")
    op.drop_index("ix_calculation_input_fact_id", table_name="calculation_input")
    op.drop_table("calculation_input")
    op.drop_index("ix_fact_rejection_claim_key", table_name="fact_rejection")
    op.drop_table("fact_rejection")
    op.drop_index("ix_fact_claim_key", table_name="fact")
    op.drop_table("fact")
    op.drop_index(
        "uq_fact_extraction_version",
        table_name="fact_extraction",
        postgresql_where=sa.text("status = 'succeeded'"),
    )
    op.drop_index(
        "uq_fact_extraction_current",
        table_name="fact_extraction",
        postgresql_where=sa.text("status = 'succeeded' AND ended_change_set_id IS NULL"),
    )
    op.drop_table("fact_extraction")
    op.drop_index(
        "uq_calculation_current",
        table_name="calculation",
        postgresql_where=sa.text("ended_change_set_id IS NULL"),
    )
    op.drop_table("calculation")
    op.drop_table("filing_namespace")
    op.drop_table("dimension_set_member")
    op.drop_table("calculation_subject")
    op.drop_table("xbrl_concept")
    op.drop_table("dimension_set")
    # ### end Alembic commands ###
    op.drop_constraint(
        op.f("uq_run_component_run_id_component_version"), "run_component", type_="unique"
    )
    for function in DROP_FUNCTIONS:
        op.execute(f"DROP FUNCTION {function}")
    # The M0 table, as in 0001.
    op.create_table(
        "fact",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=False),
        sa.Column("period_id", sa.BigInteger(), nullable=False),
        sa.Column("metric_key", sa.Text(), nullable=False),
        sa.Column(
            "dimension",
            sa.Text(),
            server_default=sa.text("''"),
            nullable=False,
            comment="Empty string means no dimension",
        ),
        sa.Column("value", sa.Numeric(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.Column("decimals", sa.Integer(), nullable=True),
        sa.Column("source_concept", sa.Text(), nullable=False),
        sa.Column("document_id", sa.BigInteger(), nullable=False),
        sa.Column("filed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "learned_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("superseded_by", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            "superseded_by IS NULL OR superseded_by <> id", name=op.f("ck_fact_not_self")
        ),
        sa.ForeignKeyConstraint(
            ["company_id"], ["company.id"], name=op.f("fk_fact_company_id_company")
        ),
        sa.ForeignKeyConstraint(
            ["document_id"], ["document.id"], name=op.f("fk_fact_document_id_document")
        ),
        sa.ForeignKeyConstraint(
            ["period_id"], ["fiscal_period.id"], name=op.f("fk_fact_period_id_fiscal_period")
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by"],
            ["fact.id"],
            name=op.f("fk_fact_superseded_by_fact"),
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fact")),
    )
    op.create_index(
        "ix_fact_lookup",
        "fact",
        ["company_id", "metric_key", "dimension", "period_id", "learned_at"],
        unique=False,
    )
    op.create_index(
        "uq_fact_current",
        "fact",
        ["company_id", "period_id", "metric_key", "dimension"],
        unique=True,
        postgresql_where=sa.text("superseded_by IS NULL"),
    )
    op.execute(f"GRANT UPDATE (superseded_by) ON fact TO {PIPELINE}")
