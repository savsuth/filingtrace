"""T-CONFIG: configuration snapshots (ADR 0001 revision 6, section 6.1)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import REPO_DIR
from tests.integration.helpers import insert_run, scalar
from weekly_intel import cli
from weekly_intel.db.config_snapshots import (
    capture_snapshot,
    export_snapshot,
    load_universe_from_snapshot,
    read_config_files,
    snapshot_sha256,
)
from weekly_intel.db.knowledge import knowledge_transaction
from weekly_intel.universe import CONFIG_LOADER_VERSION, load_universe

pytestmark = pytest.mark.db


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    target = tmp_path / "config"
    shutil.copytree(REPO_DIR / "config", target)
    return target


@pytest.fixture
def run_id(engine: Engine) -> int:
    with engine.begin() as connection:
        return insert_run(connection)


def capture(engine: Engine, run_id: int, config_dir: Path) -> int:
    with knowledge_transaction(engine, run_id=run_id, stage="config") as cs:
        return capture_snapshot(cs, read_config_files(config_dir), CONFIG_LOADER_VERSION)


def test_export_is_byte_identical(
    engine: Engine, run_id: int, config_dir: Path, tmp_path: Path
) -> None:
    snapshot = capture(engine, run_id, config_dir)
    out = tmp_path / "exported"
    with engine.connect() as connection:
        export_snapshot(connection, snapshot, out)
    original = {
        p.relative_to(config_dir): p.read_bytes() for p in config_dir.rglob("*") if p.is_file()
    }
    exported = {p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    assert exported == original


def test_loading_from_a_snapshot_equals_loading_from_the_directory(
    engine: Engine, run_id: int, config_dir: Path
) -> None:
    snapshot = capture(engine, run_id, config_dir)
    with engine.connect() as connection:
        assert load_universe_from_snapshot(connection, snapshot) == load_universe(config_dir)


def test_same_files_give_no_second_snapshot(engine: Engine, run_id: int, config_dir: Path) -> None:
    first = capture(engine, run_id, config_dir)
    second = capture(engine, run_id, config_dir)
    assert first == second
    assert scalar(engine, "SELECT count(*) FROM config_snapshot") == 1


def test_changing_one_file_gives_a_new_snapshot_and_the_old_one_is_unchanged(
    engine: Engine, run_id: int, config_dir: Path
) -> None:
    old = capture(engine, run_id, config_dir)
    old_universe = load_universe(config_dir)
    universe_file = config_dir / "universe.yaml"
    universe_file.write_text(
        universe_file.read_text(encoding="utf-8").replace("name: NVIDIA,", "name: NVIDIA Corp,", 1),
        encoding="utf-8",
    )
    new = capture(engine, run_id, config_dir)
    assert new != old
    with engine.connect() as connection:
        assert load_universe_from_snapshot(connection, old) == old_universe
        assert load_universe_from_snapshot(connection, new) == load_universe(config_dir)
    assert old_universe != load_universe(config_dir)


def test_snapshot_hash_covers_paths_and_contents() -> None:
    base = {"a.yaml": "x: 1\n", "b.yaml": "y: 2\n"}
    assert snapshot_sha256(base) == snapshot_sha256(dict(reversed(base.items())))
    assert snapshot_sha256(base) != snapshot_sha256({**base, "a.yaml": "x: 2\n"})
    assert snapshot_sha256(base) != snapshot_sha256({"c.yaml": "x: 1\n", "b.yaml": "y: 2\n"})


def write_snapshot_with_wrong_file_hash(engine: Engine, run_id: int) -> None:
    with knowledge_transaction(engine, run_id=run_id, stage="config") as cs:
        snapshot = cs.connection.execute(
            text(
                "INSERT INTO config_snapshot (sha256, loader_version, created_change_set_id) "
                "VALUES (:sha, 'x', :cs) RETURNING id"
            ),
            {"sha": "a" * 64, "cs": cs.id},
        ).scalar_one()
        cs.connection.execute(
            text(
                "INSERT INTO config_snapshot_file (snapshot_id, path, sha256, content) "
                "VALUES (:s, 'a.yaml', :sha, 'x: 1')"
            ),
            {"s": snapshot, "sha": "0" * 64},
        )


def test_wrong_file_hash_is_rejected(engine: Engine, run_id: int) -> None:
    with pytest.raises(IntegrityError, match="ck_config_snapshot_file_sha256_matches_content"):
        write_snapshot_with_wrong_file_hash(engine, run_id)


def test_file_added_in_a_later_transaction_is_rejected(
    engine: Engine, run_id: int, config_dir: Path
) -> None:
    snapshot = capture(engine, run_id, config_dir)
    with (
        pytest.raises(IntegrityError, match="open change set"),
        knowledge_transaction(engine, run_id=run_id, stage="late") as cs,
    ):
        cs.connection.execute(
            text(
                "INSERT INTO config_snapshot_file (snapshot_id, path, sha256, content) "
                "VALUES (:s, 'late.yaml', encode(sha256('a'::bytea), 'hex'), 'a')"
            ),
            {"s": snapshot},
        )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE config_snapshot SET loader_version = 'changed'",
        "DELETE FROM config_snapshot_file",
        "UPDATE config_snapshot_file SET content = content",
    ],
)
def test_snapshots_are_immutable_even_for_the_table_owner(
    engine: Engine, run_id: int, config_dir: Path, statement: str
) -> None:
    capture(engine, run_id, config_dir)
    with pytest.raises(IntegrityError, match="immutable"), engine.begin() as connection:
        connection.execute(text(statement))


def test_cli_export(
    engine: Engine,
    run_id: int,
    config_dir: Path,
    tmp_path: Path,
    migrated_database: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = capture(engine, run_id, config_dir)
    monkeypatch.setenv("WI_DATABASE_URL", migrated_database)
    out = tmp_path / "cli-out"
    assert cli.main(["config", "export", "--snapshot", str(snapshot), "--out", str(out)]) == 0
    assert (out / "universe.yaml").read_bytes() == (config_dir / "universe.yaml").read_bytes()
