"""How exact values are shown. The only place a value is rounded, and only for display."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_EVEN, Decimal

_TENTH = Decimal("0.1")


def _round(value: Decimal) -> Decimal:
    rounded = value.quantize(_TENTH, rounding=ROUND_HALF_EVEN)
    return abs(rounded) if rounded == 0 else rounded


def format_value(value: Decimal, unit: str) -> str:
    """A ratio as a percentage, a multiple as "1.5x", dollars in millions or billions.

    ``points`` is the difference of two ratios: 0.671 is 67.1 percentage points, not 67.1%.
    """
    if unit == "points":
        return f"{_round(value * 100)} percentage points"
    if unit == "multiple":
        return f"{_round(value)}x"
    if unit == "ratio":
        return f"{_round(value * 100)}%"
    if unit == "USD/share":
        return f"{'-' if value < 0 else ''}${abs(value):.2f}"
    if value == 0 and unit == "USD":
        return "$0"
    sign = "-" if value < 0 else ""
    millions = abs(value) / 1_000_000
    size = (
        f"{_round(millions / 1000):,} billion"
        if millions >= 1000
        else f"{_round(millions)} million"
    )
    return f"{sign}{size} shares" if unit == "shares" else f"{sign}${size}"


def format_change(change: Decimal, unit: str) -> str:
    """The size of a move, without its sign: ratios move by percentage points."""
    return format_value(abs(change), "points" if unit == "ratio" else unit)


def count_of(number: int, noun: str) -> str:
    """ "1 filing", "2 filings", "3 companies", "4 hypotheses"."""
    if number == 1:
        return f"1 {noun}"
    for end, plural in (("is", "es"), ("y", "ies")):
        if noun.endswith(end):
            return f"{number} {noun.removesuffix(end)}{plural}"
    return f"{number} {noun}s"


def joined(names: Sequence[str]) -> str:
    """ "A", "A and B", "A, B and C"."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
