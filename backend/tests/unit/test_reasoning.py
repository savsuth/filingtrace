"""How hypotheses are evaluated, the claim validator, and how numbers are shown."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from itertools import product
from typing import Any, Literal

import pytest
from pydantic import ValidationError

from tests.conftest import REPO_DIR
from weekly_intel.analyze.config import load_metrics
from weekly_intel.publish.format import count_of, format_change, format_value
from weekly_intel.reason.hypotheses import (
    RESOLVED,
    HypothesisConfig,
    Judgment,
    Observation,
    Resolution,
    evaluate,
    explained,
    judge,
)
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


FAR = Resolution(confirm_after=90, reject_after=90, by=date(2040, 12, 31))
NEAR = Resolution(confirm_after=3, reject_after=3, by=date(2040, 12, 31))


def quarters(
    judgments: list[Judgment], kind: Literal["test", "background", "indicator"] = "test"
) -> list[Observation]:
    return [Observation(kind, j, date(2026 + i, 3, 31)) for i, j in enumerate(judgments)]


@pytest.mark.parametrize(
    ("judgments", "expected"),
    [
        ([], "emerging"),
        ([S], "strengthening"),
        ([S, S, S, S], "supported"),
        ([S, C], "weakening"),
        ([S, C, C], "unsupported"),
        ([S, S, S, S, C, C], "reversed"),
        ([S, S, S, S, C, C, C], "reversed"),
        ([C, C, S], "strengthening"),
        ([S, S, S, S, N], "supported"),
        ([S, S, S, S, C, N, C], "weakening"),  # an undecided quarter breaks the row
        ([C, C], "unsupported"),
        ([N], "emerging"),
    ],
)
def test_status_transitions(judgments: list[Judgment], expected: str) -> None:
    assert evaluate(quarters(judgments), FAR).status == expected


@pytest.mark.parametrize(
    ("judgments", "expected"),
    [
        ([S, S, S], "confirmed"),
        ([S, C, S, S], "confirmed"),
        ([S, C, C, S, C], "rejected"),
        ([S, S, S, C, C, C], "confirmed"),  # settled: later quarters are not evidence
        ([S, S, N, C, C], "unsupported"),
    ],
)
def test_the_count_set_in_advance_settles_it(judgments: list[Judgment], expected: str) -> None:
    assert evaluate(quarters(judgments), NEAR).status == expected


def test_an_undecided_hypothesis_ends_with_its_horizon() -> None:
    open_one = evaluate(quarters([S, C]), NEAR, past_deadline=True)
    settled = evaluate(quarters([S, S, S]), NEAR, past_deadline=True)

    assert (open_one.status, open_one.confidence) == ("inconclusive", "low")
    assert "1 quarter supporting and 1 contradicting" in open_one.reason
    assert settled.status == "confirmed"


def test_what_was_known_when_it_was_written_proves_nothing() -> None:
    known = evaluate(quarters([S, S, S, S, S], "background"), NEAR)

    assert (known.status, known.supporting) == ("emerging", 0)


def test_confidence_needs_quarters_that_agree() -> None:
    def confidence(judgments: list[Judgment]) -> str:
        return evaluate(quarters(judgments), FAR).confidence

    assert confidence([S]) == "low"
    assert confidence([S, S]) == "medium"
    assert confidence([S, S, S, S]) == "high"
    assert confidence([C, C, C, S]) == "low"  # strengthening, against most of its history
    assert confidence([S, S, C, C]) == "low"
    assert confidence([C, C, C, C]) == "high"  # confidence is in the status, not in the claim


def test_an_indicator_lowers_confidence_and_never_the_status() -> None:
    tests = quarters([S, S, S, S])
    against = Observation("indicator", C, date(2030, 1, 1), "AMD/revenue")
    since = Observation("indicator", S, date(2030, 4, 1), "AMD/revenue")

    alone, doubted = evaluate(tests, FAR), evaluate([*tests, against], FAR)
    assert (alone.status, alone.confidence) == ("supported", "high")
    assert (doubted.status, doubted.confidence) == ("supported", "medium")
    assert "in conflict with the status: 1" in doubted.reason
    assert evaluate([*tests, against, since], FAR).confidence == "high"  # its latest word counts


def test_evidence_gives_the_same_answer_in_any_order() -> None:
    """Every history of up to seven quarters."""
    for length in range(8):
        for judgments in product((S, C, N), repeat=length):
            ordered = quarters(list(judgments))
            result = evaluate(ordered, NEAR)
            settled = result.supporting == 3 or result.contradicting == 3

            assert evaluate(reversed(ordered), NEAR) == result
            assert (result.status in RESOLVED) == settled


VALID: dict[str, Any] = {
    "slug": "a-claim",
    "ticker": "NVDA",
    "statement": "Something measurable.",
    "mechanism": "A reason.",
    "metric": "operating_margin",
    "comparison": "above",
    "threshold": "0.3",
    "identified_on": date(2026, 10, 1),
    "since": date(2026, 1, 1),
    "resolution": {"confirm_after": 4, "reject_after": 2, "by": date(2027, 12, 31)},
}


@pytest.mark.parametrize(
    "changes",
    [
        {"resolution": {**VALID["resolution"], "confirm_after": 1}},
        {"resolution": {**VALID["resolution"], "by": date(2026, 9, 30)}},
        {"resolution": None},
        {"identified_on": None},
        {"indicators": [{"metric": "operating_margin", "comparison": "below", "threshold": "0.5"}]},
    ],
)
def test_a_hypothesis_without_a_fair_test_is_refused(changes: dict[str, Any]) -> None:
    assert HypothesisConfig.model_validate(VALID).ticker == "NVDA"
    with pytest.raises(ValidationError):
        HypothesisConfig.model_validate({**VALID, **changes})


@pytest.mark.parametrize(
    ("value", "unit", "shown"),
    [
        ("0.12345", "ratio", "12.3%"),
        ("-0.0004", "ratio", "0.0%"),
        ("-0.051", "ratio", "-5.1%"),
        ("1456000000", "USD", "$1.5 billion"),
        ("999500000", "USD", "$999.5 million"),
        ("2780800000000", "USD", "$2.78 trillion"),
        ("-999000000", "USD", "-$999 million"),
        ("1.849", "multiple", "1.8x"),
        ("2450000000", "shares", "2.4 billion shares"),
        ("0.6712", "points", "67.1 percentage points"),
        ("0", "USD", "$0"),
    ],
)
def test_display(value: str, unit: str, shown: str) -> None:
    assert format_value(Decimal(value), unit) == shown


def test_a_ratio_moves_by_percentage_points() -> None:
    assert format_change(Decimal("-0.052"), "ratio") == "5.2 percentage points"
    assert format_change(Decimal("0.0101"), "ratio") == "1.0 percentage points"


def test_the_difference_of_two_rates_is_shown_in_percentage_points() -> None:
    metrics = load_metrics(REPO_DIR / "config")
    gap, growth = metrics.metric("capex_growth_gap_yoy"), metrics.metric("revenue_growth_yoy")

    assert (gap.unit, gap.shown_unit) == ("ratio", "points")  # stored as before
    assert growth.shown_unit == "ratio"
    event = judged("capex_growth_gap_yoy", "0.842", {"comparison": "above", "threshold": "0"})
    assert explained(event, gap) == (
        "Alder's capital expenditure growth minus revenue growth was 84.2 percentage points in "
        "Q1 FY2027. The test is above zero."
    )


def judged(key: str, value: str | None, test: dict[str, Any], **event: Any) -> dict[str, Any]:
    return {
        "metric_key": key,
        "metric_ticker": "A",
        "metric_company": "Alder",
        "ticker": "A",
        "kind": "test",
        "value": None if value is None else Decimal(value),
        "fiscal_year": 2027,
        "fiscal_quarter": 1,
        "explanation": "As it was stored.",
        "test": test,
        **event,
    }


def test_a_value_and_its_limit_never_look_the_same_unless_they_are() -> None:
    metric = load_metrics(REPO_DIR / "config").metric("cash_conversion_ttm")
    test = {"comparison": "below", "threshold": "0.80"}

    assert "was 0.84x in Q1 FY2027. The test is below 0.80x." in explained(
        judged(metric.key, "0.841", test), metric
    )
    assert "was 0.796x in Q1 FY2027. The test is below 0.800x." in explained(
        judged(metric.key, "0.7961", test), metric
    )
    assert "was 0.8x in Q1 FY2027. The test is below 0.8x." in explained(
        judged(metric.key, "0.80", test), metric
    )


def test_an_observation_is_worded_from_the_value_and_the_rule_it_was_judged_by() -> None:
    metric = load_metrics(REPO_DIR / "config").metric("gross_margin")
    indicator = {
        "ticker": None,
        "metric": "gross_margin",
        "comparison": "above",
        "threshold": "0.5",
    }
    test = {"comparison": "below", "threshold": "0.1", "indicators": [indicator]}
    event = judged("gross_margin", "0.61", test, kind="indicator", explanation="61% (restated)")

    assert explained(event, metric) == (
        "Alder's gross margin was 61.0% in Q1 FY2027 (restated). The test is above 50.0%."
    )
    assert explained(judged("gross_margin", None, test), metric) == "As it was stored."


@pytest.mark.parametrize(
    ("number", "noun", "said"),
    [
        (1, "filing", "1 filing"),
        (2, "filing", "2 filings"),
        (0, "company", "0 companies"),
        (4, "hypothesis", "4 hypotheses"),
    ],
)
def test_a_count_and_its_noun_agree(number: int, noun: str, said: str) -> None:
    assert count_of(number, noun) == said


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


def test_an_amount_may_be_quoted_with_its_scale_and_no_other() -> None:
    index = {"X1": Evidence(frozenset({"ZALDR"}), frozenset({"$9.9 billion"}))}

    def said(text: str) -> str | None:
        return check_claim(claim(text=text, evidence=("X1",)), index)

    assert said("Revenue of $9.9 billion may reflect stronger orders.") is None
    assert said("Revenue of $9.9 million may reflect stronger orders.") is not None
    assert "in words" in (said("Revenue may be worth billions, a billion more.") or "")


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
        ({"section": 3}, "section 3"),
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
