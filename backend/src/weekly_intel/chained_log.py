"""Append-only, hash-chained JSON-lines files, shared by run journals and the SEC ledger.

- Every line carries the hash of the line before it, and its own. A changed, removed,
  inserted or reordered line breaks the chain.
- A head file holds the last event: its number, its hash and the whole event. Events cut
  from, or added to, the end are noticed too, which the chain alone cannot show. ``append``
  writes the head first, durably and directory entry included, then the log. After a crash
  the head is therefore never behind the log, and at most one event ahead of it: that event
  is in the head, whole, and ``check_head`` returns it so that the owner rolls it forward.
  Removing the last line from the log alone is undone: the head puts it back. A head
  behind the log is refused. Removing it from both needs the head rewritten too, which
  nothing here can stop (below).
- Each event is made durable (``durable.sync``) before anyone acts on it. A crash can leave
  one unfinished last line, which ``split_tail`` separates. ``set_aside`` moves it to its
  own file: the copy is made durable, directory entry included, before the line is cut, and
  the cut happens only if the file still ends with exactly that line. The owner then
  records it; a crash before that is found again by ``unrecorded``, so recovery can be
  repeated and never loses the bytes.

The chain detects accidents and careless edits. It is not a signature: someone who can write
the files can also recompute the hashes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from weekly_intel.durable import sync, sync_directory

GENESIS = "0" * 64
REPLACE = os.O_CREAT | os.O_TRUNC
APPEND = os.O_CREAT | os.O_APPEND


class ChainError(RuntimeError):
    """The file is damaged, incomplete or impossible. Nothing in it can be trusted."""


@dataclass(frozen=True)
class Event:
    seq: int
    at: str
    event: str
    data: dict[str, Any]
    prev: str
    hash: str

    def line(self) -> bytes:
        return json.dumps(vars(self), sort_keys=True, separators=(",", ":")).encode() + b"\n"


def digest(seq: int, at: str, event: str, data: dict[str, Any], prev: str) -> str:
    encoded = json.dumps([seq, at, event, data, prev], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def make_event(seq: int, at: str, event: str, data: dict[str, Any], prev: str) -> Event:
    return Event(seq, at, event, data, prev, digest(seq, at, event, data, prev))


def write_synced(path: Path, data: bytes, flags: int, mode: int = 0o644) -> None:
    """Write all of ``data`` and make it durable, or raise ``OSError``. A symbolic link at
    ``path`` is refused, never followed. A short write continues where it stopped; a failed
    one (a full disk, say) leaves at most part of ``data``, which the reader finds."""
    descriptor = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | flags, mode)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(descriptor, view) :]
        sync(descriptor)
    finally:
        os.close(descriptor)


def read_log(log: Path, head: Path) -> bytes:
    """The log's bytes: empty if a crash came after the head of its first event."""
    try:
        return log.read_bytes()
    except FileNotFoundError:
        if head.exists():
            return b""
        raise


def set_aside(path: Path, keep: int, tail: bytes, mode: int = 0o644) -> tuple[str, str]:
    """Copy an unfinished last line to ``<name>.torn-<sha256[:12]>``, then cut it from ``path``.

    The cut happens only if ``path`` is still ``keep`` bytes followed by exactly ``tail``: a
    process that no longer holds the file must not cut what another has appended since.
    Returns the copy's name and the line's sha256.
    """
    digest = hashlib.sha256(tail).hexdigest()
    kept = path.with_name(f"{path.stem}.torn-{digest[:12]}")
    write_synced(kept, tail, REPLACE, mode)
    sync_directory(path.parent)  # the copy exists, durably, before the original is cut
    descriptor = os.open(path, os.O_RDWR)
    try:
        size = os.fstat(descriptor).st_size
        if size != keep + len(tail) or os.pread(descriptor, len(tail), keep) != tail:
            raise ChainError(f"{path.name} changed while its unfinished last line was set aside")
        os.ftruncate(descriptor, keep)
    finally:
        os.close(descriptor)
    return kept.name, digest


def unrecorded(path: Path, recorded: set[str]) -> list[tuple[str, str]]:
    """Copies made by ``set_aside`` that no event records: a crash came after the cut.

    Each is returned with its sha256, in name order. A copy whose bytes do not match its
    name was not made by ``set_aside`` and raises ``ChainError``: it is never recorded as one.
    """
    pattern = re.compile(rf"{re.escape(path.stem)}\.torn-([0-9a-f]{{12}})")
    found: list[tuple[str, str]] = []
    for name in sorted(p.name for p in path.parent.iterdir()):
        if name in recorded or not (match := pattern.fullmatch(name)):
            continue
        digest = hashlib.sha256((path.parent / name).read_bytes()).hexdigest()
        if not digest.startswith(match.group(1)):
            raise ChainError(f"{name} does not hold the line its name says")
        found.append((name, digest))
    return found


def split_tail(raw: bytes) -> tuple[bytes, bytes]:
    """The complete lines, and an unfinished last line (empty if there is none)."""
    end = raw.rfind(b"\n") + 1
    return raw[:end], raw[end:]


def parse(raw: bytes, *, after: Event | None = None, what: str = "journal") -> list[Event]:
    """Verify complete lines, continuing the chain from ``after`` (the start if None)."""
    events: list[Event] = []
    seq, prev = (after.seq, after.hash) if after else (0, GENESIS)
    for line in raw.splitlines():
        seq += 1
        try:
            event = Event(**json.loads(line))
            valid = (event.seq, event.prev) == (seq, prev) and event.hash == digest(
                event.seq, event.at, event.event, event.data, event.prev
            )
        except (ValueError, TypeError):
            valid = False
            event = None
        if not valid or event is None:
            raise ChainError(f"{what} line {seq} is corrupt or out of sequence")
        events.append(event)
        prev = event.hash
    return events


def check_head(head: Path, events: Sequence[Event], what: str = "journal") -> Event | None:
    """Verify the log's verified ``events`` against the head.

    Returns the event the head holds one beyond the log (a crash between the head and the
    log), which the owner must roll forward; ``None`` when the two agree. Anything else
    raises ``ChainError``: events removed, replaced, or added after the head.
    """
    try:
        recorded = cast("dict[str, Any]", json.loads(head.read_bytes()))
        seq, value, held = int(recorded["seq"]), str(recorded["hash"]), recorded.get("event")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ChainError(f"{head.name} is missing or unreadable") from None
    if events and seq == len(events) and events[-1].hash == value:
        return None
    if seq == len(events) + 1 and isinstance(held, dict):
        try:
            ahead = Event(**cast("dict[str, Any]", held))
            prev = events[-1].hash if events else GENESIS
            if (ahead.seq, ahead.prev, ahead.hash) == (seq, prev, value) and ahead.hash == digest(
                ahead.seq, ahead.at, ahead.event, ahead.data, ahead.prev
            ):
                return ahead
        except (TypeError, ValueError):
            pass
    raise ChainError(
        f"the {what} does not match {head.name}: events were removed or replaced, or added after it"
    )


def write_head(head: Path, event: Event, mode: int = 0o644) -> None:
    """Replace the head with ``event``, durably: its directory entry too."""
    fresh = head.with_name(f"{head.name}.new")
    data = json.dumps({"seq": event.seq, "hash": event.hash, "event": vars(event)}).encode()
    write_synced(fresh, data, REPLACE, mode)
    fresh.replace(head)
    sync_directory(head.parent)


def append(
    log: Path, head: Path, event: Event, mode: int = 0o644, held: Callable[[], None] | None = None
) -> None:
    """Append ``event``: the head first, then the log, each durable before the next.

    ``held``, if given, raises unless the writer still holds the file; it is asked between
    the two. If it raises, the log is not written: the event is in the head, and whoever
    holds the file next rolls it forward. It then counts, which is the safe direction.
    """
    write_head(head, event, mode)
    if held is not None:
        held()
    write_synced(log, event.line(), APPEND, mode)
