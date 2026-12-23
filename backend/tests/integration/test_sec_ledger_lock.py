"""The ledger's PostgreSQL lock serialises writers that ``flock`` cannot.

``flock`` on a directory mounted from the Mac into a Docker Desktop container is not seen
across that boundary (measured 2026-12-21). These processes stand in for the two sides: each
has its ``flock`` turned off, and only the PostgreSQL advisory lock keeps them apart.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import create_engine, make_url

from tests.conftest import ADMIN_URL_ENV, BACKEND_DIR
from weekly_intel.collect.campaign import LOCK_WAIT, Exclusive, LedgerRefusalError, SecLedger
from weekly_intel.collect.sec import SecLock
from weekly_intel.spike_a.real_sec import LEDGER_LOCK_NAME

pytestmark = pytest.mark.db


@contextmanager
def ledger_lock(url: str) -> Generator[Exclusive]:
    """The real backend's ledger lock on ``url``, its engine disposed afterwards."""
    engine = create_engine(url)
    try:
        yield lambda: SecLock(engine, name=LEDGER_LOCK_NAME, wait_seconds=LOCK_WAIT)
    finally:
        engine.dispose()


WORKER = textwrap.dedent(
    """
    import os, sys, time
    sys.path.insert(0, {src!r})
    from pathlib import Path
    from weekly_intel.collect import campaign
    from weekly_intel.collect.campaign import LedgerRefusalError, Reservation, SecLedger
    from weekly_intel.spike_a.real_sec import RealSec

    def unshared(directory):  # as flock behaves across the Mac and a Docker VM
        return os.open(directory / "ledger.lock", os.O_RDWR)

    campaign._lock = unshared
    path = Path({path!r})
    ledger = SecLedger(path, exclusive=RealSec(os.environ["LEDGER_URL"], path).ledger_exclusive())
    got = []
    while True:
        try:
            r = ledger.reserve(campaign="test-campaign", run="primary", holder="w{n}",
                               source="p", host="h", path="/")
        except LedgerRefusalError as exc:
            assert exc.reason == "campaign_budget", exc
            break
        if isinstance(r, Reservation):
            ledger.answered(r, status=200)
            got.append(r.n)
        else:
            time.sleep(min(r, 0.01))
    print(",".join(map(str, got)))
    """
)


def test_writers_without_a_shared_flock_are_kept_apart_by_postgresql(
    tmp_path: Path, migrated_database: str
) -> None:
    limit = 16
    with ledger_lock(migrated_database) as exclusive:
        found = SecLedger.create(tmp_path, ledger_id="it-ledger", exclusive=exclusive)
        found.join(
            campaign="test-campaign",
            run="primary",
            role="primary",
            mode="mock",
            anchor="a" * 64,
            plan_hash="b" * 64,
            grant=None,
            limit=limit,
        )
    workers = [
        subprocess.Popen(  # noqa: S603 - this interpreter with a test script
            [
                sys.executable,
                "-I",
                "-c",
                WORKER.format(src=str(BACKEND_DIR / "src"), path=str(tmp_path), n=n),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, "LEDGER_URL": migrated_database},
        )
        for n in range(4)
    ]
    results = [w.communicate(timeout=120) for w in workers]
    assert all(w.returncode == 0 for w in workers), [err[-1500:] for _, err in results]
    numbers = sorted(int(n) for out, _ in results for n in filter(None, out.strip().split(",")))
    assert numbers == list(range(1, limit + 1))
    state = SecLedger(tmp_path).state  # the chain is whole: every event verified again
    assert state.campaigns["test-campaign"].attempts == limit
    assert state.unanswered == {}


def test_a_ledger_is_bound_to_the_database_whose_lock_serialises_it(
    tmp_path: Path, migrated_database: str
) -> None:
    """Advisory locks of two databases do not exclude each other. A host on one database and
    a container on another would both write: the ledger must refuse the second."""
    from weekly_intel.collect.campaign import LedgerRefusalError

    other_database = os.environ[ADMIN_URL_ENV]  # the same server, database "postgres"
    with ledger_lock(migrated_database) as here, ledger_lock(other_database) as elsewhere:
        SecLedger.create(tmp_path, ledger_id="it-ledger", exclusive=here)
        SecLedger(tmp_path, exclusive=here).revoke("same-database-0001")
        before = (tmp_path / "ledger.jsonl").read_bytes()
        with pytest.raises(LedgerRefusalError, match="ledger_lock_scope"):
            SecLedger(tmp_path, exclusive=elsewhere)
        assert (tmp_path / "ledger.jsonl").read_bytes() == before


def test_a_real_run_is_held_in_postgresql_against_other_machines(
    tmp_path: Path, migrated_database: str
) -> None:
    from weekly_intel.spike_a.journal import RunLockedError
    from weekly_intel.spike_a.real_sec import RealSec

    here, there = RealSec(migrated_database, tmp_path), RealSec(migrated_database, tmp_path)
    try:
        with here.run_exclusive("one"):
            with pytest.raises(RunLockedError, match="in use"), there.run_exclusive("one"):
                pass
            with there.run_exclusive("two"):  # another run is not held
                pass
        with there.run_exclusive("one"):  # released at the end
            pass
    finally:
        for real in (here, there):
            real._engine.dispose() if real._engine else None  # pyright: ignore[reportPrivateUsage]


def test_the_ledger_lock_measures_this_clock_against_the_servers(
    tmp_path: Path, migrated_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time
    from types import SimpleNamespace

    from weekly_intel.collect import sec as sec_module
    from weekly_intel.collect.campaign import LedgerRefusalError

    with ledger_lock(migrated_database) as exclusive:
        engine = create_engine(migrated_database)
        try:
            with SecLock(engine, name=LEDGER_LOCK_NAME, wait_seconds=LOCK_WAIT) as lock:
                assert lock.clock_offset is not None
                assert abs(lock.clock_offset) < 0.5  # this machine and the server agree
        finally:
            engine.dispose()
        SecLedger.create(tmp_path, ledger_id="it-ledger", exclusive=exclusive)
        ahead = SimpleNamespace(time=lambda: time.time() + 5, monotonic=time.monotonic,
                                sleep=time.sleep)  # fmt: skip
        monkeypatch.setattr(sec_module, "time", ahead)
        with pytest.raises(LedgerRefusalError, match="clock_disagrees"):
            SecLedger(tmp_path, exclusive=exclusive)


@pytest.mark.parametrize("ran_on", ["host", "container"])
def test_a_real_report_in_another_database_refuses_and_changes_nothing(
    tmp_path: Path, migrated_database: str, monkeypatch: pytest.MonkeyPatch, ran_on: str
) -> None:
    """One side runs and holds its run lock in one database; a report on the other side,
    pointed at another database, would hold a lock that excludes nothing. It must refuse
    before the journal is recovered, and leave every file as it was."""
    from tests.spike_a_helpers import (
        REAL_IDENTITY,
        OfflineReal,
        authorization,
        host,
        sec,
        snapshot_of,
    )
    from weekly_intel.spike_a.journal import Journal
    from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF
    from weekly_intel.spike_a.real_sec import RealSec
    from weekly_intel.spike_a.runner import describe_primary, report_run, start_run
    from weekly_intel.spike_a.scope import SPIKE_A

    class Locked(OfflineReal):
        """The offline backend, with the real PostgreSQL ledger and run locks of ``url``."""

        def __init__(self, ledger: Path, url: str) -> None:
            super().__init__(sec(), ledger)
            self._database_url = url

        ledger_exclusive = RealSec.ledger_exclusive
        run_exclusive = RealSec.run_exclusive

    other_database = os.environ[ADMIN_URL_ENV]  # the same server, database "postgres"
    ran_in, reported_in = (
        (migrated_database, other_database)
        if ran_on == "host"
        else (other_database, migrated_database)
    )
    directory = tmp_path / "sec"
    runner, reporter = Locked(directory, ran_in), Locked(directory, reported_in)
    try:
        created = SecLedger.create(
            directory, ledger_id="it-ledger", exclusive=runner.ledger_exclusive()
        )
        database = make_url(ran_in).database
        assert created.state.lock_scope.startswith(f"{database}@")  # the database and cluster
        nvidia = replace(SPIKE_A, companies=(SPIKE_A.company("NVDA"),))
        plan = describe_primary(runner, created, "test-campaign-01", CORPUS_AS_OF, nvidia)
        (tmp_path / "files").mkdir()
        (tmp_path / "root").mkdir(mode=0o700)
        view = start_run(
            tmp_path / "root",
            runner,
            scope=nvidia,
            identity=REAL_IDENTITY,
            run_id="one",
            campaign="test-campaign-01",
            authorization=authorization(tmp_path / "files", plan),
            host=host(),
        )
        assert view.state == "completed"
        run_dir = tmp_path / "root" / "runs" / "one"
        with (run_dir / "journal.jsonl").open("ab") as handle:
            handle.write(b'{"seq": 99, "event": "sta')  # the other side's append, in progress
        before = snapshot_of(tmp_path)
        with monkeypatch.context() as patched:

            def refuse(*args: object, **kwargs: object) -> None:
                raise AssertionError("journal recovery began")

            patched.setattr(Journal, "recover", refuse)  # read through the class: a plain function
            with pytest.raises(LedgerRefusalError, match="ledger_lock_scope"):
                report_run(run_dir, sec=reporter)
        assert snapshot_of(tmp_path) == before
        assert report_run(run_dir, sec=runner).is_dir()  # in the run's own database
        assert list(run_dir.glob("journal.torn-*"))
    finally:
        for real in (runner, reporter):
            real._engine.dispose() if real._engine else None  # pyright: ignore[reportPrivateUsage]


def test_a_report_whose_run_lock_dies_writes_nothing_and_frees_the_run(
    tmp_path: Path, migrated_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PostgreSQL releases a session lock when its connection dies: another machine can then
    take the run while this process still believes it holds it. The journal must check the
    lock with the server before it writes, and refuse."""
    from sqlalchemy import text

    from tests.spike_a_helpers import (
        REAL_IDENTITY,
        OfflineReal,
        authorization,
        host,
        sec,
        snapshot_of,
    )
    from weekly_intel.spike_a import runner as runner_module
    from weekly_intel.spike_a.journal import RunNotHeldError
    from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF
    from weekly_intel.spike_a.real_sec import RealSec
    from weekly_intel.spike_a.runner import describe_primary, report_run, start_run
    from weekly_intel.spike_a.scope import SPIKE_A

    class Locked(OfflineReal):
        """The offline backend, with the real PostgreSQL ledger and run locks of ``url``."""

        def __init__(self, ledger: Path, url: str) -> None:
            super().__init__(sec(), ledger)
            self._database_url = url
            self.held: SecLock | None = None

        ledger_exclusive = RealSec.ledger_exclusive

        @contextmanager
        def run_exclusive(self, name: str) -> Generator[object]:
            with RealSec.run_exclusive(self, name) as held:
                self.held = held if isinstance(held, SecLock) else None
                yield held

    directory = tmp_path / "sec"
    here, there = Locked(directory, migrated_database), Locked(directory, migrated_database)
    admin = create_engine(migrated_database, isolation_level="AUTOCOMMIT")
    try:
        created = SecLedger.create(
            directory, ledger_id="it-ledger", exclusive=here.ledger_exclusive()
        )
        nvidia = replace(SPIKE_A, companies=(SPIKE_A.company("NVDA"),))
        plan = describe_primary(here, created, "test-campaign-01", CORPUS_AS_OF, nvidia)
        (tmp_path / "files").mkdir()
        (tmp_path / "root").mkdir(mode=0o700)
        view = start_run(
            tmp_path / "root",
            here,
            scope=nvidia,
            identity=REAL_IDENTITY,
            run_id="one",
            campaign="test-campaign-01",
            authorization=authorization(tmp_path / "files", plan),
            host=host(),
        )
        assert view.state == "completed"
        run_dir = tmp_path / "root" / "runs" / "one"
        with (run_dir / "journal.jsonl").open("ab") as handle:
            handle.write(b'{"seq": 99, "event": "sta')  # to be set aside by a recovery
        before = snapshot_of(tmp_path)
        checked = runner_module._check_run_ledger  # pyright: ignore[reportPrivateUsage]
        taken_elsewhere: list[str] = []

        def then_the_connection_dies(run: Path, sec_: object, host_: object) -> None:
            checked(run, sec_, host_)  # pyright: ignore[reportArgumentType]
            assert here.held is not None
            with admin.connect() as connection:
                connection.execute(
                    text("SELECT pg_terminate_backend(:pid)"), {"pid": here.held.backend_pid}
                )
            with there.run_exclusive("one"):  # the server released it: another side takes it
                taken_elsewhere.append("one")

        monkeypatch.setattr(runner_module, "_check_run_ledger", then_the_connection_dies)
        with pytest.raises(RunNotHeldError):
            report_run(run_dir, sec=here)
        assert taken_elsewhere == ["one"]
        assert snapshot_of(tmp_path) == before  # no torn line set aside, no output written
    finally:
        admin.dispose()
        for real in (here, there):
            real._engine.dispose() if real._engine else None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    "dies", ["after_the_read", "between_the_head_and_the_log", "after_the_write", "during_a_repair"]
)
def test_a_ledger_writer_whose_lock_dies_mid_operation_never_acts_on_it(
    tmp_path: Path, migrated_database: str, monkeypatch: pytest.MonkeyPatch, dies: str
) -> None:
    """The ledger's PostgreSQL lock lives on one connection for one operation. If the server
    ends that connection mid-operation, another machine (no shared ``flock``) takes the lock
    and writes. The first writer must then neither write nor act on what it wrote, and the
    other machine's events must survive."""
    from sqlalchemy import text

    from weekly_intel import chained_log
    from weekly_intel.chained_log import Event
    from weekly_intel.collect import campaign
    from weekly_intel.collect.campaign import HEAD, LOG, Reservation

    def unshared(directory: Path) -> int:  # as flock behaves across the Mac and a Docker VM
        return os.open(directory / campaign.LOCK, os.O_RDWR | os.O_CREAT, 0o600)

    monkeypatch.setattr(campaign, "_lock", unshared)
    admin = create_engine(migrated_database, isolation_level="AUTOCOMMIT")
    with ledger_lock(migrated_database) as exclusive, admin.connect() as killer:
        taken: list[SecLock] = []

        def recorded() -> SecLock:
            lock = exclusive()
            assert isinstance(lock, SecLock)
            taken.append(lock)
            return lock

        SecLedger.create(tmp_path, ledger_id="it-ledger", exclusive=exclusive).join(
            campaign="test-campaign", run="primary", role="primary", mode="mock",
            anchor="a" * 64, plan_hash="b" * 64, grant=None, limit=16,
        )  # fmt: skip
        here = SecLedger(tmp_path, exclusive=recorded)
        there = SecLedger(tmp_path, exclusive=exclusive)
        if dies == "during_a_repair":
            with (tmp_path / LOG).open("ab") as handle:
                handle.write(b'{"seq": 3, "event": "atte')  # a crash during an append
        fired: list[str] = []

        def elsewhere() -> None:  # the server ends this connection; the other side writes
            if fired:
                return
            fired.append(dies)
            pid = {"pid": taken[-1].backend_pid}
            killer.execute(text("SELECT pg_terminate_backend(:pid)"), pid)
            there.revoke("authorization-revoked-elsewhere")

        if dies == "after_the_read":
            read = SecLedger._refresh  # pyright: ignore[reportPrivateUsage]

            def refresh_then_die(self: SecLedger, scope: str | None = None) -> None:
                read(self, scope)
                if self is here:
                    elsewhere()

            monkeypatch.setattr(SecLedger, "_refresh", refresh_then_die)
        elif dies == "between_the_head_and_the_log":
            write_head = chained_log.write_head

            def head_then_die(head: Path, event: Event, mode: int = 0o644) -> None:
                write_head(head, event, mode)
                if head.name == HEAD:
                    elsewhere()  # the other side finds the attempt in the head: it counts

            monkeypatch.setattr(chained_log, "write_head", head_then_die)
        elif dies == "after_the_write":
            append = campaign.append

            def append_then_die(
                log: Path, head: Path, event: Event, mode: int, held: Callable[[], None]
            ) -> None:
                append(log, head, event, mode, held)  # head and log both written
                if head.name == HEAD and taken and taken[-1].backend_pid:
                    elsewhere()

            monkeypatch.setattr(campaign, "append", append_then_die)
        else:
            write_synced = chained_log.write_synced

            def set_aside_then_die(path: Path, data: bytes, flags: int, mode: int = 0o644) -> None:
                if path.name.startswith("ledger.torn-"):
                    elsewhere()  # the other side repairs the same tail, then writes on
                write_synced(path, data, flags, mode)

            monkeypatch.setattr(chained_log, "write_synced", set_aside_then_die)

        acted: list[object] = []
        with pytest.raises(LedgerRefusalError, match="ledger_lock_lost"):
            acted.append(
                here.reserve(campaign="test-campaign", run="primary", holder="here",
                             source="p", host="h", path="/")
            )  # fmt: skip
        assert fired == [dies]
        assert not any(isinstance(a, Reservation) for a in acted)  # nothing to send
        monkeypatch.undo()
        state = SecLedger(tmp_path).state  # every byte verified again: the chain is whole
        assert "authorization-revoked-elsewhere" in state.revoked  # the other side's write
        assert len(state.torn_files) == (dies == "during_a_repair")  # set aside once
        attempts = state.campaigns["test-campaign"].attempts  # written to the head: counted
        assert attempts == (dies in ("between_the_head_and_the_log", "after_the_write"))
    admin.dispose()


@pytest.mark.parametrize("machines", ["one", "two"])
def test_the_remaining_lock_window_is_closed_by_flock_on_one_machine_and_detected_on_two(
    tmp_path: Path, migrated_database: str, monkeypatch: pytest.MonkeyPatch, machines: str
) -> None:
    """The documented limit (L-3): after the last lock check before an event's head, the
    server may end the writer's connection, and another writer may take the lock before the
    head is written. An advisory lock cannot stop that write.

    On one machine (the supported, host-only scope) ``flock`` still excludes: the other
    writer waits, then finds the event in the head and rolls it forward. Across two
    machines nothing excludes: the stale head forks the ledger, which then refuses all
    traffic. Detected, never silent; this is why real execution is host-only."""
    import threading

    from sqlalchemy import text

    from weekly_intel import chained_log
    from weekly_intel.chained_log import Event
    from weekly_intel.collect import campaign
    from weekly_intel.collect.campaign import HEAD

    if machines == "two":

        def unshared(directory: Path) -> int:  # as flock behaves across the Mac and a VM
            return os.open(directory / campaign.LOCK, os.O_RDWR | os.O_CREAT, 0o600)

        monkeypatch.setattr(campaign, "_lock", unshared)
    admin = create_engine(migrated_database, isolation_level="AUTOCOMMIT")
    with ledger_lock(migrated_database) as exclusive, admin.connect() as killer:
        taken: list[SecLock] = []

        def recorded() -> SecLock:
            lock = exclusive()
            assert isinstance(lock, SecLock)
            taken.append(lock)
            return lock

        SecLedger.create(tmp_path, ledger_id="it-ledger", exclusive=exclusive)
        here = SecLedger(tmp_path, exclusive=recorded)
        there = SecLedger(tmp_path, exclusive=exclusive)
        other: list[object] = []

        def other_side() -> None:
            try:
                there.revoke("revoked-by-the-other-writer")
                other.append("written")
            except LedgerRefusalError as exc:
                other.append(exc.reason)

        write_head = chained_log.write_head
        fired: list[threading.Thread] = []
        waiting: list[bool] = []

        def window(head: Path, event: Event, mode: int = 0o644) -> None:
            if head.name == HEAD and not fired:  # checked held, head not yet written
                pid = {"pid": taken[-1].backend_pid}
                killer.execute(text("SELECT pg_terminate_backend(:pid)"), pid)
                worker = threading.Thread(target=other_side)
                fired.append(worker)
                worker.start()
                worker.join(timeout=2 if machines == "one" else 30)
                waiting.append(worker.is_alive())  # still blocked on flock?
            write_head(head, event, mode)

        monkeypatch.setattr(chained_log, "write_head", window)
        with pytest.raises(LedgerRefusalError, match="ledger_lock_lost"):
            here.revoke("revoked-by-the-writer-that-lost-the-lock")
        fired[0].join(timeout=30)
        monkeypatch.undo()
        if machines == "one":
            assert waiting == [True]  # flock held the other writer back during the window
            assert other == ["written"]  # then it wrote
            state = SecLedger(tmp_path).state  # whole
            assert state.revoked == {
                "revoked-by-the-writer-that-lost-the-lock",  # in the head: rolled forward
                "revoked-by-the-other-writer",
            }
        else:
            assert waiting == [False]
            assert other == ["written"]  # nothing made it wait
            with pytest.raises(LedgerRefusalError, match="ledger_corrupt"):
                SecLedger(tmp_path)  # forked: every request is refused until a person looks
    admin.dispose()
