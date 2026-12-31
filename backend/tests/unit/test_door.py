"""Who may change a person's own copy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from weekly_intel.onboard.door import Door, TooManyAttemptsError, WrongPasswordError, is_local

PASSWORD = "correct horse battery"
START = datetime(2026, 12, 31, 12, tzinfo=UTC)


class Clock:
    now = START

    def __call__(self) -> datetime:
        return self.now


@pytest.mark.parametrize("host", ["localhost", "localhost:8080", "127.0.0.1:8080", "[::1]:8080"])
def test_on_the_owners_computer_nothing_is_asked(host: str) -> None:
    assert is_local(host)
    assert Door(bound_to="127.0.0.1", password=None, now=Clock()).access(host, "") == "allowed"


@pytest.mark.parametrize(
    "host",
    ["", "filings.example.org", "192.168.1.20:8080", "localhost.example.org", "127.0.0.1.nip.io"],
)
def test_by_any_other_name_nothing_can_be_changed_without_a_password(host: str) -> None:
    """A tunnel, another machine, or a page whose own name points to this computer."""
    assert Door(bound_to="127.0.0.1", password=None, now=Clock()).access(host, "") == "off"


def test_a_site_that_others_reach_is_closed_even_by_a_local_name() -> None:
    """Whoever sends the request chooses the name in it."""
    assert Door(bound_to="0.0.0.0", password=None, now=Clock()).access("localhost", "") == "off"  # noqa: S104


def test_the_password_opens_for_a_month() -> None:
    clock = Clock()
    door = Door(bound_to="0.0.0.0", password=PASSWORD, now=clock)  # noqa: S104
    assert door.access("filings.example.org", "") == "password"
    assert door.access("localhost", "") == "password"
    token = door.sign_in(PASSWORD)
    assert PASSWORD not in token
    assert door.access("filings.example.org", token) == "allowed"
    until, _, signature = token.partition(".")
    for forged in (
        f"{int(until) + 1}.{signature}",
        f"{until}.",
        until,
        ".",
        "é.é",
        "9" * 30,
    ):
        assert door.access("filings.example.org", forged) == "password"
    other = Door(bound_to="0.0.0.0", password=PASSWORD + "!", now=clock)  # noqa: S104
    assert other.access("filings.example.org", token) == "password"
    clock.now += timedelta(days=30)
    assert door.access("filings.example.org", token) == "password"


def test_guessing_is_slowed_down() -> None:
    clock = Clock()
    door = Door(bound_to="0.0.0.0", password=PASSWORD, now=clock)  # noqa: S104
    for _ in range(5):
        with pytest.raises(WrongPasswordError):
            door.sign_in("guess")
    with pytest.raises(TooManyAttemptsError):
        door.sign_in(PASSWORD)
    clock.now += timedelta(minutes=1)
    assert door.sign_in(PASSWORD)


def test_a_short_password_is_refused_without_repeating_it() -> None:
    with pytest.raises(ValueError, match="at least 12") as refused:
        Door(bound_to="0.0.0.0", password="hunter2", now=Clock())  # noqa: S104
    assert "hunter2" not in str(refused.value)


def test_without_a_password_no_password_is_correct() -> None:
    with pytest.raises(WrongPasswordError):
        Door(bound_to="0.0.0.0", password=None, now=Clock()).sign_in("")  # noqa: S104
