"""Compatibility gate: SQLAlchemy 2.1 + Alembic + psycopg 3 on PostgreSQL 18."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, Engine, TextClause, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from weekly_intel.db.facts import FactNotCurrentError, supersede_fact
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
    document = connection.execute(
        text(
            "INSERT INTO document (company_id, source, doc_type, url, content_type, "
            "byte_size, sha256, fetched_at) VALUES (:c, 'sec_edgar', '10-Q', "
            "'https://www.sec.gov/example', 'text/html', 10, :sha, now()) RETURNING id"
        ),
        {"c": company, "sha": "a" * 64},
    ).scalar_one()
    return {"company": company, "period": period, "document": document}


def insert_fact(connection: Connection, ids: dict[str, int], value: str) -> int:
    return connection.execute(
        text(
            "INSERT INTO fact (company_id, period_id, metric_key, value, unit, "
            "source_concept, document_id, filed_at) VALUES (:c, :p, 'revenue', :v, 'USD', "
            "'us-gaap:Revenues', :d, :f) RETURNING id"
        ),
        {
            "c": ids["company"],
            "p": ids["period"],
            "v": Decimal(value),
            "d": ids["document"],
            "f": datetime(2025, 11, 19, tzinfo=UTC),
        },
    ).scalar_one()


def restate(connection: Connection, ids: dict[str, int], old_id: int, value: str) -> int:
    return supersede_fact(
        connection,
        old_id,
        value=Decimal(value),
        decimals=-6,
        source_concept="us-gaap:Revenues",
        document_id=ids["document"],
        filed_at=datetime(2026, 2, 25, tzinfo=UTC),
    )


def test_second_current_fact_for_the_same_key_is_rejected(engine: Engine) -> None:
    with engine.begin() as connection:
        ids = seed(connection)
        insert_fact(connection, ids, "57006000000")

    with pytest.raises(IntegrityError, match="uq_fact_current"), engine.begin() as connection:
        insert_fact(connection, ids, "57010000000")


def test_restatement_keeps_history_and_as_of_view_reproduces_the_past(engine: Engine) -> None:
    with engine.begin() as connection:
        ids = seed(connection)
        original = insert_fact(connection, ids, "57006000000")
    with engine.connect() as connection:
        before_restatement = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    with engine.begin() as connection:
        restated = restate(connection, ids, original, "57010000000")

    as_of_sql = text(
        "SELECT DISTINCT ON (company_id, period_id, metric_key, dimension) id, value "
        "FROM fact WHERE learned_at <= :as_of "
        "ORDER BY company_id, period_id, metric_key, dimension, learned_at DESC"
    )
    with engine.connect() as connection:
        history = connection.execute(
            text("SELECT id, value, superseded_by FROM fact ORDER BY id")
        ).all()
        then = connection.execute(as_of_sql, {"as_of": before_restatement}).one()
        now = connection.execute(as_of_sql, {"as_of": datetime.now(UTC)}).one()

    assert [tuple(row) for row in history] == [
        (original, Decimal("57006000000"), restated),
        (restated, Decimal("57010000000"), None),
    ]
    assert tuple(then) == (original, Decimal("57006000000"))
    assert tuple(now) == (restated, Decimal("57010000000"))


def test_superseding_a_superseded_fact_is_refused(engine: Engine) -> None:
    with engine.begin() as connection:
        ids = seed(connection)
        original = insert_fact(connection, ids, "1")
        restate(connection, ids, original, "2")

    with pytest.raises(FactNotCurrentError), engine.begin() as connection:
        restate(connection, ids, original, "3")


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
