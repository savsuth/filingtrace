"""Knowledge clock, change sets, run provenance, config snapshots, filings, byte identity.

ADR 0001 revision 6, sections 2, 3, 6.1, 6.2, 11.1 and 12. Guard triggers raise SQLSTATE
class 23 (integrity_constraint_violation) so callers see an IntegrityError.

Upgrade refuses if M0 ``document`` or ``run`` rows exist: their new NOT NULL provenance
cannot be invented. Downgrade refuses whenever it would drop data (D6); recovery is a
restored backup or a forward migration.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PIPELINE = "weekly_intel_pipeline"
API = "weekly_intel_api"
SHA256 = "'^[0-9a-f]{64}$'"


class _XID8(sa.types.UserDefinedType[str]):
    cache_ok = True

    def get_col_spec(self, **_: object) -> str:
        return "xid8"


FUNCTIONS = r"""
CREATE FUNCTION knowledge_cluster_id() RETURNS bigint
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$ SELECT system_identifier FROM pg_control_system() $$;

CREATE FUNCTION change_set_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.seq IS NOT NULL OR NEW.committed_at IS NOT NULL THEN
    RAISE EXCEPTION 'a change set opens unstamped; only stamping sets seq'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.writer_cluster_id <> knowledge_cluster_id()
     OR NEW.writer_xid <> pg_current_xact_id() THEN
    RAISE EXCEPTION 'a change set belongs to the transaction that opens it'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION change_set_seq_once() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.seq IS NOT NULL THEN
    RAISE EXCEPTION 'change set % is stamped once', OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF (NEW.id, NEW.writer_cluster_id, NEW.writer_xid, NEW.run_id, NEW.stage, NEW.opened_at)
     IS DISTINCT FROM
     (OLD.id, OLD.writer_cluster_id, OLD.writer_xid, OLD.run_id, OLD.stage, OLD.opened_at) THEN
    RAISE EXCEPTION 'only seq and committed_at of a change set can change'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.writer_cluster_id <> knowledge_cluster_id()
     OR OLD.writer_xid <> pg_current_xact_id() THEN
    RAISE EXCEPTION 'only the owning transaction stamps change set %', OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF NEW.seq IS DISTINCT FROM (SELECT last_seq FROM knowledge_clock WHERE id = 1) THEN
    RAISE EXCEPTION 'change set % must be stamped with the knowledge clock''s new number',
      OLD.id USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$;

CREATE FUNCTION change_set_stamped() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (SELECT seq FROM change_set WHERE id = NEW.id) IS NULL THEN
    RAISE EXCEPTION 'change set % is not stamped at commit', NEW.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;

CREATE FUNCTION knowledge_clock_advance() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.id <> OLD.id OR NEW.last_seq <> OLD.last_seq + 1 THEN
    RAISE EXCEPTION 'the knowledge clock only advances by one'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$;

-- require_own_open_change_set(column [, parent_table, parent_column]):
-- the change set named by NEW.column, or by the parent row it points to, must be the
-- open (unstamped) change set of the current transaction. A NULL column is left to the
-- table's NOT NULL constraint.
CREATE FUNCTION require_own_open_change_set() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  ref bigint := (to_jsonb(NEW) ->> TG_ARGV[0])::bigint;
  change_set_id bigint;
BEGIN
  IF ref IS NULL THEN
    RETURN NEW;
  END IF;
  IF TG_NARGS = 1 THEN
    change_set_id := ref;
  ELSE
    EXECUTE format('SELECT %I FROM %I WHERE id = $1', TG_ARGV[2], TG_ARGV[1])
      INTO change_set_id USING ref;
  END IF;
  IF change_set_id IS NULL OR NOT EXISTS (
    SELECT 1 FROM change_set c
    WHERE c.id = change_set_id AND c.seq IS NULL
      AND c.writer_cluster_id = knowledge_cluster_id()
      AND c.writer_xid = pg_current_xact_id()
  ) THEN
    RAISE EXCEPTION '%.% must use this transaction''s open change set (got %)',
      TG_TABLE_NAME, TG_ARGV[0], ref USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$;

-- Row-level (UPDATE, DELETE) and statement-level (TRUNCATE) guard for history tables.
CREATE FUNCTION forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is immutable (% refused)', TG_TABLE_NAME, TG_OP
    USING ERRCODE = 'integrity_constraint_violation';
END $$;

-- Revision 8: a change set may only belong to a run that is still running when it commits.
-- Deferred, so the run-start transaction can open its change set before its run row exists
-- (ADR 11.2). FOR SHARE serialises with a concurrent abandonment of the same run.
CREATE FUNCTION change_set_run_running() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM 1 FROM run WHERE id = NEW.run_id AND status = 'running' FOR SHARE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'change set %: run % is not running at commit', NEW.id, NEW.run_id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;

-- Revision 8: every clock advance is matched by a change set stamped with the new number.
CREATE FUNCTION knowledge_clock_has_change_set() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM change_set WHERE seq = NEW.last_seq) THEN
    RAISE EXCEPTION 'the knowledge clock advanced to % without a change set stamped with it',
      NEW.last_seq USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NULL;
END $$;

-- Revision 8: a filing's identity is history; only its collection state changes.
CREATE FUNCTION filing_identity_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.id, NEW.company_id, NEW.accession_no, NEW.form, NEW.filed_at, NEW.accepted_at,
      NEW.period_of_report, NEW.items, NEW.primary_document, NEW.is_xbrl, NEW.is_inline_xbrl,
      NEW.discovered_change_set_id)
     IS DISTINCT FROM
     (OLD.id, OLD.company_id, OLD.accession_no, OLD.form, OLD.filed_at, OLD.accepted_at,
      OLD.period_of_report, OLD.items, OLD.primary_document, OLD.is_xbrl, OLD.is_inline_xbrl,
      OLD.discovered_change_set_id) THEN
    RAISE EXCEPTION 'filing %: only the collection columns can change', OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$;
"""

# Tables whose rows are history (ADR 13.2). DELETE and TRUNCATE are refused on all of them;
# rows of the fully immutable ones cannot be updated either. Triggers bind the table owner
# too, but the owner or a superuser can still disable or drop them (documented limit).
FULLY_IMMUTABLE = (
    "config_snapshot",
    "config_snapshot_file",
    "document",
    "filing_document",
    "retrieval",
    "run_component",
)
# Their permitted updates are guarded by their own triggers (stamp once, clock +1,
# collection columns only).
DELETE_GUARDED = ("change_set", "knowledge_clock", "filing")

DROP_FUNCTIONS = (
    "filing_identity_immutable()",
    "knowledge_clock_has_change_set()",
    "change_set_run_running()",
    "forbid_change()",
    "require_own_open_change_set()",
    "knowledge_clock_advance()",
    "change_set_stamped()",
    "change_set_seq_once()",
    "change_set_insert_guard()",
    "knowledge_cluster_id()",
)

NEW_TABLES = (
    "retrieval",
    "filing_document",
    "filing",
    "config_snapshot_file",
    "config_snapshot",
    "run_component",
    "change_set",
    "knowledge_clock",
)

DOWNGRADE_DATA_CHECKS = {
    "knowledge_clock": (
        "SELECT count(*) FROM knowledge_clock WHERE last_seq > 0 OR last_committed_at IS NOT NULL"
    ),
    "change_set": "SELECT count(*) FROM change_set",
    "run_component": "SELECT count(*) FROM run_component",
    "config_snapshot": "SELECT count(*) FROM config_snapshot",
    "config_snapshot_file": "SELECT count(*) FROM config_snapshot_file",
    "filing": "SELECT count(*) FROM filing",
    "filing_document": "SELECT count(*) FROM filing_document",
    "retrieval": "SELECT count(*) FROM retrieval",
    # Byte-identity rows cannot regain M0's NOT NULL url, source, doc_type, fetched_at.
    "document": "SELECT count(*) FROM document",
    # Provenance columns would be dropped, and 'abandoned' breaks the M0 status CHECK.
    "run": "SELECT count(*) FROM run",
}


def _count(sql: str) -> int:
    return int(op.get_bind().execute(sa.text(sql)).scalar_one())


def upgrade() -> None:
    present = [
        f"{table} ({n} rows)"
        for table in ("document", "run")
        if (n := _count(f"SELECT count(*) FROM {table}"))
    ]
    if present:
        raise RuntimeError(
            "migration 0002 refused: M0 rows exist in " + ", ".join(present) + ". Their new "
            "NOT NULL provenance (filing, retrieval, run build identity) cannot be invented."
        )

    op.execute(FUNCTIONS)

    op.create_unique_constraint(
        op.f("uq_fiscal_period_id_company_id"), "fiscal_period", ["id", "company_id"]
    )
    op.create_unique_constraint(
        op.f("uq_fiscal_period_id_company_id_start_date_end_date"),
        "fiscal_period",
        ["id", "company_id", "start_date", "end_date"],
    )

    op.create_table(
        "knowledge_clock",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("last_seq", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("id = 1", name=op.f("ck_knowledge_clock_single_row")),
        sa.CheckConstraint("last_seq >= 0", name=op.f("ck_knowledge_clock_last_seq_non_negative")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_clock")),
    )
    op.execute("INSERT INTO knowledge_clock (id, last_seq) VALUES (1, 0)")
    op.execute(
        "CREATE TRIGGER knowledge_clock_advance BEFORE UPDATE ON knowledge_clock "
        "FOR EACH ROW EXECUTE FUNCTION knowledge_clock_advance()"
    )

    op.create_table(
        "change_set",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column(
            "writer_cluster_id",
            sa.BigInteger(),
            server_default=sa.text("knowledge_cluster_id()"),
            nullable=False,
        ),
        sa.Column(
            "writer_xid", _XID8(), server_default=sa.text("pg_current_xact_id()"), nullable=False
        ),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("stage", sa.Text(), nullable=False),
        sa.Column(
            "opened_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("seq", sa.BigInteger(), nullable=True),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(seq IS NULL) = (committed_at IS NULL)", name=op.f("ck_change_set_stamp_complete")
        ),
        sa.CheckConstraint("seq IS NULL OR seq >= 1", name=op.f("ck_change_set_seq_positive")),
        # Deferred: the run-start transaction opens its change set for a reserved run id
        # before the run row exists (ADR 11.2, D28). Still checked at COMMIT.
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["run.id"],
            name=op.f("fk_change_set_run_id_run"),
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_change_set")),
        sa.UniqueConstraint("seq", name=op.f("uq_change_set_seq")),
        # Superkey for retrieval's composite key: a row's run is its change set's run.
        sa.UniqueConstraint("id", "run_id", name=op.f("uq_change_set_id_run_id")),
        # One change set per transaction, open or stamped (ADR 2.2, E25).
        sa.UniqueConstraint(
            "writer_cluster_id",
            "writer_xid",
            name=op.f("uq_change_set_writer_cluster_id_writer_xid"),
        ),
    )
    op.execute(
        "CREATE TRIGGER change_set_insert_guard BEFORE INSERT ON change_set "
        "FOR EACH ROW EXECUTE FUNCTION change_set_insert_guard()"
    )
    op.execute(
        "CREATE TRIGGER change_set_seq_once BEFORE UPDATE ON change_set "
        "FOR EACH ROW EXECUTE FUNCTION change_set_seq_once()"
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER change_set_stamped AFTER INSERT ON change_set "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION change_set_stamped()"
    )

    op.create_table(
        "config_snapshot",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("loader_version", sa.Text(), nullable=False),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(f"sha256 ~ {SHA256}", name=op.f("ck_config_snapshot_sha256_format")),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_config_snapshot_created_change_set_id_change_set"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_config_snapshot")),
        sa.UniqueConstraint("sha256", name=op.f("uq_config_snapshot_sha256")),
    )
    op.create_table(
        "config_snapshot_file",
        sa.Column("snapshot_id", sa.BigInteger(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "sha256 = encode(sha256(convert_to(content, 'UTF8')), 'hex')",
            name=op.f("ck_config_snapshot_file_sha256_matches_content"),
        ),
        sa.CheckConstraint(
            r"path !~ '^/' AND path !~ '(^|/)\.\.(/|$)' AND path <> ''",
            name=op.f("ck_config_snapshot_file_relative_path"),
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["config_snapshot.id"],
            name=op.f("fk_config_snapshot_file_snapshot_id_config_snapshot"),
        ),
        sa.PrimaryKeyConstraint("snapshot_id", "path", name=op.f("pk_config_snapshot_file")),
    )

    op.drop_column("run", "config_hash")
    op.alter_column("run", "git_sha", existing_type=sa.Text(), nullable=False)
    op.add_column("run", sa.Column("git_dirty", sa.Boolean(), nullable=False))
    op.add_column("run", sa.Column("build_source", sa.Text(), nullable=False))
    op.add_column("run", sa.Column("lockfile_sha256", sa.Text(), nullable=False))
    op.add_column("run", sa.Column("environment_verified", sa.Boolean(), nullable=False))
    op.add_column("run", sa.Column("python_version", sa.Text(), nullable=False))
    op.add_column("run", sa.Column("db_server_version", sa.Text(), nullable=False))
    op.add_column("run", sa.Column("image_digest", sa.Text(), nullable=True))
    op.add_column(
        "run",
        sa.Column(
            "production_eligible",
            sa.Boolean(),
            sa.Computed(
                "build_source = 'ci' AND NOT git_dirty AND environment_verified", persisted=True
            ),
            nullable=False,
        ),
    )
    op.add_column("run", sa.Column("config_snapshot_id", sa.BigInteger(), nullable=True))
    op.add_column("run", sa.Column("error", sa.Text(), nullable=True))
    op.add_column("run", sa.Column("recovered_by_run_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        op.f("fk_run_config_snapshot_id_config_snapshot"),
        "run",
        "config_snapshot",
        ["config_snapshot_id"],
        ["id"],
    )
    # Deferred: recovery points stale runs at the new run's id before that row exists.
    op.create_foreign_key(
        op.f("fk_run_recovered_by_run_id_run"),
        "run",
        "run",
        ["recovered_by_run_id"],
        ["id"],
        deferrable=True,
        initially="DEFERRED",
    )
    op.drop_constraint(op.f("ck_run_status"), "run", type_="check")
    for name, condition in (
        ("status", "status IN ('running', 'succeeded', 'failed', 'skipped', 'abandoned')"),
        ("error_iff_failed", "(status IN ('failed', 'abandoned')) = (error IS NOT NULL)"),
        (
            "abandoned_has_recoverer",
            "(status = 'abandoned') = (recovered_by_run_id IS NOT NULL)",
        ),
        ("not_own_recoverer", "recovered_by_run_id IS DISTINCT FROM id"),
        ("finished_after_start", "finished_at IS NULL OR finished_at >= started_at"),
        ("git_sha_format", "git_sha ~ '^[0-9a-f]{40}$'"),
        ("build_source", "build_source IN ('ci', 'local')"),
        ("lockfile_sha256_format", f"lockfile_sha256 ~ {SHA256}"),
    ):
        op.create_check_constraint(op.f(f"ck_run_{name}"), "run", condition)
    op.create_index(
        "uq_run_one_running_per_stage",
        "run",
        ["stage"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )

    op.create_table(
        "run_component",
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("component", sa.Text(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "component IN ('extractor', 'taxonomy_registry', 'formulas', 'config_loader', "
            "'coverage_rules', 'edgartools')",
            name=op.f("ck_run_component_component"),
        ),
        sa.CheckConstraint("version <> ''", name=op.f("ck_run_component_version_not_empty")),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_run_component_run_id_run")),
        sa.PrimaryKeyConstraint("run_id", "component", name=op.f("pk_run_component")),
    )

    op.drop_constraint(op.f("fk_document_company_id_company"), "document", type_="foreignkey")
    op.drop_constraint(
        op.f("fk_document_parent_document_id_document"), "document", type_="foreignkey"
    )
    op.drop_constraint(op.f("ck_document_source"), "document", type_="check")
    for column in (
        "company_id",
        "source",
        "doc_type",
        "accession_no",
        "url",
        "content_type",
        "published_at",
        "fetched_at",
        "parent_document_id",
    ):
        op.drop_column("document", column)
    op.add_column(
        "document",
        sa.Column(
            "stored_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
    )

    op.create_table(
        "filing",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("company_id", sa.BigInteger(), nullable=False),
        sa.Column("accession_no", sa.Text(), nullable=False),
        sa.Column("form", sa.Text(), nullable=False),
        sa.Column("filed_at", sa.Date(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_of_report", sa.Date(), nullable=True),
        sa.Column(
            "items", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False
        ),
        sa.Column("primary_document", sa.Text(), nullable=True),
        sa.Column("is_xbrl", sa.Boolean(), nullable=False),
        sa.Column("is_inline_xbrl", sa.Boolean(), nullable=False),
        sa.Column("discovered_change_set_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "collection_status", sa.Text(), server_default=sa.text("'pending'"), nullable=False
        ),
        sa.Column("collection_error", sa.Text(), nullable=True),
        sa.Column("collection_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "accession_no ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'",
            name=op.f("ck_filing_accession_no_format"),
        ),
        sa.CheckConstraint(
            "collection_status IN ('pending', 'collected', 'failed')",
            name=op.f("ck_filing_collection_status"),
        ),
        sa.CheckConstraint(
            "(collection_status = 'failed') = (collection_error IS NOT NULL)",
            name=op.f("ck_filing_failed_has_error"),
        ),
        sa.CheckConstraint(
            "(collection_status = 'collected') = (collected_at IS NOT NULL)",
            name=op.f("ck_filing_collected_at"),
        ),
        sa.CheckConstraint(
            "collection_attempts >= 0", name=op.f("ck_filing_attempts_non_negative")
        ),
        sa.CheckConstraint(
            "collection_status <> 'collected' OR collection_attempts >= 1",
            name=op.f("ck_filing_collected_after_attempt"),
        ),
        sa.ForeignKeyConstraint(
            ["company_id"], ["company.id"], name=op.f("fk_filing_company_id_company")
        ),
        sa.ForeignKeyConstraint(
            ["discovered_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_filing_discovered_change_set_id_change_set"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_filing")),
        sa.UniqueConstraint("accession_no", name=op.f("uq_filing_accession_no")),
        sa.UniqueConstraint("id", "company_id", name=op.f("uq_filing_id_company_id")),
        sa.UniqueConstraint(
            "id", "company_id", "accepted_at", name=op.f("uq_filing_id_company_id_accepted_at")
        ),
    )
    op.create_index(
        "ix_filing_company_id_form_filed_at", "filing", ["company_id", "form", "filed_at"]
    )

    op.create_table(
        "filing_document",
        sa.Column("filing_id", sa.BigInteger(), nullable=False),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("document_id", sa.BigInteger(), nullable=False),
        sa.Column("sec_type", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("sequence", sa.SmallInteger(), nullable=True),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["filing_id"], ["filing.id"], name=op.f("fk_filing_document_filing_id_filing")
        ),
        sa.ForeignKeyConstraint(
            ["document_id"], ["document.id"], name=op.f("fk_filing_document_document_id_document")
        ),
        sa.ForeignKeyConstraint(
            ["created_change_set_id"],
            ["change_set.id"],
            name=op.f("fk_filing_document_created_change_set_id_change_set"),
        ),
        sa.PrimaryKeyConstraint("filing_id", "filename", name=op.f("pk_filing_document")),
        sa.UniqueConstraint(
            "filing_id",
            "filename",
            "document_id",
            name=op.f("uq_filing_document_filing_id_filename_document_id"),
        ),
    )
    op.create_index("ix_filing_document_document_id", "filing_document", ["document_id"])

    op.create_table(
        "retrieval",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("resource_kind", sa.Text(), nullable=False),
        sa.Column("subject_company_id", sa.BigInteger(), nullable=True),
        sa.Column("filing_id", sa.BigInteger(), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("http_status", sa.SmallInteger(), nullable=True),
        sa.Column("content_type", sa.Text(), nullable=True),
        sa.Column("last_modified", sa.Text(), nullable=True),
        sa.Column("etag", sa.Text(), nullable=True),
        sa.Column("document_id", sa.BigInteger(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("created_change_set_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("source IN ('sec_edgar', 'fred')", name=op.f("ck_retrieval_source")),
        sa.CheckConstraint(
            "resource_kind IN ('submissions_json', 'companyfacts_json', 'filing_index', "
            "'filing_file', 'fred_series')",
            name=op.f("ck_retrieval_resource_kind"),
        ),
        sa.CheckConstraint(
            "(resource_kind IN ('filing_index', 'filing_file')) = (filing_id IS NOT NULL)",
            name=op.f("ck_retrieval_filing_resources_have_filing"),
        ),
        sa.CheckConstraint(
            "resource_kind NOT IN ('submissions_json', 'companyfacts_json') "
            "OR subject_company_id IS NOT NULL",
            name=op.f("ck_retrieval_company_resources_have_company"),
        ),
        sa.CheckConstraint(
            "resource_kind <> 'fred_series' OR subject_company_id IS NULL",
            name=op.f("ck_retrieval_fred_has_no_company"),
        ),
        # Under MATCH SIMPLE the composite foreign key below is skipped when the company is
        # NULL; this CHECK makes it always apply to a filing (ADR E9).
        sa.CheckConstraint(
            "filing_id IS NULL OR subject_company_id IS NOT NULL",
            name=op.f("ck_retrieval_filing_has_company"),
        ),
        sa.CheckConstraint(
            "(document_id IS NOT NULL) = (http_status IS NOT DISTINCT FROM 200)",
            name=op.f("ck_retrieval_document_iff_ok"),
        ),
        sa.CheckConstraint(
            "(error IS NOT NULL) = "
            "(http_status IS DISTINCT FROM 200 AND http_status IS DISTINCT FROM 304)",
            name=op.f("ck_retrieval_error_iff_not_ok"),
        ),
        sa.ForeignKeyConstraint(
            ["filing_id", "subject_company_id"],
            ["filing.id", "filing.company_id"],
            name=op.f("fk_retrieval_filing_id_filing"),
        ),
        sa.ForeignKeyConstraint(
            ["subject_company_id"],
            ["company.id"],
            name=op.f("fk_retrieval_subject_company_id_company"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"], ["document.id"], name=op.f("fk_retrieval_document_id_document")
        ),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"], name=op.f("fk_retrieval_run_id_run")),
        # Composite: the retrieval's run must be the run of the change set it was written in,
        # so no writer can attribute a retrieval to another (for example abandoned) run.
        sa.ForeignKeyConstraint(
            ["created_change_set_id", "run_id"],
            ["change_set.id", "change_set.run_id"],
            name=op.f("fk_retrieval_created_change_set_id_change_set"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_retrieval")),
    )
    op.create_index("ix_retrieval_url_fetched_at", "retrieval", ["url", sa.text("fetched_at DESC")])
    op.create_index("ix_retrieval_document_id", "retrieval", ["document_id"])

    for table, column, parent in (
        ("filing", "discovered_change_set_id", None),
        ("filing_document", "created_change_set_id", None),
        ("retrieval", "created_change_set_id", None),
        ("config_snapshot", "created_change_set_id", None),
        ("config_snapshot_file", "snapshot_id", ("config_snapshot", "created_change_set_id")),
    ):
        args = f"'{column}'" if parent is None else f"'{column}', '{parent[0]}', '{parent[1]}'"
        op.execute(
            f"CREATE TRIGGER require_own_open_change_set BEFORE INSERT ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION require_own_open_change_set({args})"
        )
    for table in FULLY_IMMUTABLE:
        op.execute(
            f"CREATE TRIGGER forbid_change BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
        )
    for table in DELETE_GUARDED:
        op.execute(
            f"CREATE TRIGGER forbid_delete BEFORE DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
        )
    for table in (*FULLY_IMMUTABLE, *DELETE_GUARDED):
        op.execute(
            f"CREATE TRIGGER forbid_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()"
        )
    op.execute(
        "CREATE CONSTRAINT TRIGGER change_set_run_running AFTER INSERT ON change_set "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION change_set_run_running()"
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER knowledge_clock_has_change_set AFTER UPDATE ON "
        "knowledge_clock DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
        "EXECUTE FUNCTION knowledge_clock_has_change_set()"
    )
    op.execute(
        "CREATE TRIGGER filing_identity_immutable BEFORE UPDATE ON filing "
        "FOR EACH ROW EXECUTE FUNCTION filing_identity_immutable()"
    )

    _grant()


def _grant() -> None:
    # New tables already get SELECT (both roles), INSERT (pipeline) and sequence USAGE from
    # the default privileges set in 0001. Only the UPDATE rights are explicit.
    op.execute(f"GRANT UPDATE (last_seq, last_committed_at) ON knowledge_clock TO {PIPELINE}")
    op.execute(f"GRANT UPDATE (seq, committed_at) ON change_set TO {PIPELINE}")
    op.execute(
        "GRANT UPDATE (collection_status, collection_error, collection_attempts, collected_at) "
        f"ON filing TO {PIPELINE}"
    )
    # Provenance is written once at INSERT (ADR 3.2): the M0 grant on git_sha is withdrawn.
    op.execute(f"REVOKE UPDATE (git_sha) ON run FROM {PIPELINE}")
    op.execute(f"GRANT UPDATE (error, recovered_by_run_id) ON run TO {PIPELINE}")
    op.execute(f"REVOKE INSERT ON knowledge_clock FROM {PIPELINE}")


def downgrade() -> None:
    present = [
        f"{table} ({n} rows)" for table, sql in DOWNGRADE_DATA_CHECKS.items() if (n := _count(sql))
    ]
    if present:
        raise RuntimeError(
            "migration 0002 downgrade refused: data present in "
            + ", ".join(present)
            + ". Data-bearing downgrades are prohibited (ADR 0001 decision D6): restore the "
            "backup taken before the upgrade, or write a forward migration."
        )

    op.execute(f"REVOKE UPDATE (error, recovered_by_run_id) ON run FROM {PIPELINE}")

    op.drop_table("run_component")
    op.drop_index("uq_run_one_running_per_stage", table_name="run")
    for name in (
        "status",
        "error_iff_failed",
        "abandoned_has_recoverer",
        "not_own_recoverer",
        "finished_after_start",
        "git_sha_format",
        "build_source",
        "lockfile_sha256_format",
    ):
        op.drop_constraint(op.f(f"ck_run_{name}"), "run", type_="check")
    op.create_check_constraint(
        op.f("ck_run_status"), "run", "status IN ('running', 'succeeded', 'failed', 'skipped')"
    )
    op.drop_constraint(op.f("fk_run_recovered_by_run_id_run"), "run", type_="foreignkey")
    op.drop_constraint(op.f("fk_run_config_snapshot_id_config_snapshot"), "run", type_="foreignkey")
    for column in (
        "recovered_by_run_id",
        "error",
        "config_snapshot_id",
        "production_eligible",
        "image_digest",
        "db_server_version",
        "python_version",
        "environment_verified",
        "lockfile_sha256",
        "build_source",
        "git_dirty",
    ):
        op.drop_column("run", column)
    op.alter_column("run", "git_sha", existing_type=sa.Text(), nullable=True)
    op.add_column("run", sa.Column("config_hash", sa.Text(), nullable=True))
    op.execute(f"GRANT UPDATE (git_sha, config_hash) ON run TO {PIPELINE}")

    for table in NEW_TABLES:
        if table in {"run_component", "change_set", "knowledge_clock"}:
            continue
        op.drop_table(table)

    # document stays (M0 table); its revision 8 guard triggers go before its columns change.
    op.execute("DROP TRIGGER forbid_change ON document")
    op.execute("DROP TRIGGER forbid_truncate ON document")
    op.drop_column("document", "stored_at")
    op.add_column("document", sa.Column("company_id", sa.BigInteger(), nullable=True))
    op.add_column("document", sa.Column("source", sa.Text(), nullable=False))
    op.add_column("document", sa.Column("doc_type", sa.Text(), nullable=False))
    op.add_column("document", sa.Column("accession_no", sa.Text(), nullable=True))
    op.add_column("document", sa.Column("url", sa.Text(), nullable=False))
    op.add_column("document", sa.Column("content_type", sa.Text(), nullable=False))
    op.add_column("document", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("document", sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False))
    op.add_column("document", sa.Column("parent_document_id", sa.BigInteger(), nullable=True))
    op.create_check_constraint(
        op.f("ck_document_source"), "document", "source IN ('sec_edgar', 'fred')"
    )
    op.create_foreign_key(
        op.f("fk_document_company_id_company"), "document", "company", ["company_id"], ["id"]
    )
    op.create_foreign_key(
        op.f("fk_document_parent_document_id_document"),
        "document",
        "document",
        ["parent_document_id"],
        ["id"],
    )

    op.drop_table("change_set")
    op.drop_table("knowledge_clock")

    op.drop_constraint(
        op.f("uq_fiscal_period_id_company_id_start_date_end_date"), "fiscal_period", type_="unique"
    )
    op.drop_constraint(op.f("uq_fiscal_period_id_company_id"), "fiscal_period", type_="unique")

    for function in DROP_FUNCTIONS:
        op.execute(f"DROP FUNCTION {function}")
