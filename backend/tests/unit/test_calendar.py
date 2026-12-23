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
