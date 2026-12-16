"""Pipeline runs: the run-start transaction, abandoned-run recovery, finishing.

ADR 0001 revision 8, section 11.2 and decision D28. After the stage lock is taken, one
READ COMMITTED transaction:

1. looks up an existing config snapshot by the files' hash;
2. reserves the new run id;
3. marks stale ``running`` runs of the stage ``abandoned``, pointing at the reserved id
   (deferred key), before the insert, because only one running run per stage is allowed;
4. only for a new snapshot: opens a change set for the reserved id (deferred key) and
   inserts the snapshot with ON CONFLICT DO NOTHING;
5. inserts the run with ``config_snapshot_id`` and its component versions;
6. stamps the change set if one was opened;
7. commits: the run and its snapshot become visible together.

A failure before COMMIT undoes all of it, including the abandonment and the clock.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Engine, text

from weekly_intel.db.config_snapshots import find_snapshot, insert_snapshot, snapshot_sha256
from weekly_intel.db.knowledge import (
    RunNotRunningError,
    open_change_set,
    require_read_committed,
    stamp_change_set,
)
from weekly_intel.db.locks import stage_lock
from weekly_intel.provenance import RunProvenance, current_build, verify_runtime
from weekly_intel.universe import CONFIG_LOADER_VERSION

__all__ = ["RunNotRunningError", "runtime_provenance", "stage_run"]

ABANDONED = "abandoned: no live session held the stage lock"


def runtime_provenance(
    engine: Engine, repo_dir: Path, *, image_digest: str | None = None
) -> RunProvenance:
    """Provenance of the process that is about to start a run (ADR 0001, 3.1)."""
    build, lockfile = current_build(repo_dir)
    with engine.connect() as connection:
        server = connection.execute(text("SHOW server_version_num")).scalar_one()
    return verify_runtime(
        build, lockfile=lockfile, db_server_version=str(server), image_digest=image_digest
    )


def _start(
    engine: Engine,
    stage: str,
    provenance: RunProvenance,
    components: Mapping[str, str],
    config_files: Mapping[str, str] | None,
    loader_version: str,
) -> int:
    with engine.connect() as connection, connection.begin():
        require_read_committed(connection)
        snapshot_id = None
        if config_files is not None:
            snapshot_id = find_snapshot(connection, snapshot_sha256(config_files))
        run_id = int(
            connection.execute(
                text("SELECT nextval(pg_get_serial_sequence('run', 'id'))")
            ).scalar_one()
        )
        connection.execute(
            text(
                "UPDATE run SET status = 'abandoned', finished_at = clock_timestamp(), "
                "error = :error, recovered_by_run_id = :new "
                "WHERE stage = :stage AND status = 'running'"
            ),
            {"error": ABANDONED, "new": run_id, "stage": stage},
        )
        change_set_id = None
        if config_files is not None and snapshot_id is None:
            change_set_id = open_change_set(connection, run_id, stage)
            snapshot_id = insert_snapshot(connection, change_set_id, config_files, loader_version)
        connection.execute(
            text(
                "INSERT INTO run (id, stage, status, git_sha, git_dirty, build_source, "
                "lockfile_sha256, environment_verified, python_version, db_server_version, "
                "image_digest, config_snapshot_id) OVERRIDING SYSTEM VALUE VALUES (:id, :stage, "
                "'running', :git_sha, :git_dirty, :build_source, :lockfile_sha256, "
                ":environment_verified, :python_version, :db_server_version, :image_digest, "
                ":config_snapshot_id)"
            ),
            {
                "id": run_id,
                "stage": stage,
                "git_sha": provenance.git_sha,
                "git_dirty": provenance.git_dirty,
                "build_source": provenance.build_source,
                "lockfile_sha256": provenance.lockfile_sha256,
                "environment_verified": provenance.environment_verified,
                "python_version": provenance.python_version,
                "db_server_version": provenance.db_server_version,
                "image_digest": provenance.image_digest,
                "config_snapshot_id": snapshot_id,
            },
        )
        for component, version in components.items():
            connection.execute(
                text("INSERT INTO run_component (run_id, component, version) VALUES (:r, :c, :v)"),
                {"r": run_id, "c": component, "v": version},
            )
        if change_set_id is not None:
            stamp_change_set(connection, change_set_id)
    return run_id


def _finish(engine: Engine, run_id: int, status: str, error: str | None = None) -> None:
    """Finish a running run; raise if it is no longer running (for example abandoned)."""
    with engine.begin() as connection:
        updated = connection.execute(
            text(
                "UPDATE run SET status = :status, finished_at = clock_timestamp(), error = :error "
                "WHERE id = :id AND status = 'running'"
            ),
            {"status": status, "error": error, "id": run_id},
        ).rowcount
        if updated != 1:
            current = connection.execute(
                text("SELECT status FROM run WHERE id = :id"), {"id": run_id}
            ).scalar_one_or_none()
            raise RunNotRunningError(
                f"run {run_id} could not be marked {status}: it is {current}, not running"
            )


@contextmanager
def stage_run(
    engine: Engine,
    *,
    stage: str,
    provenance: RunProvenance,
    components: Mapping[str, str],
    config_files: Mapping[str, str] | None = None,
    loader_version: str = CONFIG_LOADER_VERSION,
) -> Generator[int, None, None]:
    """Hold the stage lock for the whole run; yield the new run's id.

    ``config_files`` (from ``read_config_files``) is captured as the run's configuration
    snapshot. Raises ``StageLockedError`` without writing anything if the stage is running,
    and ``RunNotRunningError`` at the end if the run was abandoned meanwhile.
    """
    with engine.connect() as raw_connection:
        lock_connection = raw_connection.execution_options(isolation_level="AUTOCOMMIT")
        with stage_lock(lock_connection, stage):
            run_id = _start(engine, stage, provenance, components, config_files, loader_version)
            try:
                yield run_id
            except BaseException as exc:
                _finish(engine, run_id, "failed", f"{type(exc).__name__}: {exc}")
                raise
            _finish(engine, run_id, "succeeded")
