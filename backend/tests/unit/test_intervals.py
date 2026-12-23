"""Accuracy intervals and their difference (Calculations 1.1 5.2.3 and 5.7; ADR 0001 5.5).

Expected values are worked by hand from the specification's rules, not recomputed.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from weekly_intel.extract.intervals import Derived, Reported, difference


@pytest.mark.parametrize(
    ("value", "decimals", "low", "high"),
    [
        ("1000", -3, "500", "1500"),
        ("1499", 0, "1498.5", "1499.5"),
        ("1234.5", None, "1234.5", "1234.5"),  # decimals INF: a zero-width interval
        ("-2.25", 2, "-2.255", "-2.245"),
    ],
)
def test_the_interval_of_a_reported_value(
    value: str, decimals: int | None, low: str, high: str
) -> None:
    reported = Reported(Decimal(value), decimals)

    assert (reported.low, reported.high) == (Decimal(low), Decimal(high))


def test_a_difference_subtracts_the_values_and_crosses_the_bounds() -> None:
    year = Reported(Decimal("60500000000"), -6)  # [60499500000, 60500500000]
    nine_months = Reported(Decimal("44000000000"), -8)  # [43950000000, 44050000000]

    q4 = difference(year, nine_months)

    assert q4 == Derived(
        value=Decimal("16500000000"),
        low=Decimal("16449500000"),
        high=Decimal("16550500000"),
    )


def test_a_difference_of_exact_values_is_exact() -> None:
    assert difference(Reported(Decimal("10.5"), None), Reported(Decimal("0.25"), None)) == Derived(
        Decimal("10.25"), Decimal("10.25"), Decimal("10.25")
    )


def test_a_value_with_excess_digits_is_refused() -> None:
    # Calculations 1.1 5.3: a value that is not a multiple of 10^-decimals.
    with pytest.raises(ValueError, match="excess digits"):
        Reported(Decimal("1234"), -2)


def test_a_non_finite_value_is_refused() -> None:
    with pytest.raises(ValueError, match="finite"):
        Reported(Decimal("NaN"), 0)


def test_huge_values_are_not_rounded_by_the_decimal_context() -> None:
    big = Reported(Decimal("1" + "0" * 40), None)
    small = Reported(Decimal("0.000000000000000000000000000001"), None)

    assert difference(big, small).value == Decimal("9" * 40 + "." + "9" * 29 + "9")
