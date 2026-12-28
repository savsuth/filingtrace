"""Durable writes: the platform's strongest call, no silent downgrade, no followed links.

The suite's ``plain_fsync`` fixture swaps ``F_FULLFSYNC`` for ``fsync`` to keep it fast;
these tests put the real setting back where it matters.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from weekly_intel import chained_log, durable
from weekly_intel.collect.campaign import LedgerRefusalError, SecLedger
from weekly_intel.spike_a.journal import Journal, ManifestError, read_events

MAC_FULL_SYNC = getattr(fcntl, "F_FULLFSYNC", None) if sys.platform == "darwin" else None


def now() -> datetime:
    return datetime(2026, 12, 22, tzinfo=UTC)


def test_the_platform_setting_is_the_strongest_documented_call() -> None:
    import importlib

    fresh = importlib.reload(durable)  # the value the module computes, not the fixture's
    try:
        assert fresh.FULL_SYNC == MAC_FULL_SYNC
        if sys.platform == "darwin":
            assert fresh.FULL_SYNC is not None
    finally:
        importlib.reload(durable)


def test_on_macos_the_drive_cache_is_flushed_not_just_handed_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(durable, "FULL_SYNC", 51)  # F_FULLFSYNC's value on macOS

    def full(descriptor: int, operation: int, *rest: object) -> int:
        calls.append(f"fcntl {operation}")
        return 0

    monkeypatch.setattr(fcntl, "fcntl", full)

    def fsync(descriptor: int) -> None:
        calls.append("fsync")

    monkeypatch.setattr(os, "fsync", fsync)
    chained_log.write_synced(tmp_path / "log", b"x\n", chained_log.APPEND)
    durable.sync_directory(tmp_path)
    assert calls == ["fcntl 51", "fcntl 51"]  # never fsync instead


def test_elsewhere_fsync_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(durable, "FULL_SYNC", None)

    def fsync(descriptor: int) -> None:
        calls.append("fsync")

    monkeypatch.setattr(os, "fsync", fsync)
    chained_log.write_synced(tmp_path / "log", b"x\n", chained_log.APPEND)
    assert calls == ["fsync"]


@pytest.mark.skipif(MAC_FULL_SYNC is None, reason="F_FULLFSYNC exists on macOS only")
def test_a_file_that_refuses_the_full_flush_is_an_error_never_a_weaker_flush(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(durable, "FULL_SYNC", MAC_FULL_SYNC)
    descriptor = os.open("/dev/null", os.O_WRONLY)  # a device: F_FULLFSYNC is refused
    try:
        with pytest.raises(OSError, match="not supported"):
            durable.sync(descriptor)
    finally:
        os.close(descriptor)


@pytest.mark.skipif(MAC_FULL_SYNC is None, reason="F_FULLFSYNC exists on macOS only")
def test_the_real_full_flush_makes_a_ledger_and_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(durable, "FULL_SYNC", MAC_FULL_SYNC)
    found = SecLedger.create(tmp_path / "sec", ledger_id="durable")
    found.revoke("x")
    assert "x" in SecLedger(tmp_path / "sec").state.revoked
    (tmp_path / "run").mkdir()
    Journal(tmp_path / "run", now).append("run_created", mode="mock")
    assert len(read_events(tmp_path / "run")) == 1


def failing_sync(monkeypatch: pytest.MonkeyPatch, on: str) -> None:
    """Make ``durable.sync`` fail for the file named ``on``, as an I/O error would."""
    real = durable.sync

    def sync(descriptor: int) -> None:
        name = (
            Path(os.readlink(f"/dev/fd/{descriptor}")).name
            if sys.platform != "darwin"
            else (
                Path(
                    fcntl.fcntl(descriptor, fcntl.F_GETPATH, bytes(1024)).rstrip(b"\0").decode()
                ).name
            )
        )
        if name == on:
            raise OSError(errno.EIO, "Input/output error")
        real(descriptor)

    monkeypatch.setattr(chained_log, "sync", sync)


@pytest.mark.parametrize("on", ["ledger.head.json.new", "ledger.jsonl"])
def test_a_failed_sync_refuses_the_ledger_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on: str
) -> None:
    found = SecLedger.create(tmp_path, ledger_id="durable")
    failing_sync(monkeypatch, on)
    with pytest.raises(LedgerRefusalError, match="ledger_write_failed"):
        found.revoke("x")
    monkeypatch.undo()
    # The head is written first: once it is durable, the event counts (rolled forward).
    assert ("x" in SecLedger(tmp_path).state.revoked) == (on == "ledger.jsonl")


@pytest.mark.parametrize("on", ["head.json.new", "journal.jsonl"])
def test_a_failed_sync_stops_the_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on: str
) -> None:
    journal = Journal(tmp_path, now)
    journal.append("run_created", mode="mock")
    failing_sync(monkeypatch, on)
    with pytest.raises(OSError, match="Input/output error"):
        journal.append("temporary_files_removed", n=1)
    monkeypatch.undo()
    with pytest.raises(ManifestError, match="earlier journal write failed"):
        journal.append("temporary_files_removed", n=2)  # nothing more from this session
    assert len(read_events(tmp_path)) == 1 + (on == "journal.jsonl")


def test_a_symbolic_link_is_never_written_through(tmp_path: Path) -> None:
    found = SecLedger.create(tmp_path / "sec", ledger_id="durable")
    elsewhere = tmp_path / "elsewhere.jsonl"
    log = tmp_path / "sec" / "ledger.jsonl"
    elsewhere.write_bytes(log.read_bytes())
    log.unlink()
    log.symlink_to(elsewhere)
    before = elsewhere.read_bytes()
    with pytest.raises(LedgerRefusalError, match="ledger_write_failed"):
        found.revoke("x")
    assert elsewhere.read_bytes() == before


def test_short_writes_are_continued_until_every_byte_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.write

    def short(descriptor: int, data: bytes) -> int:
        return real(descriptor, bytes(data[:3]))

    monkeypatch.setattr(os, "write", short)
    chained_log.write_synced(tmp_path / "log", b"0123456789\n", chained_log.APPEND)
    assert (tmp_path / "log").read_bytes() == b"0123456789\n"


def test_a_full_disk_mid_line_leaves_a_line_that_is_set_aside_and_rolled_forward(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The head is durable; the log gets half a line, then the disk is full. The ledger
    refuses now, and the next process sets the half line aside and rolls the event forward."""
    found = SecLedger.create(tmp_path, ledger_id="durable")
    real = chained_log.write_synced

    def write(path: Path, data: bytes, flags: int, mode: int = 0o644) -> None:
        if path.name == "ledger.jsonl":  # the head took it; the log gets half, then no space
            descriptor = os.open(path, os.O_WRONLY | flags)
            os.write(descriptor, data[: len(data) // 2])
            os.close(descriptor)
            raise OSError(errno.ENOSPC, "No space left on device")
        real(path, data, flags, mode)

    monkeypatch.setattr(chained_log, "write_synced", write)
    with pytest.raises(LedgerRefusalError, match="ledger_write_failed"):
        found.revoke("x")
    monkeypatch.undo()
    reopened = SecLedger(tmp_path).state
    assert "x" in reopened.revoked
    assert len(reopened.torn_files) == 1


def test_a_read_only_ledger_refuses_to_write(tmp_path: Path) -> None:
    found = SecLedger.create(tmp_path, ledger_id="durable")
    (tmp_path / "ledger.head.json").chmod(0o400)
    tmp_path.chmod(0o500)  # no new head file can be made, no rename
    try:
        with pytest.raises(LedgerRefusalError, match="ledger_write_failed"):
            found.revoke("x")
    finally:
        tmp_path.chmod(0o700)
    assert "x" not in SecLedger(tmp_path).state.revoked


def test_the_head_is_durable_before_the_log_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    write, sync_dir = chained_log.write_synced, chained_log.sync_directory

    def written(path: Path, data: bytes, flags: int, mode: int = 0o644) -> None:
        write(path, data, flags, mode)
        order.append(f"write {path.name}")

    def synced(directory: Path) -> None:
        sync_dir(directory)
        order.append("sync directory")

    monkeypatch.setattr(chained_log, "write_synced", written)
    monkeypatch.setattr(chained_log, "sync_directory", synced)
    event = chained_log.make_event(1, "t", "run_created", {}, chained_log.GENESIS)
    chained_log.append(tmp_path / "journal.jsonl", tmp_path / "head.json", event)
    assert order == ["write head.json.new", "sync directory", "write journal.jsonl"]


def head_ahead(tmp_path: Path, **change: object) -> Path:
    """A journal of one event whose head holds a second, changed by ``change``."""
    tmp_path.mkdir()
    journal = Journal(tmp_path, now)
    journal.append("run_created", mode="mock")
    journal.append("temporary_files_removed", n=1)
    log = tmp_path / "journal.jsonl"
    lines = log.read_bytes().splitlines(keepends=True)
    log.write_bytes(lines[0])  # the second reached the head only
    head = json.loads((tmp_path / "head.json").read_bytes())
    head["event"].update(change)
    (tmp_path / "head.json").write_text(json.dumps(head))
    return tmp_path


def test_an_event_in_the_head_is_rolled_forward_only_if_it_is_whole_and_chained(
    tmp_path: Path,
) -> None:
    assert len(read_events(head_ahead(tmp_path / "whole"))) == 2
    for name, change in {
        "tampered": {"data": {"n": 2}},  # its hash no longer matches
        "unchained": {"prev": "b" * 64},  # does not follow the log's last event
    }.items():
        directory = tmp_path / name
        head_ahead(directory, **change)
        if name == "unchained":  # rehash, so that only the chain is wrong
            head = json.loads((directory / "head.json").read_bytes())
            event = head["event"]
            event["hash"] = head["hash"] = chained_log.digest(
                event["seq"], event["at"], event["event"], event["data"], event["prev"]
            )
            (directory / "head.json").write_text(json.dumps(head))
        with pytest.raises(ManifestError, match=r"does not match head\.json"):
            read_events(directory)


def test_a_first_event_that_reached_only_the_head_is_recovered(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    Journal(run, now).append("run_created", mode="mock")
    (run / "journal.jsonl").unlink()  # a crash after the head, before the log was made
    assert len(read_events(run)) == 1
    Journal.recover(run, now)
    assert len((run / "journal.jsonl").read_bytes().splitlines()) == 1
    SecLedger.create(tmp_path / "sec", ledger_id="durable")
    (tmp_path / "sec" / "ledger.jsonl").unlink()
    assert SecLedger(tmp_path / "sec").state.ledger_id == "durable"
    assert (tmp_path / "sec" / "ledger.jsonl").exists()


def test_a_ledger_event_is_not_rolled_forward_under_a_lost_lock(tmp_path: Path) -> None:
    from tests.unit.test_sec_hardening import LosableLock, lock_in, snapshot_of

    SecLedger.create(tmp_path, ledger_id="durable", exclusive=lock_in("db@1")).revoke("x")
    log = tmp_path / "ledger.jsonl"
    log.write_bytes(b"".join(log.read_bytes().splitlines(keepends=True)[:-1]))
    before = snapshot_of(tmp_path)
    with pytest.raises(LedgerRefusalError, match="ledger_lock_lost"):
        SecLedger(tmp_path, exclusive=lambda: LosableLock("db@1", 0))
    assert snapshot_of(tmp_path) == before


def test_stored_documents_use_the_same_durable_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from weekly_intel import document_store

    calls: list[int] = []
    monkeypatch.setattr(document_store, "sync", calls.append)
    document_store.DocumentStore(tmp_path).put_stream([b"bytes"])
    assert len(calls) == 1


def test_a_journal_event_is_not_rolled_forward_without_the_run_lock(tmp_path: Path) -> None:
    from tests.unit.test_sec_hardening import snapshot_of
    from weekly_intel.spike_a.journal import RunNotHeldError

    directory = head_ahead(tmp_path / "run")
    before = snapshot_of(directory)

    def lost() -> None:
        raise RuntimeError("the connection is gone")

    with pytest.raises(RunNotHeldError):
        Journal.recover(directory, now, lost)
    assert snapshot_of(directory) == before


def test_a_well_chained_event_added_after_the_head_is_refused(tmp_path: Path) -> None:
    """Every append writes the head first, so a log line beyond the head was not written by
    an append: it is refused even though it continues the chain correctly."""
    (tmp_path / "run").mkdir()
    Journal(tmp_path / "run", now).append("run_created", mode="mock")
    last = read_events(tmp_path / "run")[-1]
    extra = chained_log.make_event(2, last.at, "temporary_files_removed", {"n": 1}, last.hash)
    with (tmp_path / "run" / "journal.jsonl").open("ab") as handle:
        handle.write(extra.line())
    with pytest.raises(ManifestError, match="added after it"):
        read_events(tmp_path / "run")
    found = SecLedger.create(tmp_path / "sec", ledger_id="durable")
    found.revoke("x")
    log = tmp_path / "sec" / "ledger.jsonl"
    last_line = json.loads(log.read_bytes().splitlines()[-1])
    forged = chained_log.make_event(
        last_line["seq"] + 1, last_line["at"], "authorization_revoked",
        {"authorization_id": "y"}, last_line["hash"],
    )  # fmt: skip
    with log.open("ab") as handle:
        handle.write(forged.line())
    with pytest.raises(LedgerRefusalError, match="added after it"):
        SecLedger(tmp_path / "sec")


def test_a_file_is_replaced_whole_or_not_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "manifest.json"
    durable.replace_file(path, b"first")

    def full_disk(descriptor: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(durable, "sync", full_disk)
    with pytest.raises(OSError, match="No space"):
        durable.replace_file(path, b"second")

    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == {"manifest.json": b"first"}
