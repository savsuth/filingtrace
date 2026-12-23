"""A crash at any point while an unfinished last line is set aside, then a restart.

A separate process starts the recovery and is killed at the chosen point (``os._exit``: no
cleanup, no ``finally``). The next recovery must finish the job from whatever is on disk: the
unfinished bytes are never lost, every set-aside file is recorded exactly once, with its
true sha256, and a further restart changes nothing.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import textwrap
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.conftest import BACKEND_DIR
from weekly_intel.chained_log import Event, parse, split_tail
from weekly_intel.collect.campaign import LOG, SecLedger
from weekly_intel.spike_a.journal import JOURNAL, Journal, read_events

TORN = b'{"seq": 2, "event": "attempt", "da'  # what a crash during an append leaves
CRASHED = 70

POINTS = [
    "before_the_copy",
    "during_the_copy",
    "before_the_directory_sync",
    "before_the_cut",
    "before_the_head",  # after the cut: the event recording it is next
    "during_the_head",
    "after_the_head",  # the event is in the head, not yet in the log
    "during_the_log",
    "after_the_log",
]

SCRIPT = textwrap.dedent(
    """
    import os, sys
    sys.path.insert(0, {src!r})
    from datetime import UTC, datetime
    from pathlib import Path
    from weekly_intel import chained_log
    from weekly_intel.collect import campaign
    from weekly_intel.spike_a import journal

    point, kind, where = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    log = "journal.jsonl" if kind == "journal" else "ledger.jsonl"
    write = chained_log.write_synced

    def die():
        os._exit({crashed})

    def half(path, data, flags):
        descriptor = os.open(path, os.O_WRONLY | flags, 0o600)
        os.write(descriptor, data[: len(data) // 2])
        die()

    def written(path, data, flags, mode=0o644):
        step = ("copy" if ".torn-" in path.name else "head" if path.name.endswith(".new")
                else "log" if path.name == log else "other")
        if point == "before_the_copy" and step == "copy" or point == "before_the_head" and (
            step == "head") or point == "after_the_head" and step == "log":
            die()
        if point == f"during_the_{{step}}":
            half(path, data, flags)
        write(path, data, flags, mode)
        if point == "after_the_log" and step == "log":
            die()

    chained_log.write_synced = written
    if point == "before_the_directory_sync":
        chained_log.sync_directory = lambda directory: die()
    if point == "before_the_cut":
        os.ftruncate = lambda descriptor, length: die()
    if kind == "journal":
        journal.Journal.recover(where, lambda: datetime(2026, 12, 22, tzinfo=UTC))
    else:
        campaign.SecLedger(where)
    """
)


def now() -> datetime:
    return datetime(2026, 12, 22, tzinfo=UTC)


def torn_journal(tmp_path: Path) -> Path:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    Journal(run_dir, now).append("run_created", mode="mock")
    with (run_dir / JOURNAL).open("ab") as handle:
        handle.write(TORN)
    return run_dir


def torn_ledger(tmp_path: Path) -> Path:
    SecLedger.create(tmp_path, ledger_id="crash-ledger")
    with (tmp_path / LOG).open("ab") as handle:
        handle.write(TORN)
    return tmp_path


def restart(kind: str, where: Path) -> list[Event]:
    """Recover in this process, then return every event, verified."""
    if kind == "journal":
        Journal.recover(where, now)
        return list(read_events(where))
    SecLedger(where)
    return parse(split_tail((where / LOG).read_bytes())[0], what="ledger")


def crash(kind: str, where: Path, point: str) -> None:
    script = SCRIPT.format(src=str(BACKEND_DIR / "src"), crashed=CRASHED)
    done = subprocess.run(  # noqa: S603 - this interpreter with a test script
        [sys.executable, "-I", "-c", script, point, kind, str(where)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == CRASHED, done.stderr[-2000:]  # the crash happened where chosen


@pytest.mark.parametrize("kind", ["journal", "ledger"])
@pytest.mark.parametrize("point", POINTS)
def test_a_crash_while_setting_aside_a_line_loses_nothing_and_records_it_once(
    tmp_path: Path, kind: str, point: str
) -> None:
    where = torn_journal(tmp_path) if kind == "journal" else torn_ledger(tmp_path)
    log = where / (JOURNAL if kind == "journal" else LOG)
    crash(kind, where, point)

    events = restart(kind, where)
    assert split_tail(log.read_bytes())[1] == b""  # the log ends with a complete event
    recorded = [e.data for e in events if e.event == "torn_line_set_aside"]
    names = [str(r["file"]) for r in recorded]
    kept = {p.name: p.read_bytes() for p in where.glob(f"{log.stem}.torn-*")}
    assert sorted(names) == sorted(kept)  # every file recorded, and only once
    for entry in recorded:
        assert entry["sha256"] == hashlib.sha256(kept[str(entry["file"])]).hexdigest()
    assert TORN in kept.values()  # the original unfinished bytes survived, whole
    assert restart(kind, where) == events  # repeating the recovery changes nothing


@pytest.mark.parametrize("kind", ["journal", "ledger"])
def test_a_set_aside_file_whose_bytes_do_not_match_its_name_is_refused(
    tmp_path: Path, kind: str
) -> None:
    """Recovery records only what it made itself: anything else is left for a person."""
    from weekly_intel.chained_log import ChainError
    from weekly_intel.collect.campaign import LedgerRefusalError

    where = torn_journal(tmp_path) if kind == "journal" else torn_ledger(tmp_path)
    stem = "journal" if kind == "journal" else "ledger"
    (where / f"{stem}.torn-{'0' * 12}").write_bytes(b"not what the name says")
    with pytest.raises((ChainError, LedgerRefusalError), match="does not hold the line"):
        restart(kind, where)


def test_the_copy_is_durable_before_the_line_is_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Power loss can undo a new file's directory entry: the copy's entry is made durable
    before the original bytes are cut, so one of the two always survives."""
    import os

    from weekly_intel import chained_log

    order: list[str] = []
    copy, sync, cut = chained_log.write_synced, chained_log.sync_directory, os.ftruncate

    def copied(path: Path, data: bytes, flags: int, mode: int = 0o644) -> None:
        copy(path, data, flags, mode)
        order.append(f"copy {path.name}")

    def synced(directory: Path) -> None:
        sync(directory)
        order.append(f"sync {directory.name}")

    def cutting(descriptor: int, length: int) -> None:
        order.append(f"cut to {length}")
        cut(descriptor, length)

    monkeypatch.setattr(chained_log, "write_synced", copied)
    monkeypatch.setattr(chained_log, "sync_directory", synced)
    monkeypatch.setattr(os, "ftruncate", cutting)
    log = tmp_path / "journal.jsonl"
    log.write_bytes(b"done\n" + TORN)
    name, _ = chained_log.set_aside(log, 5, TORN)
    assert order == [f"copy {name}", f"sync {tmp_path.name}", "cut to 5"]


def test_a_line_is_not_cut_once_another_writer_has_appended(tmp_path: Path) -> None:
    """A process that lost its lock may still try to repair: what it read is stale."""
    from weekly_intel.chained_log import ChainError, set_aside

    log = tmp_path / "ledger.jsonl"
    log.write_bytes(b"done\n" + TORN + b"\nappended by another\n")
    before = log.read_bytes()
    with pytest.raises(ChainError, match="changed while"):
        set_aside(log, 5, TORN)
    assert log.read_bytes() == before
    log.write_bytes(b"done\n" + TORN[:-1] + b"X")  # the same length, other bytes
    with pytest.raises(ChainError, match="changed while"):
        set_aside(log, 5, TORN)
