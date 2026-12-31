"""The SEC ledger: what every process, gateway and run must share, kept on disk.

The PostgreSQL advisory lock (``sec.SecLock``) lets one process send at a time, but it holds
no state. What must outlive a process lives here, in one append-only, hash-chained file
(``chained_log``):

- **The campaign budget.** Every attempt sent to SEC is recorded, before it is sent, against
  its research campaign. A campaign allows at most ``POLICY_LIMIT`` attempts over all its
  runs, retries and redirects. An authorization may lower that, never raise it, and the
  lowest limit a campaign has ever had stays.
- **Pauses.** A 403 or 429 pauses every request, in every process, until its end. A later
  pause can lengthen one, never shorten it.
- **Spacing.** Requests stay ``MIN_INTERVAL`` apart across processes too.
- **Unknown outcomes.** An attempt whose answer was never recorded, made by a process that
  no longer holds the SEC lock, may have been refused. It pauses traffic as a 403 would.
- **Authorizations.** Which authorization each run used, and which were revoked.

Every change happens under an exclusive ``flock`` on the ledger's directory: read the file,
check, append and fsync, release. Two processes therefore cannot take the same remaining
attempt. ``flock`` does not reach across the Mac and the Docker Desktop VM (tested), so the
installation's ledger is also held under a PostgreSQL advisory lock (``exclusive``), which
both sides share. Each event goes to the head first, then the log (``chained_log.append``).
A crash before the head is written leaves nothing to act on. A crash after it leaves the
event in the head, and perhaps an unfinished last line: the line is set aside and recorded,
and the event is rolled forward from the head. It then counts, whether or not it was sent,
which is the safe direction: an attempt counts against the budget and, unanswered, pauses
traffic. A damaged file refuses all traffic until a person looks at it.

PostgreSQL releases the shared lock when its connection dies, and another machine may then
write. So the lock is checked with the server before every write, and once more before an
operation returns: a writer that lost it refuses (``ledger_lock_lost``), and nobody acts on
what it read or wrote. A session lock cannot come back on the same connection, so a check
that passes proves the lock was held since it was taken. Only the instant between the last
check and a write stays open; an append made there forks the file, which then refuses all
traffic, and a cut of an unfinished line made there is refused (``chained_log.set_aside``).

**Time.** A pause must last 600 seconds of real time, whatever happens to the wall clock.
Every attempt and answer records the boot clock (``collect/boot_clock``): the boot it came
from and seconds since that boot. A pause ends only when, on the boot that recorded it, the
boot clock has passed its end and the wall clock has too. A pause recorded on another boot,
or with no boot clock, cannot be measured here: unless that boot's own later events show it
over, the next request records ``pause_restarted`` and waits the full 600 seconds from now.
That covers a reboot, a Docker VM restart, and a ledger shared by the Mac and a container,
whose clocks cannot be compared. A wall clock earlier than the last event, or a boot clock
behind what the ledger recorded on the same boot, refuses traffic.

**What binds a ledger.** Each ledger has an id and a genesis, the hash of its first event,
which includes a random nonce. A real plan names both, so its authorization does. A run
pointed at another directory finds another genesis, or no ledger, and is refused. That is
why an empty new directory, or a ledger re-created with the same id, cannot reset a budget
or a pause.
"""

from __future__ import annotations

import copy
import fcntl
import math
import os
import time
import uuid
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from weekly_intel.chained_log import (
    APPEND,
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
from weekly_intel.collect.boot_clock import (
    RATE_MARGIN,
    BootClock,
    BootClockError,
    BootTime,
    system_boot,
)
from weekly_intel.collect.refusal import SecRefusalError

POLICY_LIMIT = 600  # actual attempts over a whole campaign (spec section 4, revised)
MIN_INTERVAL = 0.2  # 5 per second, half SEC's published limit
MAX_PAUSE = 600.0
UNKNOWN_OUTCOME_PAUSE = 600.0
CLOCK_TOLERANCE = 1.0  # seconds the clock may stand behind the last event
TIMING_TOLERANCE = 0.001  # recorded times are rounded to microseconds
LOCK_WAIT = 10.0
MAX_CLOCK_OFFSET = 0.5  # from the database server's clock, under the shared lock
CROSS_CLOCK_MARGIN = 2 * MAX_CLOCK_OFFSET  # so two machines' wall clocks agree this well
LOG, HEAD, LOCK = "ledger.jsonl", "ledger.head.json", "ledger.lock"
FILE_MODE, DIRECTORY_MODE = 0o600, 0o700  # only the owner reads or writes the ledger

Wall = Callable[[], float]
Exclusive = Callable[[], AbstractContextManager[object]]


class LedgerRefusalError(SecRefusalError):
    """The ledger does not permit this request, or cannot be trusted."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason


class LedgerMissingError(LedgerRefusalError):
    def __init__(self, directory: Path) -> None:
        super().__init__("ledger_missing", f"no SEC ledger in {directory}")


@dataclass(frozen=True)
class Hold:
    """Traffic waits until ``until`` on ``boot``'s clock and ``wall_until`` on the wall.

    ``boot`` is None when the event that caused it recorded no boot clock.
    """

    seq: int
    boot: str | None
    until: float
    wall_until: float


@dataclass(frozen=True)
class Pending:
    """An attempt with no recorded answer yet."""

    holder: str
    at: float
    clock: BootTime | None


def _hold(seq: int, clock: BootTime | None, wall_at: float, seconds: float) -> Hold:
    """A hold of ``seconds`` from ``clock``, lengthened to cover a clock running fast."""
    if clock is None:
        return Hold(seq, None, math.inf, wall_at + seconds)
    return Hold(seq, clock.boot, clock.seconds + seconds * (1 + RATE_MARGIN), wall_at + seconds)


@dataclass(frozen=True)
class Grant:
    """A validated authorization, as the ledger records it. No secret is in it."""

    id: str
    digest: str
    expires_at: float
    limit: int


@dataclass
class RunEntry:
    role: str
    anchor: str
    plan_hash: str
    grant: Grant | None
    attempts: int = 0


@dataclass
class Campaign:
    mode: str
    primary_run: str
    primary_anchor: str
    limit: int
    attempts: int = 0
    runs: dict[str, RunEntry] = field(default_factory=dict[str, RunEntry])


@dataclass(frozen=True)
class Reservation:
    """One attempt, recorded before it is sent."""

    seq: int
    n: int  # its number within the campaign


@dataclass
class LedgerState:
    ledger_id: str = ""
    genesis: str = ""  # the hash of the first event
    lock_scope: str = ""  # the database whose advisory lock serialises it, if any
    campaigns: dict[str, Campaign] = field(default_factory=dict[str, Campaign])
    paused_until: float = 0.0  # on the wall clock, for display; ``pauses`` decide
    pause_status: int | None = None
    pauses: list[Hold] = field(default_factory=list[Hold])
    restarts: list[tuple[int, str]] = field(default_factory=list[tuple[int, str]])
    boots: dict[str, float] = field(default_factory=dict[str, float])  # latest reading per boot
    last_attempt_at: float = 0.0
    last_attempt_clock: BootTime | None = None
    last_at: float = 0.0
    unanswered: dict[int, Pending] = field(default_factory=dict[int, Pending])
    revoked: set[str] = field(default_factory=set[str])
    torn_files: set[str] = field(default_factory=set[str])  # unfinished lines set aside
    grants: dict[str, tuple[str, str, str]] = field(
        default_factory=dict[str, tuple[str, str, str]]
    )  # id -> (digest, campaign, run)

    def apply(self, event: Event) -> None:
        """Apply one event, or raise ``ChainError`` if it cannot follow this history."""
        handler = getattr(self, f"_on_{event.event}", None)
        if handler is None or (not self.ledger_id) != (event.event == "ledger_created"):
            raise ChainError(f"ledger event {event.seq} ({event.event}) is not allowed here")
        at = _seconds(event.at)
        try:
            clock = _clock(event.data.get("clock"))
            if clock is not None and clock.seconds < self.boots.get(clock.boot, 0.0) - (
                TIMING_TOLERANCE
            ):
                raise ValueError("its boot clock is behind an earlier event of the same boot")
            handler(event.data, at, event.seq)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ChainError(f"ledger event {event.seq} is malformed: {exc}") from None
        if event.event == "ledger_created":
            self.genesis = event.hash
        if clock is not None:
            self.boots[clock.boot] = max(self.boots.get(clock.boot, 0.0), clock.seconds)
        self.last_at = max(self.last_at, at)

    def holds(self, holder: str | None) -> list[Hold]:
        """The pauses, and the unanswered attempts of other holders, not yet superseded."""
        pending = [
            _hold(seq, p.clock, p.at, UNKNOWN_OUTCOME_PAUSE)
            for seq, p in self.unanswered.items()
            if p.holder != holder
        ]
        return [hold for hold in (*self.pauses, *pending) if not self._superseded(hold)]

    def _superseded(self, hold: Hold) -> bool:
        """A later restart on another boot replaced it with a full pause of its own."""
        return any(seq > hold.seq and boot != hold.boot for seq, boot in self.restarts)

    def wait(self, holder: str | None, now: BootTime, wall: float) -> tuple[float, bool]:
        """Seconds to wait on this boot, and whether some hold cannot be measured here."""
        wait, unmeasured = 0.0, False
        for hold in self.holds(holder):
            if hold.boot == now.boot:
                wait = max(wait, hold.until - now.seconds, hold.wall_until - wall)
            elif hold.boot is None or self.boots.get(hold.boot, -1.0) < hold.until:
                unmeasured = True  # its own boot never recorded it over
        return wait, unmeasured

    def _on_ledger_created(self, data: dict[str, Any], at: float, seq: int) -> None:
        if data["policy_limit"] != POLICY_LIMIT:
            raise ValueError("another policy limit")
        self.ledger_id = str(data["ledger_id"])
        if not self.ledger_id:
            raise ValueError("an empty ledger id")
        self.lock_scope = str(data.get("lock_scope", ""))

    def _on_run_joined(self, data: dict[str, Any], at: float, seq: int) -> None:
        name, run = str(data["campaign"]), str(data["run"])
        grant = _grant(data["grant"])
        limit = int(data["limit"])
        if not 0 <= limit <= POLICY_LIMIT:
            raise ValueError("a limit outside the policy")
        campaign = self.campaigns.get(name)
        if data["role"] == "primary":
            if campaign is not None:
                raise ValueError(f"campaign {name} already has a primary run")
            campaign = Campaign(str(data["mode"]), run, str(data["anchor"]), limit)
            self.campaigns[name] = campaign
        elif campaign is None or run in campaign.runs or campaign.mode != data["mode"]:
            raise ValueError(f"run {run} cannot join campaign {name}")
        campaign.limit = min(campaign.limit, limit)
        campaign.runs[run] = RunEntry(
            str(data["role"]), str(data["anchor"]), str(data["plan_hash"]), grant
        )
        self._use(grant, name, run)

    def _on_grant_renewed(self, data: dict[str, Any], at: float, seq: int) -> None:
        name, run = str(data["campaign"]), str(data["run"])
        entry = self.campaigns[name].runs[run]
        grant = _grant(data["grant"])
        if grant is None:
            raise ValueError("a renewal needs a grant")
        entry.grant = grant
        self.campaigns[name].limit = min(self.campaigns[name].limit, grant.limit)
        self._use(grant, name, run)

    def _use(self, grant: Grant | None, campaign: str, run: str) -> None:
        if grant is None:
            return
        known = self.grants.get(grant.id)
        if known is not None and known != (grant.digest, campaign, run):
            raise ValueError(f"authorization {grant.id} was already used otherwise")
        self.grants[grant.id] = (grant.digest, campaign, run)

    def _on_attempt(self, data: dict[str, Any], at: float, seq: int) -> None:
        campaign = self.campaigns[str(data["campaign"])]
        entry = campaign.runs[str(data["run"])]
        if data["n"] != campaign.attempts + 1 or campaign.attempts >= campaign.limit:
            raise ValueError("an attempt beyond the campaign's limit or out of order")
        campaign.attempts += 1
        entry.attempts += 1
        clock = _clock(data.get("clock"))
        self.last_attempt_at, self.last_attempt_clock = at, clock
        self.unanswered[seq] = Pending(str(data["holder"]), at, clock)

    def _on_answered(self, data: dict[str, Any], at: float, seq: int) -> None:
        del self.unanswered[int(data["attempt"])]
        until = data.get("pause_until")
        if until is not None:
            if float(until) > at + MAX_PAUSE + CLOCK_TOLERANCE:
                raise ValueError("a pause longer than the policy allows")
            seconds = float(data.get("pause_seconds", MAX_PAUSE))
            if not 0 <= seconds <= MAX_PAUSE:
                raise ValueError("a pause outside the policy")
            if float(until) >= self.paused_until:
                self.paused_until, self.pause_status = float(until), data.get("status")
            self.pauses.append(_hold(seq, _clock(data.get("clock")), at, seconds))

    def _on_pause_restarted(self, data: dict[str, Any], at: float, seq: int) -> None:
        clock = _clock(data["clock"])
        if clock is None or data["pause_seconds"] != MAX_PAUSE:
            raise ValueError("a restarted pause needs a boot clock and the full pause")
        self.restarts.append((seq, clock.boot))
        self.pauses.append(_hold(seq, clock, at, MAX_PAUSE))
        self.paused_until, self.pause_status = max(self.paused_until, at + MAX_PAUSE), None

    def _on_refused(self, data: dict[str, Any], at: float, seq: int) -> None:
        str(data["reason"])

    def _on_authorization_revoked(self, data: dict[str, Any], at: float, seq: int) -> None:
        self.revoked.add(str(data["authorization_id"]))

    def _on_torn_line_set_aside(self, data: dict[str, Any], at: float, seq: int) -> None:
        self.torn_files.add(str(data["file"]))


def _grant(raw: Any) -> Grant | None:
    if raw is None:
        return None
    return Grant(str(raw["id"]), str(raw["digest"]), float(raw["expires_at"]), int(raw["limit"]))


def _clock(raw: Any) -> BootTime | None:
    """A recorded boot clock, None if none was recorded. Anything malformed raises."""
    if raw is None:
        return None
    boot, seconds = raw["boot"], raw["seconds"]
    if not isinstance(boot, str) or not 0 < len(boot) <= 128:
        raise ValueError("a malformed boot id")
    if isinstance(seconds, bool) or not isinstance(seconds, int | float):
        raise ValueError("malformed boot seconds")
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("boot seconds out of range")
    return BootTime(boot, float(seconds))


def _clock_json(clock: BootTime | None) -> dict[str, Any] | None:
    return None if clock is None else {"boot": clock.boot, "seconds": round(clock.seconds, 6)}


def _seconds(at: str) -> float:
    return datetime.fromisoformat(at).timestamp()


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="microseconds")


class SecLedger:
    """The ledger in one directory. Every method takes the directory's lock."""

    def __init__(
        self,
        directory: Path,
        wall: Wall = time.time,
        boot: BootClock = system_boot,
        exclusive: Exclusive | None = None,
    ) -> None:
        self.directory = directory
        self.wall = wall
        self.boot = boot
        self.exclusive = exclusive  # a lock that reaches every machine sharing the directory
        self._raw = b""
        self._events: list[Event] = []
        self._state = LedgerState()
        self._held: object = None  # the shared lock, while an operation holds it
        try:
            (directory / LOG).stat()
        except FileNotFoundError:
            if not (directory / HEAD).exists():  # else its first event is in the head
                raise LedgerMissingError(directory) from None
        except OSError as exc:
            raise LedgerRefusalError("ledger_inaccessible", str(exc)) from None
        with self._locked():
            pass

    @classmethod
    def create(
        cls,
        directory: Path,
        *,
        ledger_id: str | None = None,
        wall: Wall = time.time,
        boot: BootClock = system_boot,
        exclusive: Exclusive | None = None,
    ) -> SecLedger:
        """A new, empty ledger. Refused where any ledger file is: a ledger is never replaced."""
        directory.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)
        with _exclusive(exclusive) as held:
            descriptor = _lock(directory)
            try:
                left = sorted(p.name for p in directory.iterdir() if p.name.startswith("ledger"))
                if [name for name in left if name != LOCK]:
                    raise LedgerRefusalError(
                        "ledger_exists", f"{directory} already holds {', '.join(left)}"
                    )
                data = {
                    "ledger_id": ledger_id or str(uuid.uuid4()),
                    "policy_limit": POLICY_LIMIT,
                    "nonce": uuid.uuid4().hex,  # a re-created ledger never has the same genesis
                }
                if (scope := _scope(held)) is not None:
                    data["lock_scope"] = scope
                first = make_event(1, _iso(wall()), "ledger_created", data, "0" * 64)
                _still_held(held)
                append(
                    directory / LOG,
                    directory / HEAD,
                    first,
                    FILE_MODE,
                    held=lambda: _still_held(held),
                )
                _still_held(held)
            finally:
                os.close(descriptor)
        return cls(directory, wall, boot, exclusive)

    @property
    def state(self) -> LedgerState:
        """A copy of the current state, read under the lock."""
        with self._locked():
            return copy.deepcopy(self._state)

    @contextmanager
    def _locked(self) -> Generator[LedgerState]:
        with _exclusive(self.exclusive) as held:
            descriptor = _lock(self.directory)
            self._held = held
            try:
                self._refresh(_scope(held))
                yield self._state
                _still_held(held)  # before anyone acts on what was read or written
            finally:
                self._held = None
                os.close(descriptor)

    def _refresh(self, scope: str | None = None) -> None:
        """Bring the state up to the file, verifying every byte that is new or changed.

        ``scope`` is the database of the shared lock held now. A ledger made under another
        database's lock is refused before anything is written: the two would not exclude.
        """
        path = self.directory / LOG
        try:
            raw = read_log(path, self.directory / HEAD)
        except FileNotFoundError:
            raise LedgerMissingError(self.directory) from None
        except OSError as exc:
            raise LedgerRefusalError("ledger_inaccessible", str(exc)) from None
        complete, torn = split_tail(raw)
        try:
            if not complete.startswith(self._raw):
                raise ChainError("the ledger changed under this process")
            last = self._events[-1] if self._events else None
            fresh = parse(complete[len(self._raw) :], after=last, what="ledger")
            state = self._state if self._raw else LedgerState()
            for event in fresh:
                state.apply(event)
            events = [*self._events, *fresh]
            ahead = check_head(self.directory / HEAD, events, what="ledger")
            if ahead is not None:  # written to the head, then a crash came before the log
                state.apply(ahead)
            elif not events:
                raise ChainError("the ledger has no complete event")
        except ChainError as exc:
            self._raw, self._events, self._state = b"", [], LedgerState()
            raise LedgerRefusalError("ledger_corrupt", str(exc)) from None
        if scope is not None and scope != state.lock_scope:
            self._raw, self._events, self._state = b"", [], LedgerState()
            raise LedgerRefusalError(
                "ledger_lock_scope",
                f"the ledger is serialised in {state.lock_scope or 'no database'}, not {scope}",
            )
        try:
            if torn:  # a crash during an append: never acted on, unless the head holds it
                _still_held(self._held)
                set_aside(path, len(complete), torn, FILE_MODE)
            if ahead is not None:  # the head's event, rolled forward into the log
                _still_held(self._held)
                write_synced(path, ahead.line(), APPEND, FILE_MODE)
                complete, events = complete + ahead.line(), [*events, ahead]
            self._raw, self._events, self._state = complete, events, state
            kept = unrecorded(path, state.torn_files)  # this one, and any a crash left unrecorded
        except ChainError as exc:
            _still_held(self._held)  # a writer that lost the lock is told so
            self._raw, self._events, self._state = b"", [], LedgerState()
            raise LedgerRefusalError("ledger_corrupt", str(exc)) from None
        except OSError as exc:  # a refusal, so that no caller retries or sends
            self._raw, self._events, self._state = b"", [], LedgerState()
            raise LedgerRefusalError("ledger_write_failed", str(exc)) from exc
        for name, digest in kept:
            self._append("torn_line_set_aside", {"file": name, "sha256": digest})

    def _append(self, name: str, data: dict[str, Any]) -> Event:
        last = self._events[-1]
        now = max(self.wall(), self._state.last_at)
        event = make_event(last.seq + 1, _iso(now), name, data, last.hash)
        trial = copy.deepcopy(self._state)
        try:
            trial.apply(event)
        except ChainError as exc:
            raise LedgerRefusalError("ledger_refused", str(exc)) from None
        _still_held(self._held)
        try:
            append(
                self.directory / LOG,
                self.directory / HEAD,
                event,
                FILE_MODE,
                held=lambda: _still_held(self._held),
            )
        except BaseException as exc:
            self._raw, self._events, self._state = b"", [], LedgerState()  # read it all again
            if isinstance(exc, OSError):  # a refusal, so that no caller retries or sends
                raise LedgerRefusalError("ledger_write_failed", str(exc)) from exc
            raise
        self._raw += event.line()
        self._events.append(event)
        self._state = trial
        return event

    def _now(self, state: LedgerState) -> float:
        now = self.wall()
        if now < state.last_at - CLOCK_TOLERANCE:
            raise LedgerRefusalError(
                "clock_inconsistent", "the clock is earlier than the ledger's last event"
            )
        return now

    def _boot_now(self, state: LedgerState) -> BootTime:
        """The boot clock, refused if unreadable or behind what this boot already recorded."""
        try:
            clock = self.boot()
        except BootClockError as exc:
            raise LedgerRefusalError("clock_untrusted", str(exc)) from None
        if clock.seconds < state.boots.get(clock.boot, 0.0) - TIMING_TOLERANCE:
            raise LedgerRefusalError(
                "clock_untrusted", f"the boot clock of {clock.boot} is behind the ledger"
            )
        return clock

    def pause(self) -> tuple[float, bool]:
        """Seconds any request must still wait here, and whether a pause from another boot
        will make the next request wait the full pause. Reads only."""
        with self._locked() as state:
            try:
                clock = self._boot_now(state)
            except LedgerRefusalError:
                return 0.0, True
            return state.wait(None, clock, self.wall())

    # Campaigns and runs ------------------------------------------------------------------

    def join(
        self,
        *,
        campaign: str,
        run: str,
        role: str,
        mode: str,
        anchor: str,
        plan_hash: str,
        grant: Grant | None,
        limit: int,
        parent: tuple[str, str] | None = None,
    ) -> Campaign:
        """Enter a run into its campaign, or check it is the run entered before.

        A primary run creates the campaign; a second primary run for it is refused. A
        supplemental run must name the campaign's primary run and its anchor as its parent.
        """
        with self._locked() as state:
            now = self._now(state)
            found = state.campaigns.get(campaign)
            if mode == "real" and (grant is None or grant.id in state.revoked):
                raise LedgerRefusalError("authorization_refused", "no valid authorization")
            if grant is not None and grant.expires_at <= now:
                raise LedgerRefusalError("authorization_expired", grant.id)
            if limit > POLICY_LIMIT:
                raise LedgerRefusalError("campaign_budget", f"{limit} is over {POLICY_LIMIT}")
            entry = found.runs.get(run) if found else None
            if entry is not None and found is not None:
                if (entry.role, entry.anchor, entry.plan_hash) != (role, anchor, plan_hash):
                    raise LedgerRefusalError(
                        "campaign_mismatch", f"run {run} joined with another plan"
                    )
                if grant != entry.grant and grant is not None:
                    self._append(
                        "grant_renewed",
                        {"campaign": campaign, "run": run, "grant": _grant_json(grant)},
                    )
                return copy.deepcopy(self._state.campaigns[campaign])
            if role == "primary" and found is not None:
                raise LedgerRefusalError(
                    "campaign_exists", f"campaign {campaign} already has run {found.primary_run}"
                )
            if role == "supplemental":
                if found is None or parent != (found.primary_run, found.primary_anchor):
                    raise LedgerRefusalError(
                        "campaign_mismatch", f"the parent is not campaign {campaign}'s primary run"
                    )
                if found.mode != mode:
                    raise LedgerRefusalError("campaign_mismatch", "another mode")
            self._append(
                "run_joined",
                {
                    "campaign": campaign,
                    "run": run,
                    "role": role,
                    "mode": mode,
                    "anchor": anchor,
                    "plan_hash": plan_hash,
                    "grant": _grant_json(grant),
                    "limit": min(limit, grant.limit) if grant else limit,
                },
            )
            return copy.deepcopy(self._state.campaigns[campaign])

    def attempts_since(self, moment: float) -> int:
        """The requests sent since ``moment``, over every campaign and process."""
        with self._locked():
            return sum(1 for e in self._events if e.event == "attempt" and _seconds(e.at) >= moment)

    def revoke(self, authorization_id: str) -> None:
        """Withdraw an authorization. It only ever removes permission."""
        with self._locked():
            self._append("authorization_revoked", {"authorization_id": authorization_id})

    # Attempts ----------------------------------------------------------------------------

    def reserve(
        self, *, campaign: str, run: str, holder: str, source: str, host: str, path: str
    ) -> Reservation | float:
        """Record an attempt about to be sent, or return how long to wait first.

        Raises ``LedgerRefusalError`` if the attempt must not be sent at all.
        """
        with self._locked() as state:
            now = self._now(state)
            found = state.campaigns.get(campaign)
            entry = found.runs.get(run) if found else None
            if found is None or entry is None:
                raise LedgerRefusalError("campaign_unknown", f"run {run} is not in {campaign}")
            if found.mode == "real":
                if entry.grant is None or entry.grant.id in state.revoked:
                    raise LedgerRefusalError("authorization_refused", "revoked or missing")
                if entry.grant.expires_at <= now:
                    raise LedgerRefusalError("authorization_expired", entry.grant.id)
            if found.attempts >= found.limit:
                raise LedgerRefusalError(
                    "campaign_budget", f"{found.attempts} of {found.limit} attempts used"
                )
            clock = self._boot_now(state)
            wait, unmeasured = state.wait(holder, clock, now)
            if unmeasured:  # a pause from another boot: its end is unknowable here
                self._append(
                    "pause_restarted", {"clock": _clock_json(clock), "pause_seconds": MAX_PAUSE}
                )
                return max(wait, MAX_PAUSE * (1 + RATE_MARGIN))
            spacing = state.last_attempt_at + MIN_INTERVAL - now
            last = state.last_attempt_clock
            if last is not None and last.boot == clock.boot:
                spacing = max(spacing, last.seconds + MIN_INTERVAL - clock.seconds)
            else:  # another machine's wall clock: it may differ from this one by the margin
                spacing += CROSS_CLOCK_MARGIN
            ready = max(wait, spacing)
            if ready > TIMING_TOLERANCE:
                return ready
            event = self._append(
                "attempt",
                {
                    "campaign": campaign,
                    "run": run,
                    "n": found.attempts + 1,
                    "holder": holder,
                    "source": source,
                    "host": host,
                    "path": path,
                    "clock": _clock_json(clock),
                },
            )
            return Reservation(event.seq, found.attempts + 1)

    def answered(
        self,
        reservation: Reservation,
        *,
        status: int | None = None,
        error: str | None = None,
        pause: float | None = None,
    ) -> None:
        """Record how an attempt ended, with the pause it causes, in one event."""
        with self._locked() as state:
            now = max(self.wall(), state.last_at)
            try:
                clock: BootTime | None = self._boot_now(state)
            except LedgerRefusalError:
                clock = None  # still record the answer; its pause will be restarted in full
            seconds = None if pause is None else min(max(pause, 0.0), MAX_PAUSE)
            until = None if seconds is None else now + seconds
            data = {"attempt": reservation.seq, "status": status, "error": error}
            pause_data = {"pause_until": until, "pause_seconds": seconds}
            self._append("answered", {**data, **pause_data, "clock": _clock_json(clock)})

    def refused(self, *, campaign: str, run: str, source: str, reason: str, host: str) -> None:
        """Record a request the gate refused before sending. It uses no budget."""
        with self._locked():
            data = {"campaign": campaign, "run": run, "source": source, "host": host}
            self._append("refused", {**data, "reason": reason})


def ledger_identity(directory: Path) -> tuple[str, str, str]:
    """The ledger's id, genesis and lock scope, read without its lock and without repairing
    anything: for a reader that must not write. Raises ``ChainError`` or ``OSError``."""
    events = parse(split_tail((directory / LOG).read_bytes())[0], what="ledger")
    if not events or events[0].event != "ledger_created":
        raise ChainError("the ledger does not begin with its creation")
    first = events[0]
    return str(first.data["ledger_id"]), first.hash, str(first.data.get("lock_scope", ""))


def _grant_json(grant: Grant | None) -> dict[str, Any] | None:
    if grant is None:
        return None
    return {
        "id": grant.id,
        "digest": grant.digest,
        "expires_at": grant.expires_at,
        "limit": grant.limit,
    }


def _scope(held: object) -> str | None:
    scope = getattr(held, "scope", None)
    return None if scope is None else str(scope)


@contextmanager
def _exclusive(factory: Exclusive | None) -> Generator[object]:
    """The lock shared with other machines, if the ledger has one. Failing to take it refuses."""
    if factory is None:
        yield None
        return
    try:
        held = factory()
        held.__enter__()
    except LedgerRefusalError:
        raise
    except Exception as exc:  # the message may name the database: give the kind only
        raise LedgerRefusalError(
            "ledger_lock_unavailable", f"the shared ledger lock: {type(exc).__name__}"
        ) from None
    try:
        _check_clock(held)
        yield held
    finally:
        held.__exit__(None, None, None)


def _still_held(held: object) -> None:
    """Refuse unless the shared lock is still held, asking the server (``SecLock``).

    No shared lock (``None``: a mock ledger, held by ``flock`` alone) needs no check. A lock
    that cannot be asked is refused, never trusted: a wrapper that hid ``assert_held``
    would otherwise turn every check off without a sound.
    """
    if held is None:
        return
    check = getattr(held, "assert_held", None)
    if not callable(check):
        raise LedgerRefusalError("ledger_lock_lost", "the shared ledger lock cannot be verified")
    try:
        check()
    except Exception as exc:  # only its kind: its message may name the database
        raise LedgerRefusalError(
            "ledger_lock_lost", f"the shared ledger lock is no longer held: {type(exc).__name__}"
        ) from None


def _check_clock(held: object) -> None:
    """Refuse when this machine's wall clock is too far from the database server's.

    Two machines that share the ledger also share that server, so each within
    ``MAX_CLOCK_OFFSET`` of it keeps them within ``CROSS_CLOCK_MARGIN`` of each other.
    """
    offset = getattr(held, "clock_offset", None)
    if offset is None:
        return
    spread = abs(float(offset)) + float(getattr(held, "clock_uncertainty", 0.0))
    if spread > MAX_CLOCK_OFFSET:
        raise LedgerRefusalError(
            "clock_disagrees",
            f"this clock is {float(offset):+.3f} s from the database server's; "
            f"at most {MAX_CLOCK_OFFSET} s is allowed",
        )


def _lock(directory: Path) -> int:
    """An exclusive lock on the ledger's directory, waited for at most ``LOCK_WAIT``."""
    try:
        descriptor = os.open(directory / LOCK, os.O_RDWR | os.O_CREAT, FILE_MODE)
    except OSError as exc:
        raise LedgerRefusalError("ledger_inaccessible", str(exc)) from None
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return descriptor
        except BlockingIOError:
            if time.monotonic() > deadline:
                os.close(descriptor)
                raise LedgerRefusalError("ledger_busy", "the ledger stayed locked") from None
            time.sleep(0.005)


class CampaignGuard:
    """One gateway's view of the ledger: its campaign, its run, and itself as holder.

    ``network_allowed`` says whether the ledger records a valid authorization for this run
    in a real campaign. Nothing a caller passes can make it true.
    """

    def __init__(self, ledger: SecLedger, campaign: str, run: str) -> None:
        self.ledger = ledger
        self.campaign = campaign
        self.run = run
        self.holder = uuid.uuid4().hex

    @property
    def network_allowed(self) -> bool:
        state = self.ledger.state
        found = state.campaigns.get(self.campaign)
        entry = found.runs.get(self.run) if found else None
        if found is None or entry is None or found.mode != "real" or entry.grant is None:
            return False
        live = entry.grant.expires_at > self.ledger.wall()
        return live and entry.grant.id not in state.revoked

    def remaining(self) -> int:
        found = self.ledger.state.campaigns.get(self.campaign)
        return 0 if found is None else max(found.limit - found.attempts, 0)

    def reserve(self, source: str, host: str, path: str) -> Reservation | float:
        return self.ledger.reserve(
            campaign=self.campaign,
            run=self.run,
            holder=self.holder,
            source=source,
            host=host,
            path=path,
        )

    def answered(
        self,
        reservation: Reservation,
        *,
        status: int | None = None,
        error: str | None = None,
        pause: float | None = None,
    ) -> None:
        self.ledger.answered(reservation, status=status, error=error, pause=pause)

    def refused(self, source: str, reason: str, host: str) -> None:
        self.ledger.refused(
            campaign=self.campaign, run=self.run, source=source, reason=reason, host=host
        )
