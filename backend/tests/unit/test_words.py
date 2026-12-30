"""The sentences that every page shares."""

from __future__ import annotations

from typing import Any

import pytest

from tests.conftest import REPO_DIR
from weekly_intel.analyze.config import load_metrics
from weekly_intel.publish import words


def move(name: str, now: str, before: str | None = None, **more: str) -> dict[str, Any]:
    return {
        "ticker": "A",
        "name": name,
        "against": "year_ago" if before else "zero",
        "direction": "rose",
        "shown_change": "",
        "now": {"shown": now, "quarter": "Q2 FY2027"},
        "before": {"shown": before} if before else None,
        **more,
    }


def test_days_are_written_one_way() -> None:
    assert words.day("2026-10-05") == "October 5, 2026"
    assert words.span("2026-07-27", "2026-10-25") == "July 27 to October 25, 2026"
    assert words.span("2025-12-01", "2026-02-28") == "December 1, 2025 to February 28, 2026"
    assert words.days_in_words("as of 2026-06-30") == "as of June 30, 2026"
    assert words.months("2026Q4") == "October to December 2026"


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        (
            move("Capital expenditure growth minus revenue growth", "118.6 percentage points"),
            "capital expenditure grew 118.6 percentage points faster than revenue in Q2 FY2027",
        ),
        (
            move("Inventory growth minus revenue growth", "-13.1 percentage points"),
            "inventory grew 13.1 percentage points more slowly than revenue in Q2 FY2027",
        ),
        (
            move("Change in diluted shares, year over year", "-3.1%"),
            "diluted shares fell 3.1% from a year earlier in Q2 FY2027",
        ),
        (
            move("Net margin", "39.7%", "35.7%", shown_change="4.0 percentage points"),
            "net margin rose 4.0 percentage points to 39.7% in Q2 FY2027, "
            "from 35.7% a year earlier",
        ),
        (
            move("Cash conversion, last four quarters", "2.9x", "1.4x", shown_change="1.4x"),
            "four-quarter cash conversion rose to 2.9x in Q2 FY2027, from 1.4x a year earlier",
        ),
    ],
)
def test_a_move_is_one_plain_clause(said: dict[str, Any], expected: str) -> None:
    assert words.clause(said) == expected


def test_no_measure_is_named_in_shorthand() -> None:
    for metric in load_metrics(REPO_DIR / "config").metrics:
        for short in ("YoY", "QoQ", "Capex", "R&D", " less "):
            assert short not in metric.name
        assert "," not in words.in_prose(metric.name)


def test_a_value_that_is_itself_a_change_carries_its_sign() -> None:
    moves = [move("Change in diluted shares, year over year", v) for v in ("3.1%", "-2.1%", "0.0%")]

    assert words.amounts(moves, {"A": "Alder"}) == ["Alder +3.1%", "Alder -2.1%", "Alder 0.0%"]
