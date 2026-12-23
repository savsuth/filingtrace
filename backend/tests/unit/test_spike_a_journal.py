"""The run manifest: every kind of damage or impossible history must be noticed."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.spike_a_helpers import SMALL, events, host, run_dir, sec
from weekly_intel.spike_a import journal as journal_module
from weekly_intel.spike_a.journal import (
    Journal,
    ManifestError,
    RunLockedError,
    is_locked,
    read_events,
    replay,
    run_lock,
)
from weekly_intel.spike_a.runner import inspect_run, resume_run, start_run

pytestmark = pytest.mark.usefixtures("no_network")

SHA = "a" * 64


@pytest.fixture
def finished(tmp_path: Path) -> Path:
    start_run(tmp_path, sec(), scope=SMALL, run_id="r", host=host())
    return run_dir(tmp_path)


def lines(directory: Path) -> list[bytes]:
    return (directory / "journal.jsonl").read_bytes().splitlines(keepends=True)


def edited(index: int, change: dict[str, Any]) -> Callable[[Path], None]:
    def damage(directory: Path) -> None:
        content = lines(directory)
        event = json.loads(content[index])
        event.update(change)
        content[index] = json.dumps(event, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        (directory / "journal.jsonl").write_bytes(b"".join(content))

    return damage


def rearranged(change: Callable[[list[bytes]], list[bytes]]) -> Callable[[Path], None]:
    def damage(directory: Path) -> None:
        (directory / "journal.jsonl").write_bytes(b"".join(change(lines(directory))))

    return damage


def replaced(name: str, text: str | None) -> Callable[[Path], None]:
    def damage(directory: Path) -> None:
        (directory / name).unlink()
        if text is not None:
            (directory / name).write_text(text)

    return damage


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(edited(3, {"at": "2020-01-01"}), id="changed-time"),
        pytest.param(edited(3, {"data": {}}), id="changed-data"),
        pytest.param(edited(3, {"hash": SHA}), id="changed-hash"),
        pytest.param(rearranged(lambda x: x[:4] + x[5:]), id="line-removed"),
        pytest.param(rearranged(lambda x: [*x[:4], x[5], x[4], *x[6:]]), id="reordered"),
        pytest.param(rearranged(lambda x: [*x[:4], x[3], *x[4:]]), id="duplicated"),
        pytest.param(rearranged(lambda x: [*x, x[-1]]), id="added-after-the-head"),
        pytest.param(rearranged(lambda x: x[:5]), id="many-lines-removed"),
        pytest.param(rearranged(lambda x: [*x[:4], b"\n", *x[4:]]), id="blank-line"),
        pytest.param(rearranged(lambda x: [b"not json\n"]), id="not-json"),
        pytest.param(rearranged(lambda _: []), id="empty"),
        pytest.param(replaced("head.json", None), id="no-head"),
        pytest.param(replaced("head.json", "{}"), id="bad-head"),
        pytest.param(replaced("journal.jsonl", None), id="no-journal"),
    ],
)
def test_a_damaged_manifest_is_refused_and_left_alone(
    finished: Path, damage: Callable[[Path], None]
) -> None:
    damage(finished)
    before = {p.name: p.read_bytes() for p in finished.iterdir() if p.is_file()}
    offline = sec()
    with pytest.raises(ManifestError):
        inspect_run(finished)
    with pytest.raises(ManifestError):
        resume_run(finished, offline, host=host())
    assert offline.seen == []
    assert {p.name: p.read_bytes() for p in finished.iterdir() if p.is_file()} == before


def test_a_removed_line_is_noticed_even_with_a_matching_head(finished: Path) -> None:
    content = lines(finished)
    index = next(i for i, x in enumerate(content) if b'"event":"response"' in x)
    (finished / "journal.jsonl").write_bytes(b"".join(content[:index] + content[index + 1 :]))
    head = {"seq": len(content) - 1, "hash": json.loads(content[-1])["hash"]}
    (finished / "head.json").write_text(json.dumps(head))
    with pytest.raises(ManifestError, match=f"line {index + 1} is corrupt or out of sequence"):
        read_events(finished)


def test_an_unfinished_last_line_is_set_aside_not_lost(tmp_path: Path) -> None:
    with pytest.raises(KeyboardInterrupt):
        start_run(
            tmp_path,
            sec({"index.json": [KeyboardInterrupt()]}),
            scope=SMALL,
            run_id="r",
            host=host(),
        )
    directory = run_dir(tmp_path)
    torn = b'{"seq": 999, "at": "20'
    with (directory / "journal.jsonl").open("ab") as handle:
        handle.write(torn)
    assert inspect_run(directory).state == "interrupted"  # reading does not repair
    assert lines(directory)[-1] == torn
    view = resume_run(directory, sec(), host=host())
    assert view.state == "completed"
    [event] = events(directory, "torn_line_set_aside")
    assert (directory / event["data"]["file"]).read_bytes() == torn


def test_a_failed_write_blocks_every_later_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = Journal(tmp_path, host().now)
    journal.append("run_created", run_id="r")
    real = os.write

    def half(descriptor: int, data: bytes) -> int:
        real(descriptor, bytes(data)[: len(data) // 2])
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(journal_module.os, "write", half)
    with pytest.raises(OSError, match="No space"):
        journal.append("state", state="running")
    monkeypatch.setattr(journal_module.os, "write", real)
    with pytest.raises(ManifestError, match="earlier journal write failed"):
        journal.append("state", state="running")
    recovered = Journal.recover(tmp_path, host().now)
    assert recovered.record.state == "planned"


REQUEST = {
    "id": "R1:MSFT",
    "kind": "submissions",
    "ticker": "MSFT",
    "cik": "0000789019",
    "url": "https://data.sec.gov/submissions/CIK0000789019.json",
    "accession": None,
    "filename": None,
}
Step = tuple[str, dict[str, Any]]
CREATED: Step = ("run_created", {"run_id": "r"})
RUNNING: Step = ("state", {"state": "running"})
PLANNED: Step = ("planned", {"phase": "R1", "requests": [REQUEST], "gaps": []})
ATTEMPT: Step = ("attempt", {"n": 1, "request": "R1:MSFT", "url": "x"})
DONE: Step = ("downloaded", {"request": "R1:MSFT", "sha256": SHA, "byte_size": 5})
BOUNDS: dict[str, Any] = {"least": 5, "most": 7, "limit": 600, "unread": 1, "unlisted": []}


IMPOSSIBLE: list[list[Step]] = [
    [RUNNING],
    [CREATED, CREATED],
    [CREATED, ("state", {"state": "completed"})],
    [CREATED, RUNNING, ("state", {"state": "completed"}), RUNNING],
    [CREATED, RUNNING, ("state", {"state": "stopped", "reason": "http_403"}), RUNNING],
    [CREATED, RUNNING, ("state", {"state": "stopped", "reason": "request_budget"}), RUNNING],
    [CREATED, RUNNING, ("state", {"state": "nonsense"})],
    [CREATED, RUNNING, ATTEMPT],
    [CREATED, PLANNED, ATTEMPT],
    [CREATED, RUNNING, PLANNED, PLANNED],
    [CREATED, RUNNING, PLANNED, ("planned", {**PLANNED[1], "phase": "again"})],
    [CREATED, RUNNING, PLANNED, ("attempt", {**ATTEMPT[1], "n": 2})],
    [CREATED, RUNNING, PLANNED, ATTEMPT, ATTEMPT],
    [CREATED, RUNNING, PLANNED, ("downloaded", {**DONE[1], "sha256": "short"})],
    [CREATED, RUNNING, PLANNED, ("downloaded", {**DONE[1], "byte_size": 0})],
    [CREATED, RUNNING, PLANNED, DONE, DONE],
    [CREATED, RUNNING, PLANNED, DONE, ("reused", {"request": "R1:MSFT", "sha256": "b" * 64})],
    [CREATED, RUNNING, PLANNED, ("reused", {"request": "R1:MSFT", "sha256": SHA})],
    [CREATED, RUNNING, ("invented", {})],
    [CREATED, ("bounds", BOUNDS)],
    [CREATED, RUNNING, ("bounds", {**BOUNDS, "most": 4})],
    [CREATED, RUNNING, ("bounds", {**BOUNDS, "limit": -1})],
    [CREATED, RUNNING, ("bounds", {**BOUNDS, "unread": 0})],  # nothing unread, yet not exact
    [CREATED, RUNNING, ("bounds", {**BOUNDS, "unread": 0, "most": None})],
    [CREATED, RUNNING, ("bounds", {**BOUNDS, "unlisted": ["MSFT"]})],  # nobody knows the most
]


@pytest.mark.parametrize("history", IMPOSSIBLE)
def test_an_impossible_history_is_refused(tmp_path: Path, history: list[Step]) -> None:
    journal = Journal(tmp_path, host().now)
    for name, data in history[:-1]:
        journal.append(name, **data)
    before = (
        (tmp_path / "journal.jsonl").read_bytes() if (tmp_path / "journal.jsonl").exists() else b""
    )
    name, data = history[-1]
    with pytest.raises(ManifestError):
        journal.append(name, **data)
    after = (
        (tmp_path / "journal.jsonl").read_bytes() if (tmp_path / "journal.jsonl").exists() else b""
    )
    assert after == before


def test_a_403_makes_a_run_unresumable_even_if_the_stop_was_never_recorded(tmp_path: Path) -> None:
    journal = Journal(tmp_path, host().now)
    for name, data in (CREATED, RUNNING, PLANNED, ATTEMPT):
        journal.append(name, **data)
    assert journal.record.resumable
    journal.append("response", n=1, request="R1:MSFT", status=403, headers={})
    assert replay(read_events(tmp_path)).resumable is False


def test_the_lock_is_exclusive_and_visible(tmp_path: Path) -> None:
    assert is_locked(tmp_path) is False
    with run_lock(tmp_path):
        assert is_locked(tmp_path) is True
        with pytest.raises(RunLockedError), run_lock(tmp_path):
            pass
    assert is_locked(tmp_path) is False


def test_the_last_line_removed_is_restored_from_the_head(finished: Path) -> None:
    """The head holds the last event whole (written before the log): removing the journal's
    last line loses nothing. A reader sees the event, and a recovery writes it back."""
    path = finished / "journal.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    events = read_events(finished)
    path.write_bytes(b"".join(lines[:-1]))
    assert read_events(finished) == events
    Journal.recover(finished, host().now)
    assert path.read_bytes().splitlines(keepends=True) == lines
