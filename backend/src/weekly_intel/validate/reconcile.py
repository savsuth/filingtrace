"""Compare what filings print with what the database holds, and say what that proves.

Two comparisons, both exact decimal arithmetic:

1. **filing**: each expected value against the fact extracted from the same filing, under the
   tags that ``metrics.yaml`` maps. An original and its restatement are separate filings, so
   each is held to its own page.
2. **quarter**: the discrete quarter the product shows (a coverage cell or a metric) against
   the same quarter worked out here from the expected values alone. It shares no code with
   ``analyze.compute``: that code is what it checks.

A difference is reported with what it looks like, for example a changed sign or a value found
under another tag. A look-alike is a lead for a person; it is never applied.

A restated amount can lie so close to the first one that rounding would explain the difference.
So agreement is not enough: where the product or a later filing rests on another filing than
the transcribed one, the two filings' own facts must give the same amount (``other_vintage``).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Context, Decimal
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Connection, text

from weekly_intel.analyze.compute import CompanyRow
from weekly_intel.analyze.config import MetricsConfig, concept_ref
from weekly_intel.db.facts import company_calendar
from weekly_intel.extract.intervals import Derived, Reported
from weekly_intel.extract.periods import FiscalCalendar
from weekly_intel.validate.config import (
    UNITS,
    Evidence,
    ExpectedValue,
    Figure,
    Standing,
    Transcription,
    ValidationRules,
)
from weekly_intel.validate.evidence import EvidenceError, Page

RULES_VERSION = "validation/3"

Outcome = Literal[
    "matched",
    # The database holds another number than the page.
    "value_mismatch",
    "sign_mismatch",
    "scale_mismatch",
    # The database holds no number to compare, and why.
    "concept_missing",
    "concept_mismatch",
    "dimension_only",
    "unit_mismatch",
    "period_mismatch",
    "rejected_fact",
    "filing_not_read",
    "filing_not_stored",
    "withheld",
    "not_answered",
    # Another filing than the transcribed one gives another amount: both may be right, and
    # the transcribed one says nothing about the version in force.
    "other_vintage",
    # The value has a tolerance that a person set, and lies within it. No agreement.
    "within_tolerance",
    # The form and the database disagree on which report this is.
    "filing_mismatch",
    # The expected value itself does not stand.
    "evidence_not_found",
    "rejected_by_reviewer",
    # The amounts agree, and the reviewer still says that the program holds something else.
    "disputed_by_reviewer",
]
CONTRADICTIONS: frozenset[Outcome] = frozenset(
    {"value_mismatch", "sign_mismatch", "scale_mismatch"}
)
Status = Literal[
    "validated",
    "provisional",
    "reconciled_synthetic",
    "contradicted",
    "awaiting_evidence",
    "unsupported",
]
State = Literal[
    "validated",
    "reconciled",  # all agree and were reviewed; an approval or a report is still missing
    "reconciled_synthetic",
    "unreviewed",  # transcribed, and no second person has looked
    "review_pending",  # a second person has begun, and has not decided on everything
    "review_out_of_date",  # the transcription or its page changed after the review
    "unresolved",  # reviewed, and not everything could be matched
    "rejected",
    "contradicted",
    "awaiting_evidence",
    "not_applicable",
]
"""Where a figure stands in the work of the people who validate it, for the report. The
database keeps only the coarser ``Status``."""
PROVEN: frozenset[Status] = frozenset({"validated", "reconciled_synthetic"})
Span = tuple[date | None, date]
Word = tuple[str, str, Span]  # filing, figure and period of a transcribed value
Row = Mapping[str, Any]
_EXACT = Context(prec=200)
_CANDIDATES = 5


@dataclass(frozen=True)
class Check:
    figure: str
    basis: Literal["filing", "quarter"]
    accession_no: str | None
    start: date | None
    end: date
    expected: Decimal
    found: Decimal | None
    outcome: Outcome
    detail: str = ""
    tag: str | None = None
    """What the filing's own fact for the figure and period stands under."""
    value: ExpectedValue | None = None  # of a filing, not of a quarter
    standing: Standing | None = None

    def as_json(self) -> dict[str, Any]:
        content = {
            "figure": self.figure,
            "basis": self.basis,
            "accession_no": self.accession_no,
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat(),
            "expected": format(self.expected, "f"),
            "found": None if self.found is None else format(self.found, "f"),
            "outcome": self.outcome,
            "detail": self.detail,
        }
        if self.value is not None:
            content |= {
                "tag": self.tag,
                "label": self.value.label,
                "where": self.value.where,
                "printed": self.value.printed,
                "scale": self.value.scale,
                "unit": self.value.unit,
                "vintage": self.value.vintage,
                "review": self.standing,
            }
        return content


@dataclass(frozen=True)
class Conclusion:
    figure: str
    status: Status
    reason: str
    evidence_origin: str | None
    expected_count: int
    matched_count: int
    state: State


def agrees(expected: Reported | Derived, low: Decimal, high: Decimal, value: Decimal) -> bool:
    """Whether both can be the same amount, given how far each was rounded. Neighbouring
    values at one precision only touch, so they do not agree."""
    return expected.value == value or (expected.low < high and low < expected.high)


# --- What each filing says of an amount --------------------------------------------------------


@dataclass(frozen=True)
class Amount:
    """A consolidated fact of one filing."""

    accession_no: str
    accepted_at: datetime
    tag: str
    span: Span
    unit: str
    value: Decimal
    low: Decimal
    high: Decimal

    def same_as(self, other: Amount) -> bool:
        """Whether one filing repeats the other. At one precision any difference is another
        amount; at two, the finer one must lie within the rounding of the coarser."""
        return self.value == other.value or (
            self.high - self.low != other.high - other.low
            and self.low < other.high
            and other.low < self.high
        )


class Amounts:
    """Every filing's word on every amount of a company, by fact and by figure."""

    def __init__(self, connection: Connection, company_id: int, tags: Mapping[str, list[str]]):
        self._tags = tags
        self.facts: dict[int, Amount] = {}
        self._filed: dict[tuple[str, Span, str], list[Amount]] = defaultdict(list)
        rows = connection.execute(
            text(
                "SELECT k.id, g.accession_no, g.accepted_at, k.unit, k.value, k.value_low, "
                "k.value_high, x.taxonomy || ':' || x.local_name AS tag, p.start_date, "
                "p.end_date, e.ended_change_set_id IS NULL AS current FROM fact k "
                "JOIN fact_extraction e ON e.id = k.extraction_id JOIN filing g "
                "ON g.id = k.filing_id JOIN xbrl_concept x ON x.id = k.concept_id "
                "JOIN fiscal_period p ON p.id = k.period_id "
                "WHERE k.company_id = :c AND k.dimension_set_id = 0 ORDER BY k.id"
            ),
            {"c": company_id},
        ).mappings()
        for r in rows:
            span = (r["start_date"], r["end_date"])
            amount = Amount(
                r["accession_no"],
                r["accepted_at"],
                r["tag"],
                span,
                r["unit"],
                r["value"],
                r["value_low"],
                r["value_high"],
            )
            self.facts[int(r["id"])] = amount
            if r["current"]:
                self._filed[amount.tag, span, amount.unit].append(amount)

    def of(self, figure: str, span: Span, unit: str) -> dict[str, Amount]:
        """By filing, under the first mapped tag that the filing uses."""
        found: dict[str, Amount] = {}
        for tag in self._tags[figure]:
            for amount in self._filed.get((tag, span, unit), ()):
                found.setdefault(amount.accession_no, amount)
        return found

    def figure(self, amount: Amount, among: Iterable[str]) -> str | None:
        return next((key for key in among if amount.tag in self._tags[key]), None)


def _differ(one: Amount, other: Amount) -> str:
    return (
        f"{one.accession_no} gives {format(one.value, 'f')} and "
        f"{other.accession_no} gives {format(other.value, 'f')}"
    )


# --- Expected values against the facts of the same filing ------------------------------------


def _facts(connection: Connection, filing_id: int) -> list[Row]:
    rows = connection.execute(
        text(
            "SELECT k.claim_kind, k.value, k.value_low, k.value_high, k.unit, "
            "k.dimension_set_id, k.rejection_reason, x.taxonomy || ':' || x.local_name AS tag, "
            "p.start_date, p.end_date FROM fact_claim k "
            "JOIN fact_extraction e ON e.id = k.extraction_id AND e.status = 'succeeded' "
            "AND e.ended_change_set_id IS NULL "
            "JOIN xbrl_concept x ON x.id = k.concept_id JOIN fiscal_period p ON p.id = k.period_id "
            "WHERE k.filing_id = :f ORDER BY x.taxonomy, x.local_name, p.end_date, k.claim_id"
        ),
        {"f": filing_id},
    ).mappings()
    return [dict(row) for row in rows]


def _filing_state(connection: Connection, accession: str) -> Row | None:
    row = (
        connection.execute(
            text(
                "SELECT f.id, f.form, f.period_of_report, f.accepted_at, f.collection_error, "
                "(SELECT e.status FROM fact_extraction e WHERE e.filing_id = f.id "
                "  ORDER BY (e.status = 'succeeded' AND e.ended_change_set_id IS NULL) DESC, "
                "  e.id DESC LIMIT 1) AS extraction, "
                "(SELECT e.error FROM fact_extraction e WHERE e.filing_id = f.id "
                "  ORDER BY e.id DESC LIMIT 1) AS error "
                "FROM filing f WHERE f.accession_no = :a"
            ),
            {"a": accession},
        )
        .mappings()
        .one_or_none()
    )
    return None if row is None else dict(row)


def compare_fact(
    value: ExpectedValue, tags: Sequence[str], facts: Sequence[Row]
) -> tuple[Outcome, Decimal | None, str]:
    """One expected value against the facts of its filing."""
    expected, span = value.reported, (value.start, value.end)
    unit = UNITS[value.unit]
    here = [f for f in facts if (f["start_date"], f["end_date"]) == span]
    for tag in tags:
        mine = [f for f in here if f["tag"] == tag and f["dimension_set_id"] == 0]
        in_unit = [f for f in mine if f["unit"] == unit]
        if not mine:
            continue
        if not in_unit:
            return "unit_mismatch", None, f"{tag} is reported in {mine[0]['unit']}"
        fact = in_unit[0]
        if fact["claim_kind"] == "rejection":
            return "rejected_fact", None, f"{tag}: {fact['rejection_reason']}"
        found: Decimal = fact["value"]
        if agrees(expected, fact["value_low"], fact["value_high"], found):
            return "matched", found, tag
        return _describe(expected, fact, tag)
    return _absent(expected, tags, unit, here, facts)


def _describe(expected: Reported, fact: Row, tag: str) -> tuple[Outcome, Decimal, str]:
    found: Decimal = fact["value"]
    if agrees(expected, -fact["value_high"], -fact["value_low"], -found):
        return "sign_mismatch", found, f"{tag} has the opposite sign"
    for power in (3, 6, 9):
        if found in (expected.value.scaleb(power, _EXACT), expected.value.scaleb(-power, _EXACT)):
            return "scale_mismatch", found, f"{tag} differs by a factor of 10^{power}"
    return "value_mismatch", found, tag


def _absent(
    expected: Reported, tags: Sequence[str], unit: str, here: Sequence[Row], facts: Sequence[Row]
) -> tuple[Outcome, None, str]:
    """No mapped tag has a consolidated value for the period. What is there instead?"""
    numbers = [f for f in facts if f["claim_kind"] == "fact" and f["unit"] == unit]
    if dimensional := [f for f in here if f["tag"] in tags]:
        return "dimension_only", None, f"{dimensional[0]['tag']} is given for members only"
    same = {
        f["tag"]
        for f in numbers
        if f in here and f["dimension_set_id"] == 0 and f["value"] == expected.value
    }
    if same:
        names = ", ".join(sorted(same)[:_CANDIDATES])
        return "concept_mismatch", None, f"the value is tagged {names}: a candidate, not applied"
    other = [f for f in numbers if f["tag"] in tags and f["value"] == expected.value]
    if other:
        found = other[0]
        return "period_mismatch", None, f"given for {found['start_date']} to {found['end_date']}"
    return "concept_missing", None, "no fact under " + ", ".join(tags)


def _superseded(
    value: ExpectedValue, accession: str, amounts: Amounts, transcribed: Collection[Word]
) -> str | None:
    """The latest filing that gives the amount, if it gives another one and nobody has
    transcribed that: then the printed page speaks for accounts no longer in force."""
    span = (value.start, value.end)
    filed = amounts.of(value.figure, span, UNITS[value.unit])
    latest = max(filed.values(), key=lambda a: (a.accepted_at, a.accession_no))
    mine = filed[accession]
    if mine.same_as(latest) or (latest.accession_no, value.figure, span) in transcribed:
        return None
    return f"{_differ(mine, latest)}, which is later and not transcribed"


def _tolerated(
    outcome: Outcome, expected: Decimal, found: Decimal | None, allowance: Decimal | None
) -> bool:
    """A value with a tolerance is never counted as agreeing, even if it does."""
    if allowance is None or found is None:
        return False
    difference = abs(_EXACT.subtract(expected, found))
    return outcome == "matched" or (outcome == "value_mismatch" and difference <= allowance)


def _another_filing(filing: Transcription, state: Row) -> str | None:
    """Where the first page of the transcribed report differs from the stored filing."""
    different = [
        f"{name} is {said}, stored is {state[name]}"
        for name in ("form", "period_of_report", "accepted_at")
        if (said := getattr(filing, name)) is not None and said != state[name]
    ]
    return "; ".join(different) or None


def check_filing(
    connection: Connection,
    filing: Transcription,
    evidence: Path,
    tags: Mapping[str, Sequence[str]],
    amounts: Amounts,
    transcribed: Collection[Word],
) -> list[Check]:
    state = _filing_state(connection, filing.accession_no)
    facts: Sequence[Row] = ()
    problem: tuple[Outcome, str] | None = None
    if state is None:
        problem = ("filing_not_stored", "")
    elif (other := _another_filing(filing, state)) is not None:
        problem = ("filing_mismatch", other)
    elif state["extraction"] != "succeeded":
        why = state["collection_error"] or state["error"] or "not extracted yet"
        problem = ("filing_not_read", str(why))
    else:
        facts = _facts(connection, state["id"])
    page, no_page = None, ""
    try:
        page = Page(evidence, filing.source)
    except EvidenceError as exc:
        no_page = str(exc)
    checks: list[Check] = []
    for value in filing.values:
        found: Decimal | None = None
        outcome: Outcome
        if (rejection := filing.rejection(value)) is not None:
            outcome, detail = "rejected_by_reviewer", rejection
        elif page is None or not page.prints(value.label, value.printed):
            detail = no_page or f"no row {value.label!r} with {value.printed}"
            outcome = "evidence_not_found"
        elif problem is not None:
            outcome, detail = problem
        else:
            outcome, found, detail = compare_fact(value, tags[value.figure], facts)
            later = None
            if outcome == "matched":
                later = _superseded(value, filing.accession_no, amounts, transcribed)
            if later is not None:
                outcome, detail = "other_vintage", later
            elif value.tolerance and _tolerated(
                outcome, value.reported.value, found, value.allowance
            ):
                outcome, detail = "within_tolerance", value.tolerance.reason
            elif outcome == "matched" and (dispute := filing.dispute(value)) is not None:
                outcome, detail = "disputed_by_reviewer", dispute
        mine = amounts.of(value.figure, value.span, UNITS[value.unit]).get(filing.accession_no)
        checks.append(
            Check(
                value.figure,
                "filing",
                filing.accession_no,
                value.start,
                value.end,
                value.reported.value,
                found,
                outcome,
                detail,
                mine.tag if mine is not None else None,
                value,
                filing.standing(value),
            )
        )
    return checks


# --- The product's quarters against the expected values ---------------------------------------


@dataclass(frozen=True)
class _Quarter:
    amount: Derived
    allowance: Decimal | None  # the tolerances of the values it is made of, added up


class _Book:
    """Expected values by figure and period, the last filing's word for each."""

    def __init__(self, filings: Iterable[Transcription], calendar: FiscalCalendar) -> None:
        self._values: dict[tuple[str, Span], ExpectedValue] = {}
        self._source: dict[tuple[str, Span], str] = {}
        self._per_share: set[str] = set()
        self.accessions: set[str] = set()
        for filing in filings:
            for value in filing.values:
                if filing.rejection(value) is not None:
                    continue
                self.accessions.add(filing.accession_no)
                self._values[value.figure, (value.start, value.end)] = value
                self._source[value.figure, (value.start, value.end)] = filing.accession_no
                if value.unit != "USD":
                    self._per_share.add(value.figure)
        self.quarters = [y.quarter_bounds(q) for y in calendar.years for q in (1, 2, 3, 4)]
        self._year_start = {
            y.quarter_bounds(q)[1]: y.start for y in calendar.years for q in (1, 2, 3, 4)
        }

    def source(self, figure: str, span: Span) -> str | None:
        """The transcribed filing whose word on the amount is used here."""
        return self._source.get((figure, span))

    def quarter(self, figure: str, start: date, end: date) -> _Quarter | None:
        """The discrete quarter, printed or as a difference of year-to-date amounts."""
        for span in ((start, end), (None, end)):
            if (value := self._values.get((figure, span))) is not None:
                return _combine([value], [])
        opening = self._year_start[end]
        whole = self._values.get((figure, (opening, end)))
        before = self._values.get((figure, (opening, start - timedelta(days=1))))
        if figure in self._per_share or whole is None or before is None:
            return None
        return _combine([whole], [before])

    def calculated(self, figure: Figure, start: date, end: date) -> _Quarter | None:
        plus = [self.quarter(key, start, end) for key in figure.plus]
        minus = [self.quarter(key, start, end) for key in figure.minus]
        if None in plus or None in minus:
            return None
        return _combine([v for v in plus if v], [v for v in minus if v])


def _combine(
    plus: Sequence[ExpectedValue | _Quarter], minus: Sequence[ExpectedValue | _Quarter]
) -> _Quarter:
    def amount(part: ExpectedValue | _Quarter) -> Reported | Derived:
        return part.reported if isinstance(part, ExpectedValue) else part.amount

    def total(ups: Iterable[Decimal], downs: Iterable[Decimal]) -> Decimal:
        result = Decimal(0)
        for amount in ups:
            result = _EXACT.add(result, amount)
        for amount in downs:
            result = _EXACT.subtract(result, amount)
        return result

    ups, downs = [amount(p) for p in plus], [amount(m) for m in minus]
    allowances = [p.allowance for p in (*plus, *minus) if p.allowance is not None]
    return _Quarter(
        Derived(
            total((p.value for p in ups), (m.value for m in downs)),
            total((p.low for p in ups), (m.high for m in downs)),
            total((p.high for p in ups), (m.low for m in downs)),
        ),
        total(allowances, ()) if allowances else None,
    )


_CELLS = """
SELECT k.key, p.end_date, v.state, v.reason, coalesce(f.value, c.value) AS value,
  coalesce(f.value_low, c.value_low) AS low, coalesce(f.value_high, c.value_high) AS high,
  ARRAY(SELECT s.id FROM fact s WHERE s.id = v.fact_id OR s.id IN (SELECT fact_id
    FROM calculation_input WHERE calculation_id = v.calculation_id) ORDER BY 1) AS sources
FROM coverage_current v JOIN fiscal_period p ON p.id = v.period_id
JOIN canonical_concept k ON k.id = v.canonical_concept_id
LEFT JOIN fact f ON f.id = v.fact_id LEFT JOIN calculation c ON c.id = v.calculation_id
WHERE v.company_id = :c
"""
_METRICS = """
SELECT m.metric_key AS key, p.end_date, m.state, m.reason, m.value, m.value_low AS low,
  m.value_high AS high,
  ARRAY(SELECT DISTINCT s.id FROM metric_input i JOIN fact s ON s.id = i.fact_id
    OR s.id IN (SELECT fact_id FROM calculation_input WHERE calculation_id = i.calculation_id)
    WHERE i.metric_value_id = m.id ORDER BY 1) AS sources
FROM metric_value m JOIN fiscal_period p ON p.id = m.period_id
WHERE m.company_id = :c AND m.ended_change_set_id IS NULL
"""


def _check_quarters(
    connection: Connection,
    company: CompanyRow,
    figures: Iterable[Figure],
    book: _Book,
    amounts: Amounts,
) -> list[Check]:
    answers: dict[tuple[bool, str, date], Row] = {}
    for is_metric, sql in ((False, _CELLS), (True, _METRICS)):
        for row in connection.execute(text(sql), {"c": company.id}).mappings():
            answers[is_metric, row["key"], row["end_date"]] = dict(row)
    checks: list[Check] = []
    for figure in figures:
        for start, end in book.quarters:
            expected = (
                book.calculated(figure, start, end)
                if figure.metric
                else book.quarter(figure.key, start, end)
            )
            if expected is None:
                continue
            row = answers.get(
                (figure.metric is not None, figure.metric or figure.concept or "", end)
            )
            others = _other_filings(figure, row, book, amounts) if row else ()
            outcome, found, detail = compare_quarter(expected.amount, row, others)
            amount = expected.amount.value
            if _tolerated(outcome, amount, found, expected.allowance):
                outcome, detail = "within_tolerance", "a tolerance was set for a printed value"
            checks.append(
                Check(figure.key, "quarter", None, start, end, amount, found, outcome, detail)
            )
    return checks


@dataclass(frozen=True)
class OtherFiling:
    """An amount the product rests on, from another filing than the one transcribed for it."""

    detail: str
    transcribed: bool  # something of that filing was; if not, the difference may be its own
    known_to_differ: bool  # both filings give the amount, and not the same


def _other_filings(
    figure: Figure, row: Row, book: _Book, amounts: Amounts
) -> tuple[OtherFiling, ...]:
    found: list[OtherFiling] = []
    for used in (amounts.facts[f] for f in row["sources"] if f in amounts.facts):
        key = amounts.figure(used, figure.reported_figures)
        source = book.source(key, used.span) if key else None
        if key is None or source == used.accession_no:
            continue
        transcribed = used.accession_no in book.accessions
        if source is None:  # the expected quarter is made of other amounts
            if not transcribed:
                detail = f"rests on {used.accession_no}, not transcribed"
                found.append(OtherFiling(detail, False, False))
            continue
        page = amounts.of(key, used.span, used.unit).get(source)
        if page is None:
            detail = f"rests on {used.accession_no}; transcribed is {source}"
            found.append(OtherFiling(detail, transcribed, False))
        elif not used.same_as(page):
            detail = f"rests on {used.accession_no}: {_differ(used, page)}, the transcribed one"
            found.append(OtherFiling(detail, transcribed, True))
    return tuple(found)


def compare_quarter(
    expected: Derived, row: Row | None, others: Sequence[OtherFiling]
) -> tuple[Outcome, Decimal | None, str]:
    """The product's quarter against the expected one. Rounding never explains a restatement,
    so agreement counts only if no other filing with another amount is behind it."""
    if row is None:
        return "not_answered", None, "the product has no row for the quarter"
    if row["state"] == "needs_review":
        return "withheld", None, str(row["reason"])
    if row["state"] != "present":
        return "not_answered", None, f"{row['state']}: {row['reason']}"
    value: Decimal = row["value"]
    exact = expected.value == value
    if agrees(expected, row["low"], row["high"], value):
        doubtful = [o for o in others if o.known_to_differ or not exact]
        if not doubtful:
            return "matched", value, "" if exact else "equal within rounding"
    else:
        doubtful = [o for o in others if not o.transcribed]
        if not doubtful:
            return "value_mismatch", value, ""
    return "other_vintage", value, "; ".join(dict.fromkeys(o.detail for o in doubtful))


# --- What it adds up to ------------------------------------------------------------------------


@dataclass(frozen=True)
class Reconciliation:
    checks: tuple[Check, ...]
    conclusions: tuple[Conclusion, ...]


def reconcile_company(
    connection: Connection,
    company: CompanyRow,
    rules: ValidationRules,
    metrics: MetricsConfig,
    expected: Evidence | None,
    evidence: Path,
) -> Reconciliation:
    applies = {
        **{c.key: company.archetype in c.applies_to for c in metrics.canonical_concepts},
        **{m.key: company.archetype in m.applies_to for m in metrics.metrics},
    }
    usable = [f for f in rules.figures if applies[f.concept or f.metric or ""]]
    checks: list[Check] = []
    kinds: dict[str, set[str]] = defaultdict(set)
    undecided: dict[str, dict[str, State]] = defaultdict(dict)
    if expected is not None:
        order = {a: s["accepted_at"] for a, s in _states(connection, expected).items()}
        tags = tags_by_figure(company, rules, metrics)
        amounts = Amounts(connection, company.id, tags)
        transcribed = words(expected)
        for filing in expected.filings:
            if unusable := {v.figure for v in filing.values} - set(tags):
                raise ValueError(
                    f"{filing.accession_no}: {sorted(unusable)} not used for {company.archetype}"
                )
            checks += check_filing(connection, filing, evidence, tags, amounts, transcribed)
            longest = max(
                ((v.end - v.start).days for v in filing.values if v.start is not None), default=0
            )
            for value in filing.values:
                standing = filing.standing(value)
                if standing != "rejected":
                    kinds[value.figure].add("annual" if longest > 300 else "quarterly")
                # Invented pages come without a review. One that was begun counts like any other.
                if standing != "unreviewed" or expected.origin == "manual":
                    undecided[value.figure] |= _open(filing.accession_no, standing)
        calendar = company_calendar(connection, company.id)
        if calendar is not None:
            read = sorted(
                (f for f in expected.filings if f.accession_no in order),
                key=lambda f: order[f.accession_no],
            )
            checks += _check_quarters(connection, company, usable, _Book(read, calendar), amounts)
    by_figure: dict[str, list[Check]] = defaultdict(list)
    for check in checks:
        by_figure[check.figure].append(check)
    found = {
        figure.key: conclude(
            figure,
            by_figure[figure.key],
            None if figure in usable else f"not used for {company.archetype} companies",
            expected.origin if expected is not None else None,
            undecided=_worst(undecided[key] for key in figure.reported_figures),
            both_kinds=all(len(kinds[key]) == 2 for key in figure.reported_figures),
        )
        for figure in rules.figures
    }
    return Reconciliation(
        tuple(checks), tuple(no_better_than_inputs(f, found) for f in rules.figures)
    )


def words(expected: Evidence) -> set[Word]:
    """Every amount that somebody transcribed and nobody rejected."""
    return {
        (f.accession_no, v.figure, v.span)
        for f in expected.filings
        for v in f.values
        if f.rejection(v) is None
    }


def tags_by_figure(
    company: CompanyRow, rules: ValidationRules, metrics: MetricsConfig
) -> dict[str, list[str]]:
    """The mapped tags of every reported figure that is used for this kind of company."""
    applies = {c.key for c in metrics.canonical_concepts if company.archetype in c.applies_to}
    return {
        f.key: [
            str(concept_ref(tag, company.cik))
            for tag in metrics.tags(f.concept, company.archetype, company.ticker)
        ]
        for f in rules.figures
        if f.concept is not None and f.concept in applies
    }


# What is still missing from the second person, from the most to the least urgent.
_UNDECIDED: dict[State, str] = {
    "review_out_of_date": "review out of date",
    "review_pending": "review pending",
    "unreviewed": "not reviewed",
}


def _open(accession: str, standing: Standing) -> dict[str, State]:
    states: dict[Standing, State] = {
        "out_of_date": "review_out_of_date",
        "pending": "review_pending",
        "unreviewed": "unreviewed",
    }
    return {accession: states[standing]} if standing in states else {}


def _worst(given: Iterable[Mapping[str, State]]) -> dict[str, State]:
    pairs = [pair for each in given for pair in each.items()]
    return {a: s for state in reversed(_UNDECIDED) for a, s in pairs if s == state}


def no_better_than_inputs(figure: Figure, found: Mapping[str, Conclusion]) -> Conclusion:
    """A calculated figure proves nothing that the figures it is made of do not."""
    mine = found[figure.key]
    weaker = [
        f"{key} is {found[key].status.replace('_', ' ')}"
        for key in (*figure.plus, *figure.minus)
        if found[key].status not in PROVEN
    ]
    if mine.status not in PROVEN or not weaker:
        return mine
    settled = {found[key].state for key in (*figure.plus, *figure.minus)} <= {
        "validated",
        "reconciled",
    }
    return replace(
        mine,
        status="provisional",
        reason=f"{mine.reason}; but {', '.join(weaker)}",
        state="reconciled" if settled else "unresolved",
    )


def _states(connection: Connection, expected: Evidence) -> dict[str, Row]:
    """The stored filings whose words the product can know: those it read."""
    found = {f.accession_no: _filing_state(connection, f.accession_no) for f in expected.filings}
    return {a: s for a, s in found.items() if s is not None and s["extraction"] == "succeeded"}


def conclude(
    figure: Figure,
    checks: Sequence[Check],
    unsupported: str | None,
    origin: str | None,
    *,
    undecided: Mapping[str, State],
    both_kinds: bool,
) -> Conclusion:
    """``undecided``: the filings behind the figure without a second person's decision that
    counts, each with why."""
    counts = Counter(c.outcome for c in checks)
    total, matched = len(checks), counts["matched"]

    def conclusion(status: Status, state: State, reason: str) -> Conclusion:
        evidence = origin if checks else None
        return Conclusion(figure.key, status, reason, evidence, total, matched, state)

    if unsupported is not None:
        return conclusion("unsupported", "not_applicable", unsupported)
    if not checks:
        reason = "no printed value has been transcribed"
        return conclusion("awaiting_evidence", "awaiting_evidence", reason)
    rejected = counts["rejected_by_reviewer"]
    if rejected == total:
        reason = f"the reviewer rejected every transcribed value ({total})"
        return conclusion("awaiting_evidence", "rejected", reason)
    by_state: dict[State, list[str]] = {
        s: sorted(a for a, of in undecided.items() if of == s) for s in _UNDECIDED
    }
    alone: State | None = next((s for s, filings in by_state.items() if filings), None)
    no_review = "; ".join(
        f"{_UNDECIDED[s]}: {', '.join(filings)}" for s, filings in by_state.items() if filings
    )
    others = ", ".join(
        f"{n} {o.replace('_', ' ')}" for o, n in sorted(counts.items()) if o != "matched"
    )
    if any(outcome in CONTRADICTIONS for outcome in counts):
        reason = f"{matched} of {total} agree; {others}"
        return conclusion("contradicted", "contradicted", reason)
    if others:
        reason = f"{matched} of {total} agree; {others}" + (f"; {no_review}" if alone else "")
        state: State = "rejected" if rejected else alone or "unresolved"
        return conclusion("provisional", state, reason)
    if origin == "synthetic" and alone is None:
        reason = f"all {total} agree, on invented data"
        return conclusion("reconciled_synthetic", "reconciled_synthetic", reason)
    missing = [no_review] if alone else []
    if origin == "automated":  # so it can never go further than this
        missing.append("a program read the pages, and no person has checked it")
    if figure.mapping != "approved":
        missing.append("the mapping is not approved")
    if not both_kinds:
        missing.append("needs an annual and a quarterly report")
    if missing:
        reason = f"all {total} agree; {'; '.join(missing)}"
        return conclusion("provisional", alone or "reconciled", reason)
    return conclusion("validated", "validated", f"all {total} agree")
