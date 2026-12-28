"""SQLAlchemy models (M0 baseline plus migrations 0002 to 0005, ADR 0001).

Design rules (PLAN.md section 5): exact ``numeric`` values, ``timestamptz`` times,
CHECK constraints instead of ENUM types, and facts that are never overwritten: every
claim stays, and which one is current is decided when reading (``fact_claim``).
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
    is_synthetic: Mapped[bool] = mapped_column(
        Boolean,
        Computed("cik ~ '^99999999'", persisted=True),
        comment="Fictional company: CIKs 99999999xx are reserved for synthetic data",
    )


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
        CheckConstraint(
            "kind IN ('quarter', 'year', 'year_to_date', 'instant', 'other')", name="kind"
        ),
        CheckConstraint("fiscal_quarter BETWEEN 1 AND 4", name="fiscal_quarter_range"),
        CheckConstraint(
            "kind = 'other' OR (kind = 'instant') = (start_date IS NULL)",
            name="instant_has_no_start",
        ),
        CheckConstraint("start_date IS NULL OR end_date >= start_date", name="date_order"),
        CheckConstraint(
            "(kind = 'other') = (fiscal_year IS NULL) "
            "AND (kind <> 'other' OR fiscal_quarter IS NULL)",
            name="other_is_unlabelled",
        ),
        CheckConstraint("weeks IS NULL OR weeks BETWEEN 1 AND 54", name="weeks_range"),
        CheckConstraint(
            "calendar_quarter IS NULL OR calendar_quarter ~ '^[0-9]{4}Q[1-4]$'",
            name="calendar_quarter_format",
        ),
        # One row per pair of dates, so every claim about them shares a key.
        UniqueConstraint(
            "company_id", "start_date", "end_date", postgresql_nulls_not_distinct=True
        ),
        # Superkeys that later composite foreign keys reference (ADR 0001, 5.3 and 7.2).
        UniqueConstraint("id", "company_id"),
        UniqueConstraint("id", "company_id", "start_date", "end_date"),
    )

    id: Mapped[int] = _pk()
    company_id: Mapped[int] = mapped_column(ForeignKey("company.id"))
    kind: Mapped[str] = mapped_column(Text)
    fiscal_year: Mapped[int | None] = mapped_column(SmallInteger)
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


class FilingNamespace(Base):
    """The exact taxonomy release each filing used (ADR 0001, 4.1)."""

    __tablename__ = "filing_namespace"

    filing_id: Mapped[int] = mapped_column(ForeignKey("filing.id"), primary_key=True)
    namespace_uri: Mapped[str] = mapped_column(Text, primary_key=True)
    taxonomy: Mapped[str] = mapped_column(Text)
    release: Mapped[str | None] = mapped_column(Text)
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))


class XbrlConcept(Base):
    """A concept without its release year; ``owner_key`` 0 means a standard taxonomy."""

    __tablename__ = "xbrl_concept"
    __table_args__ = (
        CheckConstraint("local_name ~ '^[A-Za-z_][A-Za-z0-9._-]*$'", name="local_name"),
        CheckConstraint(
            "(taxonomy LIKE 'ext.%') = (company_id IS NOT NULL)", name="extension_has_company"
        ),
        UniqueConstraint("taxonomy", "owner_key", "local_name"),
        UniqueConstraint("id", "owner_key"),
    )

    id: Mapped[int] = _pk()
    taxonomy: Mapped[str] = mapped_column(Text)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("company.id"))
    owner_key: Mapped[int] = mapped_column(
        BigInteger, Computed("COALESCE(company_id, 0::bigint)", persisted=True), nullable=False
    )
    local_name: Mapped[str] = mapped_column(Text)
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))


class DimensionSet(Base):
    """Id 0 is the empty set: a consolidated value with no dimensions (ADR 0001, 4.3)."""

    __tablename__ = "dimension_set"
    __table_args__ = (
        CheckConstraint("(id = 0) = (created_change_set_id IS NULL)", name="empty_set_only"),
        UniqueConstraint("id", "owner_key"),
    )

    id: Mapped[int] = _pk()
    key: Mapped[str] = mapped_column(Text, unique=True)
    owner_key: Mapped[int] = mapped_column(BigInteger)
    created_change_set_id: Mapped[int | None] = mapped_column(ForeignKey("change_set.id"))


class DimensionSetMember(Base):
    __tablename__ = "dimension_set_member"
    __table_args__ = (
        CheckConstraint("axis_owner_key IN (0, set_owner_key)", name="axis_owner"),
        CheckConstraint("member_owner_key IN (0, set_owner_key)", name="member_owner"),
        ForeignKeyConstraint(
            ["dimension_set_id", "set_owner_key"], ["dimension_set.id", "dimension_set.owner_key"]
        ),
        ForeignKeyConstraint(
            ["axis_concept_id", "axis_owner_key"], ["xbrl_concept.id", "xbrl_concept.owner_key"]
        ),
        ForeignKeyConstraint(
            ["member_concept_id", "member_owner_key"],
            ["xbrl_concept.id", "xbrl_concept.owner_key"],
        ),
    )

    dimension_set_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    axis_concept_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    set_owner_key: Mapped[int] = mapped_column(BigInteger)
    axis_owner_key: Mapped[int] = mapped_column(BigInteger)
    member_concept_id: Mapped[int] = mapped_column(BigInteger)
    member_owner_key: Mapped[int] = mapped_column(BigInteger)


class FactExtraction(Base):
    """One attempt to read a filing's instance (ADR 0001, 5.2 and 5.6)."""

    __tablename__ = "fact_extraction"
    __table_args__ = (
        CheckConstraint("status IN ('succeeded', 'failed')", name="status"),
        CheckConstraint("(status = 'failed') = (error IS NOT NULL)", name="error_iff_failed"),
        CheckConstraint(
            "fact_count >= 0 AND nil_count >= 0 AND duplicate_count >= 0 "
            "AND rejected_count >= 0 AND non_numeric_count >= 0",
            name="counts_non_negative",
        ),
        CheckConstraint(
            "status = 'succeeded' OR (fact_count = 0 AND rejected_count = 0)",
            name="failed_has_no_facts",
        ),
        CheckConstraint(
            "status = 'succeeded' OR (ended_change_set_id IS NULL AND superseded_by IS NULL)",
            name="failed_never_ends",
        ),
        CheckConstraint(
            "(ended_change_set_id IS NULL) = (ended_reason IS NULL)", name="end_complete"
        ),
        CheckConstraint("ended_reason IN ('superseded', 'retracted')", name="ended_reason"),
        CheckConstraint(
            "(ended_reason IS NOT DISTINCT FROM 'superseded') = (superseded_by IS NOT NULL)",
            name="superseded_has_replacement",
        ),
        CheckConstraint("superseded_by IS DISTINCT FROM id", name="not_self"),
        CheckConstraint(
            "ended_change_set_id IS DISTINCT FROM created_change_set_id", name="end_after_creation"
        ),
        CheckConstraint("finished_at >= started_at", name="finished_after_start"),
        ForeignKeyConstraint(
            ["filing_id", "filename", "document_id"],
            [
                "filing_document.filing_id",
                "filing_document.filename",
                "filing_document.document_id",
            ],
        ),
        ForeignKeyConstraint(
            ["run_id", "ext_component", "extraction_version"],
            ["run_component.run_id", "run_component.component", "run_component.version"],
        ),
        ForeignKeyConstraint(
            ["run_id", "tax_component", "taxonomy_registry_version"],
            ["run_component.run_id", "run_component.component", "run_component.version"],
            name="fk_fact_extraction_tax_component_run_component",
        ),
        ForeignKeyConstraint(
            ["superseded_by", "filing_id", "document_id", "succeeded_marker"],
            [
                "fact_extraction.id",
                "fact_extraction.filing_id",
                "fact_extraction.document_id",
                "fact_extraction.status",
            ],
            deferrable=True,  # the old row ends before its replacement exists
            initially="DEFERRED",
        ),
        UniqueConstraint("id", "filing_id"),
        UniqueConstraint("id", "filing_id", "document_id", "status"),
        Index(
            "uq_fact_extraction_version",
            "filing_id",
            "document_id",
            "extraction_version",
            unique=True,
            postgresql_where=text("status = 'succeeded'"),
        ),
        Index(
            "uq_fact_extraction_current",
            "filing_id",
            unique=True,
            postgresql_where=text("status = 'succeeded' AND ended_change_set_id IS NULL"),
        ),
    )

    id: Mapped[int] = _pk()
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    filing_id: Mapped[int] = mapped_column(BigInteger)
    filename: Mapped[str] = mapped_column(Text)
    document_id: Mapped[int] = mapped_column(BigInteger)
    extraction_version: Mapped[str] = mapped_column(Text)
    ext_component: Mapped[str] = mapped_column(
        Text, Computed("'extractor'::text", persisted=True), nullable=False
    )
    taxonomy_registry_version: Mapped[str] = mapped_column(Text)
    tax_component: Mapped[str] = mapped_column(
        Text, Computed("'taxonomy_registry'::text", persisted=True), nullable=False
    )
    status: Mapped[str] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fact_count: Mapped[int] = mapped_column(Integer)
    nil_count: Mapped[int] = mapped_column(Integer)
    duplicate_count: Mapped[int] = mapped_column(Integer)
    non_numeric_count: Mapped[int] = mapped_column(Integer)
    rejected_count: Mapped[int] = mapped_column(Integer)
    is_complete: Mapped[bool] = mapped_column(
        Boolean, Computed("rejected_count = 0", persisted=True), nullable=False
    )
    pending_checks: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        server_default=text("'{}'"),
        comment="Checks not performed yet (spikes A and B). Not empty: provisional",
    )
    cover: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, comment="Cover page dates and labels: the fiscal calendar's evidence"
    )
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))
    ended_change_set_id: Mapped[int | None] = mapped_column(ForeignKey("change_set.id"))
    ended_reason: Mapped[str | None] = mapped_column(Text)
    superseded_by: Mapped[int | None] = mapped_column(BigInteger)
    succeeded_marker: Mapped[str] = mapped_column(
        Text, Computed("'succeeded'::text", persisted=True), nullable=False
    )


UNIT_PATTERN = (
    r"^[a-z0-9.-]+:[A-Za-z_][A-Za-z0-9._-]*(\*[a-z0-9.-]+:[A-Za-z_][A-Za-z0-9._-]*)*"
    r"(/[a-z0-9.-]+:[A-Za-z_][A-Za-z0-9._-]*(\*[a-z0-9.-]+:[A-Za-z_][A-Za-z0-9._-]*)*)?$"
)


def _claim_constraints() -> tuple[Any, ...]:
    """What a readable claim (``fact``) and an unreadable one (``fact_rejection``) share."""
    return (
        CheckConstraint("concept_owner_key IN (0, company_id)", name="concept_owner"),
        CheckConstraint("dimension_owner_key IN (0, company_id)", name="dimension_owner"),
        CheckConstraint(f"unit ~ '{UNIT_PATTERN}'", name="unit_canonical"),
        ForeignKeyConstraint(
            ["extraction_id", "filing_id"], ["fact_extraction.id", "fact_extraction.filing_id"]
        ),
        ForeignKeyConstraint(
            ["filing_id", "company_id", "filed_at"],
            ["filing.id", "filing.company_id", "filing.accepted_at"],
        ),
        ForeignKeyConstraint(
            ["period_id", "company_id"], ["fiscal_period.id", "fiscal_period.company_id"]
        ),
        ForeignKeyConstraint(
            ["concept_id", "concept_owner_key"], ["xbrl_concept.id", "xbrl_concept.owner_key"]
        ),
        ForeignKeyConstraint(
            ["dimension_set_id", "dimension_owner_key"],
            ["dimension_set.id", "dimension_set.owner_key"],
        ),
        UniqueConstraint("extraction_id", "period_id", "concept_id", "dimension_set_id", "unit"),
        UniqueConstraint("id", "company_id", "period_id", "dimension_set_id"),
    )


class Fact(Base):
    """A reported numeric value exactly as filed. Immutable (ADR 0001, 5.3 to 5.5)."""

    __tablename__ = "fact"
    __table_args__ = (
        *_claim_constraints(),
        CheckConstraint(
            r"value_lexical ~ '^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)$'", name="value_grammar"
        ),
        CheckConstraint("value = value_lexical::numeric", name="value_matches_lexical"),
        CheckConstraint("decimals_lexical ~ '^(INF|[+-]?[0-9]+)$'", name="decimals_grammar"),
        CheckConstraint("(decimals_lexical = 'INF') = (decimals IS NULL)", name="decimals_inf"),
        CheckConstraint(
            "decimals IS NULL OR decimals = decimals_lexical::integer", name="decimals_value"
        ),
        CheckConstraint("decimals IS NULL OR decimals BETWEEN -30 AND 30", name="decimals_range"),
        CheckConstraint(
            "decimals IS NULL OR value = round(value, decimals)", name="no_excess_digits"
        ),
        CheckConstraint(
            "value_low = CASE WHEN decimals IS NULL THEN value "
            "ELSE value - 0.5 * power(10::numeric, -decimals) END",
            name="value_low",
        ),
        CheckConstraint(
            "value_high = CASE WHEN decimals IS NULL THEN value "
            "ELSE value + 0.5 * power(10::numeric, -decimals) END",
            name="value_high",
        ),
        # Calculation-input target. ``decimals`` is left out: it is NULL for INF, and a NULL
        # would switch the whole foreign key off; ``decimals_lexical`` says the same.
        UniqueConstraint(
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
        Index(
            "ix_fact_claim_key",
            "company_id",
            "period_id",
            "concept_id",
            "dimension_set_id",
            "unit",
            "filed_at",
        ),
    )

    id: Mapped[int] = _pk()
    extraction_id: Mapped[int] = mapped_column(BigInteger)
    filing_id: Mapped[int] = mapped_column(BigInteger)
    company_id: Mapped[int] = mapped_column(BigInteger)
    filed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_id: Mapped[int] = mapped_column(BigInteger)
    concept_id: Mapped[int] = mapped_column(BigInteger)
    concept_owner_key: Mapped[int] = mapped_column(BigInteger)
    dimension_set_id: Mapped[int] = mapped_column(BigInteger)
    dimension_owner_key: Mapped[int] = mapped_column(BigInteger)
    unit: Mapped[str] = mapped_column(Text)
    value_lexical: Mapped[str] = mapped_column(Text)
    value: Mapped[Decimal] = mapped_column(Numeric)
    decimals_lexical: Mapped[str] = mapped_column(Text)
    decimals: Mapped[int | None] = mapped_column(Integer)
    value_low: Mapped[Decimal] = mapped_column(Numeric)
    value_high: Mapped[Decimal] = mapped_column(Numeric)
    context_ref: Mapped[str] = mapped_column(Text)


class FactRejection(Base):
    """A claim we cannot read: the filing says something for this key (ADR 0001, 5.6)."""

    __tablename__ = "fact_rejection"
    __table_args__ = (
        *_claim_constraints(),
        CheckConstraint("reason IN ('fraction_unsupported')", name="reason"),
        Index(
            "ix_fact_rejection_claim_key",
            "company_id",
            "period_id",
            "concept_id",
            "dimension_set_id",
            "unit",
            "filed_at",
        ),
    )

    id: Mapped[int] = _pk()
    extraction_id: Mapped[int] = mapped_column(BigInteger)
    filing_id: Mapped[int] = mapped_column(BigInteger)
    company_id: Mapped[int] = mapped_column(BigInteger)
    filed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_id: Mapped[int] = mapped_column(BigInteger)
    concept_id: Mapped[int] = mapped_column(BigInteger)
    concept_owner_key: Mapped[int] = mapped_column(BigInteger)
    dimension_set_id: Mapped[int] = mapped_column(BigInteger)
    dimension_owner_key: Mapped[int] = mapped_column(BigInteger)
    unit: Mapped[str] = mapped_column(Text)
    context_ref: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)


class CalculationSubject(Base):
    """What a derived quarter is about: one concept, one period (ADR 0001, 7.2)."""

    __tablename__ = "calculation_subject"
    __table_args__ = (
        CheckConstraint("kind IN ('discrete_quarter')", name="kind"),
        CheckConstraint("period_start > fy_start", name="after_fiscal_year_start"),
        CheckConstraint("concept_owner_key IN (0, company_id)", name="concept_owner"),
        CheckConstraint("dimension_owner_key IN (0, company_id)", name="dimension_owner"),
        ForeignKeyConstraint(
            ["period_id", "company_id", "period_start", "period_end"],
            [
                "fiscal_period.id",
                "fiscal_period.company_id",
                "fiscal_period.start_date",
                "fiscal_period.end_date",
            ],
        ),
        ForeignKeyConstraint(
            ["concept_id", "concept_owner_key"], ["xbrl_concept.id", "xbrl_concept.owner_key"]
        ),
        ForeignKeyConstraint(
            ["dimension_set_id", "dimension_owner_key"],
            ["dimension_set.id", "dimension_set.owner_key"],
        ),
        UniqueConstraint("kind", "period_id", "concept_id", "dimension_set_id", "unit"),
        UniqueConstraint("id", "company_id", "period_id"),
        UniqueConstraint(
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
    )

    id: Mapped[int] = _pk()
    kind: Mapped[str] = mapped_column(Text)
    company_id: Mapped[int] = mapped_column(BigInteger)
    period_id: Mapped[int] = mapped_column(BigInteger)
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    fy_start: Mapped[date] = mapped_column(Date)
    concept_id: Mapped[int] = mapped_column(BigInteger)
    concept_owner_key: Mapped[int] = mapped_column(BigInteger)
    dimension_set_id: Mapped[int] = mapped_column(BigInteger)
    dimension_owner_key: Mapped[int] = mapped_column(BigInteger)
    unit: Mapped[str] = mapped_column(Text)


class Calculation(Base):
    """A derived quarter: the exact difference of two reported values, with its interval."""

    __tablename__ = "calculation"
    __table_args__ = (
        CheckConstraint("formula IN ('minuend_minus_subtrahend')", name="formula"),
        CheckConstraint("value_low <= value AND value <= value_high", name="interval"),
        CheckConstraint(
            "(ended_change_set_id IS NULL) = (ended_reason IS NULL)", name="end_complete"
        ),
        CheckConstraint(
            "ended_reason IN ('superseded', 'inputs_ended', 'inputs_restated', "
            "'inputs_unverifiable')",
            name="ended_reason",
        ),
        CheckConstraint(
            "(ended_reason IS NOT DISTINCT FROM 'superseded') = (superseded_by IS NOT NULL)",
            name="superseded_has_replacement",
        ),
        CheckConstraint("superseded_by IS DISTINCT FROM id", name="not_self"),
        CheckConstraint(
            "ended_change_set_id IS DISTINCT FROM created_change_set_id", name="end_after_creation"
        ),
        ForeignKeyConstraint(
            ["subject_id", "company_id", "period_id"],
            [
                "calculation_subject.id",
                "calculation_subject.company_id",
                "calculation_subject.period_id",
            ],
        ),
        ForeignKeyConstraint(
            ["run_id", "form_component", "formula_version"],
            ["run_component.run_id", "run_component.component", "run_component.version"],
        ),
        ForeignKeyConstraint(
            ["superseded_by", "subject_id"],
            ["calculation.id", "calculation.subject_id"],
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("id", "subject_id"),
        UniqueConstraint("id", "company_id", "period_id"),
        Index(
            "uq_calculation_current",
            "subject_id",
            unique=True,
            postgresql_where=text("ended_change_set_id IS NULL"),
        ),
    )

    id: Mapped[int] = _pk()
    subject_id: Mapped[int] = mapped_column(BigInteger)
    company_id: Mapped[int] = mapped_column(BigInteger)
    period_id: Mapped[int] = mapped_column(BigInteger)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    formula: Mapped[str] = mapped_column(Text)
    formula_version: Mapped[str] = mapped_column(Text)
    form_component: Mapped[str] = mapped_column(
        Text, Computed("'formulas'::text", persisted=True), nullable=False
    )
    input_hash: Mapped[str] = mapped_column(Text)
    value: Mapped[Decimal] = mapped_column(Numeric)
    value_low: Mapped[Decimal] = mapped_column(Numeric)
    value_high: Mapped[Decimal] = mapped_column(Numeric)
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))
    ended_change_set_id: Mapped[int | None] = mapped_column(ForeignKey("change_set.id"))
    ended_reason: Mapped[str | None] = mapped_column(Text)
    superseded_by: Mapped[int | None] = mapped_column(BigInteger)


class CalculationInput(Base):
    """One input fact. Foreign keys copy its key and value, so neither can drift."""

    __tablename__ = "calculation_input"
    __table_args__ = (
        CheckConstraint("role IN ('minuend', 'subtrahend')", name="role"),
        CheckConstraint("input_start = fy_start", name="starts_with_fiscal_year"),
        CheckConstraint(
            "input_end = CASE role WHEN 'minuend' THEN period_end ELSE period_start - 1 END",
            name="ends_where_role_says",
        ),
        ForeignKeyConstraint(
            ["calculation_id", "subject_id"], ["calculation.id", "calculation.subject_id"]
        ),
        ForeignKeyConstraint(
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
        ForeignKeyConstraint(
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
        ForeignKeyConstraint(
            ["input_period_id", "company_id", "input_start", "input_end"],
            [
                "fiscal_period.id",
                "fiscal_period.company_id",
                "fiscal_period.start_date",
                "fiscal_period.end_date",
            ],
        ),
        Index("ix_calculation_input_fact_id", "fact_id"),
    )

    calculation_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    role: Mapped[str] = mapped_column(Text, primary_key=True)
    coefficient: Mapped[int] = mapped_column(
        SmallInteger,
        Computed("CASE role WHEN 'minuend'::text THEN 1 ELSE -1 END", persisted=True),
        nullable=False,
    )
    subject_id: Mapped[int] = mapped_column(BigInteger)
    company_id: Mapped[int] = mapped_column(BigInteger)
    concept_id: Mapped[int] = mapped_column(BigInteger)
    dimension_set_id: Mapped[int] = mapped_column(BigInteger)
    unit: Mapped[str] = mapped_column(Text)
    fy_start: Mapped[date] = mapped_column(Date)
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    fact_id: Mapped[int] = mapped_column(BigInteger)
    input_period_id: Mapped[int] = mapped_column(BigInteger)
    input_start: Mapped[date] = mapped_column(Date)
    input_end: Mapped[date] = mapped_column(Date)
    value: Mapped[Decimal] = mapped_column(Numeric)
    decimals_lexical: Mapped[str] = mapped_column(Text)
    value_low: Mapped[Decimal] = mapped_column(Numeric)
    value_high: Mapped[Decimal] = mapped_column(Numeric)


class CanonicalConcept(Base):
    """What a mapped XBRL concept means (ADR 0001, 6.3). A changed shape is a new key."""

    __tablename__ = "canonical_concept"
    __table_args__ = (
        CheckConstraint("period_type IN ('duration', 'instant')", name="period_type"),
        CheckConstraint(
            "unit_kind IN ('monetary', 'per_share', 'shares', 'pure')", name="unit_kind"
        ),
    )

    id: Mapped[int] = _pk()
    key: Mapped[str] = mapped_column(Text, unique=True)
    period_type: Mapped[str] = mapped_column(Text)
    unit_kind: Mapped[str] = mapped_column(Text)


class ConceptMap(Base):
    """Which XBRL concepts carry a canonical concept, per configuration snapshot."""

    __tablename__ = "concept_map"
    __table_args__ = (
        CheckConstraint("priority >= 1", name="priority"),
        CheckConstraint("num_nonnulls(scope_archetype, scope_company_id) = 1", name="one_scope"),
        CheckConstraint(
            "concept_owner_key = 0 OR concept_owner_key IS NOT DISTINCT FROM scope_company_id",
            name="extension_only_for_its_company",
        ),
        ForeignKeyConstraint(
            ["concept_id", "concept_owner_key"], ["xbrl_concept.id", "xbrl_concept.owner_key"]
        ),
        UniqueConstraint(
            "snapshot_id",
            "canonical_concept_id",
            "scope_archetype",
            "scope_company_id",
            "priority",
            name="uq_concept_map_priority",
            postgresql_nulls_not_distinct=True,
        ),
        UniqueConstraint(
            "snapshot_id",
            "canonical_concept_id",
            "scope_archetype",
            "scope_company_id",
            "concept_id",
            name="uq_concept_map_concept",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = _pk()
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("config_snapshot.id"))
    canonical_concept_id: Mapped[int] = mapped_column(ForeignKey("canonical_concept.id"))
    scope_archetype: Mapped[str | None] = mapped_column(Text)
    scope_company_id: Mapped[int | None] = mapped_column(ForeignKey("company.id"))
    priority: Mapped[int] = mapped_column(SmallInteger)
    concept_id: Mapped[int] = mapped_column(BigInteger)
    concept_owner_key: Mapped[int] = mapped_column(BigInteger)
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))


class Coverage(Base):
    """One cell of the coverage matrix, with history (ADR 0001, 9)."""

    __tablename__ = "coverage"
    __table_args__ = (
        CheckConstraint(
            "state IN ('not_applicable', 'failed', 'pending', 'needs_review', 'present', "
            "'not_reported')",
            name="state",
        ),
        CheckConstraint(
            "num_nonnulls(fact_id, calculation_id, rejection_id) <= 1", name="one_target"
        ),
        CheckConstraint(
            "state <> 'present' OR num_nonnulls(fact_id, calculation_id) = 1",
            name="present_has_target",
        ),
        CheckConstraint(
            "state IN ('present', 'needs_review') "
            "OR num_nonnulls(fact_id, calculation_id, rejection_id) = 0",
            name="target_only_when_read",
        ),
        CheckConstraint("rejection_id IS NULL OR state = 'needs_review'", name="rejection_state"),
        CheckConstraint(
            "(dimension_set_id = 0) IS NOT DISTINCT FROM "
            "(CASE WHEN num_nonnulls(fact_id, rejection_id) = 1 THEN true END)",
            name="consolidated_target",
        ),
        CheckConstraint(
            "state IN ('present', 'pending') OR (reason IS NOT NULL AND btrim(reason) <> '')",
            name="reason",
        ),
        CheckConstraint(
            "ended_change_set_id IS DISTINCT FROM created_change_set_id", name="end_after_creation"
        ),
        ForeignKeyConstraint(
            ["period_id", "company_id"], ["fiscal_period.id", "fiscal_period.company_id"]
        ),
        ForeignKeyConstraint(
            ["fact_id", "company_id", "period_id", "dimension_set_id"],
            ["fact.id", "fact.company_id", "fact.period_id", "fact.dimension_set_id"],
        ),
        ForeignKeyConstraint(
            ["rejection_id", "company_id", "period_id", "dimension_set_id"],
            [
                "fact_rejection.id",
                "fact_rejection.company_id",
                "fact_rejection.period_id",
                "fact_rejection.dimension_set_id",
            ],
        ),
        ForeignKeyConstraint(
            ["calculation_id", "company_id", "period_id"],
            ["calculation.id", "calculation.company_id", "calculation.period_id"],
        ),
        Index(
            "uq_coverage_current",
            "company_id",
            "period_id",
            "canonical_concept_id",
            unique=True,
            postgresql_where=text("ended_change_set_id IS NULL"),
        ),
        Index("ix_coverage_fact_id", "fact_id"),
        Index("ix_coverage_calculation_id", "calculation_id"),
    )

    id: Mapped[int] = _pk()
    company_id: Mapped[int] = mapped_column(BigInteger)
    period_id: Mapped[int] = mapped_column(BigInteger)
    canonical_concept_id: Mapped[int] = mapped_column(ForeignKey("canonical_concept.id"))
    state: Mapped[str] = mapped_column(Text)
    fact_id: Mapped[int | None] = mapped_column(BigInteger)
    rejection_id: Mapped[int | None] = mapped_column(BigInteger)
    dimension_set_id: Mapped[int | None] = mapped_column(BigInteger)
    calculation_id: Mapped[int | None] = mapped_column(BigInteger)
    reason: Mapped[str | None] = mapped_column(Text)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))
    ended_change_set_id: Mapped[int | None] = mapped_column(ForeignKey("change_set.id"))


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
            "'coverage_rules', 'edgartools', 'metrics', 'briefing', 'taxonomy_resolver', "
            "'validation')",
            name="component",
        ),
        CheckConstraint("version <> ''", name="version_not_empty"),
        # Foreign-key target: a row's version is the version its run recorded.
        UniqueConstraint("run_id", "component", "version"),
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


class MetricValue(Base):
    """One metric for one company and period: calculated, or why it could not be.

    The definition is ``config/metrics.yaml`` in the run's configuration snapshot.
    """

    __tablename__ = "metric_value"
    __table_args__ = (
        CheckConstraint(
            "state IN ('present', 'not_applicable', 'missing_input', 'needs_review', "
            "'not_meaningful')",
            name="state",
        ),
        CheckConstraint(
            "CASE WHEN state = 'present' THEN num_nonnulls(value, value_low, value_high) = 3 "
            "ELSE num_nonnulls(value, value_low, value_high) = 0 END",
            name="value_iff_present",
        ),
        CheckConstraint("(state = 'present') = (reason IS NULL)", name="reason_iff_absent"),
        CheckConstraint("value_low <= value AND value <= value_high", name="interval"),
        CheckConstraint(
            "(ended_change_set_id IS NULL) = (ended_reason IS NULL)", name="end_complete"
        ),
        CheckConstraint("ended_reason IN ('recomputed', 'inputs_ended')", name="ended_reason"),
        CheckConstraint(
            "ended_change_set_id IS DISTINCT FROM created_change_set_id", name="end_after_creation"
        ),
        ForeignKeyConstraint(
            ["period_id", "company_id"], ["fiscal_period.id", "fiscal_period.company_id"]
        ),
        ForeignKeyConstraint(
            ["run_id", "metric_component", "engine_version"],
            ["run_component.run_id", "run_component.component", "run_component.version"],
        ),
        UniqueConstraint("id", "company_id"),
        Index(
            "uq_metric_value_current",
            "company_id",
            "period_id",
            "metric_key",
            unique=True,
            postgresql_where=text("ended_change_set_id IS NULL"),
        ),
    )

    id: Mapped[int] = _pk()
    company_id: Mapped[int] = mapped_column(BigInteger)
    period_id: Mapped[int] = mapped_column(BigInteger)
    metric_key: Mapped[str] = mapped_column(Text)
    definition_sha256: Mapped[str] = mapped_column(Text)
    unit: Mapped[str] = mapped_column(Text, comment="'ratio', or a canonical unit")
    state: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    value: Mapped[Decimal | None] = mapped_column(Numeric)
    value_low: Mapped[Decimal | None] = mapped_column(Numeric)
    value_high: Mapped[Decimal | None] = mapped_column(Numeric)
    input_hash: Mapped[str] = mapped_column(Text)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    engine_version: Mapped[str] = mapped_column(Text)
    metric_component: Mapped[str] = mapped_column(
        Text, Computed("'metrics'::text", persisted=True), nullable=False
    )
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))
    ended_change_set_id: Mapped[int | None] = mapped_column(ForeignKey("change_set.id"))
    ended_reason: Mapped[str | None] = mapped_column(Text)


class MetricInput(Base):
    """The reported fact or derived quarter behind one input of a metric."""

    __tablename__ = "metric_input"
    __table_args__ = (
        CheckConstraint("num_nonnulls(fact_id, calculation_id) = 1", name="one_source"),
        CheckConstraint(
            "(dimension_set_id = 0) IS NOT DISTINCT FROM "
            "(CASE WHEN fact_id IS NOT NULL THEN true END)",
            name="consolidated_fact",
        ),
        ForeignKeyConstraint(
            ["metric_value_id", "company_id"], ["metric_value.id", "metric_value.company_id"]
        ),
        ForeignKeyConstraint(
            ["fact_id", "company_id", "period_id", "dimension_set_id"],
            ["fact.id", "fact.company_id", "fact.period_id", "fact.dimension_set_id"],
        ),
        ForeignKeyConstraint(
            ["calculation_id", "company_id", "period_id"],
            ["calculation.id", "calculation.company_id", "calculation.period_id"],
        ),
        Index("ix_metric_input_fact_id", "fact_id"),
        Index("ix_metric_input_calculation_id", "calculation_id"),
    )

    metric_value_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    alias: Mapped[str] = mapped_column(Text, primary_key=True)
    company_id: Mapped[int] = mapped_column(BigInteger)
    period_id: Mapped[int] = mapped_column(BigInteger)
    canonical_concept_id: Mapped[int] = mapped_column(ForeignKey("canonical_concept.id"))
    fact_id: Mapped[int | None] = mapped_column(BigInteger)
    dimension_set_id: Mapped[int | None] = mapped_column(BigInteger)
    calculation_id: Mapped[int | None] = mapped_column(BigInteger)
    value: Mapped[Decimal] = mapped_column(Numeric)


class LlmCall(Base):
    """One model response, reused for an identical request (the cost and cache ledger)."""

    __tablename__ = "llm_call"
    __table_args__ = (
        CheckConstraint("cache_key ~ '^[0-9a-f]{64}$'", name="cache_key_format"),
        CheckConstraint("input_tokens >= 0 AND output_tokens >= 0", name="tokens_non_negative"),
    )

    id: Mapped[int] = _pk()
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    cache_key: Mapped[str] = mapped_column(Text, unique=True)
    purpose: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    model_requested: Mapped[str] = mapped_column(Text)
    model_returned: Mapped[str] = mapped_column(Text)
    request: Mapped[dict[str, Any]] = mapped_column(JSONB)
    response: Mapped[dict[str, Any]] = mapped_column(JSONB)
    stop_reason: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    simulated: Mapped[bool] = mapped_column(
        Boolean, comment="True when a test double answered, not a model"
    )
    created_at: Mapped[datetime] = _created_at()


class Briefing(Base):
    """A published weekly briefing. A changed week is a new revision, never an update."""

    __tablename__ = "briefing"
    __table_args__ = (
        CheckConstraint("extract(isodow FROM week_start) = 1", name="week_starts_on_monday"),
        CheckConstraint("revision >= 1", name="revision"),
        CheckConstraint("mode IN ('deterministic', 'ai')", name="mode"),
        CheckConstraint("(mode = 'ai') = (llm_call_id IS NOT NULL)", name="ai_has_call"),
        CheckConstraint("dropped_claims >= 0", name="dropped_claims"),
        UniqueConstraint("week_start", "revision"),
        UniqueConstraint("week_start", "content_sha256"),
    )

    id: Mapped[int] = _pk()
    week_start: Mapped[date] = mapped_column(Date)
    revision: Mapped[int] = mapped_column(SmallInteger)
    knowledge_seq: Mapped[int] = mapped_column(BigInteger)
    mode: Mapped[str] = mapped_column(Text)
    is_synthetic: Mapped[bool] = mapped_column(Boolean)
    is_provisional: Mapped[bool] = mapped_column(
        Boolean, comment="Cites data from unapproved rules or an unverified build"
    )
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    llm_call_id: Mapped[int | None] = mapped_column(ForeignKey("llm_call.id"))
    fact_sheet: Mapped[dict[str, Any]] = mapped_column(JSONB)
    content_sha256: Mapped[str] = mapped_column(Text)
    markdown: Mapped[str] = mapped_column(Text)
    dropped_claims: Mapped[int] = mapped_column(Integer)
    published_at: Mapped[datetime] = _created_at()


class Claim(Base):
    __tablename__ = "claim"
    __table_args__ = (
        CheckConstraint("section BETWEEN 1 AND 9", name="section"),
        CheckConstraint(
            "label IN ('fact', 'calculated', 'interpretation', 'hypothesis')", name="label"
        ),
        CheckConstraint("confidence IN ('low', 'medium', 'high')", name="confidence"),
        CheckConstraint(
            "(label IN ('interpretation', 'hypothesis')) = (confidence IS NOT NULL)",
            name="confidence_iff_judgment",
        ),
        CheckConstraint("author IN ('code', 'model')", name="author"),
        CheckConstraint(
            "author = 'code' OR label IN ('interpretation', 'hypothesis')",
            name="model_only_interprets",
        ),
        UniqueConstraint("briefing_id", "section", "position"),
    )

    id: Mapped[int] = _pk()
    briefing_id: Mapped[int] = mapped_column(ForeignKey("briefing.id"))
    section: Mapped[int] = mapped_column(SmallInteger)
    position: Mapped[int] = mapped_column(SmallInteger)
    label: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(Text)
    confidence: Mapped[str | None] = mapped_column(Text)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("company.id"))
    text: Mapped[str] = mapped_column(Text)


class ClaimEvidence(Base):
    __tablename__ = "claim_evidence"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(metric_value_id, fact_id, filing_id, hypothesis_event_id) = 1",
            name="one_target",
        ),
    )

    claim_id: Mapped[int] = mapped_column(ForeignKey("claim.id"), primary_key=True)
    position: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    metric_value_id: Mapped[int | None] = mapped_column(ForeignKey("metric_value.id"))
    fact_id: Mapped[int | None] = mapped_column(ForeignKey("fact.id"))
    filing_id: Mapped[int | None] = mapped_column(ForeignKey("filing.id"))
    hypothesis_event_id: Mapped[int | None] = mapped_column(ForeignKey("hypothesis_event.id"))


class Hypothesis(Base):
    """A tracked statement with a test that code can evaluate (PLAN.md 5.6)."""

    __tablename__ = "hypothesis"
    __table_args__ = (CheckConstraint("resolve_by > identified_on", name="horizon"),)

    id: Mapped[int] = _pk()
    slug: Mapped[str] = mapped_column(Text, unique=True)
    statement: Mapped[str] = mapped_column(Text)
    mechanism: Mapped[str] = mapped_column(Text)
    company_id: Mapped[int] = mapped_column(ForeignKey("company.id"))
    test: Mapped[dict[str, Any]] = mapped_column(JSONB)
    identified_on: Mapped[date | None] = mapped_column(Date)
    resolve_by: Mapped[date | None] = mapped_column(Date)
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))


class HypothesisEvent(Base):
    """Append-only history. Each event stores the evaluation it left behind, and the current
    status is the last event's. Events older than revision 0007 have no evaluation."""

    __tablename__ = "hypothesis_event"
    __table_args__ = (
        CheckConstraint(
            "to_status IN ('emerging', 'strengthening', 'weakening', 'supported', "
            "'unsupported', 'reversed', 'confirmed', 'rejected', 'inconclusive')",
            name="to_status",
        ),
        CheckConstraint(
            "kind IN ('opened', 'test', 'background', 'indicator', 'withdrawn', 'deadline')",
            name="kind",
        ),
        CheckConstraint("confidence IN ('low', 'medium', 'high')", name="confidence"),
        CheckConstraint(
            "num_nonnulls(kind, confidence, supporting, contradicting, neutral, reason, "
            "observed_at) IN (0, 7)",
            name="evaluation_complete",
        ),
        CheckConstraint("judgment IN ('supports', 'contradicts', 'neutral')", name="judgment"),
        CheckConstraint(
            "(judgment IS NULL) = (metric_value_id IS NULL)", name="judgment_has_evidence"
        ),
        UniqueConstraint("hypothesis_id", "metric_value_id"),
    )

    id: Mapped[int] = _pk()
    hypothesis_id: Mapped[int] = mapped_column(ForeignKey("hypothesis.id"))
    to_status: Mapped[str] = mapped_column(Text)
    judgment: Mapped[str | None] = mapped_column(Text)
    metric_value_id: Mapped[int | None] = mapped_column(ForeignKey("metric_value.id"))
    explanation: Mapped[str] = mapped_column(Text)
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))
    kind: Mapped[str | None] = mapped_column(Text)
    from_status: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[str | None] = mapped_column(Text)
    supporting: Mapped[int | None] = mapped_column(SmallInteger)
    contradicting: Mapped[int | None] = mapped_column(SmallInteger)
    neutral: Mapped[int | None] = mapped_column(SmallInteger)
    reason: Mapped[str | None] = mapped_column(Text)
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaxonomyResolution(Base):
    """How far the taxonomy of one extraction resolved (spike B, extract/filing_taxonomy.py)."""

    __tablename__ = "taxonomy_resolution"
    __table_args__ = (
        CheckConstraint(
            "status IN ('resolved', 'partial', 'unresolved', 'unsupported', 'invalid')",
            name="status",
        ),
        CheckConstraint(
            "status NOT IN ('resolved', 'partial') OR (entry_point IS NOT NULL "
            "AND fingerprint IS NOT NULL AND jsonb_array_length(documents) > 0)",
            name="usable_names_its_documents",
        ),
        CheckConstraint("status = 'resolved' OR jsonb_array_length(findings) > 0", name="says_why"),
        ForeignKeyConstraint(
            ["run_id", "component", "resolver_version"],
            ["run_component.run_id", "run_component.component", "run_component.version"],
        ),
    )

    extraction_id: Mapped[int] = mapped_column(
        ForeignKey("fact_extraction.id"), primary_key=True, autoincrement=False
    )
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    component: Mapped[str] = mapped_column(
        Text, Computed("'taxonomy_resolver'::text", persisted=True), nullable=False
    )
    resolver_version: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    entry_point: Mapped[str | None] = mapped_column(Text)
    fingerprint: Mapped[str | None] = mapped_column(Text)
    documents: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    relationships: Mapped[dict[str, int]] = mapped_column(JSONB)
    defaults: Mapped[dict[str, str]] = mapped_column(JSONB)
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))


class MetricValidation(Base):
    """What one validation run concluded about one figure of one company. Append-only: the
    latest row of a (company, figure) is the current conclusion (validate/reconcile.py)."""

    __tablename__ = "metric_validation"
    __table_args__ = (
        CheckConstraint(
            "status IN ('validated', 'provisional', 'reconciled_synthetic', 'contradicted', "
            "'awaiting_evidence', 'unsupported')",
            name="status",
        ),
        CheckConstraint(
            "evidence_origin IN ('manual', 'automated', 'synthetic')", name="evidence_origin"
        ),
        CheckConstraint(
            "expected_count >= 0 AND matched_count BETWEEN 0 AND expected_count", name="counts"
        ),
        # Only values a person read from a filing can validate, and only if all of them agree.
        CheckConstraint(
            "status <> 'validated' OR (evidence_origin IS NOT DISTINCT FROM 'manual' "
            "AND matched_count > 0 AND matched_count = expected_count)",
            name="validated_needs_evidence",
        ),
        CheckConstraint("report_sha256 ~ '^[0-9a-f]{64}$'", name="report_sha256"),
        ForeignKeyConstraint(
            ["run_id", "component", "rules_version"],
            ["run_component.run_id", "run_component.component", "run_component.version"],
        ),
        UniqueConstraint("run_id", "company_id", "figure"),
        Index("ix_metric_validation_figure", "company_id", "figure", "id"),
    )

    id: Mapped[int] = _pk()
    company_id: Mapped[int] = mapped_column(ForeignKey("company.id"))
    figure: Mapped[str] = mapped_column(Text, comment="a key of config/validation.yaml")
    status: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    evidence_origin: Mapped[str | None] = mapped_column(Text)
    expected_count: Mapped[int] = mapped_column(Integer)
    matched_count: Mapped[int] = mapped_column(Integer)
    report_sha256: Mapped[str] = mapped_column(Text)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"))
    component: Mapped[str] = mapped_column(
        Text, Computed("'validation'::text", persisted=True), nullable=False
    )
    rules_version: Mapped[str] = mapped_column(Text)
    created_change_set_id: Mapped[int] = mapped_column(ForeignKey("change_set.id"))
