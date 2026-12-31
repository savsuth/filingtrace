"""Fiscal-period resolution: XBRL context dates to fiscal periods (PLAN.md 5.3).

Pure and deterministic: inputs are ``datetime.date`` values and an explicit calendar.
Nothing is read from the database, the network or the clock.

The calendar is the company's contiguous sequence of fiscal years (and transition periods
when the fiscal year end changes), each fiscal year with its label and quarter ends. The
caller builds it from evidence: the annual and quarterly contexts and the dei labels of the
filings. It is never built from filing dates, and the resolver takes no filing date.

Resolution matches context dates exactly against the calendar's boundaries. A date range
that does not match exactly raises ``UnresolvablePeriodError`` with a stable ``reason`` code;
the resolver never rounds to the nearest period. Dates are the lexical dates as filed, with
the end inclusive (ADR 0001 4.4 C8).

Three shapes of fiscal year are accepted, and nothing else:
- **month-based**: 12 whole calendar months starting on the 1st, quarters ending on the
  last day of months 3, 6 and 9 (365 or 366 days);
- **week-based**: 52 or 53 weeks (364 or 371 days), each quarter 13 or 14 whole weeks,
  quarter ends given explicitly (the extra week's position varies by company);
- **weekday quarters**: 12 whole calendar months, but the first three quarters end on one
  weekday near the month ends, 13 or 14 whole weeks apart, given explicitly. The year end cuts
  the first and last quarter, so their lengths differ by some days from year to year.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise
from typing import Literal

PeriodKind = Literal["quarter", "year_to_date", "year", "instant"]

WEEK_BASED_YEAR_DAYS = (364, 371)  # 52 and 53 weeks; a calendar-month year has 365 or 366
WEEK_BASED_QUARTER_DAYS = (91, 98)  # 13 and 14 weeks
NEAR_MONTH_END = 6  # days: "the last Sunday of March" is at most this far from its end


class UnresolvablePeriodError(ValueError):
    """A date range that does not match the calendar exactly.

    ``reason`` is one of: ``end_before_start``, ``outside_calendar``,
    ``transition_period``, ``no_matching_period``, ``instant_not_on_boundary``,
    ``midpoint_ambiguous``.
    """

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason


class InvalidCalendarError(ValueError):
    """The calendar given by the caller is inconsistent."""


def _days(start: date, end: date) -> int:
    """Days in start..end, both inclusive."""
    return (end - start).days + 1


def _month_end(year: int, month: int) -> date:
    first_of_next = date(year + month // 12, month % 12 + 1, 1)
    return first_of_next - timedelta(days=1)


def _add_months_end(start: date, months: int) -> date:
    """The last day of the ``months``-th month counted from ``start``'s month."""
    index = start.month - 1 + months - 1
    return _month_end(start.year + index // 12, index % 12 + 1)


def _month_quarter_ends(start: date) -> tuple[date, date, date]:
    return (_add_months_end(start, 3), _add_months_end(start, 6), _add_months_end(start, 9))


@dataclass(frozen=True)
class FiscalYear:
    """One fiscal year. ``quarter_ends`` are the last days of Q1, Q2 and Q3.

    Build it with ``month_based``, ``week_based`` or ``weekday_quarters``. A directly
    constructed year is checked when it is put into a ``FiscalCalendar``.
    """

    label: int
    start: date
    end: date
    quarter_ends: tuple[date, date, date]

    @classmethod
    def month_based(cls, label: int, start: date, end: date) -> FiscalYear:
        """A 12-month fiscal year starting on the 1st, with quarters at month ends."""
        year = cls(label, start, end, _month_quarter_ends(start))
        year.check()
        return year

    @classmethod
    def week_based(
        cls, label: int, start: date, end: date, quarter_ends: tuple[date, date, date]
    ) -> FiscalYear:
        """A 52- or 53-week fiscal year with quarters of 13 or 14 whole weeks."""
        year = cls(label, start, end, quarter_ends)
        year.check()
        return year

    @classmethod
    def weekday_quarters(
        cls, label: int, start: date, end: date, quarter_ends: tuple[date, date, date]
    ) -> FiscalYear:
        """A 12-month fiscal year whose quarters end on a weekday near the month ends."""
        year = cls(label, start, end, quarter_ends)
        year.check()
        return year

    @property
    def week_based_year(self) -> bool:
        return _days(self.start, self.end) in WEEK_BASED_YEAR_DAYS

    def check(self) -> None:
        """Raise ``InvalidCalendarError`` unless the year has one of the three shapes."""
        days = _days(self.start, self.end)
        if self.week_based_year:
            for quarter in (1, 2, 3, 4):
                q_start, q_end = self.quarter_bounds(quarter)
                if q_end < q_start or _days(q_start, q_end) not in WEEK_BASED_QUARTER_DAYS:
                    raise InvalidCalendarError(
                        f"fiscal year {self.label}: Q{quarter} {q_start}..{q_end} "
                        "is not 13 or 14 weeks"
                    )
            return
        if self.start.day != 1 or self.end != _add_months_end(self.start, 12):
            raise InvalidCalendarError(
                f"fiscal year {self.label}: {self.start}..{self.end} ({days} days) is neither "
                "12 whole calendar months nor 52 or 53 weeks"
            )
        month_ends = _month_quarter_ends(self.start)
        near = all(
            abs((given - end).days) <= NEAR_MONTH_END
            for given, end in zip(self.quarter_ends, month_ends, strict=True)
        )
        weeks_apart = all(
            (later - earlier).days in WEEK_BASED_QUARTER_DAYS
            for earlier, later in pairwise(self.quarter_ends)
        )
        if self.quarter_ends != month_ends and not (near and weeks_apart):
            raise InvalidCalendarError(
                f"fiscal year {self.label}: quarter ends {self.quarter_ends} are not the "
                "month ends of a 12-month year, nor a weekday near them"
            )

    def year_end_signature(self) -> tuple[str, bool]:
        """The year end as MMDD and whether the year is week-based.

        This is the shape ``tests/fiscal_expectations.Detected`` compares with the
        independent table from PLAN.md 1.6.
        """
        return f"{self.end:%m%d}", self.week_based_year

    def weeks(self, start: date, end: date) -> int | None:
        """Whole weeks in start..end for a week-based year, else None."""
        return _days(start, end) // 7 if self.week_based_year else None

    def quarter_bounds(self, quarter: int) -> tuple[date, date]:
        starts = (self.start, *(e + timedelta(days=1) for e in self.quarter_ends))
        ends = (*self.quarter_ends, self.end)
        return starts[quarter - 1], ends[quarter - 1]


@dataclass(frozen=True)
class TransitionPeriod:
    """The period between two fiscal years when the fiscal year end changes (10-KT).

    It belongs to no fiscal year and has no quarters, so nothing inside it is resolved.
    """

    start: date
    end: date


@dataclass(frozen=True)
class ResolvedPeriod:
    """A resolved period, shaped like a ``fiscal_period`` row.

    ``fiscal_quarter`` is the quarter for a quarter, the last quarter covered for a
    year-to-date period, the quarter that just ended for an instant, and None for a year.
    ``calendar_quarter`` is set only for quarters (the midpoint rule, PLAN.md 5.3), and is
    None when the midpoint is ambiguous.
    """

    kind: PeriodKind
    fiscal_year: int
    fiscal_quarter: int | None
    start_date: date | None
    end_date: date
    weeks: int | None
    calendar_quarter: str | None


class FiscalCalendar:
    """A company's fiscal years and transition periods: contiguous and in order."""

    def __init__(self, entries: Sequence[FiscalYear | TransitionPeriod]) -> None:
        if not entries:
            raise InvalidCalendarError("a calendar needs at least one fiscal year")
        last_label: int | None = None
        for previous, current in pairwise(entries):
            if current.start != previous.end + timedelta(days=1):
                raise InvalidCalendarError(
                    f"gap or overlap between {previous.start}..{previous.end} "
                    f"and {current.start}..{current.end}"
                )
            if (
                isinstance(previous, FiscalYear)
                and isinstance(current, FiscalYear)
                and current.label != previous.label + 1
            ):
                raise InvalidCalendarError(
                    f"adjacent fiscal years need consecutive labels: {previous.label} "
                    f"then {current.label}"
                )
        for entry in entries:
            if entry.end < entry.start:
                raise InvalidCalendarError(f"{entry.start}..{entry.end} ends before it starts")
            if isinstance(entry, FiscalYear):
                entry.check()
                if last_label is not None and entry.label <= last_label:
                    raise InvalidCalendarError(
                        f"fiscal year labels must increase: {entry.label} after {last_label}"
                    )
                last_label = entry.label
        if last_label is None:
            raise InvalidCalendarError("a calendar needs at least one fiscal year")
        self.entries = tuple(entries)

    @property
    def years(self) -> tuple[FiscalYear, ...]:
        return tuple(e for e in self.entries if isinstance(e, FiscalYear))

    @property
    def start(self) -> date:
        return self.entries[0].start

    @property
    def end(self) -> date:
        return self.entries[-1].end

    def entry_containing(self, day: date) -> FiscalYear | TransitionPeriod | None:
        for entry in self.entries:
            if entry.start <= day <= entry.end:
                return entry
        return None


def calendar_quarter_of(start: date, end: date) -> str:
    """The calendar quarter containing the midpoint of start..end (PLAN.md 5.3).

    With an even number of days the midpoint lies between two days. If those two days are
    in different calendar quarters, the answer is ambiguous and ``UnresolvablePeriodError``
    (``midpoint_ambiguous``) is raised.
    """
    offset = (end - start).days
    lower = start + timedelta(days=offset // 2)
    upper = start + timedelta(days=(offset + 1) // 2)
    lower_q = f"{lower.year}Q{(lower.month - 1) // 3 + 1}"
    upper_q = f"{upper.year}Q{(upper.month - 1) // 3 + 1}"
    if lower_q != upper_q:
        raise UnresolvablePeriodError(
            "midpoint_ambiguous", f"{start}..{end} has its midpoint between {lower} and {upper}"
        )
    return lower_q


def _quarter_label(start: date, end: date) -> str | None:
    try:
        return calendar_quarter_of(start, end)
    except UnresolvablePeriodError:
        return None


def resolve_duration(calendar: FiscalCalendar, start: date, end: date) -> ResolvedPeriod:
    """Resolve a duration context (start and end inclusive) to a fiscal period."""
    if end < start:
        raise UnresolvablePeriodError("end_before_start", f"{start}..{end}")
    if start < calendar.start or end > calendar.end:
        raise UnresolvablePeriodError(
            "outside_calendar", f"{start}..{end} is outside {calendar.start}..{calendar.end}"
        )
    year = calendar.entry_containing(start)
    if not isinstance(year, FiscalYear) or isinstance(
        calendar.entry_containing(end), TransitionPeriod
    ):
        raise UnresolvablePeriodError("transition_period", f"{start}..{end}")
    for quarter in (1, 2, 3, 4):
        if year.quarter_bounds(quarter) == (start, end):
            return ResolvedPeriod(
                kind="quarter",
                fiscal_year=year.label,
                fiscal_quarter=quarter,
                start_date=start,
                end_date=end,
                weeks=year.weeks(start, end),
                calendar_quarter=_quarter_label(start, end),
            )
    if start == year.start:
        if end == year.end:
            return ResolvedPeriod(
                "year", year.label, None, start, end, year.weeks(start, end), None
            )
        for quarter in (2, 3):
            if end == year.quarter_ends[quarter - 1]:
                return ResolvedPeriod(
                    "year_to_date", year.label, quarter, start, end, year.weeks(start, end), None
                )
    raise UnresolvablePeriodError("no_matching_period", f"{start}..{end}")


def resolve_instant(calendar: FiscalCalendar, day: date) -> ResolvedPeriod:
    """Resolve an instant context. Only quarter and year ends resolve."""
    entry = calendar.entry_containing(day)
    if entry is None:
        raise UnresolvablePeriodError(
            "outside_calendar", f"{day} is outside {calendar.start}..{calendar.end}"
        )
    if isinstance(entry, TransitionPeriod):
        raise UnresolvablePeriodError("transition_period", str(day))
    ends = (*entry.quarter_ends, entry.end)
    if day not in ends:
        raise UnresolvablePeriodError("instant_not_on_boundary", str(day))
    return ResolvedPeriod("instant", entry.label, ends.index(day) + 1, None, day, None, None)


@dataclass(frozen=True)
class QuarterDerivation:
    """A discrete quarter as ``minuend - subtrahend`` (ADR 0001 7.1).

    Q2 = YTD(Q2) - Q1; Q3 = YTD(Q3) - YTD(Q2); Q4 = year - YTD(Q3). Every input starts on
    the fiscal year start, so a calculation never needs another calculation as input.
    """

    target: ResolvedPeriod
    minuend: ResolvedPeriod
    subtrahend: ResolvedPeriod


def discrete_quarter_inputs(
    calendar: FiscalCalendar, fiscal_year: int, quarter: int
) -> QuarterDerivation | None:
    """The periods whose difference gives a discrete quarter; None for Q1 (reported)."""
    if quarter not in (1, 2, 3, 4):
        raise ValueError(f"fiscal quarter must be 1 to 4, not {quarter}")
    year = next((y for y in calendar.years if y.label == fiscal_year), None)
    if year is None:
        raise UnresolvablePeriodError("outside_calendar", f"fiscal year {fiscal_year}")
    if quarter == 1:
        return None
    target = resolve_duration(calendar, *year.quarter_bounds(quarter))
    minuend_end = year.end if quarter == 4 else year.quarter_ends[quarter - 1]
    minuend = resolve_duration(calendar, year.start, minuend_end)
    subtrahend = resolve_duration(calendar, year.start, year.quarter_ends[quarter - 2])
    return QuarterDerivation(target, minuend, subtrahend)
