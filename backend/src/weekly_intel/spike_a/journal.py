"""The run manifest: an append-only, hash-chained journal, one JSON event per line.

It is the only record of a run's history, kept as a local file because the execution
specification (section 4) says the spike does not write the database's filing and
retrieval tables. Nothing in it is ever rewritten. The chain itself is ``chained_log``.

- Each event is durable, head first, before the runner acts on it (``chained_log.append``).
  A crash can leave the head one event ahead of the log, and one unfinished last line;
  ``recover`` moves the line to its own file, records that it did, and rolls the head's
  event forward. A crash during that is repaired by the next ``recover``: the bytes are
  never lost, and each file is recorded once.
- ``replay`` rebuilds the run from the events and refuses an impossible history.

The SEC ledger (``collect/campaign.py``) is a separate file of the same kind: it holds what
must be shared by every run, which this journal must not.
"""

from __future__ import annotations

import fcntl
import os
import re
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from weekly_intel.chained_log import (
    APPEND,
    GENESIS,
    ChainError,
    Event,
    append,
    check_head,
    make_event,
    parse,
    read_log,
    set_aside,
    split_tail,
    unrecorded,
    write_synced,
)
from weekly_intel.spike_a.plan import Gap, PlannedRequest
from weekly_intel.spike_a.stops import RESUMABLE_STOPS, TRANSITIONS, RunState, StopReason

JOURNAL = "journal.jsonl"
HEAD = "head.json"
LOCK = "lock"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

Now = Callable[[], datetime]
ManifestError = ChainError  # the journal is damaged, incomplete or impossible


class RunLockedError(RuntimeError):
    """Another process is using this run."""


class RunLockUnavailableError(RunLockedError):
    """Whether another machine is using this run cannot be known: its lock cannot be asked."""


class RunNotHeldError(ManifestError):
    """This session no longer holds its run, so it must write nothing more to it.

    A ``ManifestError``, so that a session ends at once, appending no last state: whoever
    holds the run now may be writing to it."""


Owner = Callable[[], None]  # raises if this process no longer holds the run


def read_events(run_dir: Path) -> tuple[Event, ...]:
    """Every event, verified, the one the head holds beyond the log included (a crash came
    between the two: it is durable, and ``recover`` writes it to the log). An unfinished
    last line is left out, never repaired here."""
    try:
        raw = read_log(run_dir / JOURNAL, run_dir / HEAD)
    except FileNotFoundError:
        raise ManifestError(f"{run_dir} holds no run") from None
    events = parse(split_tail(raw)[0])
    if (ahead := check_head(run_dir / HEAD, events)) is not None:
        events.append(ahead)
    if not events:
        raise ManifestError("the journal has no complete event")
    return tuple(events)


@contextmanager
def run_lock(run_dir: Path) -> Generator[None]:
    """Hold the run exclusively; the kernel releases it if the process dies."""
    descriptor = os.open(run_dir / LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunLockedError(f"{run_dir.name} is in use by another process") from None
        yield
    finally:
        os.close(descriptor)


def is_locked(run_dir: Path) -> bool:
    try:
        with run_lock(run_dir):
            return False
    except RunLockedError:
        return True


class Journal:
    """Appends to a run's journal. Hold ``run_lock`` while using it.

    ``owner``, if given, proves before every write that the run is still held: for a real
    run, that the PostgreSQL run lock is still this session's (``SecLock.assert_held``).
    That lock is what keeps a machine on the other side of a shared root out, and PostgreSQL
    releases it when its connection dies, so it is checked rather than assumed.
    """

    def __init__(
        self, run_dir: Path, now: Now, events: Sequence[Event] = (), owner: Owner | None = None
    ) -> None:
        self.run_dir = run_dir
        self._now = now
        self._owner = owner
        self._seq = len(events)
        self._prev: str = events[-1].hash if events else GENESIS
        self._broken = False
        self.record = replay(events) if events else RunRecord()

    def check_owner(self) -> None:
        """Raise ``RunNotHeldError`` unless this session still holds the run."""
        if self._owner is None:
            return
        try:
            self._owner()
        except Exception as exc:
            raise RunNotHeldError(
                f"this session no longer holds the run ({type(exc).__name__}); nothing more "
                "was written. Inspect it before resuming: another machine may hold it"
            ) from exc

    @classmethod
    def recover(cls, run_dir: Path, now: Now, owner: Owner | None = None) -> Journal:
        """Open an existing run for writing, setting aside an unfinished last line."""
        events = read_events(run_dir)
        path = run_dir / JOURNAL
        complete, torn = split_tail(read_log(path, run_dir / HEAD))
        journal = cls(run_dir, now, events, owner)
        if torn:
            journal.check_owner()
            set_aside(path, len(complete), torn)
        if complete.count(b"\n") < len(events):  # the head's event, rolled forward
            journal.check_owner()
            journal._broken = True
            write_synced(path, events[-1].line(), APPEND)
            journal._broken = False
        for name, digest in unrecorded(path, journal.record.torn_files):  # this one, and any
            journal.append("torn_line_set_aside", file=name, sha256=digest)  # a crash left
        return journal

    def append(self, event: str, **data: Any) -> None:
        """Apply the event to the record, which checks it, and write it durably.

        After a failed write the file may end in half a line, so nothing more is written.
        """
        if self._broken:
            raise ManifestError("an earlier journal write failed; resume the run")
        self.check_owner()
        at = self._now().isoformat()
        seq = self._seq + 1
        entry = make_event(seq, at, event, data, self._prev)
        self.record.apply(entry)
        self._broken = True
        append(self.run_dir / JOURNAL, self.run_dir / HEAD, entry, held=self.check_owner)
        self._seq, self._prev, self._broken = seq, entry.hash, False


@dataclass(frozen=True)
class Outcome:
    """How a planned request ended, last. ``downloaded`` means complete, hashed and valid."""

    status: str  # downloaded, missing or failed
    sha256: str | None = None
    byte_size: int | None = None
    reason: str | None = None


@dataclass
class RunRecord:
    """A run rebuilt from its events."""

    header: dict[str, Any] = field(default_factory=dict[str, Any])
    state: RunState | None = None
    stop_reason: StopReason | None = None
    detail: str = ""
    sessions: int = 0
    created_at: str = ""
    ended_at: str = ""  # when the last state was recorded
    outputs: dict[str, Any] = field(default_factory=dict[str, Any])  # the latest set
    stage_1_documents: dict[str, str] = field(default_factory=dict[str, str])
    phases: dict[str, tuple[tuple[PlannedRequest, ...], tuple[Gap, ...]]] = field(
        default_factory=dict[str, "tuple[tuple[PlannedRequest, ...], tuple[Gap, ...]]"]
    )
    planned: dict[str, PlannedRequest] = field(default_factory=dict[str, PlannedRequest])
    outcomes: dict[str, Outcome] = field(default_factory=dict[str, Outcome])
    bounds: dict[str, Any] | None = None  # the latest, what the whole plan costs
    lost: dict[str, str] = field(default_factory=dict[str, str])  # request -> first sha256
    attempts: int = 0  # recorded before sending, so never fewer than were sent
    refused: int = 0  # of those, refused by the gate before sending
    authorizations: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    answered: int = 0
    statuses: dict[int, int] = field(default_factory=dict[int, int])
    reused: int = 0
    torn_files: set[str] = field(default_factory=set[str])  # unfinished lines set aside

    @property
    def supplemental(self) -> bool:
        return self.header.get("role") == "supplemental"

    @property
    def gaps(self) -> tuple[Gap, ...]:
        return tuple(gap for _, gaps in self.phases.values() for gap in gaps)

    @property
    def resumable(self) -> bool:
        """Whether the last state permits another session. After any 403 it never does,
        even if the process died before the stop was recorded."""
        if 403 in self.statuses:
            return False
        if self.state == "stopped":
            return self.stop_reason in RESUMABLE_STOPS
        return self.state in ("planned", "running", "failed", "interrupted")

    def count(self, status: str) -> int:
        return sum(1 for o in self.outcomes.values() if o.status == status)

    def apply(self, event: Event) -> None:
        """Apply one event, or raise ``ManifestError`` if it cannot follow this history."""
        handler = getattr(self, f"_on_{event.event}", None)
        if handler is None or (self.state is None) != (event.event == "run_created"):
            raise ManifestError(f"event {event.seq} ({event.event}) is not allowed here")
        try:
            handler(event.data)
        except (KeyError, TypeError, ValueError) as exc:
            raise ManifestError(f"event {event.seq} ({event.event}) is malformed: {exc}") from None
        if event.event == "run_created":
            self.created_at = event.at
        elif event.event == "state":
            self.ended_at = event.at

    def _on_run_created(self, data: dict[str, Any]) -> None:
        self.header = data
        self.state = "planned"

    def _on_state(self, data: dict[str, Any]) -> None:
        new: RunState = data["state"]
        if new not in TRANSITIONS[self.state]:
            raise ManifestError(f"a run cannot go from {self.state} to {new}")
        if new == "running" and not self.resumable:
            raise ManifestError(f"a run stopped by {self.stop_reason} cannot run again")
        self.state, self.detail = new, str(data.get("detail", ""))
        self.stop_reason = data["reason"] if new == "stopped" else None
        self.sessions += new == "running"

    def _on_planned(self, data: dict[str, Any]) -> None:
        phase = str(data["phase"])
        requests = tuple(PlannedRequest(**r) for r in data["requests"])
        urls = {r.url for r in self.planned.values()}
        if phase in self.phases:
            raise ValueError(f"phase {phase} is already planned")
        for request in requests:
            if request.id in self.planned or request.url in urls:
                raise ValueError(f"{request.id} is planned twice")
            self.planned[request.id] = request
            urls.add(request.url)
        self.phases[phase] = (requests, tuple(Gap(**g) for g in data["gaps"]))

    def _on_bounds(self, data: dict[str, Any]) -> None:
        """What the whole plan costs in attempts, if nothing more is repeated: at least
        ``least``, at most ``most`` (None: not known). Both are proved, not estimated, and
        equal once no filing is ``unread`` and no company ``unlisted``."""
        if self.state != "running":
            raise ValueError("no session is running")
        least, most, unread = int(data["least"]), data["most"], int(data["unread"])
        if min(least, unread, int(data["limit"])) < 0 or (most is not None and most < least):
            raise ValueError("the bounds contradict each other")
        if data["unlisted"] and most is not None:
            raise ValueError("without a company's filing list nobody knows the most")
        if not unread and not data["unlisted"] and most != least:
            raise ValueError("a plan with nothing left to read is exact")
        self.bounds = dict(data)

    def _on_attempt(self, data: dict[str, Any]) -> None:
        self._require_open(data)
        if data["n"] != self.attempts + 1:
            raise ValueError(f"attempt {data['n']} follows attempt {self.attempts}")
        self.attempts += 1

    def _on_response(self, data: dict[str, Any]) -> None:
        self._require_open(data)
        status = int(data["status"])
        self.answered += 1
        self.statuses[status] = self.statuses.get(status, 0) + 1

    def _on_attempt_failed(self, data: dict[str, Any]) -> None:
        """An attempt the gate refused (never sent) or that failed on the way."""
        self._require_open(data)
        self.refused += bool(data.get("refused"))

    def _on_authorized(self, data: dict[str, Any]) -> None:
        """The authorization a real session runs under (its id and limits, nothing secret)."""
        if self.header.get("mode") != "real":
            raise ValueError("only a real run is authorized")
        self.authorizations.append(dict(data))

    def _on_downloaded(self, data: dict[str, Any]) -> None:
        self._require_open(data)
        sha256, size = str(data["sha256"]), int(data["byte_size"])
        if not _SHA256.fullmatch(sha256) or size < 1:
            raise ValueError("a download needs a sha256 and a size")
        self.outcomes[data["request"]] = Outcome("downloaded", sha256, size)

    def _on_missing(self, data: dict[str, Any]) -> None:
        self._require_open(data)
        self.outcomes[data["request"]] = Outcome("missing", reason=str(data["reason"]))

    def _on_failed(self, data: dict[str, Any]) -> None:
        self._require_open(data)
        self.outcomes[data["request"]] = Outcome(
            "failed", sha256=data.get("sha256"), reason=str(data["reason"])
        )

    def _on_reused(self, data: dict[str, Any]) -> None:
        if self.outcomes[data["request"]].sha256 != data["sha256"]:
            raise ValueError("a reused document must be the one that was downloaded")
        self.reused += 1

    def _on_document_lost(self, data: dict[str, Any]) -> None:
        """A downloaded document is no longer in the store, so it must be fetched again."""
        self.lost.setdefault(data["request"], str(self.outcomes.pop(data["request"]).sha256))

    def _on_refusal_evidence(self, data: dict[str, Any]) -> None:
        self._require_open(data)

    def _on_temporary_files_removed(self, data: dict[str, Any]) -> None: ...

    def _on_torn_line_set_aside(self, data: dict[str, Any]) -> None:
        self.torn_files.add(str(data["file"]))

    def _on_outputs(self, data: dict[str, Any]) -> None:
        self.outputs = data

    def _on_stage_1_documents(self, data: dict[str, Any]) -> None:
        """The stored documents of stage 1 that this supplemental run relies on."""
        if self.stage_1_documents or not self.supplemental:
            raise ValueError("only a supplemental run names them, and once")
        documents: dict[str, str] = data["documents"]
        if not documents or not all(_SHA256.fullmatch(d) for d in documents.values()):
            raise ValueError("each needs a sha256")
        self.stage_1_documents = documents

    def _require_open(self, data: dict[str, Any]) -> None:
        """The event is about a planned request that has no document yet, in a session."""
        request = data["request"]
        if self.state != "running":
            raise ValueError("no session is running")
        if request not in self.planned:
            raise ValueError(f"{request} was never planned")
        if self.outcomes.get(request, Outcome("")).status == "downloaded":
            raise ValueError(f"{request} is already downloaded")


def replay(events: Sequence[Event]) -> RunRecord:
    record = RunRecord()
    for event in events:
        record.apply(event)
    return record
