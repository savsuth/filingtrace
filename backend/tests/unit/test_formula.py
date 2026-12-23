from __future__ import annotations

import random
from decimal import Decimal
from fractions import Fraction

import pytest

from weekly_intel.analyze.formula import FormulaError, Input, NotMeaningfulError, parse_formula
from weekly_intel.extract.intervals import Derived, Reported


def exact(value: int | str) -> Derived:
    number = Decimal(value)
    return Derived(number, number, number)


def reported(value: str, decimals: int) -> Derived:
    fact = Reported(Decimal(value), decimals)
    return Derived(fact.value, fact.low, fact.high)


def test_growth_uses_the_quarter_offset() -> None:
    formula = parse_formula("revenue / revenue[-4] - 1")

    assert formula.inputs == (Input("revenue", 0), Input("revenue", -4))
    assert [i.alias for i in formula.inputs] == ["revenue", "revenue[-4]"]
    result = formula.evaluate({Input("revenue", 0): exact(125), Input("revenue", -4): exact(100)})
    assert result == exact("0.25")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "1 + 1",
        "revenue ** 2",
        "revenue * 1.5",
        "revenue[4]",
        "revenue[0]",
        "revenue[-1.5]",
        "abs(revenue)",
        "revenue.real",
        "__import__('os')",
        "-revenue",
        "revenue if revenue else 1",
        "revenue * True",
    ],
)
def test_anything_outside_the_language_is_refused(text: str) -> None:
    with pytest.raises(FormulaError):
        parse_formula(text)


@pytest.mark.parametrize(
    "divisor", [exact(0), exact(-5), Derived(Decimal(1), Decimal(0), Decimal(2))]
)
def test_a_divisor_that_may_not_be_positive_has_no_meaning(divisor: Derived) -> None:
    with pytest.raises(NotMeaningfulError):
        parse_formula("a / b").evaluate({Input("a", 0): exact(1), Input("b", 0): divisor})


def test_rounding_in_the_filing_widens_the_result() -> None:
    result = parse_formula("a / b").evaluate(
        {Input("a", 0): reported("50", 0), Input("b", 0): reported("100", 0)}
    )

    assert result.value == Decimal("0.5")
    assert Fraction(result.low) <= Fraction("49.5") / Fraction("100.5")
    assert Fraction(result.high) >= Fraction("50.5") / Fraction("99.5")
    assert result.high - result.low < Decimal("0.02")


def test_the_interval_holds_every_value_the_inputs_allow() -> None:
    """Checked with exact fractions, independently of Decimal rounding."""
    source = random.Random(20261222)  # noqa: S311 (test data, not a secret)
    formula = parse_formula("(a - b) / c - a * 2 / d")
    half = Fraction(1, 2)
    for _ in range(300):
        a, b, c, d = (source.randint(1, 10 ** source.randint(1, 12)) for _ in range(4))
        result = formula.evaluate(
            {
                Input(name, 0): reported(str(value), 0)
                for name, value in {"a": a, "b": b, "c": c, "d": d}.items()
            }
        )
        for signs in range(16):
            w, x, y, z = (half if signs >> bit & 1 else -half for bit in range(4))
            true = (a + w - b - x) / (c + y) - (a + w) * 2 / (d + z)
            assert Fraction(result.low) <= true <= Fraction(result.high)
        assert result.low <= result.value <= result.high


def test_a_ratio_knows_which_quarters_stand_on_each_side() -> None:
    growth = parse_formula("(a + b[-1]) / a[-4] - c / d")
    offsets = [({i.offset for i in above}, {i.offset for i in below})
               for above, below in growth.ratios]  # fmt: skip
    assert sorted(map(str, offsets)) == ["({0, -1}, {-4})", "({0}, {0})"]
    assert parse_formula("a - b").ratios == ()
