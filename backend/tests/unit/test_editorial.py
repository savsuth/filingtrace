"""The part of docs/editorial-standard.md that a program checks."""

from __future__ import annotations

import pytest

from weekly_intel.publish.company import compared
from weekly_intel.publish.editorial import STYLE, style_problems
from weekly_intel.reason.synthesis import SYSTEM


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("Net interest income was $2.4 billion in Q3 FY2027, down 3% from a year earlier.", "fact"),
        ("The bank states that U.S. deposits fell at October 25, 2026.", "fact"),
        ("Higher provisions are likely to weigh on profit.", "interpretation"),
        ("Deposits may fall again. An increase in Q4 FY2027 would disprove this.", "hypothesis"),
    ],
)
def test_professional_writing_passes(text: str, label: str) -> None:
    assert style_problems(text, label) == []


@pytest.mark.parametrize(
    ("text", "label", "problem"),
    [
        ("The company doesn't explain it.", "fact", "contraction"),
        ("It\u2019s lower.", "fact", "contraction"),
        ("There was a big change.", "fact", "conversational"),
        ("Revenue skyrocketed.", "fact", "promotional or dramatic"),
        ("Stakes were 65,528 (in millions of dollars).", "fact", "unit with the amount"),
        ("Cash fell by 25 October 2026.", "fact", "write March 5, 2026"),
        ("Cash fell by 2026-10-25.", "fact", "write March 5, 2026"),
        ("Cash fell in the third quarter of fiscal year 2027.", "fact", "write Q3 FY2026"),
        ("Cash fell in fiscal 2027.", "fact", "write FY2026"),
        ("Cash fell", "fact", "full stop"),
        ("Demand is likely to fall.", "fact", "not a reading"),
        ("Demand may fall.", "hypothesis", "disprove"),
        (" ".join(["word"] * 41) + ".", "fact", "a sentence of 41 words"),
        ("Cash fell in the year. " * 20, "fact", "one point per statement"),
    ],
)
def test_what_the_standard_excludes_is_named(text: str, label: str, problem: str) -> None:
    assert any(problem in found for found in style_problems(text, label))


@pytest.mark.parametrize(
    ("moves", "said"),
    [
        ([(1, "2% from A"), (1, "3% from B")], ", up 2% from A and 3% from B"),
        ([(-1, "2% from A"), (1, "3% from B")], ", down 2% from A but up 3% from B"),
        ([(0, "A"), (1, "3% from B")], ", broadly unchanged from A and up 3% from B"),
        ([(0, "A"), (0, "B")], ", broadly unchanged from A and B"),
        ([(-1, "2% from A")], ", down 2% from A"),
        ([], ""),
    ],
)
def test_a_comparison_reads_as_one_sentence(moves: list[tuple[int, str]], said: str) -> None:
    assert compared(moves) == said


def test_the_weekly_model_is_given_the_same_style() -> None:
    assert STYLE in SYSTEM
