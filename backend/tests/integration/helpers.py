"""Shared helpers for migration 0002 integration tests (ADR 0001 revision 6)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, text

from weekly_intel.provenance import RunProvenance

PIPELINE = "weekly_intel_pipeline"
API = "weekly_intel_api"
GOOD_SHA = "0123456789abcdef0123456789abcdef01234567"
LOCK_SHA = "f" * 64
PROVENANCE = RunProvenance(
    git_sha=GOOD_SHA,
    git_dirty=False,
    build_source="ci",
    lockfile_sha256=LOCK_SHA,
    environment_verified=True,
    python_version="3.14.0",
    db_server_version="180007",
    image_digest=None,
)
COMPONENTS = {"config_loader": "config-loader/1", "edgartools": "6.6.0"}


def role_engine(database_url: str, role: str, **options: Any) -> Engine:
    """An engine whose every session runs as ``role`` (SET ROLE at connect)."""
    return create_engine(database_url, connect_args={"options": f"-c role={role}"}, **options)


def run_values(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "stage": "test",
        "status": "running",
        "git_sha": GOOD_SHA,
        "git_dirty": False,
        "build_source": "ci",
        "lockfile_sha256": LOCK_SHA,
        "environment_verified": True,
        "python_version": "3.14.0",
        "db_server_version": "180007",
        "image_digest": None,
        "error": None,
        "finished_at": None,
        "recovered_by_run_id": None,
    }
    values.update(overrides)
    return values


def insert_run(connection: Connection, **overrides: object) -> int:
    """Insert a run row with complete, valid provenance; override any column."""
    values = run_values(**overrides)
    columns = ", ".join(values)
    params = ", ".join(f":{name}" for name in values)
    overriding = " OVERRIDING SYSTEM VALUE" if "id" in values else ""
    return connection.execute(
        text(f"INSERT INTO run ({columns}){overriding} VALUES ({params}) RETURNING id"), values
    ).scalar_one()


def insert_company(connection: Connection, cik: str = "0001045810", ticker: str = "NVDA") -> int:
    return connection.execute(
        text(
            "INSERT INTO company (cik, ticker, name, archetype) "
            "VALUES (:cik, :ticker, :ticker, 'standard') RETURNING id"
        ),
        {"cik": cik, "ticker": ticker},
    ).scalar_one()


def insert_failed_retrieval(connection: Connection, run_id: int, change_set_id: int) -> int:
    """The smallest valid knowledge row: a failed FRED request (no company, no bytes)."""
    return connection.execute(
        text(
            "INSERT INTO retrieval (source, resource_kind, url, fetched_at, http_status, error, "
            "run_id, created_change_set_id) VALUES ('fred', 'fred_series', "
            "'https://api.stlouisfed.org/example', now(), 503, 'unavailable', :run, :cs) "
            "RETURNING id"
        ),
        {"run": run_id, "cs": change_set_id},
    ).scalar_one()


def backend_pid(connection: Connection) -> int:
    return connection.execute(text("SELECT pg_backend_pid()")).scalar_one()


def wait_until_waiting_on_lock(observer: Engine, pid: int, timeout: float = 10.0) -> None:
    """Block until backend ``pid`` is waiting on a heavyweight lock."""
    deadline = time.monotonic() + timeout
    with observer.connect() as connection:
        while time.monotonic() < deadline:
            state = connection.execute(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": pid},
            ).scalar_one_or_none()
            connection.rollback()
            if state == "Lock":
                return
            time.sleep(0.02)
    raise AssertionError(f"backend {pid} never waited on a lock")


def wait_until_query_waits(observer: Engine, pattern: str, timeout: float = 10.0) -> None:
    """Block until some backend whose query matches LIKE ``pattern`` waits on a lock."""
    deadline = time.monotonic() + timeout
    with observer.connect() as connection:
        while time.monotonic() < deadline:
            waiting = connection.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                    "AND wait_event_type = 'Lock' AND query LIKE :p"
                ),
                {"p": pattern},
            ).scalar_one()
            connection.rollback()
            if waiting:
                return
            time.sleep(0.02)
    raise AssertionError(f"no backend running {pattern!r} waited on a lock")


def stamp_raw(connection: Connection, change_set_id: int) -> None:
    """Advance the clock and stamp, bypassing db/knowledge.py (as a careless writer would)."""
    seq = connection.execute(
        text(
            "UPDATE knowledge_clock SET last_seq = last_seq + 1, "
            "last_committed_at = clock_timestamp() WHERE id = 1 RETURNING last_seq"
        )
    ).scalar_one()
    connection.execute(
        text("UPDATE change_set SET seq = :s, committed_at = clock_timestamp() WHERE id = :i"),
        {"s": seq, "i": change_set_id},
    )


class Worker:
    """Run ``target`` in a thread and keep its result or exception for the test."""

    def __init__(self, target: Callable[[], object]) -> None:
        self.result: object = None
        self.error: BaseException | None = None
        self._target = target
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            self.result = self._target()
        except BaseException as exc:  # handed to the test thread in join()
            self.error = exc

    def start(self) -> Worker:
        self._thread.start()
        return self

    def join(self, timeout: float = 20.0) -> object:
        self._thread.join(timeout)
        if self._thread.is_alive():
            raise AssertionError("worker did not finish")
        return self.result

    @property
    def done(self) -> bool:
        return not self._thread.is_alive()


def scalar(engine: Engine, sql: str, params: Mapping[str, object] | None = None) -> Any:
    with engine.connect() as connection:
        return connection.execute(text(sql), dict(params or {})).scalar_one()
