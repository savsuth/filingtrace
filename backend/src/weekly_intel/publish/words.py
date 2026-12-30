"""How the generated sentences name things: companies, measures, days and moves.

Amounts come from ``format``. Everything else that more than one kind of page says is worded
here, so that a briefing, a report and the comparison read the same.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from weekly_intel.publish.format import signed

FORMS = {"10-Q": "quarterly report (10-Q)", "10-K": "annual report (10-K)"}
_NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_ISO = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_GAP = " growth minus revenue growth"
_CHANGE_IN = "Change in "
_SPANS = {
    ", year over year": "year-over-year ",
    ", quarter over quarter": "quarter-over-quarter ",
    ", last four quarters": "four-quarter ",
}


def number(count: int) -> str:
    return _NUMBERS[count] if count < len(_NUMBERS) else str(count)


def sentence(words: str) -> str:
    return words[:1].upper() + words[1:]


def status(stored: str) -> str:
    """Where a hypothesis stands. A new one has met no test, which "emerging" does not say."""
    return "not yet tested" if stored == "emerging" else stored


def possessive(name: str) -> str:
    return f"{name}'" if name.endswith("s") else f"{name}'s"


def filed(form: str) -> str:
    """The report a form is: "quarterly report (10-Q)"."""
    return FORMS.get(form, form)


# --- Days and periods ---------------------------------------------------------------------------


def day(value: date | str) -> str:
    """ "October 25, 2026"."""
    on = date.fromisoformat(value) if isinstance(value, str) else value
    return f"{on:%B} {on.day}, {on.year}"


def span(first: date | str, last: date | str) -> str:
    """ "July 27 to October 25, 2026"."""
    start = date.fromisoformat(first) if isinstance(first, str) else first
    end = date.fromisoformat(last) if isinstance(last, str) else last
    return f"{f'{start:%B} {start.day}' if start.year == end.year else day(start)} to {day(end)}"


def days_in_words(text: str) -> str:
    return _ISO.sub(lambda found: day(found.group()), text)


def months(calendar_quarter: str) -> str:
    """ "2026Q3" as "July to September 2026"."""
    year, quarter = calendar_quarter.split("Q")
    first = int(quarter) * 3 - 2
    return f"{date(int(year), first, 1):%B} to {date(int(year), first + 2, 1):%B} {year}"


# --- Measures and moves -------------------------------------------------------------------------


def in_prose(name: str) -> str:
    """A measure's name inside a sentence: "four-quarter free cash flow margin"."""
    for ending, lead in _SPANS.items():
        if name.endswith(ending):
            return lead + in_prose(name.removesuffix(ending))
    return name if name[:2].isupper() else name[:1].lower() + name[1:]


def earlier(move: Mapping[str, Any]) -> str:
    since = "in the previous quarter" if move["against"] == "previous_quarter" else "a year earlier"
    return f"{move['before']['shown']} {since}"


def clause(move: Mapping[str, Any], *, dated: bool = True) -> str:
    """What one measure of one company did, to follow "Oracle's" or to stand in a list."""
    now, name = move["now"], move["name"]
    when = f" in {now['quarter']}" if dated else ""
    size = now["shown"].lstrip("-")
    fell = now["shown"].startswith("-")
    if name.endswith(_GAP):
        pace = "more slowly" if fell else "faster"
        return f"{in_prose(name.removesuffix(_GAP))} grew {size} {pace} than revenue{when}"
    if name.startswith(_CHANGE_IN):
        what = in_prose(name.removeprefix(_CHANGE_IN)).removeprefix("year-over-year ")
        return f"{what} {'fell' if fell else 'rose'} {size} from a year earlier{when}"
    if move["before"] is None:
        return f"{in_prose(name)} was {now['shown']}{when}"
    # "Rose 1.4x to 2.9x" would read as a multiplication.
    by = "" if move["shown_change"].endswith("x") else f" {move['shown_change']}"
    if move["direction"] == "did not move":
        return f"{in_prose(name)} was unchanged at {now['shown']}{when}"
    return f"{in_prose(name)} {move['direction']}{by} to {now['shown']}{when}, from {earlier(move)}"


def beside(move: Mapping[str, Any]) -> str:
    """The same move in brackets: "operating margin (33.6%, from 29.5% a year earlier)"."""
    if move["before"] is None:
        return clause(move, dated=False)
    return f"{in_prose(move['name'])} ({move['now']['shown']}, from {earlier(move)})"


def basis(name: str, against: str) -> str:
    """What the amounts listed after a finding are."""
    if against == "zero":
        return name
    since = "from the previous quarter" if against == "previous_quarter" else "over a year"
    return f"Change in {in_prose(name)} {since}"


_POINTS = " percentage points"


def amounts(moves: Sequence[Mapping[str, Any]], names: Mapping[str, str]) -> list[str]:
    """Each company with its change, or with the value where that is itself a change."""
    found: list[str] = []
    for move in moves:
        shown = move["now"]["shown"]
        size = (
            signed("fell" if shown.startswith("-") else "rose", shown.lstrip("-"))
            if move["before"] is None
            else signed(move["direction"], move["shown_change"])
        )
        found.append(f"{names.get(move['ticker'], move['ticker'])} {size}")
    return found


def in_a_row(what: str, listed: Sequence[str]) -> str:
    """ "Operating margin, in percentage points: A +6.1, B +4.2": a shared unit is said once."""
    if listed and all(a.endswith(_POINTS) for a in listed):
        what += ", in percentage points"
        listed = [a.removesuffix(_POINTS) for a in listed]
    return f"{what}: {', '.join(listed)}"
