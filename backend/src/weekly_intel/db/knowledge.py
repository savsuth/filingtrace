"""The only way to write knowledge: one change set per transaction, stamped in commit order.

ADR 0001 revision 8, section 2.3:

1. READ COMMITTED (a REPEATABLE READ writer fails on the clock update under concurrency).
2. Lock the run row FOR SHARE and require it to be running; then open the change set.
3. The caller writes rows that reference it.
4. Make only the intra-transaction allowlist IMMEDIATE.
5. Advance the knowledge clock and stamp the change set (this takes the clock row lock).
6. COMMIT: deferred cross-transaction checks fire here, under the clock lock, so they see
   every earlier knowledge commit.

Locks are always taken run row first, clock second, here and in the run-start
transaction (db/runs.py), so the two cannot deadlock each other.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import Connection, Engine, text

# Checks that read only this transaction's own rows and immutable rows. Only these may
# run before the clock lock.
IMMEDIATE_ALLOWLIST: tuple[str, ...] = ("calculation_inputs_complete",)

# Checks that read rows other transactions can change. They must stay deferred so they
# run after step 5.
CROSS_TRANSACTION_TRIGGERS = frozenset(
    {
        "calculation_input_eligible",
        "coverage_target_eligible",
        "restatement_dependents",
        "extraction_end_dependents",
        "calculation_end_dependents",
        "coverage_rejection_dependents",
        "metric_inputs_eligible",
    }
)

DEFAULT_LOCK_TIMEOUT = "30s"


class IsolationLevelError(RuntimeError):
    """A knowledge writer must run at READ COMMITTED."""


class RunNotRunningError(RuntimeError):
    """The run is missing or no longer running (for example abandoned by recovery)."""


@dataclass
class ChangeSet:
    connection: Connection
    id: int
    seq: int | None = None


def require_read_committed(connection: Connection) -> None:
    isolation = connection.execute(text("SHOW transaction_isolation")).scalar_one()
    if isolation != "read committed":
        raise IsolationLevelError(
            f"knowledge writers must use READ COMMITTED, not {isolation.upper()}"
        )


def require_running_run(connection: Connection, run_id: int) -> None:
    """Lock the run row FOR SHARE until COMMIT and require it to be running.

    A concurrent abandonment of this run waits for the lock; if the abandonment committed
    first, this read sees it and refuses.
    """
    status = connection.execute(
        text("SELECT status FROM run WHERE id = :run FOR SHARE"), {"run": run_id}
    ).scalar_one_or_none()
    if status is None:
        raise RunNotRunningError(f"run {run_id} does not exist")
    if status != "running":
        raise RunNotRunningError(f"run {run_id} is {status}, not running")


def open_change_set(connection: Connection, run_id: int, stage: str) -> int:
    return connection.execute(
        text("INSERT INTO change_set (run_id, stage) VALUES (:run, :stage) RETURNING id"),
        {"run": run_id, "stage": stage},
    ).scalar_one()


def stamp_change_set(
    connection: Connection, change_set_id: int, lock_timeout: str = DEFAULT_LOCK_TIMEOUT
) -> int:
    """Steps 4 and 5: allowlisted checks, then advance the clock and stamp."""
    if IMMEDIATE_ALLOWLIST:
        connection.execute(text("SET CONSTRAINTS " + ", ".join(IMMEDIATE_ALLOWLIST) + " IMMEDIATE"))
    connection.execute(text("SELECT set_config('lock_timeout', :t, true)"), {"t": lock_timeout})
    seq, committed_at = connection.execute(
        text(
            "UPDATE knowledge_clock SET last_seq = last_seq + 1, "
            "last_committed_at = clock_timestamp() WHERE id = 1 "
            "RETURNING last_seq, last_committed_at"
        )
    ).one()
    connection.execute(
        text("UPDATE change_set SET seq = :seq, committed_at = :at WHERE id = :id"),
        {"seq": seq, "at": committed_at, "id": change_set_id},
    )
    return int(seq)


@contextmanager
def knowledge_transaction(
    engine: Engine,
    *,
    run_id: int,
    stage: str,
    on_stamped: Callable[[Connection], None] | None = None,
    lock_timeout: str = DEFAULT_LOCK_TIMEOUT,
) -> Generator[ChangeSet, None, None]:
    """Open a change set for a running run, let the caller write, then stamp and commit.

    ``on_stamped`` runs after stamping and before COMMIT, while the clock row lock is
    held; tests use it to hold a transaction open at that point.
    """
    with engine.connect() as connection, connection.begin():
        require_read_committed(connection)
        require_running_run(connection, run_id)
        change_set = ChangeSet(connection=connection, id=open_change_set(connection, run_id, stage))
        yield change_set
        change_set.seq = stamp_change_set(connection, change_set.id, lock_timeout)
        if on_stamped is not None:
            on_stamped(connection)


def knowledge_point(connection: Connection) -> int:
    """The latest committed knowledge sequence number N (ADR 0001, 2.4)."""
    return connection.execute(
        text("SELECT last_seq FROM knowledge_clock WHERE id = 1")
    ).scalar_one()


def production_change_sets(connection: Connection, *, known_seq: int) -> list[int]:
    """Change sets a production briefing may cite at ``known_seq`` (ADR 0001, 3.3).

    Stub for M3: only change sets of production-eligible runs, in commit order.
    """
    return list(
        connection.execute(
            text(
                "SELECT c.id FROM change_set c JOIN run r ON r.id = c.run_id "
                "WHERE c.seq <= :n AND r.production_eligible ORDER BY c.seq"
            ),
            {"n": known_seq},
        ).scalars()
    )
