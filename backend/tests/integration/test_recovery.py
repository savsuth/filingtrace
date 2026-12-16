"""T-RECOVER, 0002 part (ADR 0001 revision 6, sections 11.1 and 11.2).

The run_company lifecycle and its recovery arrive with migration 0004.
"""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from tests.integration.helpers import (
    COMPONENTS,
    PROVENANCE,
    Worker,
    insert_failed_retrieval,
    insert_run,
    scalar,
)
from weekly_intel.db.knowledge import knowledge_transaction
from weekly_intel.db.locks import StageLockedError
from weekly_intel.db.runs import stage_run

pytestmark = pytest.mark.db


def test_crash_inside_a_knowledge_transaction_leaves_nothing(engine: Engine) -> None:
    with engine.begin() as connection:
        run = insert_run(connection)

    def crash_after_writing() -> None:
        with knowledge_transaction(engine, run_id=run, stage="s") as cs:
            insert_failed_retrieval(cs.connection, run, cs.id)
            raise RuntimeError("simulated crash after writing")

    with pytest.raises(RuntimeError, match="crash"):
        crash_after_writing()
    assert scalar(engine, "SELECT count(*) FROM change_set") == 0
    assert scalar(engine, "SELECT count(*) FROM retrieval") == 0
    assert scalar(engine, "SELECT last_seq FROM knowledge_clock") == 0


def test_start_marks_stale_running_runs_of_the_same_stage_abandoned(engine: Engine) -> None:
    with engine.begin() as connection:
        stale = insert_run(connection, stage="collect")
        other = insert_run(connection, stage="derive")
    with (
        stage_run(engine, stage="collect", provenance=PROVENANCE, components=COMPONENTS) as run,
        engine.connect() as connection,
    ):
        row = connection.execute(
            text("SELECT status, recovered_by_run_id, error, finished_at FROM run WHERE id = :i"),
            {"i": stale},
        ).one()
        assert row.status == "abandoned"
        assert row.recovered_by_run_id == run
        assert row.error.startswith("abandoned")
        assert row.finished_at is not None
        assert scalar(engine, "SELECT status FROM run WHERE id = :i", {"i": other}) == "running"
        assert scalar(engine, "SELECT status FROM run WHERE id = :i", {"i": run}) == "running"
        components = dict(
            connection.execute(
                text("SELECT component, version FROM run_component WHERE run_id = :r"),
                {"r": run},
            ).all()
        )
        assert components == COMPONENTS
    assert scalar(engine, "SELECT status FROM run WHERE id = :i", {"i": run}) == "succeeded"

    # Idempotent: a second start finds nothing more to recover.
    with stage_run(engine, stage="collect", provenance=PROVENANCE, components=COMPONENTS):
        pass
    assert scalar(engine, "SELECT recovered_by_run_id FROM run WHERE id = :i", {"i": stale}) == run
    assert scalar(engine, "SELECT count(*) FROM run WHERE status = 'abandoned'") == 1


def test_failure_inside_a_stage_marks_the_run_failed(engine: Engine) -> None:
    with (
        pytest.raises(ValueError, match="bad input"),
        stage_run(engine, stage="collect", provenance=PROVENANCE, components=COMPONENTS),
    ):
        raise ValueError("bad input")
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT status, error, finished_at FROM run ORDER BY id DESC LIMIT 1")
        ).one()
    assert row.status == "failed"
    assert "bad input" in row.error
    assert row.finished_at is not None


def test_second_instance_cannot_start_while_the_lock_is_held(engine: Engine) -> None:
    started, release = threading.Event(), threading.Event()

    def first() -> None:
        with stage_run(engine, stage="collect", provenance=PROVENANCE, components=COMPONENTS):
            started.set()
            assert release.wait(20)

    worker = Worker(first).start()
    assert started.wait(20)
    try:
        with (
            pytest.raises(StageLockedError),
            stage_run(engine, stage="collect", provenance=PROVENANCE, components=COMPONENTS),
        ):
            pass
        # The refused start wrote nothing and did not touch the live run.
        assert scalar(engine, "SELECT count(*) FROM run") == 1
        assert scalar(engine, "SELECT status FROM run") == "running"
    finally:
        release.set()
        worker.join()
    assert worker.error is None


def test_one_running_run_per_stage(engine: Engine) -> None:
    with engine.begin() as connection:
        insert_run(connection, stage="collect")
    with pytest.raises(IntegrityError, match="uq_run_one_running_per_stage"), engine.begin() as c:
        insert_run(c, stage="collect")


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    [
        ({"status": "running", "finished_at": "2099-01-01T00:00:00Z"}, "ck_run_finished"),
        ({"status": "failed", "finished_at": "2099-01-01T00:00:00Z"}, "ck_run_error_iff_failed"),
        (
            {"status": "succeeded", "finished_at": "2099-01-01T00:00:00Z", "error": "x"},
            "ck_run_error_iff_failed",
        ),
        (
            {"status": "abandoned", "finished_at": "2099-01-01T00:00:00Z", "error": "x"},
            "ck_run_abandoned_has_recoverer",
        ),
        (
            {"status": "succeeded", "finished_at": "1999-01-01T00:00:00Z"},
            "ck_run_finished_after_start",
        ),
    ],
)
def test_run_lifecycle_checks(
    engine: Engine, overrides: dict[str, object], constraint: str
) -> None:
    with pytest.raises(IntegrityError, match=constraint), engine.begin() as connection:
        insert_run(connection, **overrides)


def test_run_cannot_recover_itself(engine: Engine) -> None:
    with engine.begin() as connection:
        run = insert_run(connection)
    with pytest.raises(IntegrityError, match="ck_run_not_own_recoverer"), engine.begin() as c:
        c.execute(
            text(
                "UPDATE run SET status = 'abandoned', finished_at = now(), error = 'x', "
                "recovered_by_run_id = id WHERE id = :id"
            ),
            {"id": run},
        )
