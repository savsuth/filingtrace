"""T-KNOW: knowledge clock and change sets (ADR 0001 revision 6, sections 2.2 to 2.5).

Two-session tests run each session in its own thread and connection. "Blocked" is
observed from a third connection through pg_stat_activity, never assumed from a sleep.
"""

from __future__ import annotations

import ast
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError

from tests.integration.helpers import (
    PIPELINE,
    Worker,
    backend_pid,
    insert_failed_retrieval,
    insert_run,
    role_engine,
    scalar,
    stamp_raw,
    wait_until_waiting_on_lock,
)
from weekly_intel.db import knowledge
from weekly_intel.db.knowledge import (
    CROSS_TRANSACTION_TRIGGERS,
    IMMEDIATE_ALLOWLIST,
    ChangeSet,
    IsolationLevelError,
    knowledge_point,
    knowledge_transaction,
)

pytestmark = pytest.mark.db


@pytest.fixture
def pipeline(migrated_database: str) -> Iterator[Engine]:
    db = role_engine(migrated_database, PIPELINE)
    try:
        yield db
    finally:
        db.dispose()


@pytest.fixture
def run_id(pipeline: Engine) -> int:
    with pipeline.begin() as connection:
        return insert_run(connection)


def test_know_1_second_writer_waits_then_takes_the_next_number(
    pipeline: Engine, engine: Engine, run_id: int
) -> None:
    stamped, release = threading.Event(), threading.Event()
    b_pid: list[int] = []

    def hold(_: Connection) -> None:
        stamped.set()
        assert release.wait(20)

    def writer_a() -> int | None:
        with knowledge_transaction(pipeline, run_id=run_id, stage="a", on_stamped=hold) as cs:
            insert_failed_retrieval(cs.connection, run_id, cs.id)
        return cs.seq

    def writer_b() -> int | None:
        with knowledge_transaction(pipeline, run_id=run_id, stage="b") as cs:
            b_pid.append(backend_pid(cs.connection))
            insert_failed_retrieval(cs.connection, run_id, cs.id)
        return cs.seq

    a = Worker(writer_a).start()
    assert stamped.wait(20)
    with pipeline.connect() as reader:
        assert knowledge_point(reader) == 0  # A's stamp is not committed yet
    b = Worker(writer_b).start()
    while not b_pid:
        time.sleep(0.01)
    wait_until_waiting_on_lock(engine, b_pid[0])
    assert not b.done
    release.set()
    assert a.join() == 1
    assert b.join() == 2
    assert scalar(pipeline, "SELECT last_seq FROM knowledge_clock") == 2


def test_know_2_rollback_leaves_no_gap(pipeline: Engine, engine: Engine, run_id: int) -> None:
    stamped, release = threading.Event(), threading.Event()
    b_pid: list[int] = []

    def hold_then_fail(_: Connection) -> None:
        stamped.set()
        assert release.wait(20)
        raise RuntimeError("writer A gives up after stamping")

    def writer_a() -> None:
        with knowledge_transaction(
            pipeline, run_id=run_id, stage="a", on_stamped=hold_then_fail
        ) as cs:
            insert_failed_retrieval(cs.connection, run_id, cs.id)

    def writer_b() -> int | None:
        with knowledge_transaction(pipeline, run_id=run_id, stage="b") as cs:
            b_pid.append(backend_pid(cs.connection))
        return cs.seq

    a = Worker(writer_a).start()
    assert stamped.wait(20)
    b = Worker(writer_b).start()
    while not b_pid:
        time.sleep(0.01)
    wait_until_waiting_on_lock(engine, b_pid[0])
    release.set()
    a.join()
    assert isinstance(a.error, RuntimeError)
    assert b.join() == 1
    assert scalar(pipeline, "SELECT last_seq FROM knowledge_clock") == 1
    assert scalar(pipeline, "SELECT count(*) FROM retrieval") == 0


VISIBLE_RETRIEVALS = (
    "SELECT count(*) FROM retrieval r JOIN change_set c ON c.id = r.created_change_set_id "
    "WHERE c.seq <= :n"
)


def test_know_3_reader_at_n_never_sees_later_or_partial_change_sets(
    pipeline: Engine, run_id: int
) -> None:
    with knowledge_transaction(pipeline, run_id=run_id, stage="first") as cs:
        insert_failed_retrieval(cs.connection, run_id, cs.id)
    with pipeline.connect() as reader:
        n = knowledge_point(reader)
        reader.rollback()
        assert n == 1
        seen_while_open: list[int] = []

        def peek(_: Connection) -> None:
            # Writer has stamped N+1 but not committed: none of its rows is visible.
            seen_while_open.append(
                reader.execute(text(VISIBLE_RETRIEVALS), {"n": n + 1}).scalar_one()
            )
            reader.rollback()

        with knowledge_transaction(pipeline, run_id=run_id, stage="second", on_stamped=peek) as cs:
            for _ in range(3):
                insert_failed_retrieval(cs.connection, run_id, cs.id)

        assert seen_while_open == [1]
        assert reader.execute(text(VISIBLE_RETRIEVALS), {"n": n}).scalar_one() == 1
        all_of_second = reader.execute(
            text(
                "SELECT count(*) FROM retrieval r JOIN change_set c "
                "ON c.id = r.created_change_set_id WHERE c.seq = :n"
            ),
            {"n": n + 1},
        ).scalar_one()
        assert all_of_second == 3


def test_know_4a_knowledge_row_needs_a_change_set(pipeline: Engine, run_id: int) -> None:
    with pytest.raises(IntegrityError, match="created_change_set_id"), pipeline.begin() as c:
        c.execute(
            text(
                "INSERT INTO retrieval (source, resource_kind, url, fetched_at, http_status, "
                "error, run_id) VALUES ('fred', 'fred_series', 'u', now(), 503, 'x', :run)"
            ),
            {"run": run_id},
        )


def test_know_4b_committed_change_set_is_closed_to_new_rows(pipeline: Engine, run_id: int) -> None:
    with knowledge_transaction(pipeline, run_id=run_id, stage="s") as cs:
        pass
    with pytest.raises(IntegrityError, match="open change set"), pipeline.begin() as c:
        insert_failed_retrieval(c, run_id, cs.id)


def test_know_4c_another_transactions_change_set_is_refused(pipeline: Engine, run_id: int) -> None:
    opened, release = threading.Event(), threading.Event()
    holder_id: list[int] = []

    def holder() -> None:
        with knowledge_transaction(pipeline, run_id=run_id, stage="holder") as cs:
            holder_id.append(cs.id)
            opened.set()
            assert release.wait(20)

    worker = Worker(holder).start()
    assert opened.wait(20)
    try:
        with pytest.raises(IntegrityError, match="open change set"), pipeline.begin() as c:
            insert_failed_retrieval(c, run_id, holder_id[0])
    finally:
        release.set()
        worker.join()
    assert worker.error is None


def test_know_5_no_rows_after_stamping_and_no_second_stamp(pipeline: Engine, run_id: int) -> None:
    def write_after_stamp(connection: Connection) -> None:
        change_set = connection.execute(
            text("SELECT max(id) FROM change_set WHERE seq IS NOT NULL")
        ).scalar_one()
        insert_failed_retrieval(connection, run_id, change_set)

    with (
        pytest.raises(IntegrityError, match="open change set"),
        knowledge_transaction(pipeline, run_id=run_id, stage="s", on_stamped=write_after_stamp),
    ):
        pass

    def stamp_again(connection: Connection) -> None:
        connection.execute(text("UPDATE change_set SET seq = seq + 100 WHERE seq IS NOT NULL"))

    with (
        pytest.raises(IntegrityError, match="stamped once"),
        knowledge_transaction(pipeline, run_id=run_id, stage="s", on_stamped=stamp_again),
    ):
        pass
    assert scalar(pipeline, "SELECT last_seq FROM knowledge_clock") == 0


def test_know_6_second_change_set_before_stamping_is_refused(pipeline: Engine, run_id: int) -> None:
    with (
        pytest.raises(IntegrityError, match="uq_change_set_writer_cluster_id_writer_xid"),
        knowledge_transaction(pipeline, run_id=run_id, stage="s") as cs,
    ):
        cs.connection.execute(
            text("INSERT INTO change_set (run_id, stage) VALUES (:run, 'again')"),
            {"run": run_id},
        )


def test_know_6b_change_set_cannot_be_inserted_pre_stamped_or_for_another_writer(
    pipeline: Engine, run_id: int
) -> None:
    for column, value in (("seq", "1"), ("committed_at", "now()"), ("writer_xid", "'1'::xid8")):
        with pytest.raises(IntegrityError, match="change set"), pipeline.begin() as c:
            c.execute(
                text(
                    f"INSERT INTO change_set (run_id, stage, {column}) VALUES (:run, 's', {value})"
                ),
                {"run": run_id},
            )


def test_know_7_order_follows_commit_not_identity(pipeline: Engine, run_id: int) -> None:
    a_open, a_release = threading.Event(), threading.Event()

    def writer_a() -> ChangeSet:
        with knowledge_transaction(pipeline, run_id=run_id, stage="a") as cs:
            a_open.set()
            assert a_release.wait(20)
        return cs

    a = Worker(writer_a).start()
    assert a_open.wait(20)
    with knowledge_transaction(pipeline, run_id=run_id, stage="b") as b:
        pass
    a_release.set()
    first = a.join()
    assert isinstance(first, ChangeSet)
    assert first.id < b.id  # A got the lower identity value
    assert b.seq == 1  # but B committed first
    assert first.seq == 2
    with pipeline.connect() as connection:
        order = connection.execute(text("SELECT stage FROM change_set ORDER BY seq")).scalars()
        assert list(order) == ["b", "a"]


def test_know_8a_repeatable_read_writer_is_refused_before_writing(
    migrated_database: str, pipeline: Engine, run_id: int
) -> None:
    repeatable = role_engine(migrated_database, PIPELINE, isolation_level="REPEATABLE READ")
    try:
        with (
            pytest.raises(IsolationLevelError),
            knowledge_transaction(repeatable, run_id=run_id, stage="s"),
        ):
            pass
    finally:
        repeatable.dispose()
    assert scalar(pipeline, "SELECT count(*) FROM change_set") == 0


def test_know_8b_bypassing_the_guard_gives_a_serialization_failure(
    migrated_database: str, engine: Engine
) -> None:
    """A REPEATABLE READ writer whose snapshot predates a committed stamp fails (E15)."""
    stamped, release = threading.Event(), threading.Event()
    bump = "UPDATE knowledge_clock SET last_seq = last_seq + 1 WHERE id = 1"
    repeatable = create_engine(migrated_database, isolation_level="REPEATABLE READ")
    b_pid: list[int] = []

    with engine.begin() as connection:
        run = insert_run(connection)

    def writer_a() -> None:
        # A complete stamp: since the clock refuses to advance without a change set.
        with engine.connect() as connection:
            change_set = connection.execute(
                text("INSERT INTO change_set (run_id, stage) VALUES (:r, 'a') RETURNING id"),
                {"r": run},
            ).scalar_one()
            stamp_raw(connection, change_set)
            stamped.set()
            assert release.wait(20)
            connection.commit()

    def writer_b() -> None:
        with repeatable.connect() as connection:
            b_pid.append(backend_pid(connection))
            connection.execute(text("SELECT 1"))  # takes the transaction snapshot
            connection.execute(text(bump))

    a = Worker(writer_a).start()
    assert stamped.wait(20)
    b = Worker(writer_b).start()
    while not b_pid:
        time.sleep(0.01)
    wait_until_waiting_on_lock(engine, b_pid[0])
    release.set()
    a.join()
    b.join()
    repeatable.dispose()
    assert isinstance(b.error, OperationalError)
    assert "could not serialize access due to concurrent update" in str(b.error)


def test_know_9_commit_without_a_stamp_is_refused(pipeline: Engine, run_id: int) -> None:
    with pytest.raises(IntegrityError, match="not stamped"), pipeline.begin() as c:
        c.execute(
            text("INSERT INTO change_set (run_id, stage) VALUES (:run, 'unstamped')"),
            {"run": run_id},
        )
    assert scalar(pipeline, "SELECT count(*) FROM change_set") == 0


def test_know_10_as_known_reads_at_every_boundary(pipeline: Engine, run_id: int) -> None:
    """0002 part of T-KNOW-10. The fact timeline of ADR 10.3 needs 0003 (T-HIST)."""
    ids: list[int] = []
    for stage in ("one", "two", "three"):
        with knowledge_transaction(pipeline, run_id=run_id, stage=stage) as cs:
            ids.append(insert_failed_retrieval(cs.connection, run_id, cs.id))
    query = text(
        "SELECT r.id FROM retrieval r JOIN change_set c ON c.id = r.created_change_set_id "
        "WHERE c.seq <= :n ORDER BY r.id"
    )
    with pipeline.connect() as connection:
        for n, expected in enumerate([[], ids[:1], ids[:2], ids]):
            assert list(connection.execute(query, {"n": n}).scalars()) == expected


def test_know_11_old_arm_partial_index_allows_second_change_set_after_stamp(
    engine: Engine,
) -> None:
    """Revision 5 schema, recreated in a scratch schema: the defect (E24)."""
    with engine.begin() as connection:
        connection.execute(text("CREATE SCHEMA rev5"))
        connection.execute(
            text(
                "CREATE TABLE rev5.change_set (id bigint GENERATED ALWAYS AS IDENTITY, "
                "writer_xid xid8 NOT NULL DEFAULT pg_current_xact_id(), seq bigint UNIQUE)"
            )
        )
        connection.execute(
            text("CREATE UNIQUE INDEX ON rev5.change_set (writer_xid) WHERE seq IS NULL")
        )
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO rev5.change_set DEFAULT VALUES"))
        connection.execute(text("UPDATE rev5.change_set SET seq = 1"))
        connection.execute(text("INSERT INTO rev5.change_set DEFAULT VALUES"))
        assert connection.execute(text("SELECT count(*) FROM rev5.change_set")).scalar_one() == 2


def test_know_11_fixed_arm_refuses_second_change_set_after_stamp(
    pipeline: Engine, run_id: int
) -> None:
    def open_another(connection: Connection) -> None:
        connection.execute(
            text("INSERT INTO change_set (run_id, stage) VALUES (:run, 'second')"),
            {"run": run_id},
        )

    with (
        pytest.raises(IntegrityError, match="uq_change_set_writer_cluster_id_writer_xid"),
        knowledge_transaction(pipeline, run_id=run_id, stage="first", on_stamped=open_another),
    ):
        pass
    assert scalar(pipeline, "SELECT count(*) FROM change_set") == 0
    assert scalar(pipeline, "SELECT last_seq FROM knowledge_clock") == 0


def test_know_12a_savepoint_rollback_does_not_block_a_new_change_set(
    pipeline: Engine, run_id: int
) -> None:
    with pipeline.connect() as connection:
        connection.execute(text("BEGIN"))
        connection.execute(text("SAVEPOINT s"))
        connection.execute(
            text("INSERT INTO change_set (run_id, stage) VALUES (:run, 'x')"), {"run": run_id}
        )
        connection.execute(text("ROLLBACK TO SAVEPOINT s"))
        connection.execute(
            text("INSERT INTO change_set (run_id, stage) VALUES (:run, 'y')"), {"run": run_id}
        )
        count = connection.execute(text("SELECT count(*) FROM change_set")).scalar_one()
        connection.execute(text("ROLLBACK"))
    assert count == 1


def test_know_12b_restored_rows_from_another_cluster_do_not_collide(
    engine: Engine, pipeline: Engine, run_id: int
) -> None:
    """Simulates restored rows: same transaction id, another cluster's identifier.

    Triggers are disabled for the simulated restore, as pg_restore loads data before it
    creates triggers. A real dump and restore is verified outside the suite.
    """
    with engine.begin() as connection:
        xid = connection.execute(text("SELECT pg_current_xact_id()")).scalar_one()
        cluster = connection.execute(text("SELECT knowledge_cluster_id()")).scalar_one()
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(
            text(
                "INSERT INTO change_set (run_id, stage, writer_cluster_id, writer_xid, seq, "
                "committed_at) VALUES (:run, 'restored', :cluster, :xid, 1, now())"
            ),
            {"run": run_id, "cluster": cluster + 1, "xid": xid},
        )
        connection.execute(text("UPDATE knowledge_clock SET last_seq = 1"))
        connection.execute(text("SET LOCAL session_replication_role = origin"))
        # Same transaction id as the restored row, but this cluster: no conflict.
        connection.execute(
            text("INSERT INTO change_set (run_id, stage) VALUES (:run, 'live')"),
            {"run": run_id},
        )
        connection.execute(
            text(
                "UPDATE knowledge_clock SET last_seq = last_seq + 1, "
                "last_committed_at = clock_timestamp() WHERE id = 1"
            )
        )
        connection.execute(
            text(
                "UPDATE change_set SET seq = 2, committed_at = clock_timestamp() "
                "WHERE stage = 'live'"
            )
        )
    assert scalar(pipeline, "SELECT count(*) FROM change_set") == 2


def test_know_13_measure_clock_lock_hold(
    pipeline: Engine, run_id: int, record_property: Callable[[str, object], None]
) -> None:
    """Measurement, not pass/fail (0002 part). The 10-K extraction case needs 0003."""
    timings: list[float] = []

    def mark(_: Connection) -> None:
        timings.append(time.perf_counter())

    with knowledge_transaction(pipeline, run_id=run_id, stage="m", on_stamped=mark) as cs:
        for _ in range(1500):
            insert_failed_retrieval(cs.connection, run_id, cs.id)
    held_ms = (time.perf_counter() - timings[0]) * 1000
    record_property("clock_lock_hold_ms_after_stamp", round(held_ms, 3))
    assert held_ms >= 0


def test_know_14_static_allowlist_never_contains_cross_transaction_triggers() -> None:
    assert set(IMMEDIATE_ALLOWLIST) <= {"calculation_inputs_complete"}
    assert not set(IMMEDIATE_ALLOWLIST) & CROSS_TRANSACTION_TRIGGERS
    source = Path(knowledge.__file__).read_text(encoding="utf-8")
    for name in CROSS_TRANSACTION_TRIGGERS:
        assert source.count(name) == 1, f"{name} must appear only in its declaration"
    tree = ast.parse(source)
    set_constraints = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and "SET CONSTRAINTS" in node.value.upper()
    ]
    assert len(set_constraints) == 1, "only the allowlist may be made IMMEDIATE"


@pytest.fixture
def ordering_probe(engine: Engine) -> None:
    """A test-only deferred constraint trigger that records whether its change set was
    already stamped when it fired."""
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE probe_fired (change_set_id bigint, seq_when_fired bigint, "
                "fired_after_lock boolean)"
            )
        )
        connection.execute(
            text(
                "CREATE FUNCTION probe_record() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                "INSERT INTO probe_fired SELECT NEW.created_change_set_id, c.seq, "
                "c.seq IS NOT NULL FROM change_set c WHERE c.id = NEW.created_change_set_id; "
                "RETURN NULL; END $$"
            )
        )
        connection.execute(
            text(
                "CREATE CONSTRAINT TRIGGER probe_cross_transaction AFTER INSERT ON retrieval "
                "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION probe_record()"
            )
        )
        connection.execute(text(f"GRANT SELECT, INSERT ON probe_fired TO {PIPELINE}"))


@pytest.mark.usefixtures("ordering_probe")
def test_know_14_dynamic_deferred_checks_fire_after_the_clock_lock(
    pipeline: Engine, run_id: int
) -> None:
    # Fixed arm: the real protocol leaves deferred triggers to COMMIT, after stamping.
    with knowledge_transaction(pipeline, run_id=run_id, stage="fixed") as cs:
        insert_failed_retrieval(cs.connection, run_id, cs.id)
    # Old-ordering arm: forcing the trigger IMMEDIATE before stamping (revision 5 step 4).
    with knowledge_transaction(pipeline, run_id=run_id, stage="old") as cs:
        insert_failed_retrieval(cs.connection, run_id, cs.id)
        cs.connection.execute(text("SET CONSTRAINTS probe_cross_transaction IMMEDIATE"))
    with pipeline.connect() as connection:
        fired = connection.execute(
            text(
                "SELECT c.stage, p.fired_after_lock FROM probe_fired p "
                "JOIN change_set c ON c.id = p.change_set_id ORDER BY c.seq"
            )
        ).all()
    assert [tuple(row) for row in fired] == [("fixed", True), ("old", False)]


def test_know_15_clock_cannot_advance_without_a_change_set(pipeline: Engine) -> None:
    """Revision 8: a clock advance must be matched by a change set stamped with it."""
    with pytest.raises(IntegrityError, match="knowledge clock"), pipeline.begin() as c:
        c.execute(text("UPDATE knowledge_clock SET last_seq = last_seq + 1 WHERE id = 1"))
    assert scalar(pipeline, "SELECT last_seq FROM knowledge_clock") == 0


def test_raise_errors_map_to_integrity_errors(pipeline: Engine, run_id: int) -> None:
    """Guard triggers raise SQLSTATE class 23, so callers can catch IntegrityError."""
    with pytest.raises(DBAPIError) as caught, pipeline.begin() as c:
        c.execute(
            text("INSERT INTO change_set (run_id, stage) VALUES (:run, 'unstamped')"),
            {"run": run_id},
        )
    assert isinstance(caught.value, IntegrityError)
