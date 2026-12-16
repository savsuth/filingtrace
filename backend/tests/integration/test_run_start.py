"""T-START: the run-start transaction (ADR 0001 revision 7, section 11.2, decision D28).

Concurrency is staged with real row locks, never with test hooks inside the code: a
session holding the clock row (or a stale run's row) makes the start transaction wait at
that exact point, and other sessions observe it there.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from tests.integration.helpers import (
    COMPONENTS,
    PIPELINE,
    PROVENANCE,
    Worker,
    insert_run,
    role_engine,
    scalar,
    stamp_raw,
    wait_until_query_waits,
)
from weekly_intel.db.runs import stage_run

pytestmark = pytest.mark.db

FILES = {"universe.yaml": "companies: []\n", "peer_groups.yaml": "peer_groups: []\n"}
NEW = {"universe.yaml": "companies: [race]\n"}


@pytest.fixture
def pipeline(migrated_database: str) -> Iterator[Engine]:
    db = role_engine(migrated_database, PIPELINE)
    try:
        yield db
    finally:
        db.dispose()


def start(
    engine: Engine,
    stage: str,
    files: Mapping[str, str] | None,
    components: Mapping[str, str] = COMPONENTS,
) -> int:
    with stage_run(
        engine, stage=stage, provenance=PROVENANCE, components=components, config_files=files
    ) as run:
        return run


LINK = text(
    "SELECT r.config_snapshot_id AS snapshot, c.run_id AS change_set_run, c.seq AS seq, "
    "(SELECT count(*) FROM config_snapshot_file f WHERE f.snapshot_id = s.id) AS files "
    "FROM run r JOIN config_snapshot s ON s.id = r.config_snapshot_id "
    "JOIN change_set c ON c.id = s.created_change_set_id WHERE r.id = :run"
)


def test_start_1_new_config_run_and_snapshot_become_visible_together(
    engine: Engine, pipeline: Engine
) -> None:
    with engine.begin() as connection:
        stale = insert_run(connection, stage="collect")
    with engine.connect() as holder:
        holder.execute(text("SELECT 1 FROM knowledge_clock WHERE id = 1 FOR UPDATE"))
        worker = Worker(lambda: start(pipeline, "collect", FILES)).start()
        # The start transaction has written the abandonment, change set, snapshot and run,
        # and now waits to stamp. None of it is visible yet.
        wait_until_query_waits(engine, "UPDATE knowledge_clock%")
        assert scalar(engine, "SELECT count(*) FROM run") == 1
        assert scalar(engine, "SELECT count(*) FROM config_snapshot") == 0
        assert scalar(engine, "SELECT count(*) FROM change_set") == 0
        assert scalar(engine, "SELECT status FROM run WHERE id = :i", {"i": stale}) == "running"
        holder.rollback()
    run = worker.join()
    assert worker.error is None
    with engine.connect() as connection:
        link = connection.execute(LINK, {"run": run}).one()
        stale_row = connection.execute(
            text("SELECT status, recovered_by_run_id FROM run WHERE id = :i"), {"i": stale}
        ).one()
    assert link.change_set_run == run
    assert link.seq == 1
    assert link.files == len(FILES)
    assert tuple(stale_row) == ("abandoned", run)
    assert scalar(engine, "SELECT last_seq FROM knowledge_clock") == 1


def test_start_2_existing_config_is_reused_without_a_change_set(
    engine: Engine, pipeline: Engine
) -> None:
    first = start(pipeline, "collect", FILES)
    second = start(pipeline, "collect", FILES)
    snapshots = [
        scalar(engine, "SELECT config_snapshot_id FROM run WHERE id = :i", {"i": run})
        for run in (first, second)
    ]
    assert snapshots[0] is not None
    assert snapshots[0] == snapshots[1]
    assert scalar(engine, "SELECT count(*) FROM change_set") == 1
    assert scalar(engine, "SELECT last_seq FROM knowledge_clock") == 1


def test_start_without_configuration_records_no_snapshot(engine: Engine, pipeline: Engine) -> None:
    run = start(pipeline, "collect", None)
    assert scalar(engine, "SELECT config_snapshot_id FROM run WHERE id = :i", {"i": run}) is None
    assert scalar(engine, "SELECT count(*) FROM change_set") == 0


def test_start_3_failure_after_the_run_insert_rolls_everything_back(
    engine: Engine, pipeline: Engine
) -> None:
    with engine.begin() as connection:
        stale = insert_run(connection, stage="collect")
    # An unknown component fails after the run row is inserted, inside the same transaction.
    with pytest.raises(IntegrityError, match="ck_run_component_component"):
        start(pipeline, "collect", FILES, components={"bogus": "1"})
    assert scalar(engine, "SELECT count(*) FROM run") == 1
    assert scalar(engine, "SELECT status FROM run WHERE id = :i", {"i": stale}) == "running"
    assert scalar(engine, "SELECT count(*) FROM change_set") == 0
    assert scalar(engine, "SELECT count(*) FROM config_snapshot") == 0
    assert scalar(engine, "SELECT last_seq FROM knowledge_clock") == 0


def test_start_4_change_set_for_a_run_that_never_appears_is_refused_at_commit(
    engine: Engine, pipeline: Engine
) -> None:
    # With every guard active: the insert is accepted (the key is deferred), COMMIT refuses.
    with pipeline.connect() as connection:
        connection.begin()
        change_set = connection.execute(
            text("INSERT INTO change_set (run_id, stage) VALUES (999999, 'x') RETURNING id")
        ).scalar_one()
        stamp_raw(connection, change_set)
        with pytest.raises(IntegrityError, match="run 999999 is not running"):
            connection.commit()
    # The deferred foreign key alone also refuses at COMMIT: disable only the run-status
    # trigger, inside a transaction that the failed COMMIT rolls back.
    with engine.connect() as connection:
        connection.begin()
        connection.execute(text("ALTER TABLE change_set DISABLE TRIGGER change_set_run_running"))
        change_set = connection.execute(
            text("INSERT INTO change_set (run_id, stage) VALUES (999999, 'x') RETURNING id")
        ).scalar_one()
        stamp_raw(connection, change_set)
        with pytest.raises(IntegrityError, match="fk_change_set_run_id_run"):
            connection.commit()
    assert scalar(engine, "SELECT last_seq FROM knowledge_clock") == 0
    assert (
        scalar(
            engine,
            "SELECT tgenabled FROM pg_trigger WHERE tgname = 'change_set_run_running'",
        )
        == "O"
    )  # the ALTER rolled back with the transaction


def snapshot_users(engine: Engine, runs: tuple[int, int]) -> set[int]:
    with engine.connect() as connection:
        return set(
            connection.execute(
                text("SELECT config_snapshot_id FROM run WHERE id = ANY(:r)"), {"r": list(runs)}
            ).scalars()
        )


EMPTY_CHANGE_SETS = (
    "SELECT count(*) FROM change_set c WHERE NOT EXISTS "
    "(SELECT 1 FROM config_snapshot s WHERE s.created_change_set_id = c.id)"
)


def test_start_5a_concurrent_capture_while_the_other_insert_is_uncommitted(
    engine: Engine, pipeline: Engine
) -> None:
    with engine.connect() as holder:
        holder.execute(text("SELECT 1 FROM knowledge_clock WHERE id = 1 FOR UPDATE"))
        first = Worker(lambda: start(pipeline, "derive", NEW)).start()
        wait_until_query_waits(engine, "UPDATE knowledge_clock%")  # snapshot inserted, open
        second = Worker(lambda: start(pipeline, "score", NEW)).start()
        wait_until_query_waits(engine, "%ON CONFLICT%")  # waits on the first's insert
        holder.rollback()
    run_1, run_2 = first.join(), second.join()
    assert first.error is None
    assert second.error is None
    assert isinstance(run_1, int)
    assert isinstance(run_2, int)
    assert len(snapshot_users(engine, (run_1, run_2))) == 1
    assert scalar(engine, "SELECT count(*) FROM config_snapshot") == 1
    assert scalar(engine, EMPTY_CHANGE_SETS) == 1
    assert scalar(engine, "SELECT last_seq FROM knowledge_clock") == 2


def test_start_5b_concurrent_capture_after_the_other_committed(
    engine: Engine, pipeline: Engine
) -> None:
    with engine.begin() as connection:
        stale = insert_run(connection, stage="score")
    with engine.connect() as locker:
        locker.execute(text("SELECT 1 FROM run WHERE id = :i FOR UPDATE"), {"i": stale})
        # The second start has looked the snapshot up (none yet) and waits to abandon.
        second = Worker(lambda: start(pipeline, "score", NEW)).start()
        wait_until_query_waits(engine, "UPDATE run SET status = 'abandoned'%")
        run_1 = start(pipeline, "derive", NEW)  # captures and commits first
        locker.rollback()
    run_2 = second.join()
    assert second.error is None
    assert isinstance(run_2, int)
    assert len(snapshot_users(engine, (run_1, run_2))) == 1
    assert scalar(engine, "SELECT count(*) FROM config_snapshot") == 1
    assert scalar(engine, EMPTY_CHANGE_SETS) == 1
    assert scalar(engine, "SELECT recovered_by_run_id FROM run WHERE id = :i", {"i": stale}) == (
        run_2
    )


def test_start_6_failure_while_recovering_leaves_the_stale_run_running(
    engine: Engine, pipeline: Engine
) -> None:
    start(pipeline, "other", FILES)  # the snapshot exists, so no change set is opened below
    with engine.begin() as connection:
        stale = insert_run(connection, stage="collect")
    with pytest.raises(IntegrityError, match="ck_run_component_component"):
        start(pipeline, "collect", FILES, components={"bogus": "1"})
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT status, recovered_by_run_id FROM run WHERE id = :i"), {"i": stale}
        ).one()
    assert tuple(row) == ("running", None)
    assert scalar(engine, "SELECT last_seq FROM knowledge_clock") == 1
