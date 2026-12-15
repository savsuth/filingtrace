"""SQLAlchemy models for the M0 baseline schema.

Design rules (PLAN.md section 5): exact ``numeric`` values, ``timestamptz`` times,
CHECK constraints instead of ENUM types, and facts that are never overwritten:
a restated value is a new row and the old row gets ``superseded_by``.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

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
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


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
    __tablename__ = "document"
    __table_args__ = (
        CheckConstraint("source IN ('sec_edgar', 'fred')", name="source"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        CheckConstraint("byte_size >= 0", name="byte_size_non_negative"),
    )

    id: Mapped[int] = _pk()
    company_id: Mapped[int | None] = mapped_column(ForeignKey("company.id"))
    source: Mapped[str] = mapped_column(Text)
    doc_type: Mapped[str] = mapped_column(Text)
    accession_no: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(Text)
    byte_size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    parent_document_id: Mapped[int | None] = mapped_column(ForeignKey("document.id"))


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
    __tablename__ = "run"
    __table_args__ = (
        CheckConstraint("status IN ('running', 'succeeded', 'failed', 'skipped')", name="status"),
        CheckConstraint("(status = 'running') = (finished_at IS NULL)", name="finished"),
    )

    id: Mapped[int] = _pk()
    stage: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime] = _created_at()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    git_sha: Mapped[str | None] = mapped_column(Text)
    config_hash: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))


class RunCompany(Base):
    __tablename__ = "run_company"
    __table_args__ = (
        CheckConstraint("status IN ('succeeded', 'failed', 'skipped')", name="status"),
    )

    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("company.id"), primary_key=True)
    status: Mapped[str] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
