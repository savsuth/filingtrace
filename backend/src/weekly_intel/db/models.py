"""SQLAlchemy models (M0 baseline plus migration 0002, ADR 0001 revision 6).

Design rules (PLAN.md section 5): exact ``numeric`` values, ``timestamptz`` times,
CHECK constraints instead of ENUM types, and facts that are never overwritten:
a restated value is a new row and the old row gets ``superseded_by``.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.dialects.postgresql.base import ischema_names
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.schema import ForeignKeyConstraint
from sqlalchemy.types import UserDefinedType

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class XID8(UserDefinedType[str]):
    """PostgreSQL ``xid8``: a 64-bit transaction id that never wraps within a cluster."""

    cache_ok = True

    def get_col_spec(self, **_: object) -> str:
        return "XID8"


# Let reflection (Alembic's drift check) recognise the type instead of warning.
cast(dict[str, Any], ischema_names)["xid8"] = XID8


def _pk() -> Mapped[int]:
    return mapped_column(BigInteger, Identity(always=True), primary_key=True)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Company(Base):
    __tablename__ = "company"
    __table_args__ = (
        CheckConstraint("archetype IN ('standard', 'bank')", name="archetype"),
        CheckConstraint("cik ~ '^[0-9]{10}$'", name="cik_format"),
        CheckConstraint(
            "fiscal_year_end IS NULL OR fiscal_year_end ~ '^[0-9]{4}$'",
            name="fiscal_year_end_format",
        ),
    )

    id: Mapped[int] = _pk()
    cik: Mapped[str] = mapped_column(String(10), unique=True)
    ticker: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    other_tickers: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    archetype: Mapped[str] = mapped_column(Text)
    flags: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    fiscal_year_end: Mapped[str | None] = mapped_column(String(4), comment="MMDD, from XBRL")
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = _created_at()


class PeerGroup(Base):
    __tablename__ = "peer_group"

    id: Mapped[int] = _pk()
    slug: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)


class CompanyPeerGroup(Base):
    __tablename__ = "company_peer_group"
    __table_args__ = (
        CheckConstraint("valid_to IS NULL OR valid_to > valid_from", name="valid_range"),
    )

    company_id: Mapped[int] = mapped_column(ForeignKey("company.id"), primary_key=True)
    peer_group_id: Mapped[int] = mapped_column(ForeignKey("peer_group.id"), primary_key=True)
    valid_from: Mapped[date] = mapped_column(Date, primary_key=True)
    valid_to: Mapped[date | None] = mapped_column(Date)


class FiscalPeriod(Base):
    __tablename__ = "fiscal_period"
    __table_args__ = (
        CheckConstraint("kind IN ('quarter', 'year', 'year_to_date', 'instant')", name="kind"),
        CheckConstraint("fiscal_quarter BETWEEN 1 AND 4", name="fiscal_quarter_range"),
        CheckConstraint("(kind = 'instant') = (start_date IS NULL)", name="instant_has_no_start"),
        CheckConstraint("start_date IS NULL OR end_date > start_date", name="date_order"),
        CheckConstraint("weeks IS NULL OR weeks BETWEEN 1 AND 54", name="weeks_range"),
        CheckConstraint(
            "calendar_quarter IS NULL OR calendar_quarter ~ '^[0-9]{4}Q[1-4]$'",
            name="calendar_quarter_format",
        ),
        UniqueConstraint(
            "company_id", "kind", "start_date", "end_date", postgresql_nulls_not_distinct=True
        ),
        # Superkeys that later composite foreign keys reference (ADR 0001, 5.3 and 7.2).
        UniqueConstraint("id", "company_id"),
        UniqueConstraint("id", "company_id", "start_date", "end_date"),
    )

    id: Mapped[int] = _pk()
    company_id: Mapped[int] = mapped_column(ForeignKey("company.id"))
    kind: Mapped[str] = mapped_column(Text)
    fiscal_year: Mapped[int] = mapped_column(SmallInteger)
    fiscal_quarter: Mapped[int | None] = mapped_column(SmallInteger)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    weeks: Mapped[int | None] = mapped_column(SmallInteger)
    calendar_quarter: Mapped[str | None] = mapped_column(
        String(6), comment="Calendar quarter containing the period midpoint"
    )


class Document(Base):
    """Byte identity only; filing and retrieval metadata live elsewhere (ADR 0001, 6.2)."""

    __tablename__ = "document"
    __table_args__ = (
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        CheckConstraint("byte_size >= 0", name="byte_size_non_negative"),
    )

    id: Mapped[int] = _pk()
    byte_size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    stored_at: Mapped[datetime] = _created_at()


class DocumentSection(Base):
    __tablename__ = "document_section"
    __table_args__ = (
        CheckConstraint("char_end > char_start AND char_start >= 0", name="span"),
        Index("ix_document_section_search", "search", postgresql_using="gin"),
    )

    id: Mapped[int] = _pk()
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id"))
    kind: Mapped[str] = mapped_column(Text)
    char_start: Mapped[int] = mapped_column(Integer)
    char_end: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    search: Mapped[Any] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english'::regconfig, text)", persisted=True)
    )


class Fact(Base):
    """A reported value as filed. Never updated except to set ``superseded_by``."""

    __tablename__ = "fact"
    __table_args__ = (
        CheckConstraint("superseded_by IS NULL OR superseded_by <> id", name="not_self"),
        Index(
            "uq_fact_current",
            "company_id",
            "period_id",
            "metric_key",
            "dimension",
            unique=True,
            postgresql_where=text("superseded_by IS NULL"),
        ),
        Index("ix_fact_lookup", "company_id", "metric_key", "dimension", "period_id", "learned_at"),
    )

    id: Mapped[int] = _pk()
    company_id: Mapped[int] = mapped_column(ForeignKey("company.id"))
    period_id: Mapped[int] = mapped_column(ForeignKey("fiscal_period.id"))
    metric_key: Mapped[str] = mapped_column(Text)
    dimension: Mapped[str] = mapped_column(
        Text, server_default=text("''"), comment="Empty string means no dimension"
    )
    value: Mapped[Decimal] = mapped_column(Numeric)
    unit: Mapped[str] = mapped_column(Text)
    decimals: Mapped[int | None] = mapped_column(Integer)
    source_concept: Mapped[str] = mapped_column(Text)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id"))
    filed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    learned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Deferred so a restatement can point the old row at the new row's id inside one
    # transaction before that row exists (see weekly_intel.db.facts.supersede_fact).
    superseded_by: Mapped[int | None] = mapped_column(
        ForeignKey("fact.id", deferrable=True, initially="DEFERRED")
    )


class Run(Base):
    """A pipeline run with its build and runtime provenance (ADR 0001, 3.2 and 11.1)."""

    __tablename__ = "run"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'skipped', 'abandoned')", name="status"
        ),
        CheckConstraint("(status = 'running') = (finished_at IS NULL)", name="finished"),
        CheckConstraint(
            "(status IN ('failed', 'abandoned')) = (error IS NOT NULL)", name="error_iff_failed"
        ),
        CheckConstraint(
            "(status = 'abandoned') = (recovered_by_run_id IS NOT NULL)",
            name="abandoned_has_recoverer",
        ),
        CheckConstraint("recovered_by_run_id IS DISTINCT FROM id", name="not_own_recoverer"),
        CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at", name="finished_after_start"
        ),
        CheckConstraint("git_sha ~ '^[0-9a-f]{40}$'", name="git_sha_format"),
        CheckConstraint("build_source IN ('ci', 'local')", name="build_source"),
        CheckConstraint("lockfile_sha256 ~ '^[0-9a-f]{64}$'", name="lockfile_sha256_format"),
        Index(
            "uq_run_one_running_per_stage",
            "stage",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[int] = _pk()
    stage: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime] = _created_at()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    git_sha: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    git_dirty: Mapped[bool] = mapped_column(Boolean)
    build_source: Mapped[str] = mapped_column(Text)
    lockfile_sha256: Mapped[str] = mapped_column(Text)
    environment_verified: Mapped[bool] = mapped_column(Boolean)
    python_version: Mapped[str] = mapped_column(Text)
    db_server_version: Mapped[str] = mapped_column(Text)
    image_digest: Mapped[str | None] = mapped_column(Text)
    production_eligible: Mapped[bool] = mapped_column(
        Boolean,
        Computed("build_source = 'ci' AND NOT git_dirty AND environment_verified", persisted=True),
    )
    # run -> config_snapshot -> change_set -> run is a cycle; the migration adds this key
    # with ALTER TABLE, and use_alter tells SQLAlchemy the same.
    config_snapshot_id: Mapped[int | None] = mapped_column(
        ForeignKey("config_snapshot.id", use_alter=True)
    )
    error: Mapped[str | None] = mapped_column(Text)
    # Deferred: recovery points stale runs at the new run's id before that row exists.
    recovered_by_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("run.id", deferrable=True, initially="DEFERRED")
    )


class RunComponent(Base):
    __tablename__ = "run_component"
    __table_args__ = (
        CheckConstraint(
            "component IN ('extractor', 'taxonomy_registry', 'formulas', 'config_loader', "
            "'coverage_rules', 'edgartools')",
            name="component",
        ),
        CheckConstraint("version <> ''", name="version_not_empty"),
    )

    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"), primary_key=True)
    component: Mapped[str] = mapped_column(Text, primary_key=True)
    version: Mapped[str] = mapped_column(Text)


class KnowledgeClock(Base):
    """One row. ``last_seq`` is the commit-ordered knowledge sequence (ADR 0001, 2.2)."""

    __tablename__ = "knowledge_clock"
    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("last_seq >= 0", name="last_seq_non_negative"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    last_seq: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    last_committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ChangeSet(Base):
    """One knowledge-writing transaction (ADR 0001, 2.2 and 2.3)."""

    __tablename__ = "change_set"
    __table_args__ = (
        CheckConstraint("(seq IS NULL) = (committed_at IS NULL)", name="stamp_complete"),
        CheckConstraint("seq IS NULL OR seq >= 1", name="seq_positive"),
        UniqueConstraint("writer_cluster_id", "writer_xid"),
        UniqueConstraint("id", "run_id"),
    )

    id: Mapped[int] = _pk()
    writer_cluster_id: Mapped[int] = mapped_column(
        BigInteger, server_default=text("knowledge_cluster_id()")
    )
    writer_xid: Mapped[str] = mapped_column(XID8, server_default=text("pg_current_xact_id()"))
    # Deferred: the run-start transaction opens its change set before the run row exists.
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", deferrable=True, initially="DEFERRED"))
    stage: Mapped[str] = mapped_column(Text)
    opened_at: Mapped[datetime] = _created_at()
    seq: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConfigSnapshot(Base):
    __tablename__ = "config_snapshot"
    __table_args__ = (CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),)

    id: Mapped[int] = _pk()
    sha256: Mapped[str] = mapped_column(Text, unique=True)
    captured_at: Mapped[datetime] = _created_at()
    loader_version: Mapped[str] = mapped_column(Text)
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))


class ConfigSnapshotFile(Base):
    __tablename__ = "config_snapshot_file"
    __table_args__ = (
        CheckConstraint(
            "sha256 = encode(sha256(convert_to(content, 'UTF8')), 'hex')",
            name="sha256_matches_content",
        ),
        CheckConstraint(
            r"path !~ '^/' AND path !~ '(^|/)\.\.(/|$)' AND path <> ''", name="relative_path"
        ),
    )

    snapshot_id: Mapped[int] = mapped_column(ForeignKey("config_snapshot.id"), primary_key=True)
    path: Mapped[str] = mapped_column(Text, primary_key=True)
    sha256: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)


class Filing(Base):
    """One SEC accession (ADR 0001, 6.2)."""

    __tablename__ = "filing"
    __table_args__ = (
        CheckConstraint(
            "accession_no ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'", name="accession_no_format"
        ),
        CheckConstraint(
            "collection_status IN ('pending', 'collected', 'failed')", name="collection_status"
        ),
        CheckConstraint(
            "(collection_status = 'failed') = (collection_error IS NOT NULL)",
            name="failed_has_error",
        ),
        CheckConstraint(
            "(collection_status = 'collected') = (collected_at IS NOT NULL)", name="collected_at"
        ),
        CheckConstraint("collection_attempts >= 0", name="attempts_non_negative"),
        CheckConstraint(
            "collection_status <> 'collected' OR collection_attempts >= 1",
            name="collected_after_attempt",
        ),
        UniqueConstraint("id", "company_id"),
        UniqueConstraint("id", "company_id", "accepted_at"),
        Index("ix_filing_company_id_form_filed_at", "company_id", "form", "filed_at"),
    )

    id: Mapped[int] = _pk()
    company_id: Mapped[int] = mapped_column(ForeignKey("company.id"))
    accession_no: Mapped[str] = mapped_column(Text, unique=True)
    form: Mapped[str] = mapped_column(Text)
    filed_at: Mapped[date] = mapped_column(Date)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_of_report: Mapped[date | None] = mapped_column(Date)
    items: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    primary_document: Mapped[str | None] = mapped_column(Text)
    is_xbrl: Mapped[bool] = mapped_column(Boolean)
    is_inline_xbrl: Mapped[bool] = mapped_column(Boolean)
    discovered_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))
    collection_status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    collection_error: Mapped[str | None] = mapped_column(Text)
    collection_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FilingDocument(Base):
    """Which stored bytes belong to which filing, under which filename."""

    __tablename__ = "filing_document"
    __table_args__ = (
        UniqueConstraint("filing_id", "filename", "document_id"),
        Index("ix_filing_document_document_id", "document_id"),
    )

    filing_id: Mapped[int] = mapped_column(ForeignKey("filing.id"), primary_key=True)
    filename: Mapped[str] = mapped_column(Text, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("document.id"))
    sec_type: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    sequence: Mapped[int | None] = mapped_column(SmallInteger)
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))


class Retrieval(Base):
    """One HTTP attempt (ADR 0001, 6.2)."""

    __tablename__ = "retrieval"
    __table_args__ = (
        CheckConstraint("source IN ('sec_edgar', 'fred')", name="source"),
        CheckConstraint(
            "resource_kind IN ('submissions_json', 'companyfacts_json', 'filing_index', "
            "'filing_file', 'fred_series')",
            name="resource_kind",
        ),
        CheckConstraint(
            "(resource_kind IN ('filing_index', 'filing_file')) = (filing_id IS NOT NULL)",
            name="filing_resources_have_filing",
        ),
        CheckConstraint(
            "resource_kind NOT IN ('submissions_json', 'companyfacts_json') "
            "OR subject_company_id IS NOT NULL",
            name="company_resources_have_company",
        ),
        CheckConstraint(
            "resource_kind <> 'fred_series' OR subject_company_id IS NULL",
            name="fred_has_no_company",
        ),
        CheckConstraint(
            "filing_id IS NULL OR subject_company_id IS NOT NULL", name="filing_has_company"
        ),
        CheckConstraint(
            "(document_id IS NOT NULL) = (http_status IS NOT DISTINCT FROM 200)",
            name="document_iff_ok",
        ),
        CheckConstraint(
            "(error IS NOT NULL) = "
            "(http_status IS DISTINCT FROM 200 AND http_status IS DISTINCT FROM 304)",
            name="error_iff_not_ok",
        ),
        ForeignKeyConstraint(
            ["filing_id", "subject_company_id"], ["filing.id", "filing.company_id"]
        ),
        # The retrieval's run is the run of its change set.
        ForeignKeyConstraint(
            ["created_change_set_id", "run_id"], ["change_set.id", "change_set.run_id"]
        ),
        Index("ix_retrieval_url_fetched_at", "url", text("fetched_at DESC")),
        Index("ix_retrieval_document_id", "document_id"),
    )

    id: Mapped[int] = _pk()
    source: Mapped[str] = mapped_column(Text)
    resource_kind: Mapped[str] = mapped_column(Text)
    subject_company_id: Mapped[int | None] = mapped_column(ForeignKey("company.id"))
    filing_id: Mapped[int | None] = mapped_column(BigInteger)
    url: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    http_status: Mapped[int | None] = mapped_column(SmallInteger)
    content_type: Mapped[str | None] = mapped_column(Text)
    last_modified: Mapped[str | None] = mapped_column(Text)
    etag: Mapped[str | None] = mapped_column(Text)
    document_id: Mapped[int | None] = mapped_column(ForeignKey("document.id"))
    error: Mapped[str | None] = mapped_column(Text)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    created_change_set_id: Mapped[int] = mapped_column(BigInteger)


class RunCompany(Base):
    __tablename__ = "run_company"
    __table_args__ = (
        CheckConstraint("status IN ('succeeded', 'failed', 'skipped')", name="status"),
    )

    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("company.id"), primary_key=True)
    status: Mapped[str] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
