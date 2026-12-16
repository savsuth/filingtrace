"""The application roles get only the privileges PLAN.md section 5 allows."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import ProgrammingError

from tests.integration.helpers import insert_run
from tests.integration.test_migrations import insert_fact, restate, seed

pytestmark = pytest.mark.db


def execute_as(engine: Engine, role: str, statement: str, params: dict[str, object]) -> None:
    with engine.begin() as connection:
        connection.execute(text(f"SET LOCAL ROLE {role}"))
        connection.execute(text(statement), params)


def test_api_role_can_read_but_not_write(engine: Engine) -> None:
    with engine.begin() as connection:
        ids = seed(connection)
        insert_fact(connection, ids, "1")

    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE weekly_intel_api"))
        assert connection.execute(text("SELECT count(*) FROM fact")).scalar_one() == 1

    with pytest.raises(ProgrammingError, match="permission denied"):
        execute_as(
            engine,
            "weekly_intel_api",
            "INSERT INTO run (stage, status) VALUES ('collect', 'running')",
            {},
        )


@pytest.mark.parametrize(
    "statement",
    ["UPDATE fact SET value = 99 WHERE id = :id", "DELETE FROM fact WHERE id = :id"],
)
def test_pipeline_role_can_restate_but_never_rewrite_or_delete_facts(
    engine: Engine, statement: str
) -> None:
    with engine.begin() as connection:
        ids = seed(connection)
        original = insert_fact(connection, ids, "1")

    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE weekly_intel_pipeline"))
        restate(connection, ids, original, "2")

    with pytest.raises(ProgrammingError, match="permission denied"):
        execute_as(engine, "weekly_intel_pipeline", statement, {"id": original})


def test_pipeline_role_can_record_runs(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE weekly_intel_pipeline"))
        # Since migration 0002 a run carries its full provenance (ADR 0001, section 3.2).
        run_id = insert_run(connection, stage="collect")
        connection.execute(
            text("UPDATE run SET status = 'succeeded', finished_at = :t WHERE id = :id"),
            {"t": datetime.now(UTC), "id": run_id},
        )
        status = connection.execute(
            text("SELECT status FROM run WHERE id = :id"), {"id": run_id}
        ).scalar_one()
    assert status == "succeeded"
