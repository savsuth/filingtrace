"""Fiscal-period resolution (PLAN.md 5.3, ADR 0001 4.4 C8).

All calendars here are synthetic. Where a calendar mirrors a company's publicly known fiscal
year (for example a late-January 52/53-week year), it is an illustration, not SEC evidence.
"""

from __future__ import annotations

import inspect
from datetime import date

import pytest

from tests.fiscal_expectations import Detected, load_expected, mismatches
from weekly_intel.extract.periods import (
    FiscalCalendar,
    FiscalYear,
    InvalidCalendarError,
    ResolvedPeriod,
    TransitionPeriod,
    UnresolvablePeriodError,
    calendar_quarter_of,
    discrete_quarter_inputs,
    resolve_duration,
    resolve_instant,
)


def calendar_year(label: int) -> FiscalYear:
    return FiscalYear.month_based(label, date(label, 1, 1), date(label, 12, 31))


def test_a_calendar_quarter_resolves_to_its_fiscal_quarter() -> None:
    calendar = FiscalCalendar([calendar_year(2024)])

    resolved = resolve_duration(calendar, date(2024, 4, 1), date(2024, 6, 30))

    assert resolved == ResolvedPeriod(
        kind="quarter",
        fiscal_year=2024,
        fiscal_quarter=2,
        start_date=date(2024, 4, 1),
        end_date=date(2024, 6, 30),
        weeks=None,
        calendar_quarter="2024Q2",
    )


def july_june_year(label: int) -> FiscalYear:
    """A fiscal year ending 30 June, labelled by the calendar year it ends in."""
    return FiscalYear.month_based(label, date(label - 1, 7, 1), date(label, 6, 30))


def test_a_non_calendar_fiscal_year_numbers_its_quarters_from_its_own_start() -> None:
    calendar = FiscalCalendar([july_june_year(2025)])

    first = resolve_duration(calendar, date(2024, 7, 1), date(2024, 9, 30))
    third = resolve_duration(calendar, date(2025, 1, 1), date(2025, 3, 31))

    assert (first.fiscal_year, first.fiscal_quarter, first.calendar_quarter) == (2025, 1, "2024Q3")
    assert (third.fiscal_year, third.fiscal_quarter, third.calendar_quarter) == (2025, 3, "2025Q1")


def test_year_to_date_and_annual_durations_resolve_with_their_kind() -> None:
    calendar = FiscalCalendar([july_june_year(2025)])

    six_months = resolve_duration(calendar, date(2024, 7, 1), date(2024, 12, 31))
    nine_months = resolve_duration(calendar, date(2024, 7, 1), date(2025, 3, 31))
    year = resolve_duration(calendar, date(2024, 7, 1), date(2025, 6, 30))

    assert (six_months.kind, six_months.fiscal_quarter) == ("year_to_date", 2)
    assert (nine_months.kind, nine_months.fiscal_quarter) == ("year_to_date", 3)
    assert (year.kind, year.fiscal_year, year.fiscal_quarter) == ("year", 2025, None)
    # The calendar quarter (midpoint rule) is only for quarters, the cross-company unit.
    assert six_months.calendar_quarter is None
    assert year.calendar_quarter is None


def week_based_53() -> FiscalYear:
    """A synthetic 53-week year (371 days) whose extra week falls in Q4 (13, 13, 13, 14)."""
    return FiscalYear.week_based(
        2023,
        date(2022, 12, 26),
        date(2023, 12, 31),
        (date(2023, 3, 26), date(2023, 6, 25), date(2023, 9, 24)),
    )


def test_a_52_week_year_reports_13_week_quarters() -> None:
    # Late-January 52-week year, shaped like NVDA fiscal 2024 (illustration only).
    year = FiscalYear.week_based(
        2024,
        date(2023, 1, 30),
        date(2024, 1, 28),
        (date(2023, 4, 30), date(2023, 7, 30), date(2023, 10, 29)),
    )
    calendar = FiscalCalendar([year])

    q4 = resolve_duration(calendar, date(2023, 10, 30), date(2024, 1, 28))
    full = resolve_duration(calendar, date(2023, 1, 30), date(2024, 1, 28))

    assert (q4.fiscal_quarter, q4.weeks, q4.calendar_quarter) == (4, 13, "2023Q4")
    assert (full.kind, full.weeks) == ("year", 52)


def test_a_53_week_year_has_a_14_week_quarter() -> None:
    calendar = FiscalCalendar([week_based_53()])

    q4 = resolve_duration(calendar, date(2023, 9, 25), date(2023, 12, 31))
    q1 = resolve_duration(calendar, date(2022, 12, 26), date(2023, 3, 26))
    full = resolve_duration(calendar, date(2022, 12, 26), date(2023, 12, 31))
    ytd = resolve_duration(calendar, date(2022, 12, 26), date(2023, 9, 24))

    assert (q4.weeks, q1.weeks, full.weeks, ytd.weeks) == (14, 13, 53, 39)
    # Q1 starts in December 2022 but its midpoint is in February 2023.
    assert q1.calendar_quarter == "2023Q1"


def test_month_based_periods_have_no_week_count() -> None:
    calendar = FiscalCalendar([calendar_year(2024)])

    assert resolve_duration(calendar, date(2024, 1, 1), date(2024, 3, 31)).weeks is None


@pytest.mark.parametrize(
    ("start", "end", "quarter_ends"),
    [
        # 360 days: neither 52 nor 53 weeks.
        (
            date(2023, 1, 2),
            date(2023, 12, 27),
            (date(2023, 4, 2), date(2023, 7, 2), date(2023, 10, 1)),
        ),
        # Right length, but Q1 is 12 weeks and 6 days.
        (
            date(2023, 1, 2),
            date(2023, 12, 31),
            (date(2023, 4, 1), date(2023, 7, 2), date(2023, 10, 1)),
        ),
        # Quarter ends out of order.
        (
            date(2023, 1, 2),
            date(2023, 12, 31),
            (date(2023, 7, 2), date(2023, 4, 2), date(2023, 10, 1)),
        ),
        # A quarter of 15 weeks.
        (
            date(2023, 1, 2),
            date(2023, 12, 31),
            (date(2023, 4, 16), date(2023, 7, 2), date(2023, 10, 1)),
        ),
    ],
)
def test_an_inconsistent_week_based_year_is_rejected(
    start: date, end: date, quarter_ends: tuple[date, date, date]
) -> None:
    with pytest.raises(InvalidCalendarError):
        FiscalYear.week_based(2023, start, end, quarter_ends)


def test_prior_year_comparatives_resolve_against_their_own_year() -> None:
    calendar = FiscalCalendar([july_june_year(2024), july_june_year(2025)])

    prior = resolve_duration(calendar, date(2023, 10, 1), date(2023, 12, 31))

    assert (prior.fiscal_year, prior.fiscal_quarter) == (2024, 2)


def test_years_must_be_contiguous_and_labels_increasing() -> None:
    with pytest.raises(InvalidCalendarError, match="gap or overlap"):
        FiscalCalendar([calendar_year(2023), calendar_year(2025)])
    with pytest.raises(InvalidCalendarError, match="labels"):
        FiscalCalendar(
            [
                calendar_year(2023),
                FiscalYear.month_based(2023, date(2024, 1, 1), date(2024, 12, 31)),
            ]
        )


def test_a_hand_built_year_with_wrong_quarter_ends_is_rejected() -> None:
    wrong = FiscalYear(
        2024,
        date(2024, 1, 1),
        date(2024, 12, 31),
        (date(2024, 3, 30), date(2024, 6, 30), date(2024, 9, 30)),
    )

    with pytest.raises(InvalidCalendarError):
        FiscalCalendar([wrong])


def test_a_fiscal_year_end_change_keeps_the_transition_period_unresolved() -> None:
    # December year end changes to March: a three-month transition period (10-KT) in between.
    calendar = FiscalCalendar(
        [
            calendar_year(2023),
            TransitionPeriod(date(2024, 1, 1), date(2024, 3, 31)),
            FiscalYear.month_based(2025, date(2024, 4, 1), date(2025, 3, 31)),
        ]
    )

    before = resolve_duration(calendar, date(2023, 10, 1), date(2023, 12, 31))
    after = resolve_duration(calendar, date(2024, 4, 1), date(2024, 6, 30))
    with pytest.raises(UnresolvablePeriodError) as transition:
        resolve_duration(calendar, date(2024, 1, 1), date(2024, 3, 31))

    assert (before.fiscal_year, before.fiscal_quarter) == (2023, 4)
    assert (after.fiscal_year, after.fiscal_quarter) == (2025, 1)
    assert transition.value.reason == "transition_period"


def test_a_transition_period_must_also_be_contiguous() -> None:
    with pytest.raises(InvalidCalendarError, match="gap or overlap"):
        FiscalCalendar([calendar_year(2023), TransitionPeriod(date(2024, 2, 1), date(2024, 3, 31))])


@pytest.mark.parametrize(
    ("start", "end", "reason"),
    [
        (date(2024, 2, 1), date(2024, 4, 30), "no_matching_period"),  # misaligned quarter
        (date(2024, 4, 1), date(2024, 12, 31), "no_matching_period"),  # YTD not from year start
        (date(2024, 1, 1), date(2024, 1, 31), "no_matching_period"),  # one month
        (date(2023, 1, 1), date(2023, 3, 31), "outside_calendar"),
        (date(2024, 12, 1), date(2025, 2, 28), "outside_calendar"),  # runs past the last year
        (date(2024, 6, 30), date(2024, 4, 1), "end_before_start"),
    ],
)
def test_a_duration_that_does_not_match_exactly_is_not_resolved(
    start: date, end: date, reason: str
) -> None:
    calendar = FiscalCalendar([calendar_year(2024)])

    with pytest.raises(UnresolvablePeriodError) as raised:
        resolve_duration(calendar, start, end)

    assert raised.value.reason == reason


def test_instants_on_quarter_and_year_ends_resolve() -> None:
    calendar = FiscalCalendar([july_june_year(2024), july_june_year(2025)])

    q3_end = resolve_instant(calendar, date(2025, 3, 31))
    prior_year_end = resolve_instant(calendar, date(2024, 6, 30))

    assert q3_end == ResolvedPeriod("instant", 2025, 3, None, date(2025, 3, 31), None, None)
    assert (prior_year_end.fiscal_year, prior_year_end.fiscal_quarter) == (2024, 4)


@pytest.mark.parametrize(
    ("day", "reason"),
    [
        (date(2025, 2, 14), "instant_not_on_boundary"),  # for example a share-count date
        (date(2023, 6, 30), "outside_calendar"),  # the year end before the first year
    ],
)
def test_other_instants_are_not_resolved(day: date, reason: str) -> None:
    calendar = FiscalCalendar([july_june_year(2024), july_june_year(2025)])

    with pytest.raises(UnresolvablePeriodError) as raised:
        resolve_instant(calendar, day)

    assert raised.value.reason == reason


def test_a_fiscal_year_ending_on_29_february() -> None:
    year = FiscalYear.month_based(2024, date(2023, 3, 1), date(2024, 2, 29))
    calendar = FiscalCalendar(
        [year, FiscalYear.month_based(2025, date(2024, 3, 1), date(2025, 2, 28))]
    )

    q4 = resolve_duration(calendar, date(2023, 12, 1), date(2024, 2, 29))
    next_q1 = resolve_duration(calendar, date(2024, 3, 1), date(2024, 5, 31))

    assert year.quarter_ends == (date(2023, 5, 31), date(2023, 8, 31), date(2023, 11, 30))
    assert (q4.fiscal_year, q4.fiscal_quarter, q4.calendar_quarter) == (2024, 4, "2024Q1")
    assert (next_q1.fiscal_year, next_q1.fiscal_quarter) == (2025, 1)


def test_a_month_based_year_must_be_twelve_whole_months() -> None:
    with pytest.raises(InvalidCalendarError):
        FiscalYear.month_based(2024, date(2023, 3, 1), date(2024, 2, 28))  # misses 29 February
    with pytest.raises(InvalidCalendarError):
        FiscalYear.month_based(2024, date(2023, 3, 2), date(2024, 3, 1))


def test_the_midpoint_rule_with_odd_and_even_day_counts() -> None:
    # 91 days: the 46th day, 15 February, is the midpoint.
    assert calendar_quarter_of(date(2023, 1, 1), date(2023, 4, 1)) == "2023Q1"
    # 98 days whose two middle days, 31 March and 1 April, lie in different quarters.
    with pytest.raises(UnresolvablePeriodError) as raised:
        calendar_quarter_of(date(2023, 2, 11), date(2023, 5, 19))
    assert raised.value.reason == "midpoint_ambiguous"


def test_a_quarter_with_an_ambiguous_midpoint_resolves_without_a_calendar_quarter() -> None:
    year = FiscalYear.week_based(
        2023,
        date(2022, 5, 14),
        date(2023, 5, 19),
        (date(2022, 8, 12), date(2022, 11, 11), date(2023, 2, 10)),
    )

    q4 = resolve_duration(FiscalCalendar([year]), date(2023, 2, 11), date(2023, 5, 19))

    assert (q4.fiscal_quarter, q4.weeks, q4.calendar_quarter) == (4, 14, None)


def test_a_trailing_twelve_months_across_two_years_is_not_resolved() -> None:
    calendar = FiscalCalendar([calendar_year(2023), calendar_year(2024)])

    with pytest.raises(UnresolvablePeriodError) as raised:
        resolve_duration(calendar, date(2023, 7, 1), date(2024, 6, 30))

    assert raised.value.reason == "no_matching_period"


def test_discrete_quarters_come_from_year_to_date_differences() -> None:
    calendar = FiscalCalendar([july_june_year(2025)])

    q2 = discrete_quarter_inputs(calendar, 2025, 2)
    q3 = discrete_quarter_inputs(calendar, 2025, 3)
    q4 = discrete_quarter_inputs(calendar, 2025, 4)

    assert q2 is not None
    assert q3 is not None
    assert q4 is not None
    # Q2 = six months - Q1; Q3 = nine months - six months; Q4 = year - nine months.
    assert (q2.target.start_date, q2.target.end_date) == (date(2024, 10, 1), date(2024, 12, 31))
    assert (q2.minuend.kind, q2.minuend.end_date) == ("year_to_date", date(2024, 12, 31))
    assert (q2.subtrahend.kind, q2.subtrahend.end_date) == ("quarter", date(2024, 9, 30))
    assert (q3.minuend.end_date, q3.subtrahend.end_date) == (date(2025, 3, 31), date(2024, 12, 31))
    assert (q3.subtrahend.kind, q4.subtrahend.kind) == ("year_to_date", "year_to_date")
    assert (q4.minuend.kind, q4.target.fiscal_quarter) == ("year", 4)


def test_q1_is_reported_directly_and_has_no_derivation() -> None:
    calendar = FiscalCalendar([calendar_year(2024)])

    assert discrete_quarter_inputs(calendar, 2024, 1) is None


def test_a_14_week_q4_derived_from_a_53_week_year_keeps_its_week_count() -> None:
    q4 = discrete_quarter_inputs(FiscalCalendar([week_based_53()]), 2023, 4)

    assert q4 is not None
    assert (q4.target.weeks, q4.minuend.weeks, q4.subtrahend.weeks) == (14, 53, 39)


def test_derivation_for_an_unknown_year_or_quarter_is_refused() -> None:
    calendar = FiscalCalendar([calendar_year(2024)])

    with pytest.raises(UnresolvablePeriodError) as raised:
        discrete_quarter_inputs(calendar, 2023, 2)
    assert raised.value.reason == "outside_calendar"
    with pytest.raises(ValueError, match="quarter"):
        discrete_quarter_inputs(calendar, 2024, 5)


# Synthetic calendars shaped like the companies' publicly known fiscal years. They exercise
# the comparison with the independent fixture; they are not evidence from SEC filings.
SHAPED_LIKE: dict[str, FiscalYear] = {
    "NVDA": FiscalYear.week_based(
        2024,
        date(2023, 1, 30),
        date(2024, 1, 28),
        (date(2023, 4, 30), date(2023, 7, 30), date(2023, 10, 29)),
    ),
    # A 53-week year with the extra week in Q1 (14, 13, 13, 13).
    "AVGO": FiscalYear.week_based(
        2024,
        date(2023, 10, 30),
        date(2024, 11, 3),
        (date(2024, 2, 4), date(2024, 5, 5), date(2024, 8, 4)),
    ),
    "MSFT": FiscalYear.month_based(2025, date(2024, 7, 1), date(2025, 6, 30)),
    "ORCL": FiscalYear.month_based(2025, date(2024, 6, 1), date(2025, 5, 31)),
    "WMT": FiscalYear.month_based(2025, date(2024, 2, 1), date(2025, 1, 31)),
    "CAT": FiscalYear.month_based(2024, date(2024, 1, 1), date(2024, 12, 31)),
}


@pytest.mark.parametrize("ticker", sorted(SHAPED_LIKE))
def test_year_end_signature_matches_the_independent_fixture(ticker: str) -> None:
    mmdd, week_based = SHAPED_LIKE[ticker].year_end_signature()

    assert mismatches(load_expected()[ticker], Detected(ticker, mmdd, week_based)) == []


def test_a_53_week_q1_is_resolved_as_14_weeks() -> None:
    q1 = resolve_duration(
        FiscalCalendar([SHAPED_LIKE["AVGO"]]), date(2023, 10, 30), date(2024, 2, 4)
    )

    assert (q1.fiscal_quarter, q1.weeks, q1.calendar_quarter) == (1, 14, "2023Q4")


def test_a_wrong_calendar_kind_is_caught_by_the_fixture() -> None:
    # A month-based January year end for NVDA would contradict PLAN.md 1.6.
    wrong = FiscalYear.month_based(2024, date(2023, 2, 1), date(2024, 1, 31))

    mmdd, week_based = wrong.year_end_signature()

    assert mismatches(load_expected()["NVDA"], Detected("NVDA", mmdd, week_based)) != []


def test_resolution_takes_context_dates_only_never_a_filing_date() -> None:
    # A 10-K accepted weeks after its year end is resolved from its context dates alone:
    # the public functions have no parameter through which a filing date could enter.
    assert list(inspect.signature(resolve_duration).parameters) == ["calendar", "start", "end"]
    assert list(inspect.signature(resolve_instant).parameters) == ["calendar", "day"]


def test_adjacent_fiscal_years_must_have_consecutive_labels() -> None:
    # Labels come from the filings' dei data; a skipped label between two adjacent years
    # would silently mislabel one of them.
    with pytest.raises(InvalidCalendarError, match="consecutive"):
        FiscalCalendar(
            [
                calendar_year(2023),
                FiscalYear.month_based(2025, date(2024, 1, 1), date(2024, 12, 31)),
            ]
        )


def test_labels_may_skip_across_a_transition_period() -> None:
    calendar = FiscalCalendar(
        [
            calendar_year(2023),
            TransitionPeriod(date(2024, 1, 1), date(2024, 3, 31)),
            FiscalYear.month_based(2025, date(2024, 4, 1), date(2025, 3, 31)),
        ]
    )

    assert [y.label for y in calendar.years] == [2023, 2025]
