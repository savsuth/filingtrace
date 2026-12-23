"""Hypothesis transitions, the claim validator, and how numbers are shown."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

import pytest

from weekly_intel.publish.format import format_change, format_value
from weekly_intel.reason.hypotheses import Judgment, judge, status_after
from weekly_intel.reason.synthesis import Evidence, ModelClaim, check_claim, numbers

S: Judgment = "supports"
C: Judgment = "contradicts"
N: Judgment = "neutral"


@pytest.mark.parametrize(
    ("low", "high", "comparison", "expected"),
    [
        ("0.31", "0.33", "above", S),
        ("0.27", "0.29", "above", C),
        ("0.29", "0.31", "above", N),
        ("0.30", "0.31", "above", N),
        ("0.27", "0.29", "below", S),
        ("0.31", "0.33", "below", C),
    ],
)
def test_a_quarter_is_judged_on_its_whole_interval(
    low: str, high: str, comparison: Literal["above", "below"], expected: Judgment
) -> None:
    assert judge(Decimal(low), Decimal(high), comparison, Decimal("0.30")) == expected


@pytest.mark.parametrize(
    ("previous", "judgments", "expected"),
    [
        ("emerging", [S], "strengthening"),
        ("strengthening", [S, S, S, S], "supported"),
        ("strengthening", [S, C], "weakening"),
        ("weakening", [S, C, C], "unsupported"),
        ("weakening", [S, S, S, S, C, C], "reversed"),
        ("reversed", [S, S, S, S, C, C, C], "reversed"),
        ("unsupported", [C, C, S], "strengthening"),
        ("supported", [S, S, S, S, N], "supported"),
        ("emerging", [C, C], "unsupported"),
    ],
)
def test_status_transitions(previous: str, judgments: list[Judgment], expected: str) -> None:
    assert status_after(previous, judgments) == expected


@pytest.mark.parametrize(
    ("value", "unit", "shown"),
    [
        ("0.12345", "ratio", "12.3%"),
        ("-0.0004", "ratio", "0.0%"),
        ("-0.051", "ratio", "-5.1%"),
        ("1456000000", "USD", "$1.5 billion"),
        ("-999000000", "USD", "-$999.0 million"),
    ],
)
def test_display(value: str, unit: str, shown: str) -> None:
    assert format_value(Decimal(value), unit) == shown


def test_a_ratio_moves_by_percentage_points() -> None:
    assert format_change(Decimal("-0.052"), "ratio") == "5.2 percentage points"


INDEX = {
    "M1": Evidence(frozenset({"ZALDR"}), frozenset({"39.0%", "3", "2026"})),
    "M2": Evidence(frozenset({"ZBRCH"}), frozenset({"24.0%"})),
}


def claim(**changes: Any) -> ModelClaim:
    values: dict[str, Any] = {
        "section": 4,
        "label": "interpretation",
        "ticker": None,
        "confidence": "low",
        "text": "Margins of 39.0% and 24.0% may reflect different cost pressure.",
        "evidence": ("M1", "M2"),
    }
    return ModelClaim(**{**values, **changes})


def test_a_supported_claim_passes() -> None:
    assert check_claim(claim(), INDEX) is None


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"evidence": ()}, "no evidence"),
        ({"evidence": ("M1", "M9")}, "M9"),
        ({"evidence": ("M1",)}, "24.0%"),
        ({"text": "Its margin may fall 15.0 percentage points."}, "15.0 percentage points"),
        ({"text": "Its margin of 39% may hold."}, "39%"),
        ({"text": "It may be about half as profitable."}, "in words"),
        ({"text": "Margins will recover."}, "certain"),
        ({"text": "This may be a reason to buy."}, "advice"),
        ({"ticker": "ZALDR"}, "another company"),
        ({"section": 5}, "section 5"),
        ({"label": "fact"}, "may not label"),
    ],
)
def test_an_unsupported_claim_is_refused(changes: dict[str, Any], problem: str) -> None:
    refusal = check_claim(claim(**changes), INDEX)

    assert refusal is not None
    assert problem in refusal


def test_scale_and_sign_are_part_of_a_number() -> None:
    assert numbers("fell to -5.1% from $1.5 billion") == {"-5.1%", "$1.5 billion"}
    assert numbers("5 million") != numbers("5%")
