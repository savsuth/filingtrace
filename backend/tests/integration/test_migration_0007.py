"""Migration 0007 with hypotheses stored before and after it."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.integration.helpers import insert_company, insert_run, scalar
from weekly_intel.db.knowledge import knowledge_transaction

pytestmark = pytest.mark.db


def add_event(db: Engine, status: str, confidence: str | None) -> None:
    with db.begin() as connection:
        run = insert_run(connection, stage="later")
    with knowledge_transaction(db, run_id=run, stage="hypotheses") as change_set:
        change_set.connection.execute(
            text(
                "INSERT INTO hypothesis_event (hypothesis_id, to_status, explanation, "
                "confidence, created_change_set_id) "
                "SELECT id, :s, 'x', :c, :cs FROM hypothesis"
            ),
            {"s": status, "c": confidence, "cs": change_set.id},
        )


@pytest.fixture
def at_0006(empty_database: str) -> Iterator[Engine]:
    """One hypothesis, opened and then withdrawn, as revision 0006 stored it."""
    command.upgrade(alembic_config(empty_database), "0006")
    db = create_engine(empty_database)
    try:
        with db.begin() as connection:
            company, run = insert_company(connection), insert_run(connection)
        with knowledge_transaction(db, run_id=run, stage="hypotheses") as change_set:
            hypothesis = change_set.connection.execute(
                text(
                    "INSERT INTO hypothesis (slug, statement, mechanism, company_id, test, "
                    "created_change_set_id) VALUES ('s', 's', 'm', :c, '{}', :cs) RETURNING id"
                ),
                {"c": company, "cs": change_set.id},
            ).scalar_one()
            for status in ("emerging", "weakening"):
                change_set.connection.execute(
                    text(
                        "INSERT INTO hypothesis_event (hypothesis_id, to_status, explanation, "
                        "created_change_set_id) VALUES (:h, :s, 'x', :cs)"
                    ),
                    {"h": hypothesis, "s": status, "cs": change_set.id},
                )
        yield db
    finally:
        db.dispose()


def test_old_events_survive_without_an_invented_evaluation(
    empty_database: str, at_0006: Engine
) -> None:
    config = alembic_config(empty_database)
    command.upgrade(config, "0007")
    with at_0006.connect() as connection:
        rows = connection.execute(
            text("SELECT kind, to_status, confidence, reason FROM hypothesis_event ORDER BY id")
        ).all()
    assert [tuple(r) for r in rows] == [
        (None, "emerging", None, None),
        (None, "weakening", None, None),
    ]

    command.downgrade(config, "0006")
    assert scalar(at_0006, "SELECT count(*) FROM hypothesis_event") == 2


def test_an_evaluation_is_stored_whole_or_not_at_all(empty_database: str, at_0006: Engine) -> None:
    command.upgrade(alembic_config(empty_database), "0007")
    with pytest.raises(IntegrityError, match="evaluation_complete"):
        add_event(at_0006, "supported", "low")


def test_downgrade_refuses_while_a_hypothesis_is_resolved(
    empty_database: str, at_0006: Engine
) -> None:
    config = alembic_config(empty_database)
    command.upgrade(config, "0007")
    add_event(at_0006, "confirmed", None)

    with pytest.raises(IntegrityError, match="to_status"):
        command.downgrade(config, "0006")
    assert scalar(at_0006, "SELECT version_num FROM alembic_version") == "0007"
