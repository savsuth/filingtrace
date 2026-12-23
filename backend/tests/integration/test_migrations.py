"""Compatibility gate: SQLAlchemy 2.1 + Alembic + psycopg 3 on PostgreSQL 18."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, Engine, TextClause, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from weekly_intel.db.models import Base

pytestmark = pytest.mark.db


def test_server_is_postgresql_18(engine: Engine) -> None:
    with engine.connect() as connection:
        version = connection.execute(text("SHOW server_version_num")).scalar_one()
    assert 180000 <= int(version) < 190000


def test_upgrade_downgrade_upgrade_round_trip(empty_database: str) -> None:
    config = alembic_config(empty_database)

    command.upgrade(config, "head")
    command.downgrade(config, "base")
    db = create_engine(empty_database)
    try:
        assert set(inspect(db).get_table_names()) == {"alembic_version"}
    finally:
        db.dispose()
    command.upgrade(config, "head")


def test_models_and_migrations_have_no_drift(engine: Engine) -> None:
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"compare_type": True, "compare_server_default": True}
        )
        differences = compare_metadata(context, Base.metadata)
    assert differences == []


def seed(connection: Connection) -> dict[str, int]:
    company = connection.execute(
        text(
            "INSERT INTO company (cik, ticker, name, archetype) "
            "VALUES ('0001045810', 'NVDA', 'NVIDIA', 'standard') RETURNING id"
        )
    ).scalar_one()
    period = connection.execute(
        text(
            "INSERT INTO fiscal_period (company_id, kind, fiscal_year, fiscal_quarter, "
            "start_date, end_date, weeks, calendar_quarter) "
            "VALUES (:c, 'quarter', 2026, 3, :s, :e, 13, '2025Q3') RETURNING id"
        ),
        {"c": company, "s": date(2025, 7, 28), "e": date(2025, 10, 26)},
    ).scalar_one()
    # Since migration 0002 a document row is byte identity only (ADR 0001, section 6.2).
    document = connection.execute(
        text("INSERT INTO document (byte_size, sha256) VALUES (10, :sha) RETURNING id"),
        {"sha": "a" * 64},
    ).scalar_one()
    return {"company": company, "period": period, "document": document}


def test_check_constraints_reject_invalid_rows(engine: Engine) -> None:
    with pytest.raises(IntegrityError, match="ck_company_archetype"), engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO company (cik, ticker, name, archetype) "
                "VALUES ('0000000001', 'X', 'X', 'insurer')"
            )
        )
    with engine.begin() as connection:
        ids = seed(connection)
    instant_with_start = text(
        "INSERT INTO fiscal_period (company_id, kind, fiscal_year, start_date, end_date) "
        "VALUES (:c, 'instant', 2026, :s, :e)"
    )
    params = {"c": ids["company"], "s": date(2025, 7, 28), "e": date(2025, 10, 26)}
    with pytest.raises(IntegrityError, match="ck_fiscal_period_instant_has_no_start"):
        execute(engine, instant_with_start, params)


def execute(engine: Engine, statement: TextClause, params: Mapping[str, object]) -> None:
    with engine.begin() as connection:
        connection.execute(statement, params)


def test_instant_periods_are_unique_despite_null_start_dates(engine: Engine) -> None:
    statement = text(
        "INSERT INTO fiscal_period (company_id, kind, fiscal_year, end_date) "
        "VALUES (:c, 'instant', 2026, :d)"
    )
    with engine.begin() as connection:
        ids = seed(connection)
        connection.execute(statement, {"c": ids["company"], "d": date(2025, 10, 26)})

    with pytest.raises(IntegrityError, match="uq_fiscal_period"), engine.begin() as connection:
        connection.execute(statement, {"c": ids["company"], "d": date(2025, 10, 26)})


def test_full_text_search_uses_generated_tsvector(engine: Engine) -> None:
    with engine.begin() as connection:
        ids = seed(connection)
        connection.execute(
            text(
                "INSERT INTO document_section (document_id, kind, char_start, char_end, text) "
                "VALUES (:d, 'mdna', 0, 80, :t)"
            ),
            {"d": ids["document"], "t": "Capital expenditures increased for data center buildout."},
        )
    with engine.connect() as connection:
        hits = (
            connection.execute(
                text(
                    "SELECT kind FROM document_section "
                    "WHERE search @@ websearch_to_tsquery('english', 'capital expenditure')"
                )
            )
            .scalars()
            .all()
        )
        misses = connection.execute(
            text(
                "SELECT count(*) FROM document_section "
                "WHERE search @@ websearch_to_tsquery('english', 'dividend')"
            )
        ).scalar_one()
    assert hits == ["mdna"]
    assert misses == 0
