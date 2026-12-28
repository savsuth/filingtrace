"""``config/validation.yaml`` and the work of two people under ``config/validation/``.

- ``validation.yaml``: the rules per figure and the expectations per company.
- ``validation/<TICKER>[.<anything>].yaml``: a transcription. Numbers that one person read from
  the printed statement of a filing, each with its row label, and the hash of the page.
- ``validation/reviews/*.yaml``: what a second person decided about one transcribed filing.

A review is a file of its own and names the transcription and the page by hash. It can change
neither, and once either changes it counts for nothing: it is out of date. A corrected
transcription is a new file that names the one it ``corrects``; the old one stays and is listed.
All of it is configuration, so every run records exactly the files it used.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from weekly_intel.analyze.config import Key, MetricsConfig
from weekly_intel.extract.intervals import Reported
from weekly_intel.universe import Universe

MonthDay = Annotated[str, StringConstraints(pattern=r"^(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])$")]
Said = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
# No digit or comma: a date beside the name would make one person look like two.
Person = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[^\W\d][^\d,;]*$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Accession = Annotated[str, StringConstraints(pattern=r"^\d{10}-\d{2}-\d{6}$")]
FileName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*\.yaml$")]
UNITS = {
    "USD": "iso4217:USD",
    "USD/share": "iso4217:USD/xbrli:shares",
    "shares": "xbrli:shares",
}


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Figure(_Model):
    """Something worth validating: a reported concept, or a metric calculated from some."""

    key: Key
    name: str
    concept: Key | None = None
    metric: Key | None = None
    plus: tuple[Key, ...] = ()
    minus: tuple[Key, ...] = ()
    mapping: Literal["proposed", "approved"]
    labels: tuple[str, ...] = ()
    """Wordings of its row, as printed in filings that were read; ``heading: row`` where the
    row's own words are not enough. ``wi read-printed`` looks for these and nothing else."""
    sign: str
    limits: str

    @property
    def reported_figures(self) -> tuple[Key, ...]:
        """The figures a person reads from a page for this one: itself, or its inputs."""
        return (self.key,) if self.concept is not None else (*self.plus, *self.minus)

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.concept is None) == (self.metric is None):
            raise ValueError(f"{self.key}: name a concept or a metric")
        if (self.metric is not None) != bool(self.plus):
            raise ValueError(f"{self.key}: a metric, and only a metric, needs its expected inputs")
        return self


class FiscalYearEnd(_Model):
    from_: MonthDay = Field(alias="from")
    to: MonthDay
    week_based: bool

    def includes(self, day: date) -> bool:
        found = f"{day:%m%d}"
        if self.from_ <= self.to:
            return self.from_ <= found <= self.to
        return found >= self.from_ or found <= self.to


class CompanyExpectation(_Model):
    fiscal_year_end: FiscalYearEnd
    first_period_end: date | None = None
    last_period_end: date | None = None
    breakdowns: dict[str, dict[str, str]] = {}
    """By axis, how the company's tables word each member. For the segments, in the order of
    the columns of the segment note."""
    notes: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _both_bounds(self) -> Self:
        if (self.first_period_end is None) != (self.last_period_end is None):
            raise ValueError("give both the first and the last expected period end, or neither")
        return self


class ValidationRules(_Model):
    figures: tuple[Figure, ...]
    companies: dict[str, CompanyExpectation]

    @model_validator(mode="after")
    def _inputs_exist(self) -> Self:
        concepts = {f.key for f in self.figures if f.concept is not None}
        if len({f.key for f in self.figures}) != len(self.figures):
            raise ValueError("figure keys must be unique")
        for figure in self.figures:
            if unknown := {*figure.plus, *figure.minus} - concepts:
                raise ValueError(f"{figure.key}: no such reported figure: {sorted(unknown)}")
        return self

    def check(self, metrics: MetricsConfig, universe: Universe) -> None:
        concepts = {c.key for c in metrics.canonical_concepts}
        names = {m.key for m in metrics.metrics}
        for figure in self.figures:
            if (figure.concept or figure.metric) not in (concepts if figure.concept else names):
                raise ValueError(f"{figure.key} names nothing in metrics.yaml")
        if unknown := set(self.companies) - {c.ticker for c in universe.companies}:
            raise ValueError(f"validation.yaml names unknown companies {sorted(unknown)}")


class Source(_Model):
    """The page the values were read from, relative to the evidence directory: a saved web page,
    or the text of a PDF with its layout (``wi read-printed``)."""

    file: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]*\.(html?|txt)$")
    sha256: Sha256
    pdf_sha256: Sha256 | None = None
    """The PDF that the text was taken from."""
    url: str | None = None

    @model_validator(mode="after")
    def _inside(self) -> Self:
        if ".." in self.file.split("/"):
            raise ValueError("the source must lie inside the evidence directory")
        return self


class Tolerance(_Model):
    """A difference beyond rounding that a person accepts. The default is none: two amounts
    agree if both can be the same number, given how each was rounded. A figure with a value
    that needs this is never validated."""

    plus_minus: Decimal = Field(gt=0)  # in the printed unit and scale
    reason: Said


Vintage = Literal["first_reported", "comparative", "restated"]
# manual: read by a person. automated: read from the page by a program (validate/printed.py), so
# it never validates a figure. synthetic: invented, like the filing it is for.
Origin = Literal["manual", "automated", "synthetic"]


class ExpectedValue(_Model):
    figure: Key
    label: str = Field(min_length=1)
    where: Said | None = None
    """The title of the statement and its page, as printed."""
    printed: str = Field(pattern=r"^(\(?\$?-?[0-9][0-9,]*(\.[0-9]+)?\)?|\u2014)$")
    """As it stands there. A long dash is how statements print nothing: zero."""
    scale: Literal[1, 1_000, 1_000_000, 1_000_000_000]
    unit: Literal["USD", "USD/share", "shares"]
    outflow: bool = False
    """The statement prints a payment as a negative number; the tagged fact is positive."""
    vintage: Vintage | None = None
    """Printed for the first time here, repeated from an earlier report, or changed since."""
    start: date | None  # None for a balance
    end: date
    tolerance: Tolerance | None = None

    @model_validator(mode="after")
    def _per_share(self) -> Self:
        if self.unit == "USD/share" and self.scale != 1:
            raise ValueError("an amount per share is printed in full: scale is 1")
        return self

    @property
    def span(self) -> tuple[date | None, date]:
        return self.start, self.end

    @property
    def allowance(self) -> Decimal | None:
        return None if self.tolerance is None else self.tolerance.plus_minus * self.scale

    @property
    def reported(self) -> Reported:
        """The value in units, with the precision it was printed with."""
        negative = self.printed.startswith("(") or "-" in self.printed
        digits = re.sub(r"[()$,-]", "", self.printed.replace("\u2014", "0"))
        number = Decimal(digits) * self.scale
        places = len(digits.partition(".")[2]) - (len(str(self.scale)) - 1)
        return Reported(-number if negative != self.outflow else number, places)


class ExpectedFiling(_Model):
    """One report, as named on its first page, and what its statements print."""

    accession_no: Accession
    form: str | None = None
    fiscal_period: str | None = None  # for people; the exact dates stand beside each value
    period_of_report: date | None = None
    accepted_at: AwareDatetime | None = None
    source: Source
    values: tuple[ExpectedValue, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _values_fit(self) -> Self:
        keys = [(v.figure, v.span) for v in self.values]
        if len(set(keys)) != len(keys):
            raise ValueError(f"{self.accession_no}: a figure is given twice for one period")
        for value in self.values:
            first = value.vintage == "first_reported"
            if first and self.period_of_report not in (None, value.end):
                raise ValueError(
                    f"{self.accession_no}: {named(value)} is not the period of this report, so it "
                    "is comparative or restated, not first_reported"
                )
        return self

    @property
    def missing(self) -> list[str]:
        """What a real transcription must say and this one does not."""
        filing = [
            f"{name} is empty"
            for name in ("form", "fiscal_period", "period_of_report", "accepted_at")
            if getattr(self, name) is None
        ]
        return filing + [
            f"{named(value)}: {name} is empty"
            for value in self.values
            for name in ("where", "vintage")
            if getattr(value, name) is None
        ]


def named(value: ExpectedValue | ReviewedValue) -> str:
    """A transcribed value as people refer to it: its figure and its period."""
    period = f"at {value.end}" if value.start is None else f"{value.start} to {value.end}"
    return f"{value.figure}, {period}"


class Correction(_Model):
    file: FileName
    reason: Said


class ExpectedValues(_Model):
    """A transcription file."""

    ticker: str
    origin: Origin
    prepared_by: Person
    prepared_on: date | None = None
    corrects: Correction | None = None
    """The transcription of the same filing that this one takes the place of."""
    filings: tuple[ExpectedFiling, ...]

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if len({f.accession_no for f in self.filings}) != len(self.filings):
            raise ValueError(f"{self.ticker}: a filing is transcribed twice")
        if self.origin == "manual":
            if self.prepared_on is None:
                raise ValueError("say when it was transcribed: prepared_on is empty")
            for filing in self.filings:
                if missing := filing.missing:
                    raise ValueError(f"{filing.accession_no}: {'; '.join(missing)}")
        return self


# --- The second person ---------------------------------------------------------------------------

Decision = Literal["approve", "reject", "pending"]
Discrepancy = Literal[
    "none",
    # The transcription is wrong. The words say what was misread.
    "label",
    "number",
    "period",
    "sign",
    "scale",
    "unit",
    "vintage",
    "other",
    # The transcription is right, and the program holds something else.
    "program_differs",
]
_ABOUT_THE_PROGRAM: frozenset[Discrepancy] = frozenset({"none", "program_differs"})


def _pending(value: Any) -> Any:
    return "pending" if value is None else value


class ReviewedValue(_Model):
    figure: Key
    start: date | None
    end: date
    decision: Annotated[Decision, BeforeValidator(_pending)] = "pending"
    discrepancy: Discrepancy = "none"
    notes: str = ""

    @model_validator(mode="after")
    def _explained(self) -> Self:
        wrong = self.discrepancy not in _ABOUT_THE_PROGRAM
        if self.decision == "approve" and wrong:
            raise ValueError(
                f"{named(self)}: approved with the discrepancy {self.discrepancy!r}; reject it, or "
                "say none or program_differs"
            )
        if self.decision == "reject" and not (wrong and self.notes.strip()):
            raise ValueError(
                f"{named(self)}: a rejection says which discrepancy (not none or "
                "program_differs) and explains it in notes"
            )
        return self


class Review(_Model):
    """A second person compared one transcribed filing with the page."""

    transcription: FileName
    transcription_sha256: Sha256
    accession_no: Accession
    page_sha256: Sha256
    reviewed_by: Person | None = None
    reviewed_at: datetime | None = None
    decision: Annotated[Decision, BeforeValidator(_pending)] = "pending"
    """Of the transcription as a whole. Without ``approve`` nothing in it is approved."""
    notes: str = ""
    values: tuple[ReviewedValue, ...] = ()

    @field_validator("reviewed_at", mode="before")
    @classmethod
    def _to_the_minute(cls, value: Any) -> Any:
        if value is not None and not isinstance(value, datetime) and ":" not in str(value):
            raise ValueError("give the date and the time, for example 2026-01-31 14:05")
        return value

    @model_validator(mode="after")
    def _signed(self) -> Self:
        keys = [(v.figure, v.start, v.end) for v in self.values]
        if len(set(keys)) != len(keys):
            raise ValueError("a figure is reviewed twice for one period")
        if any(d != "pending" for d in (self.decision, *(v.decision for v in self.values))) and (
            self.reviewed_by is None or self.reviewed_at is None
        ):
            raise ValueError("a decision needs a name and a time: reviewed_by and reviewed_at")
        if self.decision == "reject" and not self.notes.strip():
            raise ValueError("notes must say why the whole transcription is rejected")
        return self

    def of(self, value: ExpectedValue) -> ReviewedValue | None:
        key = (value.figure, value.start, value.end)
        return next((v for v in self.values if (v.figure, v.start, v.end) == key), None)


Standing = Literal["approved", "rejected", "pending", "out_of_date", "unreviewed"]


class Transcription(ExpectedFiling):
    """A transcribed filing in force, with who stands behind it."""

    file: str
    sha256: Sha256
    prepared_by: Person
    authors: tuple[Person, ...]
    """Also those of the versions it corrects: none of them can review it."""
    prepared_on: date | None
    corrects: Correction | None
    review: Review | None = None
    review_file: str | None = None
    void: str | None = None
    """Why the review no longer counts."""

    def standing(self, value: ExpectedValue) -> Standing:
        if self.review is None:
            return "unreviewed"
        if self.void is not None:
            return "out_of_date"
        if self.review.decision == "reject":
            return "rejected"
        mine = self.review.of(value)
        if mine is not None and mine.decision == "reject":
            return "rejected"
        if self.review.decision == "approve" and mine is not None and mine.decision == "approve":
            return "approved"
        return "pending"

    def dispute(self, value: ExpectedValue) -> str | None:
        """The page was read correctly, and the reviewer says the program holds something else."""
        mine = self.review.of(value) if self.review and self.void is None else None
        if mine is None or mine.discrepancy != "program_differs":
            return None
        return mine.notes or "the reviewer says that the program differs from the page"

    def rejection(self, value: ExpectedValue) -> str | None:
        """Why the reviewer does not accept it. It stays listed and proves nothing."""
        if self.review is None or self.standing(value) != "rejected":
            return None
        mine = self.review.of(value)
        if mine is not None and mine.decision == "reject":
            return f"{mine.discrepancy}: {mine.notes}"
        return self.review.notes


class Replaced(_Model):
    """A transcribed filing that a corrected one took the place of. Kept, and used for nothing."""

    accession_no: str
    file: str
    sha256: str
    by: str
    reason: str


class Evidence(_Model):
    """Everything two people wrote about one company."""

    ticker: str
    origin: Origin
    filings: tuple[Transcription, ...]
    replaced: tuple[Replaced, ...] = ()


class EvidenceFileError(ValueError):
    """A transcription or a review that cannot be used, in words for the person who wrote it."""


def _same_person(one: str, other: str) -> bool:
    first, second = (re.sub(r"[\W_]+", "", name).casefold() for name in (one, other))
    return first == second


def load_rules(config_dir: Path) -> ValidationRules:
    return ValidationRules.model_validate(
        yaml.safe_load((config_dir / "validation.yaml").read_text("utf-8"))
    )


def _inside(document: Any, step: str | int) -> Any:
    try:
        return document[step]
    except (KeyError, IndexError, TypeError):
        return None


def explain(error: ValidationError, document: object) -> list[str]:
    """What is wrong with a file, by the names its writer used."""
    found: list[str] = []
    empty: dict[str, list[str]] = {}
    for problem in error.errors():
        at: Any = document
        where: list[str] = []
        for step in problem["loc"]:
            at = _inside(at, step)
            if isinstance(step, str) and step not in ("filings", "values"):
                where.append(step)
            elif (figure := _inside(at, "figure")) is not None:
                start, end = _inside(at, "start"), _inside(at, "end")
                where.append(f"{figure}, " + (f"{start} to {end}" if start else f"at {end}"))
        if problem["type"] == "missing" or (at is None and problem["type"] != "value_error"):
            empty.setdefault(": ".join(where[:-1]), []).append(where[-1] if where else "the file")
            continue
        elif problem["type"] == "extra_forbidden":
            message = "is not a field of this file"
        else:
            message = _HINTS.get(where[-1] if where else "") or problem["msg"].removeprefix(
                "Value error, "
            )
        found.append(f"{': '.join(where)}: {message}" if where else message)
    return [
        *(
            f"{of}: {', '.join(names)}: empty" if of else f"{', '.join(names)}: empty"
            for of, names in empty.items()
        ),
        *found,
    ]


_HINTS = {
    "printed": 'copy the number as printed, in quotes, for example "1,234" or "(1,234)"',
    "scale": "must be 1, 1000, 1000000 or 1000000000",
    "unit": "must be USD, USD/share or shares",
    "outflow": "must be true or false",
    "vintage": "must be first_reported, comparative or restated",
    "decision": "must be approve, reject or pending",
    "discrepancy": "must be none, label, number, period, sign, scale, unit, vintage, other or "
    "program_differs",
    "start": "must be a date, YYYY-MM-DD, or null for a balance",
    "end": "must be a date, YYYY-MM-DD",
    "prepared_on": "must be a date, YYYY-MM-DD",
    "prepared_by": "must be a name, without digits, commas or a date",
    "reviewed_by": "must be a name, without digits, commas or a date",
    "sha256": "is not a SHA-256; ask for the form with --page",
}


def read_evidence_file[M: _Model](data: bytes, model: type[M]) -> M:
    try:
        document: object = yaml.safe_load(data.decode("utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        mark = getattr(exc, "problem_mark", None)
        at = f"line {mark.line + 1}" if mark is not None else "the file"
        raise EvidenceFileError(f"{at} cannot be read: check quotes, colons and spaces") from exc
    try:
        return model.model_validate(document)
    except ValidationError as exc:
        raise EvidenceFileError("\n".join(explain(exc, document))) from exc


def _read_all[M: _Model](directory: Path, model: type[M]) -> dict[str, tuple[M, str]]:
    found: dict[str, tuple[M, str]] = {}
    for path in sorted(directory.glob("*.yaml")):
        data = path.read_bytes()
        try:
            found[path.name] = read_evidence_file(data, model), hashlib.sha256(data).hexdigest()
        except EvidenceFileError as exc:
            raise EvidenceFileError(f"{path.name}: {exc}") from exc
    return found


def load_expected(config_dir: Path, rules: ValidationRules) -> dict[str, Evidence]:
    """The transcriptions in force and their reviews, by ticker. A company without any is absent."""
    directory = config_dir / "validation"
    files = _read_all(directory, ExpectedValues)
    reviews = _read_all(directory / "reviews", Review)
    reported = {f.key for f in rules.figures if f.concept is not None}
    replaced: dict[tuple[str, str], tuple[str, str]] = {}
    for name, (document, _) in files.items():
        ticker, held = document.ticker, {f.accession_no for f in document.filings}
        stem = name.removesuffix(".yaml")
        if not (stem == ticker or stem.startswith(f"{ticker}.")) or ticker not in rules.companies:
            raise EvidenceFileError(f"{name} is for {ticker}, or for no expected company")
        if unknown := {v.figure for f in document.filings for v in f.values} - reported:
            raise EvidenceFileError(f"{name} names no reported figure: {sorted(unknown)}")
        if document.corrects is not None:
            old = files.get(document.corrects.file)
            if old is None or not held <= {f.accession_no for f in old[0].filings}:
                raise EvidenceFileError(
                    f"{name} corrects {document.corrects.file}, which is not there or does not "
                    "transcribe the same filing"
                )
            for accession in held:
                replaced[document.corrects.file, accession] = (name, document.corrects.reason)
    _check_references(files, reviews)
    found: dict[str, Evidence] = {}
    for ticker in dict.fromkeys(document.ticker for document, _ in files.values()):
        mine = {n: f for n, f in files.items() if f[0].ticker == ticker}
        if any(document.origin == "manual" for document, _ in mine.values()):
            # What a person read takes the place of everything a program read.
            mine = {n: f for n, f in mine.items() if f[0].origin != "automated"}
        if len({document.origin for document, _ in mine.values()}) > 1:
            raise EvidenceFileError(f"{ticker} has values of two origins: {', '.join(mine)}")
        current: dict[str, Transcription] = {}
        for name, (document, sha256) in mine.items():
            for filing in document.filings:
                accession = filing.accession_no
                if (name, accession) in replaced:
                    continue
                if (other := current.get(accession)) is not None:
                    raise EvidenceFileError(
                        f"{accession} is transcribed twice, in {other.file} and {name}: a "
                        "corrected transcription names the old one under corrects"
                    )
                current[accession] = _with_review(
                    Transcription(
                        **filing.model_dump(),
                        file=name,
                        sha256=sha256,
                        prepared_by=document.prepared_by,
                        authors=_authors(name, files),
                        prepared_on=document.prepared_on,
                        corrects=document.corrects,
                    ),
                    reviews,
                )
        old = tuple(
            Replaced(accession_no=a, file=n, sha256=mine[n][1], by=by, reason=reason)
            for (n, a), (by, reason) in sorted(replaced.items())
            if n in mine
        )
        if lost := {r.accession_no for r in old} - set(current):
            raise EvidenceFileError(f"{', '.join(sorted(lost))}: the files correct each other")
        found[ticker] = Evidence(
            ticker=ticker,
            origin=next(iter(mine.values()))[0].origin,
            filings=tuple(current.values()),
            replaced=old,
        )
    return found


def _authors(name: str, files: Mapping[str, tuple[ExpectedValues, str]]) -> tuple[str, ...]:
    seen: dict[str, str] = {}
    while name not in seen:
        document = files[name][0]
        seen[name] = document.prepared_by
        name = document.corrects.file if document.corrects is not None else name
    return tuple(dict.fromkeys(seen.values()))


def _check_references(
    files: Mapping[str, tuple[ExpectedValues, str]], reviews: Mapping[str, tuple[Review, str]]
) -> None:
    for name, (review, _) in reviews.items():
        known = files.get(review.transcription)
        if known is None or review.accession_no not in {f.accession_no for f in known[0].filings}:
            raise EvidenceFileError(
                f"reviews/{name} is for {review.accession_no} in {review.transcription}, which is "
                "not there"
            )


def _with_review(filing: Transcription, reviews: Mapping[str, tuple[Review, str]]) -> Transcription:
    """The filing with the review that counts, or else with the last one that no longer does."""
    mine = [
        (name, review, why_void(review, filing))
        for name, (review, _) in sorted(reviews.items(), key=lambda r: (len(r[0]), r[0]))
        if (review.transcription, review.accession_no) == (filing.file, filing.accession_no)
    ]
    current = [m for m in mine if m[2] is None]
    if len(current) > 1:
        names = " and ".join(f"reviews/{name}" for name, _, _ in current)
        raise EvidenceFileError(f"{names} review the same transcription: only one can decide")
    if not mine:
        return filing
    name, review, void = (current or mine)[-1]
    if void is None:
        try:
            check_review(review, filing)
        except EvidenceFileError as exc:
            raise EvidenceFileError(f"reviews/{name}: {exc}") from exc
    return filing.model_copy(update={"review": review, "review_file": name, "void": void})


def why_void(review: Review, filing: Transcription) -> str | None:
    if review.transcription_sha256 != filing.sha256:
        return "the transcription changed after this review was begun"
    if review.page_sha256 != filing.source.sha256:
        return "it was made against another page"
    return None


def check_review(review: Review, filing: Transcription) -> None:
    who = review.reviewed_by
    if who is not None and any(_same_person(who, author) for author in filing.authors):
        raise EvidenceFileError(f"{who} cannot review their own work")
    when, prepared = review.reviewed_at, filing.prepared_on
    if when is not None and prepared is not None and when.date() < prepared:
        raise EvidenceFileError(f"reviewed on {when.date()}, before the transcription ({prepared})")
    transcribed = {(v.figure, v.start, v.end) for v in filing.values}
    for value in review.values:
        if (value.figure, value.start, value.end) not in transcribed:
            raise EvidenceFileError(f"{named(value)} is not in the transcription")
