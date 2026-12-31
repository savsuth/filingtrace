"""Build a company's fiscal calendar from its filings' cover pages and contexts.

``extract.periods`` resolves dates against a calendar; this module gathers the evidence for
one. Every boundary comes from a filing: the cover context (fiscal year start to period end),
the dei labels, and the undimensioned durations filed beside them (quarters, year-to-date
periods and prior-year comparatives).

Only the end of a fiscal year still in progress can be unknown. It is then projected (12
months, or 52 weeks) so that the reported quarters resolve; nothing is stored for a projected
date, because a period row exists only for dates a filing reports.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from weekly_intel.extract.periods import (
    WEEK_BASED_QUARTER_DAYS,
    WEEK_BASED_YEAR_DAYS,
    FiscalCalendar,
    FiscalYear,
    InvalidCalendarError,
)

_DAY = timedelta(days=1)
_YEAR_DAYS = range(WEEK_BASED_YEAR_DAYS[0], WEEK_BASED_YEAR_DAYS[1] + 1)
# Length in days of a year-to-date period of 1, 2 and 3 quarters, month- or week-based.
_TO_DATE = (range(88, 99), range(180, 190), range(271, 281))
# The same in a year of whole months whose quarters end on a weekday (``NEAR_MONTH_END``).
_TO_WEEKDAY = (range(84, 99), range(175, 191), range(266, 283))


@dataclass(frozen=True)
class Cover:
    """One filing's cover context and dei labels, plus its undimensioned durations."""

    fiscal_year: int
    quarter: int | None  # None for an annual report
    start: date
    end: date
    durations: tuple[tuple[date, date], ...]
    stated_fiscal_year: int | None = None  # only if the filing's own label was corrected


@dataclass
class _Year:
    label: int
    start: date
    end: date | None = None
    quarter_ends: dict[int, date] = field(default_factory=lambda: {})


def _days(start: date, end: date) -> int:
    return (end - start).days + 1


def _quarter_of(start: date, end: date, lengths: Sequence[range] = _TO_DATE) -> int | None:
    days = _days(start, end)
    return next((i for i, length in enumerate(lengths, start=1) if days in length), None)


class _Evidence:
    def __init__(self) -> None:
        self.years: dict[date, _Year] = {}

    def year(self, label: int, start: date) -> _Year:
        year = self.years.setdefault(start, _Year(label, start))
        if year.label != label:
            raise InvalidCalendarError(
                f"the fiscal year starting {start} is labelled both {year.label} and {label}"
            )
        return year

    def end(self, year: _Year, end: date) -> None:
        if year.end not in (None, end):
            raise InvalidCalendarError(f"fiscal year {year.label} ends on {year.end} and {end}")
        year.end = end

    def quarter(self, year: _Year, quarter: int, end: date) -> None:
        if year.quarter_ends.setdefault(quarter, end) != end:
            raise InvalidCalendarError(
                f"fiscal year {year.label}: Q{quarter} ends on "
                f"{year.quarter_ends[quarter]} and {end}"
            )


def build_calendar(covers: Sequence[Cover]) -> FiscalCalendar:
    """The longest contiguous calendar that ends with the latest fiscal year."""
    evidence = _Evidence()
    durations = {d for cover in covers for d in cover.durations}
    for cover in covers:
        year = evidence.year(cover.fiscal_year, cover.start)
        if cover.quarter is None:
            evidence.end(year, cover.end)
        else:
            evidence.quarter(year, cover.quarter, cover.end)
    _prior_years(evidence, covers, durations)
    years = [evidence.years[start] for start in sorted(evidence.years)]
    for earlier, later in itertools.pairwise(years):
        if later.label == earlier.label + 1:
            evidence.end(earlier, later.start - _DAY)
    lengths = _TO_WEEKDAY if _weekday_quarters(years) else _TO_DATE
    for start, end in durations:
        year = evidence.years.get(start)
        quarter = _quarter_of(start, end, lengths)
        if year is not None and quarter is not None:
            evidence.quarter(year, quarter, end)
    if _weekday_quarters(years):
        built = [_with_weekday_quarters(year) for year in years]
    else:
        month_based = _month_based(years)
        built = [_complete(year, month_based) for year in years]
    run: list[FiscalYear] = []
    for year in reversed(built):
        if year is None or (run and year.end + _DAY != run[0].start):
            break
        run.insert(0, year)
    if not run:
        raise InvalidCalendarError("no complete fiscal year can be built from the filings")
    return FiscalCalendar(run)


def _prior_years(
    evidence: _Evidence, covers: Sequence[Cover], durations: Iterable[tuple[date, date]]
) -> None:
    """Fiscal years seen only as comparatives in later filings."""
    ordered = sorted(durations, reverse=True)
    for cover in covers:
        if cover.quarter is None:
            continue
        lengths = _TO_WEEKDAY if _on_a_weekday(cover) else _TO_DATE
        for start, end in cover.durations:  # the same year-to-date period, one year before
            if (
                _days(start, cover.start) - 1 in _YEAR_DAYS
                and _quarter_of(start, end, lengths) == cover.quarter
            ):
                evidence.year(cover.fiscal_year - 1, start)
    changed = True
    while changed:  # annual comparatives chain back one year at a time
        changed = False
        for start, end in ordered:
            following = evidence.years.get(end + _DAY)
            if (
                following is not None
                and start not in evidence.years
                and _days(start, end) in _YEAR_DAYS
            ):
                evidence.end(evidence.year(following.label - 1, start), end)
                changed = True


def _month_based(years: Sequence[_Year]) -> bool:
    boundaries = [end for y in years for end in (y.end, *y.quarter_ends.values()) if end]
    return all(y.start.day == 1 for y in years) and all((b + _DAY).day == 1 for b in boundaries)


def _on_a_weekday(cover: Cover) -> bool:
    """A quarterly report whose year starts with a month and whose quarter ends within one."""
    return cover.start.day == 1 and (cover.end + _DAY).day != 1


def _weekday_quarters(years: Sequence[_Year]) -> bool:
    """Years of whole months, by every start and end that is known, but not such quarters. One
    start alone says nothing: a year of 52 weeks can begin on the first of a month too."""
    whole = all(y.start.day == 1 for y in years) and all(
        (y.end + _DAY).day == 1 for y in years if y.end
    )
    known = len(years) > 1 or any(y.end for y in years)
    return whole and known and not _month_based(years)


def _with_weekday_quarters(year: _Year) -> FiscalYear | None:
    """The year with the quarter ends that filings give. The others are 13 weeks from the nearest
    one until their own filing is read. None if no filing gives one, or if they do not fit."""
    given = {q: end for q, end in year.quarter_ends.items() if q < 4}
    if not given:
        return None
    ends: list[date] = []
    for quarter in (1, 2, 3):
        nearest = min(given, key=lambda q: abs(q - quarter))
        ends.append(
            given[nearest] + timedelta(days=(quarter - nearest) * WEEK_BASED_QUARTER_DAYS[0])
        )
    end = year.end or date(year.start.year + 1, year.start.month, 1) - _DAY
    return FiscalYear.weekday_quarters(year.label, year.start, end, (ends[0], ends[1], ends[2]))


def _complete(year: _Year, month_based: bool) -> FiscalYear | None:
    """The year with every quarter end, or None if the evidence leaves one open."""
    if month_based:
        months = year.start.month - 1 + 12
        end = year.end or date(year.start.year + months // 12, months % 12 + 1, 1) - _DAY
        built = FiscalYear.month_based(year.label, year.start, end)
        reported = dict(enumerate(built.quarter_ends, start=1))
        if any(reported.get(q) != e for q, e in year.quarter_ends.items()):
            raise InvalidCalendarError(f"fiscal year {year.label}: quarters are not month ends")
        return built
    end = year.end or year.start + timedelta(days=WEEK_BASED_YEAR_DAYS[0] - 1)
    if year.end is None and year.quarter_ends:
        last = max(year.quarter_ends)
        end = year.quarter_ends[last] + timedelta(days=WEEK_BASED_QUARTER_DAYS[0] * (4 - last))
    candidates = [
        ends
        for long_quarter in (None, 1, 2, 3, 4)
        if (ends := _week_ends(year, end, long_quarter)) is not None
    ]
    if len(candidates) != 1:
        return None  # a 53-week year whose long quarter no filing shows
    return FiscalYear.week_based(year.label, year.start, end, candidates[0])


def _week_ends(year: _Year, end: date, long_quarter: int | None) -> tuple[date, date, date] | None:
    """Q1 to Q3 ends if ``long_quarter`` has 14 weeks, or None if that contradicts evidence."""
    ends: list[date] = []
    cursor = year.start - _DAY
    for quarter in (1, 2, 3, 4):
        cursor += timedelta(days=WEEK_BASED_QUARTER_DAYS[quarter == long_quarter])
        ends.append(cursor)
        if year.quarter_ends.get(quarter, cursor) != cursor:
            return None
    return (ends[0], ends[1], ends[2]) if ends[3] == end else None
