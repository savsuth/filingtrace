"""The calendar builder: fiscal years from cover pages and comparatives."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from weekly_intel.extract.calendar import Cover, build_calendar
from weekly_intel.extract.periods import InvalidCalendarError

DAY = timedelta(days=1)


def cover(year: int, quarter: int | None, *spans: tuple[date, date]) -> Cover:
    """The first span is the cover context (fiscal year to date)."""
    return Cover(year, quarter, spans[0][0], spans[0][1], tuple(sorted(spans)))


def test_a_calendar_year_from_one_annual_report_and_its_comparatives() -> None:
    calendar = build_calendar(
        [
            cover(
                2025,
                None,
                (date(2025, 1, 1), date(2025, 12, 31)),
                (date(2024, 1, 1), date(2024, 12, 31)),
                (date(2023, 1, 1), date(2023, 12, 31)),
            )
        ]
    )

    assert [y.label for y in calendar.years] == [2023, 2024, 2025]
    assert calendar.years[-1].quarter_ends == (
        date(2025, 3, 31),
        date(2025, 6, 30),
        date(2025, 9, 30),
    )


def test_a_year_in_progress_and_the_year_before_it() -> None:
    calendar = build_calendar(
        [
            cover(
                2027,
                1,
                (date(2026, 7, 1), date(2026, 9, 30)),
                (date(2025, 7, 1), date(2025, 9, 30)),
            )
        ]
    )

    assert [(y.label, y.start, y.end) for y in calendar.years] == [
        (2026, date(2025, 7, 1), date(2026, 6, 30)),
        (2027, date(2026, 7, 1), date(2027, 6, 30)),
    ]


def week_year(start: date, weeks: tuple[int, int, int, int]) -> list[date]:
    ends: list[date] = []
    day = start - DAY
    for count in weeks:
        day += timedelta(weeks=count)
        ends.append(day)
    return ends


def test_a_53_week_year_whose_filings_show_the_long_quarter() -> None:
    start = date(2023, 1, 29)
    ends = week_year(start, (13, 13, 13, 14))

    calendar = build_calendar(
        [
            cover(2024, 3, (start, ends[2]), (start, ends[0]), (start, ends[1])),
            cover(2024, None, (start, ends[3])),
        ]
    )

    assert calendar.years[0].end == ends[3] == date(2024, 2, 3)
    assert calendar.years[0].quarter_ends == (ends[0], ends[1], ends[2])


def test_a_53_week_year_is_not_guessed_when_no_filing_shows_the_long_quarter() -> None:
    start = date(2023, 1, 29)

    with pytest.raises(InvalidCalendarError, match="no complete fiscal year"):
        build_calendar([cover(2024, None, (start, date(2024, 2, 3)))])


def test_contradicting_labels_and_dates_are_refused() -> None:
    year = (date(2025, 1, 1), date(2025, 12, 31))
    with pytest.raises(InvalidCalendarError, match="labelled both"):
        build_calendar([cover(2025, None, year), cover(2026, None, year)])

    with pytest.raises(InvalidCalendarError, match="ends on"):
        build_calendar([cover(2025, None, year), cover(2025, None, (year[0], date(2025, 12, 27)))])


def test_a_change_of_year_end_is_refused_and_never_bridged() -> None:
    """Six months lie between the two years. Quarter arithmetic must never reach across them."""
    with pytest.raises(InvalidCalendarError, match="fiscal year 2023 ends on"):
        build_calendar(
            [
                cover(2023, None, (date(2022, 7, 1), date(2023, 6, 30))),
                cover(2024, None, (date(2024, 1, 1), date(2024, 12, 31))),
            ]
        )


# A year of whole months whose quarters end on a weekday ------------------------------------


def ends_from(first: date) -> tuple[date, date, date]:
    return first, first + timedelta(weeks=13), first + timedelta(weeks=26)


def year_of(year: int) -> tuple[date, date]:
    return date(year, 1, 1), date(year, 12, 31)


FRIDAYS = {
    2024: ends_from(date(2024, 3, 29)),
    2025: ends_from(date(2025, 3, 28)),  # 87 days
    2026: ends_from(date(2026, 4, 3)),  # 93 days
}


def reports_with_friday_quarters() -> list[Cover]:
    covers: list[Cover] = []
    for year, ends in FRIDAYS.items():
        start, before = date(year, 1, 1), FRIDAYS.get(year - 1)
        for quarter, end in enumerate(ends, start=1):
            earlier = [(date(year - 1, 1, 1), before[quarter - 1])] if before else []
            covers.append(cover(year, quarter, (start, end), *earlier))
        covers.append(cover(year, None, year_of(year), year_of(year - 1)))
    return covers


def test_quarters_may_end_on_a_weekday_in_a_year_of_whole_months() -> None:
    calendar = build_calendar(reports_with_friday_quarters())

    assert {y.label: y.quarter_ends for y in calendar.years} == FRIDAYS
    assert [y.end for y in calendar.years] == [date(y, 12, 31) for y in FRIDAYS]
    assert not any(y.week_based_year for y in calendar.years)


def test_the_first_such_report_is_enough_for_its_own_dates() -> None:
    """Its own quarter gives the others, 13 weeks apart, until their reports are read."""
    calendar = build_calendar(
        [
            cover(
                2025,
                3,
                (date(2025, 1, 1), date(2025, 9, 26)),
                (date(2025, 6, 28), date(2025, 9, 26)),
                (date(2024, 1, 1), date(2024, 9, 27)),
                year_of(2024),
            )
        ]
    )

    assert {y.label: y.quarter_ends for y in calendar.years} == {
        year: FRIDAYS[year] for year in (2024, 2025)
    }


def test_the_last_sunday_of_a_month_can_make_a_quarter_of_14_weeks() -> None:
    ends = (date(2029, 3, 25), date(2029, 6, 24), date(2029, 9, 30))
    start = date(2029, 1, 1)
    reports = [cover(2029, q, (start, end), year_of(2028)) for q, end in enumerate(ends, start=1)]
    reports += [cover(2028, None, year_of(2028)), cover(2029, None, year_of(2029))]

    assert build_calendar(reports).years[-1].quarter_ends == ends


@pytest.mark.parametrize(
    "ends",
    [
        (date(2025, 3, 28), date(2025, 6, 26), date(2025, 9, 26)),  # not whole weeks apart
        (date(2025, 3, 14), date(2025, 6, 13), date(2025, 9, 12)),  # not near the month ends
    ],
)
def test_other_quarters_in_a_year_of_whole_months_are_refused(
    ends: tuple[date, date, date],
) -> None:
    start = date(2025, 1, 1)
    reports = [cover(2025, q, (start, end), year_of(2024)) for q, end in enumerate(ends, start=1)]

    with pytest.raises(InvalidCalendarError):
        build_calendar([*reports, cover(2025, None, year_of(2025))])


def test_a_year_without_any_reported_quarter_is_left_out() -> None:
    """Whether its quarters ended on a weekday too, no filing says."""
    reports = [c for c in reports_with_friday_quarters() if c.fiscal_year != 2024]

    assert [y.label for y in build_calendar(reports).years] == [2024, 2025, 2026]
    alone = [c for c in reports if c.fiscal_year == 2025 and c.quarter is None]
    later = [c for c in reports if c.fiscal_year == 2026]
    assert [y.label for y in build_calendar([*alone, *later]).years] == [2025, 2026]
