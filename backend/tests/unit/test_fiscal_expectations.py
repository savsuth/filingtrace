"""The independent fiscal-year-end table and its comparator (PLAN.md 1.6).

These tests check the fixture and the comparison rules with hand-made detected values.
The comparison against values detected from real filings is added with the extractor.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import REPO_DIR
from tests.fiscal_expectations import Detected, in_window, load_expected, mismatches
from weekly_intel.universe import load_universe


def test_fixture_covers_exactly_the_configured_universe() -> None:
    tickers = {c.ticker for c in load_universe(REPO_DIR / "config").companies}

    assert set(load_expected()) == tickers


def test_only_52_53_week_companies_have_a_date_window() -> None:
    for expected in load_expected().values():
        fixed = expected.window[0] == expected.window[1]
        assert fixed != expected.week_based, expected.ticker
        assert ("52/53-week" in expected.plan_text) == expected.week_based, expected.ticker


@pytest.mark.parametrize(
    ("ticker", "mmdd", "week_based"),
    [
        ("NVDA", "0126", True),  # last Sunday of January
        ("AVGO", "1029", True),  # "around early November" includes late October
        ("ADBE", "1201", True),
        ("MSFT", "0630", False),
        ("WMT", "0131", False),
    ],
)
def test_plausible_detected_values_match(ticker: str, mmdd: str, week_based: bool) -> None:
    expected = load_expected()[ticker]

    assert mismatches(expected, Detected(ticker, mmdd, week_based)) == []


def test_wrong_month_is_reported_not_accepted() -> None:
    expected = load_expected()["ORCL"]

    problems = mismatches(expected, Detected("ORCL", "0630", week_based=False))

    assert problems == ["ORCL: fiscal year end 0630 is outside 0531-0531 ('May 31')"]


def test_calendar_kind_mismatch_is_reported() -> None:
    expected = load_expected()["NVDA"]

    problems = mismatches(expected, Detected("NVDA", "0131", week_based=False))

    assert problems == [
        "NVDA: detected a calendar-month fiscal year, expected 'Late January (52/53-week)'"
    ]


def test_window_may_wrap_the_year_end() -> None:
    assert in_window("1230", ("1225", "0105"))
    assert in_window("0103", ("1225", "0105"))
    assert not in_window("0110", ("1225", "0105"))


def test_malformed_fixture_values_are_refused(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        'companies:\n  X: {plan_text: "x", window: ["1332", "0101"], week_based: false}\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="MMDD"):
        load_expected(bad)
