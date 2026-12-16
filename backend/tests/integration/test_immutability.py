"""History and snapshot tables refuse DELETE, TRUNCATE and rewriting, even for the table
owner (ADR 0001 revision 8, section 13.2). The tests run as the migration owner.

A superuser, or the owner, can still disable triggers (ALTER TABLE ... DISABLE TRIGGER,
session_replication_role = replica, DROP TRIGGER); that limit is documented in the ADR and
is not something PostgreSQL lets a trigger prevent.
"""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from tests.integration.helpers import insert_company, insert_run, scalar
from weekly_intel.db.config_snapshots import capture_snapshot
from weekly_intel.db.knowledge import knowledge_transaction

pytestmark = pytest.mark.db

HISTORY_TABLES = [
    "knowledge_clock",
    "change_set",
    "run_component",
    "config_snapshot",
    "config_snapshot_file",
    "document",
    "filing",
    "filing_document",
    "retrieval",
]


@pytest.fixture
def seeded(engine: Engine) -> Engine:
    with engine.begin() as connection:
        run = insert_run(connection)
        company = insert_company(connection)
        connection.execute(
            text("INSERT INTO run_component VALUES (:r, 'edgartools', '6.6.0')"), {"r": run}
        )
    with knowledge_transaction(engine, run_id=run, stage="seed") as cs:
        c = cs.connection
        filing = c.execute(
            text(
                "INSERT INTO filing (company_id, accession_no, form, filed_at, accepted_at, "
                "is_xbrl, is_inline_xbrl, discovered_change_set_id) VALUES (:co, "
                "'0001045810-25-000001', '10-Q', '2025-08-27', '2025-08-27T20:05:00Z', true, "
                "true, :cs) RETURNING id"
            ),
            {"co": company, "cs": cs.id},
        ).scalar_one()
        document = c.execute(
            text("INSERT INTO document (sha256, byte_size) VALUES (:s, 3) RETURNING id"),
            {"s": "a" * 64},
        ).scalar_one()
        c.execute(
            text(
                "INSERT INTO filing_document (filing_id, filename, document_id, sec_type, "
                "created_change_set_id) VALUES (:f, 'a.htm', :d, '10-Q', :cs)"
            ),
            {"f": filing, "d": document, "cs": cs.id},
        )
        c.execute(
            text(
                "INSERT INTO retrieval (source, resource_kind, subject_company_id, filing_id, url, "
                "fetched_at, http_status, document_id, run_id, created_change_set_id) VALUES "
                "('sec_edgar', 'filing_file', :co, :f, 'u', now(), 200, :d, :r, :cs)"
            ),
            {"co": company, "f": filing, "d": document, "r": run, "cs": cs.id},
        )
        capture_snapshot(cs, {"universe.yaml": "companies: []\n"}, "config-loader/1")
    for table in HISTORY_TABLES:
        assert scalar(engine, f"SELECT count(*) FROM {table}") >= 1, table
    return engine


@pytest.mark.parametrize("table", HISTORY_TABLES)
def test_owner_cannot_delete_history(seeded: Engine, table: str) -> None:
    with pytest.raises(IntegrityError, match="immutable"), seeded.begin() as connection:
        connection.execute(text(f"DELETE FROM {table}"))


@pytest.mark.parametrize("table", HISTORY_TABLES)
def test_owner_cannot_truncate_history(seeded: Engine, table: str) -> None:
    # CASCADE removes the foreign-key objection, so only the trigger can refuse.
    with pytest.raises(IntegrityError, match="immutable"), seeded.begin() as connection:
        connection.execute(text(f"TRUNCATE {table} CASCADE"))


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE document SET byte_size = 4",
        "UPDATE filing_document SET sec_type = 'EX-99.1'",
        "UPDATE retrieval SET url = 'changed'",
        "UPDATE run_component SET version = '7'",
        "UPDATE config_snapshot SET loader_version = 'changed'",
        "UPDATE config_snapshot_file SET content = content",
    ],
)
def test_owner_cannot_rewrite_immutable_rows(seeded: Engine, statement: str) -> None:
    with pytest.raises(IntegrityError, match="immutable"), seeded.begin() as connection:
        connection.execute(text(statement))


@pytest.mark.parametrize(
    "assignment",
    ["form = '10-K'", "accepted_at = now()", "accession_no = '0001045810-25-000009'"],
)
def test_owner_cannot_rewrite_filing_identity(seeded: Engine, assignment: str) -> None:
    with pytest.raises(IntegrityError, match="collection"), seeded.begin() as connection:
        connection.execute(text(f"UPDATE filing SET {assignment}"))


def test_filing_collection_state_still_updates(seeded: Engine) -> None:
    with seeded.begin() as connection:
        connection.execute(
            text(
                "UPDATE filing SET collection_status = 'collected', collection_attempts = 1, "
                "collected_at = now()"
            )
        )
    assert scalar(seeded, "SELECT collection_status FROM filing") == "collected"
