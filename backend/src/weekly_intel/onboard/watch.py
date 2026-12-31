"""The background program: a check for new filings once a day, for as long as it runs.

When the last check was is written in the data directory, and the clock is read every few
minutes. So a computer that was off or asleep checks soon after it is back, and starting the
program twice in a day checks once.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from weekly_intel.durable import replace_file
from weekly_intel.onboard.add import Say
from weekly_intel.onboard.update import Checked

STATE = "last-check.json"
EVERY = timedelta(days=1)
AGAIN = timedelta(hours=1)  # after a check that did not finish
LOOK = 300.0  # seconds between two looks at the clock


@dataclass(frozen=True)
class LastCheck:
    tried: datetime
    finished: datetime | None  # the last one that went through for every company

    def next(self) -> datetime:
        if self.finished is not None and self.finished >= self.tried:
            return self.finished + EVERY
        return self.tried + AGAIN


def read_last_check(data: Path) -> LastCheck | None:
    try:
        found = json.loads((data / STATE).read_text("utf-8"))
        finished = found["finished"]
        return LastCheck(
            datetime.fromisoformat(found["tried"]),
            datetime.fromisoformat(finished) if finished else None,
        )
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return None  # no check yet, or a damaged note: check now, which costs little


def record_check(data: Path, now: datetime, *, complete: bool) -> None:
    before = read_last_check(data)
    finished = now if complete else (before.finished if before else None)
    note = {"tried": now.isoformat(), "finished": finished.isoformat() if finished else None}
    replace_file(data / STATE, (json.dumps(note, indent=2) + "\n").encode())


def is_due(data: Path, now: datetime) -> bool:
    last = read_last_check(data)
    # A note from the future means that the clock was changed.
    return last is None or now >= last.next() or last.tried > now


def watch(
    data: Path,
    check: Callable[[], Checked],
    ready: Callable[[], str | None],
    *,
    now: Callable[[], datetime],
    sleep: Callable[[float], None],
    say: Say,
    problems: tuple[type[Exception], ...],
    rounds: int | None = None,
) -> None:
    """Check whenever a check is due. ``ready`` says what is still missing, if anything is:
    until setup is done, nothing is asked of SEC. ``problems`` are the failures after which
    another attempt can succeed."""
    told: str | None = None
    while rounds is None or rounds > 0:
        waiting = ready()
        if waiting is not None and waiting != told:
            say(f"waiting: {waiting}")
        told = waiting
        if waiting is None and is_due(data, now()):
            say(f"checking for new filings, {now():%Y-%m-%d %H:%M} UTC")
            complete = False
            try:
                checked = check()
                complete = not checked.failed
                say(summary(checked))
            except problems as exc:
                say(f"the check did not finish: {exc}")
            record_check(data, now(), complete=complete)
            if not complete:
                say("another attempt follows in an hour")
        if rounds is not None:
            rounds -= 1
        sleep(LOOK)


def summary(checked: Checked) -> str:
    lines = [f"{f.ticker}: added its {f.form} for the period to {f.period}" for f in checked.new]
    lines += [f"{ticker}: not checked: {why}" for ticker, why in checked.failed.items()]
    if not lines:
        companies = "1 company" if checked.companies == 1 else f"{checked.companies} companies"
        lines = [f"no new filings, {companies} checked"]
    return "\n".join(lines)
