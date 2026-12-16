"""Compare detected fiscal calendars with the hand-written expectations from PLAN.md 1.6.

The expectations live in ``tests/fixtures/expected_fiscal_year_ends.yaml``. The detected
values come from the pipeline (``dei:CurrentFiscalYearEndDate`` and the length of reported
fiscal years). Mismatches are returned, never corrected.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast

import yaml

FIXTURE = Path(__file__).parent / "fixtures" / "expected_fiscal_year_ends.yaml"


@dataclass(frozen=True)
class Expected:
    ticker: str
    plan_text: str
    window: tuple[str, str]
    week_based: bool


@dataclass(frozen=True)
class Detected:
    ticker: str
    year_end_mmdd: str
    week_based: bool


def load_expected(path: Path = FIXTURE) -> dict[str, Expected]:
    with path.open(encoding="utf-8") as handle:
        document = cast("dict[str, dict[str, dict[str, object]]]", yaml.safe_load(handle))
    expected: dict[str, Expected] = {}
    for ticker, row in document["companies"].items():
        start, end = cast("list[str]", row["window"])
        for mmdd in (start, end):
            _validate_mmdd(mmdd)
        expected[ticker] = Expected(
            ticker=ticker,
            plan_text=str(row["plan_text"]),
            window=(start, end),
            week_based=bool(row["week_based"]),
        )
    return expected


def _validate_mmdd(value: str) -> None:
    if len(value) != 4 or not value.isdigit():
        raise ValueError(f"not an MMDD value: {value!r}")
    month, day = int(value[:2]), int(value[2:])
    if not (1 <= month <= 12 and 1 <= day <= 31):
        raise ValueError(f"not an MMDD value: {value!r}")


def in_window(mmdd: str, window: tuple[str, str]) -> bool:
    """True when ``mmdd`` lies in the inclusive window; windows may wrap past 31 December."""
    _validate_mmdd(mmdd)
    start, end = window
    if start <= end:
        return start <= mmdd <= end
    return mmdd >= start or mmdd <= end


def mismatches(expected: Expected, detected: Detected) -> list[str]:
    """Human-readable differences between the expected and the detected calendar."""
    problems: list[str] = []
    if not in_window(detected.year_end_mmdd, expected.window):
        problems.append(
            f"{expected.ticker}: fiscal year end {detected.year_end_mmdd} is outside "
            f"{expected.window[0]}-{expected.window[1]} ({expected.plan_text!r})"
        )
    if detected.week_based != expected.week_based:
        kind = "52/53-week" if detected.week_based else "calendar-month"
        problems.append(
            f"{expected.ticker}: detected a {kind} fiscal year, expected {expected.plan_text!r}"
        )
    return problems
