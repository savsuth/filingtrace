"""Reading printed statements and tables, and the check of a note against its pages."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from tests.conftest import REPO_DIR
from weekly_intel.analyze.config import load_metrics
from weekly_intel.publish.company import (
    Cell,
    Company,
    CompanyNotes,
    Note,
    NotesError,
    check_note,
    check_writing,
)
from weekly_intel.publish.segments import is_segment
from weekly_intel.validate.config import load_rules
from weekly_intel.validate.crosscheck import CrossCheck, table_rows
from weekly_intel.validate.printed import PrintedError, read_values, statement_lines

CONFIG = REPO_DIR / "config"
QUARTER = (date(2026, 7, 1), date(2026, 9, 30))
YEAR_TO_DATE = (date(2026, 1, 1), date(2026, 9, 30))
BALANCE = (None, date(2026, 9, 30))
STATEMENTS = """\
Revenue rose to 9,999 in the Condensed Consolidated Statements of Income
\f
             Condensed Consolidated Statements of Income
                 (In millions, except per share data)
                       Three Months Ended            Nine Months Ended
                     Sep 30, 2026  Sep 30, 2025   Sep 30, 2026  Sep 30, 2025
Revenue              $   9,900     $   6,000      $  25,900     $  16,400
Cost of revenue          3,564         2,304          9,465
Net income per share:
  Diluted            $    2.78     $    1.46      $    7.05     $    3.86
 See accompanying notes
Revenue                  1             2              3             4
\f
             Condensed Consolidated Balance Sheets
                       (In millions)
                                     Sep 30, 2026      Dec 31, 2025
Total assets                       $     47,520      $     32,964
\f
             Condensed Consolidated Statements of Cash Flows
                       (In millions)
                                          Nine Months Ended
                                     Sep 30, 2026      Sep 30, 2025
Purchases related to property and equipment and intangible assets  (2,731)           (1,399)
"""


def test_a_statement_gives_each_amount_its_period_and_scale() -> None:
    values, absent = read_values(
        STATEMENTS,
        load_rules(CONFIG),
        load_metrics(CONFIG),
        "standard",
        (QUARTER, YEAR_TO_DATE, BALANCE),
    )
    found = {(v["figure"], v["start"], v["end"]): (v["printed"], v["scale"]) for v in values}
    assert found == {
        ("revenue", *QUARTER): ("9,900", 1_000_000),  # not the prose, not the row after the end
        ("revenue", *YEAR_TO_DATE): ("25,900", 1_000_000),
        ("eps_diluted", *QUARTER): ("2.78", 1),
        ("eps_diluted", *YEAR_TO_DATE): ("7.05", 1),
        ("total_assets", *BALANCE): ("47,520", 1_000_000),
        ("capital_expenditure", *YEAR_TO_DATE): ("(2,731)", 1_000_000),
    }
    # Three amounts under four columns: which one is missing would be a guess.
    assert "cost_of_revenue" in absent
    [spent] = [v for v in values if v["figure"] == "capital_expenditure"]
    assert spent["outflow"] is True


def test_a_figure_printed_twice_with_different_amounts_is_refused() -> None:
    line = "Revenue              $   9,900     $   6,000      $  25,900     $  16,400\n"
    twice = STATEMENTS.replace(line, line + line.replace("9,900", "9,901"))
    with pytest.raises(PrintedError, match="9,900 and 9,901"):
        read_values(twice, load_rules(CONFIG), load_metrics(CONFIG), "standard", (QUARTER,))


def test_dates_that_do_not_fit_their_period_lengths_are_refused() -> None:
    broken = STATEMENTS.replace(
        "Sep 30, 2026  Sep 30, 2025   Sep 30, 2026  Sep 30, 2025", "Sep 30, 2026"
    )
    with pytest.raises(PrintedError, match="1 dates stand under 2"):
        list(statement_lines(broken))


TABLES = """\
                     Three Months Ended
              Sep 30, 2026  Jun 30, 2026  Sep 30, 2025   Quarter-over-Quarter Change
Revenue             9,900         8,500         6,000        16 %
Gross margin         64.0 %        63.4 %        61.6 %       0.6 pts
                     Three Months Ended
              Sep 30, 2026  Change  Sep 30, 2025
Revenue             9,900     3,900         6,000
                     Sep 30, 2026  Dec 31, 2025
Deferred revenue           10            20
"""


def test_a_table_is_read_only_while_its_columns_are_known() -> None:
    rows = list(table_rows(TABLES))
    # The second table has a column between its dates; the third has balances.
    assert [(r.label, r.cells) for r in rows] == [
        ("Revenue", ("9,900", "8,500", "6,000")),
        ("Gross margin", ("64.0", "63.4", "61.6")),
    ]
    assert {c.months for c in rows[0].columns} == {3}


@pytest.mark.parametrize(
    ("printed", "reported", "stored", "unit", "status"),
    [
        ("9,900", "9900000000", "9900400000", "USD", "agrees"),
        ("9,900", "9900000000", "9901000000", "USD", "DIFFERS"),
        ("(56)", "-56000000", "56000000", "USD", "DIFFERS"),
        ("66.9", "0.669", "0.66917", "ratio", "agrees"),
        ("66.8", "0.668", "0.66917", "ratio", "last digits"),
        ("66.7", "0.667", "0.66917", "ratio", "DIFFERS"),
        ("2.78", "2.78", "2.79", "USD/share", "DIFFERS"),
        ("1.76", "1.76", None, "USD/share", "not stored"),
    ],
)
def test_a_stored_value_agrees_only_within_the_printed_digits(
    printed: str, reported: str, stored: str | None, unit: str, status: str
) -> None:
    value = None if stored is None else Decimal(stored)
    check = CrossCheck("a", "x", QUARTER, printed, Decimal(reported), value, unit, 1, None)
    assert check.status == status


@pytest.mark.parametrize(
    ("dimensions", "marked", "member", "segment"),
    [
        (1, False, "Compute", True),
        (2, True, "Compute", True),  # also marked as an operating segment, as NVIDIA does
        (2, False, "Compute", False),  # split further, by region for one
        (3, True, "Compute", False),
        (1, True, None, False),  # the sum of all segments
        (0, False, None, False),
    ],
)
def test_only_the_standard_mark_may_stand_beside_a_segment(
    dimensions: int, marked: bool, member: str | None, segment: bool
) -> None:
    assert is_segment({"n": dimensions, "marked": marked, "member": member}) is segment


# --- Notes ----------------------------------------------------------------------------------


def company(**standing: str) -> Company:
    cells = {("gross_margin", "Q3 FY2026"): Cell(Decimal("0.64"), "ratio", "M7")}
    inputs = {"gross_margin": ("revenue", "gross_profit")}
    return Company(1, "X", "X", (), (), cells, {}, standing, inputs, (), frozenset())


PAGES = {"10-Q": "cover\fThree customers made up 36% of revenue of $ 9,900 million in 2026."}


def note(text: str, **changes: Any) -> Note:
    given: Mapping[str, Any] = {
        "section": 8,
        "label": "fact",
        "text": text,
        "cites": [{"document": "10-Q", "page": 2, "find": "Three customers"}],
    }
    return Note.model_validate({**given, **changes})


def test_a_note_stands_on_its_page_and_its_figures() -> None:
    assert check_note(note("Three customers were 36% of $9,900 million."), PAGES, company()) == (
        "10-Q p.2",
    )
    both = note(
        "With 36% from a few customers, a gross margin of 64.0% may not last.",
        label="interpretation",
        confidence="low",
        figures=["gross_margin Q3 FY2026"],
    )
    assert check_note(both, PAGES, company()) == ("10-Q p.2", "M7")


READING = {"label": "interpretation", "confidence": "low"}


@pytest.mark.parametrize(
    ("given", "message"),
    [
        (note("Customers made up 37%."), "do not show 37%"),
        (note("Two customers made up 36%."), "do not say two"),
        (
            note("36%", cites=[{"document": "10-Q", "page": 1, "find": "Three customers"}]),
            "not on page 1",
        ),
        (
            note("36%", cites=[{"document": "10-K", "page": 1, "find": "Three customers"}]),
            "no document",
        ),
        (note("Margin was 64.0%.", figures=["net_margin Q3 FY2026"]), "not a usable"),
        (note("Revenue will certainly fall.", **READING), "as certain"),
        (note("Investors should buy the shares.", **READING), "as investment advice"),
    ],
)
def test_a_note_its_sources_do_not_bear_out_is_refused(given: Note, message: str) -> None:
    with pytest.raises(NotesError, match=message):
        check_note(given, PAGES, company())


TABLE = {
    "10-Q": "In the third quarter of fiscal year 2026 three customers bought more.\n(In millions)\n"
    "Securities $ 65,528 $ 43,050 $ 97 2027"
}


def on_table(text: str, **changes: Any) -> Note:
    cite = {"document": "10-Q", "page": 1, "find": "three customers"}
    return note(text, cites=[cite], **changes)


@pytest.mark.parametrize("amount", ["$65.5 billion", "$65,528 million", "$43.05 billion"])
def test_an_amount_may_carry_the_unit_that_its_table_prints_apart(amount: str) -> None:
    assert check_note(on_table(f"Securities were {amount}."), TABLE, company())


@pytest.mark.parametrize(
    "amount",
    ["$65.6 billion", "$65.5 million", "$66 billion", "$97 million", "$2.03 billion"],
)
def test_another_amount_or_unit_is_refused(amount: str) -> None:
    with pytest.raises(NotesError, match="do not show"):
        check_note(on_table(f"Securities were {amount}."), TABLE, company())


def test_a_period_is_one_that_the_sources_speak_of() -> None:
    assert check_note(on_table("Three customers bought more in Q3 FY2026."), TABLE, company())
    for period in ("Q2 FY2026", "Q3 FY2027"):
        with pytest.raises(NotesError, match=f"do not speak of {period}"):
            check_note(on_table(f"Three customers bought more in {period}."), TABLE, company())


def test_a_difference_of_two_rates_is_in_percentage_points() -> None:
    gap = {("growth_gap", "Q3 FY2026"): Cell(Decimal("0.395"), "ratio", "M8")}
    given = note(
        "The gap was 39.5 percentage points.", cites=[], figures=["growth_gap Q3 FY2026"], **READING
    )
    one = replace(company(), cells=gap)
    points = {("growth_gap", "Q3 FY2026"): Cell(Decimal("0.395"), "points", "M8")}
    assert check_note(given, {}, replace(one, cells=points)) == ("M8",)
    with pytest.raises(NotesError, match=r"do not show 39\.5 percentage points"):
        check_note(given, {}, one)


def test_a_section_opens_with_one_lead_and_says_nothing_twice() -> None:
    def problems(*notes: Note) -> list[str]:
        documents = {"10-Q": {"title": "Q3", "accession_no": "1"}}
        return check_writing(
            CompanyNotes.model_validate(
                {"ticker": "X", "written_by": "a test", "documents": documents, "notes": notes}
            )
        )

    opening = note("Revenue rose.", lead=True)
    assert problems(opening, note("Costs fell.")) == []
    assert "section 8 has 0 notes marked `lead`" in problems(note("Costs fell."))[0]
    assert "said twice" in problems(opening, note("Costs fell. Revenue rose."))[0]


def test_a_note_cannot_rest_on_a_contradicted_figure() -> None:
    given = note("Margin was 64.0%.", figures=["gross_margin Q3 FY2026"])
    with pytest.raises(NotesError, match="not a usable"):
        check_note(given, PAGES, company(revenue="contradicted"))


@pytest.mark.parametrize(
    "changes",
    [{"cites": []}, {"confidence": "high"}, {"label": "hypothesis"}, {"label": "calculated"}],
)
def test_a_note_says_what_it_is_and_what_it_rests_on(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        note("36%", **changes)
