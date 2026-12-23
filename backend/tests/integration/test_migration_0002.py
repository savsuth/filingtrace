"""T-MIG for migration 0002 (ADR 0001 revision 6, section 12).

Upgrade guards, data-bearing downgrade refusals, empty round trips and grants.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import ProgrammingError

from tests.conftest import alembic_config
from tests.integration.helpers import (
    API,
    PIPELINE,
    insert_company,
    insert_failed_retrieval,
    insert_run,
    scalar,
)
from weekly_intel.db.knowledge import knowledge_transaction

pytestmark = pytest.mark.db

HEAD = "0006"  # these tests go down from the newest revision, through every later one

NEW_TABLES = (
    "knowledge_clock",
    "change_set",
    "run_component",
    "config_snapshot",
    "config_snapshot_file",
    "filing",
    "filing_document",
    "retrieval",
)


def revision(database_url: str) -> str:
    db = create_engine(database_url)
    try:
        return scalar(db, "SELECT version_num FROM alembic_version")
    finally:
        db.dispose()


@pytest.fixture
def at_0001(empty_database: str) -> Iterator[Engine]:
    command.upgrade(alembic_config(empty_database), "0001")
    db = create_engine(empty_database)
    try:
        yield db
    finally:
        db.dispose()


def test_upgrade_refuses_when_m0_documents_exist(empty_database: str, at_0001: Engine) -> None:
    with at_0001.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO document (source, doc_type, url, content_type, byte_size, sha256, "
                "fetched_at) VALUES ('sec_edgar', '10-Q', 'u', 'text/html', 1, :sha, now())"
            ),
            {"sha": "a" * 64},
        )
    with pytest.raises(RuntimeError, match=r"0002.*document"):
        command.upgrade(alembic_config(empty_database), "head")
    assert revision(empty_database) == "0001"
    assert scalar(at_0001, "SELECT count(*) FROM document") == 1


def test_upgrade_refuses_when_m0_runs_exist(empty_database: str, at_0001: Engine) -> None:
    with at_0001.begin() as connection:
        connection.execute(text("INSERT INTO run (stage, status) VALUES ('collect', 'running')"))
    with pytest.raises(RuntimeError, match=r"0002.*run"):
        command.upgrade(alembic_config(empty_database), "head")
    assert revision(empty_database) == "0001"


def test_empty_round_trip_through_0002(empty_database: str) -> None:
    config = alembic_config(empty_database)
    command.upgrade(config, "head")
    command.downgrade(config, "0001")
    assert revision(empty_database) == "0001"
    db = create_engine(empty_database)
    try:
        with db.connect() as connection:
            tables = set(
                connection.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                ).scalars()
            )
            document_columns = set(
                connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'document'"
                    )
                ).scalars()
            )
    finally:
        db.dispose()
    assert not tables & set(NEW_TABLES)
    assert {"url", "fetched_at", "accession_no", "source", "doc_type"} <= document_columns
    assert leftovers_after_downgrade(empty_database) == ([], [])
    command.upgrade(config, "head")
    assert revision(empty_database) == HEAD


ADDED_FUNCTIONS = (
    "knowledge_cluster_id",
    "change_set_insert_guard",
    "change_set_seq_once",
    "change_set_stamped",
    "knowledge_clock_advance",
    "require_own_open_change_set",
    "forbid_change",
    "change_set_run_running",
    "knowledge_clock_has_change_set",
    "filing_identity_immutable",
)


def leftovers_after_downgrade(database_url: str) -> tuple[list[str], list[str]]:
    """User triggers (M0 has none) and 0002 functions still present."""
    db = create_engine(database_url)
    try:
        with db.connect() as connection:
            triggers = list(
                connection.execute(
                    text(
                        "SELECT tgrelid::regclass || '.' || tgname FROM pg_trigger "
                        "WHERE NOT tgisinternal ORDER BY 1"
                    )
                ).scalars()
            )
            functions = list(
                connection.execute(
                    text(
                        "SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace "
                        "AND proname = ANY(:names) ORDER BY 1"
                    ),
                    {"names": list(ADDED_FUNCTIONS)},
                ).scalars()
            )
    finally:
        db.dispose()
    return triggers, functions


def test_head_has_every_0002_function(migrated_database: str) -> None:
    """Guards the list above: at head all ten functions exist, so the downgrade check bites."""
    db = create_engine(migrated_database)
    try:
        found = scalar(
            db,
            "SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace "
            "AND proname = ANY(:names)",
            {"names": list(ADDED_FUNCTIONS)},
        )
    finally:
        db.dispose()
    assert found == len(ADDED_FUNCTIONS)


def seed_document(connection: Connection) -> None:
    connection.execute(
        text("INSERT INTO document (sha256, byte_size) VALUES (:sha, 3)"), {"sha": "b" * 64}
    )


def seed_run(connection: Connection) -> None:
    insert_run(connection)


def seed_run_component(connection: Connection) -> None:
    run = insert_run(connection)
    connection.execute(
        text("INSERT INTO run_component VALUES (:run, 'config_loader', 'config-loader/1')"),
        {"run": run},
    )


SEEDS: dict[str, tuple[Callable[[Connection], None], set[str]]] = {
    "document": (seed_document, {"document"}),
    "run": (seed_run, {"run"}),
    "run_component": (seed_run_component, {"run", "run_component"}),
}


@pytest.mark.parametrize("case", sorted(SEEDS))
def test_downgrade_refuses_with_data(migrated_database: str, engine: Engine, case: str) -> None:
    seed, expected = SEEDS[case]
    with engine.begin() as connection:
        seed(connection)
    with pytest.raises(RuntimeError, match="downgrade refused") as refused:
        command.downgrade(alembic_config(migrated_database), "0001")
    message = str(refused.value)
    for table in expected:
        assert f"{table} (" in message
    assert "backup" in message
    assert revision(migrated_database) == HEAD


def test_downgrade_refuses_with_knowledge_rows(migrated_database: str, engine: Engine) -> None:
    with engine.begin() as connection:
        run = insert_run(connection)
        company = insert_company(connection)
    with knowledge_transaction(engine, run_id=run, stage="seed") as cs:
        filing = cs.connection.execute(
            text(
                "INSERT INTO filing (company_id, accession_no, form, filed_at, accepted_at, "
                "is_xbrl, is_inline_xbrl, discovered_change_set_id) VALUES (:c, "
                "'0001045810-25-000001', '10-Q', '2025-08-27', '2025-08-27T20:05:00Z', true, "
                "true, :cs) RETURNING id"
            ),
            {"c": company, "cs": cs.id},
        ).scalar_one()
        document = cs.connection.execute(
            text("INSERT INTO document (sha256, byte_size) VALUES (:sha, 3) RETURNING id"),
            {"sha": "c" * 64},
        ).scalar_one()
        cs.connection.execute(
            text(
                "INSERT INTO filing_document (filing_id, filename, document_id, sec_type, "
                "created_change_set_id) VALUES (:f, 'x.htm', :d, '10-Q', :cs)"
            ),
            {"f": filing, "d": document, "cs": cs.id},
        )
        insert_failed_retrieval(cs.connection, run, cs.id)
    with pytest.raises(RuntimeError, match="downgrade refused") as refused:
        command.downgrade(alembic_config(migrated_database), "0001")
    message = str(refused.value)
    for table in (
        "knowledge_clock",
        "change_set",
        "filing",
        "filing_document",
        "retrieval",
        "document",
        "run",
    ):
        assert f"{table} (" in message, table
    assert revision(migrated_database) == HEAD
    assert scalar(engine, "SELECT count(*) FROM filing") == 1


def execute_as(engine: Engine, role: str, statement: str) -> None:
    with engine.begin() as connection:
        connection.execute(text(f"SET LOCAL ROLE {role}"))
        connection.execute(text(statement))


ALLOWED_PIPELINE_UPDATES = [
    "UPDATE knowledge_clock SET last_seq = last_seq, last_committed_at = now() WHERE false",
    "UPDATE change_set SET seq = seq, committed_at = committed_at WHERE false",
    "UPDATE filing SET collection_status = collection_status, collection_error = NULL, "
    "collection_attempts = 0, collected_at = NULL WHERE false",
    "UPDATE run SET status = status, finished_at = NULL, error = NULL, details = details, "
    "recovered_by_run_id = NULL WHERE false",
]

DENIED_PIPELINE_STATEMENTS = [
    *(
        f"UPDATE run SET {column} = {column} WHERE false"
        for column in (
            "stage",
            "started_at",
            "git_sha",
            "git_dirty",
            "build_source",
            "lockfile_sha256",
            "environment_verified",
            "python_version",
            "db_server_version",
            "image_digest",
            "config_snapshot_id",
        )
    ),
    "UPDATE change_set SET run_id = run_id WHERE false",
    "UPDATE change_set SET writer_xid = writer_xid WHERE false",
    "UPDATE knowledge_clock SET id = id WHERE false",
    "UPDATE filing SET accepted_at = accepted_at WHERE false",
    "UPDATE document SET byte_size = byte_size WHERE false",
    "UPDATE filing_document SET sec_type = sec_type WHERE false",
    "UPDATE retrieval SET url = url WHERE false",
    "UPDATE config_snapshot SET sha256 = sha256 WHERE false",
    "UPDATE config_snapshot_file SET content = content WHERE false",
    "UPDATE run_component SET version = version WHERE false",
    *(f"DELETE FROM {table} WHERE false" for table in (*NEW_TABLES, "document", "run")),
]


@pytest.mark.parametrize("statement", ALLOWED_PIPELINE_UPDATES)
def test_pipeline_update_grants(engine: Engine, statement: str) -> None:
    execute_as(engine, PIPELINE, statement)


@pytest.mark.parametrize("statement", DENIED_PIPELINE_STATEMENTS)
def test_pipeline_cannot_change_provenance_or_knowledge(engine: Engine, statement: str) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        execute_as(engine, PIPELINE, statement)


@pytest.mark.parametrize("table", [*NEW_TABLES, "document", "run"])
def test_api_reads_but_never_inserts(engine: Engine, table: str) -> None:
    execute_as(engine, API, f"SELECT count(*) FROM {table}")
    with pytest.raises(ProgrammingError, match="permission denied"):
        execute_as(engine, API, f"INSERT INTO {table} DEFAULT VALUES")
