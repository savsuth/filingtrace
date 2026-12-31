"""What the site asks for, done one thing at a time, in turn with the daily check."""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from typing import Literal

from weekly_intel.onboard.add import (
    YEARS,
    Added,
    Installation,
    Say,
    add_company,
    remove_company,
)
from weekly_intel.onboard.update import Checked, check_for_filings
from weekly_intel.onboard.watch import summary

KEPT = 5  # finished jobs that the site still shows
MOST_WAITING = 20
Kind = Literal["add", "remove"]
Open = Callable[[], AbstractContextManager[Installation]]
log = logging.getLogger(__name__)


class TooManyError(RuntimeError):
    """The queue is full."""


@dataclass
class Job:
    id: int
    kind: Kind
    company: str
    years: int = YEARS
    state: Literal["waiting", "running", "done", "failed"] = "waiting"
    ticker: str | None = None  # once known: the company may be given by its SEC number
    steps: list[str] = field(default_factory=list[str])
    problem: str | None = None


class Worker:
    """One thread runs ``watch`` with ``wait`` as its sleep, so jobs fill the time between two
    checks. Jobs are kept in memory only: after a restart, one that did not finish is asked for
    again and continues with what was downloaded."""

    def __init__(self, opened: Open, problems: tuple[type[Exception], ...], say: Say) -> None:
        self._open, self._problems, self._say = opened, problems, say
        self._queue: queue.Queue[Job] = queue.Queue()
        self._lock = threading.Lock()
        self._jobs: list[Job] = []
        self._made = 0
        self._checking = False
        self._result: str | None = None

    def ask(self, kind: Kind, company: str, years: int = YEARS) -> Job:
        """Put a job in the queue, unless the same one is there."""
        with self._lock:
            open_jobs = [j for j in self._jobs if j.state in ("waiting", "running")]
            for job in open_jobs:
                if (job.kind, job.company, job.years) == (kind, company, years):
                    return replace(job)
            if len(open_jobs) >= MOST_WAITING:
                raise TooManyError(f"{MOST_WAITING} requests are waiting. Try again later")
            self._made += 1
            job = Job(self._made, kind, company, years)
            self._jobs.append(job)
            self._queue.put(job)
            return replace(job)

    def jobs(self) -> list[Job]:
        """The newest last. A copy, so that a reader never sees one half changed."""
        with self._lock:
            return [replace(j, steps=list(j.steps)) for j in self._jobs]

    @property
    def checking(self) -> bool:
        return self._checking

    @property
    def result(self) -> str | None:
        """What the last check since the start found."""
        return self._result

    def check(self) -> Checked:
        self._checking = True
        try:
            with self._open() as at:  # opened anew each day, so nothing goes stale
                checked = check_for_filings(at, say=self._say)
            self._result = summary(checked)
            return checked
        finally:
            self._checking = False

    def wait(self, seconds: float) -> None:
        """Sleep, but do what is asked for meanwhile."""
        until = time.monotonic() + seconds
        while (left := until - time.monotonic()) > 0:
            try:
                job = self._queue.get(timeout=left)
            except queue.Empty:
                return
            self._do(job)

    def _do(self, job: Job) -> None:
        def say(line: str) -> None:
            self._say(line)
            with self._lock:
                job.steps.append(line)

        self._set(job, state="running")
        self._say(f"{job.kind} {job.company}")
        try:
            with self._open() as at:
                if job.kind == "remove":
                    remove_company(at, job.company)
                    self._set(job, ticker=job.company)
                else:
                    added = add_company(at, job.company, years=job.years, say=say)
                    self._set(job, ticker=added.ticker)
                    for line in notes(added):
                        say(line)
        except self._problems as exc:
            self._say(f"refused: {exc}")
            self._set(job, state="failed", problem=str(exc))
        except Exception:  # the next job and the daily check go on
            log.exception("%s %s", job.kind, job.company)
            self._set(job, state="failed", problem="an unexpected error, which is in the log")
        else:
            self._set(job, state="done")

    def _set(self, job: Job, **changes: object) -> None:
        with self._lock:
            for name, value in changes.items():
                setattr(job, name, value)
            finished = [j for j in self._jobs if j.state in ("done", "failed")]
            for old in finished[:-KEPT]:
                self._jobs.remove(old)


def notes(added: Added) -> list[str]:
    """What a person should know about a company that was added."""
    lines = [
        f"{added.filings} filings, the latest for the period to {added.latest}",
        f"the latest quarter has {added.newest[0]} of {added.newest[1]} measures; the reports "
        "do not support the others",
    ]
    if added.unread:
        lines.append(f"{added.unread} filings could not be read")
    if added.financial:
        lines.append(
            "this is a financial company but not a bank, so several measures do not suit it"
        )
    return lines
