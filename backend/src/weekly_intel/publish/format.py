"""How exact values are shown. The only place a value is rounded, and only for display."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

_TENTH = Decimal("0.1")


def _round(value: Decimal) -> Decimal:
    rounded = value.quantize(_TENTH, rounding=ROUND_HALF_EVEN)
    return abs(rounded) if rounded == 0 else rounded


def format_value(value: Decimal, unit: str) -> str:
    """A ratio as a percentage, a multiple as "1.5x", dollars in millions or billions."""
    if unit == "multiple":
        return f"{_round(value)}x"
    if unit == "ratio":
        return f"{_round(value * 100)}%"
    if unit == "USD/share":
        return f"{'-' if value < 0 else ''}${abs(value):.2f}"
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
    if unit == "ratio":
        return f"{_round(abs(change) * 100)} percentage points"
    return format_value(abs(change), unit)
