"""Migration 0008: a conclusion on values that a program read from the page."""

from __future__ import annotations

import pytest
from alembic import command
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import alembic_config
from tests.integration.helpers import insert_company, insert_run, scalar
from weekly_intel.db.knowledge import knowledge_transaction

pytestmark = pytest.mark.db


def conclude(db: Engine, company: int, status: str, stage: str = "validate") -> None:
    with db.begin() as connection:
        run = insert_run(connection, stage=stage)
        connection.execute(
            text(
                "INSERT INTO run_component (run_id, component, version) "
                "VALUES (:r, 'validation', '1')"
            ),
            {"r": run},
        )
    with knowledge_transaction(db, run_id=run, stage=stage) as change_set:
        change_set.connection.execute(
            text(
                "INSERT INTO metric_validation (company_id, figure, status, reason, "
                "evidence_origin, expected_count, matched_count, report_sha256, run_id, "
                "rules_version, created_change_set_id) "
                "VALUES (:c, 'revenue', :s, 'x', 'automated', 1, 1, :sha, :r, '1', :cs)"
            ),
            {"c": company, "s": status, "sha": "0" * 64, "r": run, "cs": change_set.id},
        )


def test_automated_evidence_is_kept_and_never_validates(empty_database: str) -> None:
    config = alembic_config(empty_database)
    command.upgrade(config, "0007")
    db = create_engine(empty_database)
    try:
        with db.begin() as connection:
            company = insert_company(connection)
        with pytest.raises(IntegrityError, match="evidence_origin"):
            conclude(db, company, "provisional", "before")
        command.upgrade(config, "0008")
        with pytest.raises(IntegrityError, match="validated_needs_evidence"):
            conclude(db, company, "validated", "refused")
        conclude(db, company, "provisional")

        with pytest.raises(IntegrityError, match="evidence_origin"):
            command.downgrade(config, "0007")
        assert scalar(db, "SELECT version_num FROM alembic_version") == "0008"
        assert scalar(db, "SELECT count(*) FROM metric_validation") == 1
    finally:
        db.dispose()
