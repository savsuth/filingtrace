"""Accuracy intervals of reported values and of their differences.

Rules from XBRL Calculations 1.1 (REC 2023-02-22), round-to-nearest mode, as recorded in
ADR 0001 5.5:
- the interval of a value v with ``decimals`` d is the closed [v - 0.5*10^-d, v + 0.5*10^-d],
  and [v, v] when decimals is INF (5.2.3);
- a difference adds the minuend's interval to the subtrahend's interval multiplied by the
  weight -1, which gives [low1 - high2, high1 - low2] (5.7);
- a value with digits beyond its decimals is refused (5.3).

All arithmetic is exact: ``Decimal`` with a context that traps any rounding. No float is
ever involved. ``decimals`` None means INF.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Context, Decimal, Inexact, Rounded

# Enough digits for any value XBRL can carry with decimals in the project's range; any
# result that would still need rounding raises instead (Inexact and Rounded are trapped).
_EXACT = Context(prec=200, traps=[Inexact, Rounded])


def _half_unit(decimals: int) -> Decimal:
    return _EXACT.multiply(Decimal("0.5"), Decimal(1).scaleb(-decimals, _EXACT))


@dataclass(frozen=True)
class Reported:
    """A reported numeric value and its ``decimals`` (None for INF)."""

    value: Decimal
    decimals: int | None

    def __post_init__(self) -> None:
        if not self.value.is_finite():
            raise ValueError(f"value must be finite, not {self.value}")
        if self.decimals is not None:
            scaled = self.value.scaleb(self.decimals, _EXACT)
            if scaled != scaled.to_integral_value():
                raise ValueError(
                    f"excess digits: {self.value} has digits beyond decimals={self.decimals}"
                )

    @property
    def low(self) -> Decimal:
        if self.decimals is None:
            return self.value
        return _EXACT.subtract(self.value, _half_unit(self.decimals))

    @property
    def high(self) -> Decimal:
        if self.decimals is None:
            return self.value
        return _EXACT.add(self.value, _half_unit(self.decimals))


@dataclass(frozen=True)
class Derived:
    """A derived value with its closed interval."""

    value: Decimal
    low: Decimal
    high: Decimal


def difference(minuend: Reported, subtrahend: Reported) -> Derived:
    """``minuend - subtrahend`` with interval arithmetic (Calculations 1.1 5.7)."""
    return Derived(
        value=_EXACT.subtract(minuend.value, subtrahend.value),
        low=_EXACT.subtract(minuend.low, subtrahend.high),
        high=_EXACT.subtract(minuend.high, subtrahend.low),
    )
