"""Metric formulas: parsed by a small whitelist, evaluated with Decimal intervals.

A formula has names, whole numbers, ``+ - * /`` and quarter offsets (``revenue[-4]``).
Python's parser reads it, and only the listed node types are accepted; nothing is executed.

Every input carries the interval its filing's rounding allows (``extract.intervals``). The
result's interval holds every value those inputs allow, because each bound is rounded
outwards. A division whose divisor may be zero or negative has no meaning as a growth rate
or a margin, and raises ``NotMeaningfulError``.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import (
    ROUND_CEILING,
    ROUND_FLOOR,
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
)

from weekly_intel.extract.intervals import Derived

FORMULA_ENGINE_VERSION = "metrics/3"

_DIGITS = 40
_TRAPS = [InvalidOperation, DivisionByZero, Overflow]
_NEAREST = Context(prec=_DIGITS, rounding=ROUND_HALF_EVEN, traps=_TRAPS)
_DOWN = Context(prec=_DIGITS, rounding=ROUND_FLOOR, traps=_TRAPS)
_UP = Context(prec=_DIGITS, rounding=ROUND_CEILING, traps=_TRAPS)


class FormulaError(ValueError):
    """The formula is not in the allowed language."""


class NotMeaningfulError(ValueError):
    """The inputs are known, but the ratio they give has no meaning."""


@dataclass(frozen=True, order=True)
class Input:
    concept: str
    offset: int  # quarters before the metric's own, 0 or negative

    @property
    def alias(self) -> str:
        return self.concept if self.offset == 0 else f"{self.concept}[{self.offset}]"


@dataclass(frozen=True)
class Formula:
    text: str
    inputs: tuple[Input, ...]
    ratios: tuple[tuple[frozenset[Input], frozenset[Input]], ...]
    """The inputs above and below the line of each division."""
    _tree: ast.expr

    def evaluate(self, values: Mapping[Input, Derived]) -> Derived:
        return _evaluate(self._tree, values)


def parse_formula(text: str) -> Formula:
    try:
        tree = ast.parse(text, mode="eval").body
    except SyntaxError as exc:
        raise FormulaError(f"{text!r}: {exc.msg}") from exc
    found: set[Input] = set()
    _check(tree, text, found)
    if not found:
        raise FormulaError(f"{text!r} uses no input")
    ratios = tuple(
        (_inputs(node.left), _inputs(node.right))
        for node in ast.walk(tree)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
    )
    return Formula(text, tuple(sorted(found, key=lambda i: (i.concept, -i.offset))), ratios, tree)


def _inputs(node: ast.expr) -> frozenset[Input]:
    if isinstance(node, ast.BinOp):
        return _inputs(node.left) | _inputs(node.right)
    found = _input(node)
    return frozenset() if found is None else frozenset({found})


def _check(node: ast.expr, text: str, found: set[Input]) -> None:
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATIONS:
        _check(node.left, text, found)
        _check(node.right, text, found)
    elif isinstance(node, ast.Constant) and type(node.value) is int:
        return
    elif (found_input := _input(node)) is not None:
        found.add(found_input)
    else:
        raise FormulaError(f"{text!r}: {ast.unparse(node)!r} is not allowed")


def _input(node: ast.expr) -> Input | None:
    if isinstance(node, ast.Name):
        return Input(node.id, 0)
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and isinstance(node.slice, ast.UnaryOp)
        and isinstance(node.slice.op, ast.USub)
        and isinstance(node.slice.operand, ast.Constant)
        and type(node.slice.operand.value) is int
        and node.slice.operand.value > 0
    ):
        return Input(node.value.id, -node.slice.operand.value)
    return None


def _evaluate(node: ast.expr, values: Mapping[Input, Derived]) -> Derived:
    if isinstance(node, ast.BinOp):
        operation = _OPERATIONS[type(node.op)]
        return operation(_evaluate(node.left, values), _evaluate(node.right, values))
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        number = Decimal(node.value)
        return Derived(number, number, number)
    found = _input(node)
    if found is None:
        raise FormulaError(ast.unparse(node))
    return values[found]


def _add(a: Derived, b: Derived) -> Derived:
    return Derived(_NEAREST.add(a.value, b.value), _DOWN.add(a.low, b.low), _UP.add(a.high, b.high))


def _subtract(a: Derived, b: Derived) -> Derived:
    return Derived(
        _NEAREST.subtract(a.value, b.value),
        _DOWN.subtract(a.low, b.high),
        _UP.subtract(a.high, b.low),
    )


def _bounds(
    value: Decimal, a: Derived, b: Derived, op: Callable[[Context, Decimal, Decimal], Decimal]
) -> Derived:
    pairs = [(x, y) for x in (a.low, a.high) for y in (b.low, b.high)]
    return Derived(
        value, min(op(_DOWN, x, y) for x, y in pairs), max(op(_UP, x, y) for x, y in pairs)
    )


def _multiply(a: Derived, b: Derived) -> Derived:
    return _bounds(_NEAREST.multiply(a.value, b.value), a, b, Context.multiply)


def _divide(a: Derived, b: Derived) -> Derived:
    if b.low <= 0:
        raise NotMeaningfulError("the divisor is zero or negative")
    return _bounds(_NEAREST.divide(a.value, b.value), a, b, Context.divide)


_OPERATIONS: dict[type[ast.operator], Callable[[Derived, Derived], Derived]] = {
    ast.Add: _add,
    ast.Sub: _subtract,
    ast.Mult: _multiply,
    ast.Div: _divide,
}
