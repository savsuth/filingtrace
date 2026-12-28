"""The database's part of the storage report, and test databases that clean up after themselves."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, text

from tests.conftest import REPO_DIR, database_name, drop_abandoned_databases
from tests.integration.helpers import scalar
from weekly_intel import storage
from weekly_intel.cli import main
from weekly_intel.pipeline import Pipeline

pytestmark = pytest.mark.db


def test_the_database_is_measured_by_what_fills_it(computed: Pipeline) -> None:
    usage = storage.measure_database(computed.engine)

    size = scalar(computed.engine, "SELECT pg_database_size(current_database())")
    assert usage.log is not None  # the tests connect as the server's owner
    assert usage.total == size + usage.log
    assert 0 < usage.tables + usage.indexes < size
    assert {"fact", "metric_value"} <= {name for name, _ in usage.largest}
    assert all(bytes_ > 0 for _, bytes_ in usage.largest)


def test_a_role_that_may_not_see_the_log_still_gets_a_report(
    engine: Engine, migrated_database: str
) -> None:
    role = f"wi_test_role_{uuid.uuid4().hex[:8]}"
    with engine.begin() as connection:
        connection.execute(text(f"CREATE ROLE {role}"))
    try:
        limited = create_engine(migrated_database, connect_args={"options": f"-c role={role}"})
        usage = storage.measure_database(limited)
        limited.dispose()
    finally:
        with engine.begin() as connection:
            connection.execute(text(f"DROP ROLE {role}"))
    assert usage.log is None
    assert usage.total == scalar(engine, "SELECT pg_database_size(current_database())")


def test_the_command_measures_files_and_database(
    migrated_database: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WI_DATABASE_URL", migrated_database)
    monkeypatch.setenv("WI_DATA", str(tmp_path))
    monkeypatch.setenv("WI_SEC_STATE_DIR", str(tmp_path / "sec"))
    monkeypatch.setenv("WI_CONFIG_DIR", str(REPO_DIR / "config"))

    assert main(["storage"]) == 0

    out = capsys.readouterr().out
    assert "write-ahead log" in out
    assert "not measured" not in out
    [sample] = storage.read_history(tmp_path / storage.HISTORY)
    assert (sample.usage["database"] or 0) > 0


def test_databases_of_killed_test_runs_are_dropped_and_no_others(admin_url: str) -> None:
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    abandoned = f"wi_test_{gone.pid}_{uuid.uuid4().hex[:12]}"
    in_use, unrelated = database_name(), f"wi_keep_{os.getpid()}"
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            for name in (abandoned, in_use, unrelated):
                connection.execute(text(f'CREATE DATABASE "{name}"'))
        assert abandoned in drop_abandoned_databases(admin_url)
        with admin.connect() as connection:
            left = set(connection.execute(text("SELECT datname FROM pg_database")).scalars())
        assert abandoned not in left
        assert {in_use, unrelated, "postgres"} <= left
    finally:
        with admin.connect() as connection:
            for name in (abandoned, in_use, unrelated):
                connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        admin.dispose()
