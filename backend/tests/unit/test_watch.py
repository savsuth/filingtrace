"""When the background program checks: once a day, and soon after the computer is back."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from weekly_intel.onboard.update import Checked, NewFiling
from weekly_intel.onboard.watch import STATE, is_due, record_check, summary, watch

START = datetime(2027, 1, 4, 9, tzinfo=UTC)


class Day:
    """A clock that moves only while the program sleeps."""

    def __init__(self, data: Path) -> None:
        self.data, self.now, self.ready = data, START, None
        self.checks: list[datetime] = []
        self.said: list[str] = []
        self.outcomes: list[Checked | Exception] = []

    def check(self) -> Checked:
        self.checks.append(self.now)
        outcome = self.outcomes.pop(0) if self.outcomes else Checked(companies=2)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def run(self, hours: float, waiting: str | None = None) -> list[float]:
        """Hours after the start at which it checked."""
        watch(
            self.data,
            self.check,
            lambda: waiting,
            now=lambda: self.now,
            sleep=self.sleep,
            say=self.said.append,
            problems=(ValueError,),
            rounds=round(hours * 12),
        )
        return [(c - START) / timedelta(hours=1) for c in self.checks]


@pytest.fixture
def day(tmp_path: Path) -> Day:
    return Day(tmp_path)


def test_it_checks_at_once_and_then_once_a_day(day: Day) -> None:
    assert day.run(73) == [0, 24, 48, 72]


def test_starting_it_again_does_not_check_again(day: Day) -> None:
    day.run(1)
    day.run(1)
    assert len(day.checks) == 1


def test_a_computer_that_was_off_catches_up_at_once(day: Day) -> None:
    day.run(1)
    day.now += timedelta(days=9)
    day.run(1)
    assert len(day.checks) == 2


@pytest.mark.parametrize("outcome", [ValueError("no network"), Checked(1, [], {"ABC": "why"})])
def test_a_check_that_failed_is_tried_in_an_hour(day: Day, outcome: Checked | Exception) -> None:
    day.outcomes = [Checked(companies=1), outcome]
    assert day.run(50) == [0, 24, 25, 49]


def test_nothing_is_checked_before_setup_and_it_is_said_once(day: Day) -> None:
    assert day.run(48, waiting="run wi setup") == []
    assert day.said == ["waiting: run wi setup"]
    assert len(day.run(1)) == 1


def test_an_unforeseen_failure_is_not_hidden(day: Day) -> None:
    day.outcomes = [KeyError("a mistake")]
    with pytest.raises(KeyError):
        day.run(1)


def test_a_damaged_note_or_a_changed_clock_means_a_check(tmp_path: Path) -> None:
    (tmp_path / STATE).write_text("{")
    assert is_due(tmp_path, START)
    record_check(tmp_path, START, complete=True)
    assert not is_due(tmp_path, START + timedelta(hours=23))
    assert is_due(tmp_path, START - timedelta(days=30))


def test_the_summary_names_what_arrived_and_what_did_not() -> None:
    new = [NewFiling("ABC", "10-Q", date(2027, 3, 31), date(2027, 4, 28))]
    assert summary(Checked(2, new, {"XYZ": "no answer"})) == (
        "ABC: added its 10-Q for the period to 2027-03-31\nXYZ: not checked: no answer"
    )
    assert summary(Checked(2)) == "no new filings, 2 companies checked"
