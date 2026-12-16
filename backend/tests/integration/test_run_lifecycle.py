"""Abandoned runs: finishing fails explicitly, writes are refused, and abandonment
serialises with in-flight writes and with finishing (ADR 0001 revision 8, section 11.2).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from tests.integration.helpers import (
    COMPONENTS,
    PIPELINE,
    PROVENANCE,
    Worker,
    insert_failed_retrieval,
    insert_run,
    role_engine,
    scalar,
    stamp_raw,
    wait_until_query_waits,
)
from weekly_intel.db.knowledge import RunNotRunningError, knowledge_transaction
from weekly_intel.db.runs import stage_run

pytestmark = pytest.mark.db

ABANDON = text(
    "UPDATE run SET status = 'abandoned', finished_at = clock_timestamp(), "
    "error = 'abandoned by test', recovered_by_run_id = :by WHERE id = :id AND status = 'running'"
)


@pytest.fixture
def pipeline(migrated_database: str) -> Iterator[Engine]:
    db = role_engine(migrated_database, PIPELINE)
    try:
        yield db
    finally:
        db.dispose()


@pytest.fixture
def recoverer(engine: Engine) -> int:
    """A run that abandons others, standing in for a second instance."""
    with engine.begin() as connection:
        return insert_run(connection, stage="recoverer")


def abandon(connection: Connection, run: int, by: int) -> int:
    return connection.execute(ABANDON, {"by": by, "id": run}).rowcount


def run_then_get_abandoned(engine: Engine, pipeline: Engine, recoverer: int) -> None:
    # The abandonment commits (inner block exits first) before the run tries to finish.
    with (
        stage_run(pipeline, stage="collect", provenance=PROVENANCE, components=COMPONENTS) as run,
        engine.begin() as connection,
    ):
        abandon(connection, run, recoverer)


def test_finishing_an_abandoned_run_raises(
    engine: Engine, pipeline: Engine, recoverer: int
) -> None:
    with pytest.raises(RunNotRunningError, match="abandoned"):
        run_then_get_abandoned(engine, pipeline, recoverer)
    assert scalar(engine, "SELECT status FROM run WHERE stage = 'collect'") == "abandoned"


def fail_after_being_abandoned(engine: Engine, pipeline: Engine, recoverer: int) -> None:
    with stage_run(pipeline, stage="collect", provenance=PROVENANCE, components=COMPONENTS) as run:
        with engine.begin() as connection:
            abandon(connection, run, recoverer)
        raise ValueError("stage failed too")


def test_a_failing_abandoned_run_still_reports_the_abandonment(
    engine: Engine, pipeline: Engine, recoverer: int
) -> None:
    with pytest.raises(RunNotRunningError) as raised:
        fail_after_being_abandoned(engine, pipeline, recoverer)
    assert isinstance(raised.value.__context__, ValueError)


@pytest.fixture
def abandoned_run(engine: Engine, recoverer: int) -> int:
    with engine.begin() as connection:
        run = insert_run(connection, stage="collect")
        abandon(connection, run, recoverer)
    return run


def test_knowledge_transaction_refuses_an_abandoned_run(
    pipeline: Engine, abandoned_run: int
) -> None:
    with (
        pytest.raises(RunNotRunningError, match="abandoned"),
        knowledge_transaction(pipeline, run_id=abandoned_run, stage="late"),
    ):
        pass
    assert scalar(pipeline, "SELECT count(*) FROM change_set") == 0


def test_database_refuses_a_change_set_of_an_abandoned_run(
    pipeline: Engine, abandoned_run: int
) -> None:
    """Bypassing db/knowledge.py: the deferred trigger refuses at COMMIT."""
    with pytest.raises(IntegrityError, match="not running"):
        write_change_set_directly(pipeline, abandoned_run)
    assert scalar(pipeline, "SELECT count(*) FROM change_set") == 0
    assert scalar(pipeline, "SELECT last_seq FROM knowledge_clock") == 0


def write_change_set_directly(engine: Engine, run: int) -> None:
    with engine.begin() as connection:
        change_set = connection.execute(
            text("INSERT INTO change_set (run_id, stage) VALUES (:r, 'late') RETURNING id"),
            {"r": run},
        ).scalar_one()
        stamp_raw(connection, change_set)


def test_abandonment_waits_for_an_in_flight_knowledge_write(
    engine: Engine, pipeline: Engine, recoverer: int
) -> None:
    with engine.begin() as connection:
        run = insert_run(connection, stage="collect")
    writing, release = threading.Event(), threading.Event()

    def writer() -> None:
        with knowledge_transaction(pipeline, run_id=run, stage="w") as cs:
            insert_failed_retrieval(cs.connection, run, cs.id)
            writing.set()
            assert release.wait(20)

    def abandoner() -> int:
        with engine.begin() as connection:
            return abandon(connection, run, recoverer)

    w = Worker(writer).start()
    assert writing.wait(20)
    r = Worker(abandoner).start()
    wait_until_query_waits(engine, "UPDATE run SET status = 'abandoned'%")
    release.set()
    w.join()
    assert w.error is None
    assert r.join() == 1
    # The write committed while the run was running; the abandonment came after it.
    assert scalar(engine, "SELECT count(*) FROM retrieval") == 1
    assert scalar(engine, "SELECT status FROM run WHERE id = :i", {"i": run}) == "abandoned"


def test_a_write_waits_for_an_uncommitted_abandonment_then_is_refused(
    engine: Engine, pipeline: Engine, recoverer: int
) -> None:
    with engine.begin() as connection:
        run = insert_run(connection, stage="collect")

    def writer() -> None:
        with knowledge_transaction(pipeline, run_id=run, stage="w") as cs:
            insert_failed_retrieval(cs.connection, run, cs.id)

    with engine.connect() as recovery:
        assert abandon(recovery, run, recoverer) == 1  # not committed yet
        w = Worker(writer).start()
        wait_until_query_waits(engine, "%FOR SHARE%")
        recovery.commit()
    w.join()
    assert isinstance(w.error, RunNotRunningError)
    assert scalar(engine, "SELECT count(*) FROM change_set") == 0


def test_finish_waits_for_an_uncommitted_abandonment_then_raises(
    engine: Engine, pipeline: Engine, recoverer: int
) -> None:
    abandoned_open, committed = threading.Event(), threading.Event()

    def recovery(run: int) -> None:
        with engine.connect() as connection:
            assert abandon(connection, run, recoverer) == 1
            abandoned_open.set()
            wait_until_query_waits(engine, "UPDATE run SET status = $1%")  # finish is waiting
            connection.commit()
            committed.set()

    def stage() -> None:
        with stage_run(
            pipeline, stage="collect", provenance=PROVENANCE, components=COMPONENTS
        ) as run:
            r = Worker(lambda: recovery(run)).start()
            assert abandoned_open.wait(20)
        r.join()

    s = Worker(stage).start()
    s.join()
    assert committed.wait(20)
    assert isinstance(s.error, RunNotRunningError)
    assert scalar(engine, "SELECT status FROM run WHERE stage = 'collect'") == "abandoned"


def test_abandonment_after_a_committed_finish_changes_nothing(
    engine: Engine, pipeline: Engine, recoverer: int
) -> None:
    with engine.begin() as connection:
        run = insert_run(connection, stage="collect")
    with engine.connect() as finisher:
        finisher.execute(
            text(
                "UPDATE run SET status = 'succeeded', finished_at = clock_timestamp() "
                "WHERE id = :i AND status = 'running'"
            ),
            {"i": run},
        )
        r = Worker(lambda: abandon_in_own_transaction(engine, run, recoverer)).start()
        wait_until_query_waits(engine, "UPDATE run SET status = 'abandoned'%")
        finisher.commit()
    assert r.join() == 0  # re-evaluated after the finish committed: no longer running
    assert scalar(engine, "SELECT status FROM run WHERE id = :i", {"i": run}) == "succeeded"


def abandon_in_own_transaction(engine: Engine, run: int, by: int) -> int:
    with engine.begin() as connection:
        return abandon(connection, run, by)
