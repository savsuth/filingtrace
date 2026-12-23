"""The commands of the two people: check a form, hand it in, and begin its review.

None of them replaces a file. What was handed in is read-only, a correction is a new file, and a
review that no longer counts stays beside the one that takes its place.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import count
from pathlib import Path

import yaml
from sqlalchemy import Connection

from weekly_intel.analyze.compute import CompanyRow
from weekly_intel.analyze.config import MetricsConfig, load_metrics
from weekly_intel.universe import load_universe
from weekly_intel.validate.config import (
    UNITS,
    EvidenceFileError,
    ExpectedValues,
    Review,
    Transcription,
    load_expected,
    load_rules,
    named,
    read_evidence_file,
)
from weekly_intel.validate.evidence import EvidenceError, Page, against_pages
from weekly_intel.validate.reconcile import Amounts, Check, check_filing, tags_by_figure, words
from weekly_intel.validate.template import UNIT_KINDS, in_words

_READ_ONLY = 0o444


@dataclass(frozen=True)
class Checked:
    """What ``wi validation-check`` says. Without problems the file can be used."""

    kind: str
    problems: tuple[str, ...]
    summary: str = ""


def check_file(path: Path, config_dir: Path, evidence: Path) -> Checked:
    """A form, a transcription or a review against the page and the rules. It reads no database,
    so it cannot tell the transcriber what the program extracted."""
    data = path.read_bytes()
    try:
        document: object = yaml.safe_load(data.decode("utf-8", "replace"))
    except yaml.YAMLError:
        document = None  # said better below
    if isinstance(document, dict) and "transcription" in document:
        return _check_review(path, data, config_dir, evidence)
    try:
        expected = read_evidence_file(data, ExpectedValues)
    except EvidenceFileError as exc:
        return Checked("transcription", tuple(str(exc).splitlines()))
    problems = _check_transcription(expected, config_dir, evidence)
    total = sum(len(f.values) for f in expected.filings)
    return Checked("transcription", tuple(problems), f"{total} values, each found on its page")


def _check_transcription(expected: ExpectedValues, config_dir: Path, evidence: Path) -> list[str]:
    rules, metrics = load_rules(config_dir), load_metrics(config_dir)
    kinds = {c.key: c for c in metrics.canonical_concepts}
    concepts = {f.key: kinds[f.concept] for f in rules.figures if f.concept is not None}
    archetypes = {c.ticker: c.archetype for c in load_universe(config_dir).companies}
    if expected.ticker not in rules.companies:
        return [f"ticker: {expected.ticker} is no company of this installation"]
    archetype = archetypes[expected.ticker]
    problems: list[str] = []
    if expected.prepared_on is None:
        problems.append("prepared_on is empty")
    for filing in expected.filings:
        problems += filing.missing
        page: Page | None = None
        try:
            page = Page(evidence, filing.source)
        except EvidenceError as exc:
            problems.append(f"source: {exc}")
        for value in filing.values:
            concept = concepts.get(value.figure)
            if concept is None or archetype not in concept.applies_to:
                problems.append(f"{named(value)}: this figure is not used for {expected.ticker}")
                continue
            if value.unit != UNIT_KINDS.get(concept.unit_kind):
                problems.append(
                    f"{named(value)}: unit is {value.unit}, and this figure is in "
                    f"{UNIT_KINDS.get(concept.unit_kind)}"
                )
            if (value.start is None) != (concept.period_type == "instant"):
                problems.append(f"{named(value)}: start and end are not as in the form")
            if page is not None and not page.prints(value.label, value.printed):
                problems.append(
                    f"{named(value)}: the page has no row {value.label!r} with {value.printed}"
                )
    return problems


def _check_review(path: Path, data: bytes, config_dir: Path, evidence: Path) -> Checked:
    try:
        review = read_evidence_file(data, Review)
        filing = _reviewed(path.name, config_dir)
        Page(evidence, filing.source)
    except (EvidenceFileError, EvidenceError) as exc:
        return Checked("review", tuple(str(exc).splitlines()))
    if filing.void is not None or filing.review != review:
        reason = filing.void or "another review of the transcription counts"
        return Checked("review", (f"out of date: {reason}; begin a new one with wi review-sheet",))
    standing = Counter(filing.standing(v) for v in filing.values)
    counts = ", ".join(f"{n} {s}" for s, n in sorted(standing.items()))
    problems = [
        f"{named(v)}: still pending" for v in filing.values if filing.standing(v) == "pending"
    ]
    if review.decision == "pending":
        problems = ["decision is pending for the transcription as a whole, so nothing is approved"]
    return Checked("review", tuple(problems), f"{len(filing.values)} values: {counts}")


def _reviewed(name: str, config_dir: Path) -> Transcription:
    for expected in load_expected(config_dir, load_rules(config_dir)).values():
        for filing in expected.filings:
            if filing.review_file == name:
                return filing
    raise EvidenceFileError(
        f"{name} is not the review that counts in {config_dir / 'validation' / 'reviews'}"
    )


def submit(path: Path, config_dir: Path) -> Path:
    """Put a checked form where ``wi validate`` reads it, under a new name and read-only."""
    data = path.read_bytes()
    expected = read_evidence_file(data, ExpectedValues)
    rules = load_rules(config_dir)
    accessions = {f.accession_no for f in expected.filings}
    corrected = expected.corrects.file if expected.corrects is not None else None
    for known in load_expected(config_dir, rules).values():
        for filing in known.filings:
            if filing.accession_no in accessions and filing.file != corrected:
                raise EvidenceFileError(
                    f"{filing.accession_no} was handed in as {filing.file}, which is kept. To "
                    "correct it, name that file and the reason under corrects"
                )
    stem = f"{expected.ticker}.{min(accessions)}"
    written = _write_new(config_dir / "validation", stem, lambda _: data)
    try:
        load_expected(config_dir, rules)
    except EvidenceFileError:
        written.unlink()  # made a moment ago, and it would stop every validation
        raise
    written.chmod(_READ_ONLY)
    return written


def _write_new(directory: Path, stem: str, content: Callable[[Path], bytes]) -> Path:
    """Under the first name nobody has used, and never over a file."""
    directory.mkdir(parents=True, exist_ok=True)
    for number in count(1):
        path = directory / (f"{stem}.yaml" if number == 1 else f"{stem}.{number}.yaml")
        try:
            with path.open("xb") as handle:
                handle.write(content(path))
        except FileExistsError:
            continue
        return path
    raise AssertionError  # count() does not end


# --- The review sheet ----------------------------------------------------------------------------

_SHEET = """\
# Review of {transcription}
# {accession}: {about}. Transcribed by {author}.
#
# You need this file and the page: {page}
#
# 1. For every entry, first find the row and the column on the page yourself, then compare them
#    with the lines "page" and "as printed". Only then look at what the program extracted.
# 2. Write a decision for every entry:
#      approve  the transcription says what the page prints: label, number, period, sign, scale,
#               unit and vintage
#      reject   it does not. Say which under discrepancy, and what the page prints under notes
#      pending  not decided yet. An entry left at pending proves nothing
#    discrepancy is one of: none, label, number, period, sign, scale, unit, vintage, other, or
#    program_differs if the transcription is right and the program holds something else. Approve
#    those: they are errors of the program, and you do not have to make them agree.
# 3. Then decide on the transcription as a whole, below. Without approve there, nothing in it is
#    approved. Give your name and the time.
# 4. Check this file with: wi validation-check {path} --evidence {evidence}
#
# Change nothing but decision, discrepancy, notes, reviewed_by and reviewed_at. Do not correct
# the transcription: whoever wrote it hands in a new one, and it gets a new review. The four lines
# after this one tie your review to exactly this transcription and this page. If either changes
# by one character, the review is out of date and counts for nothing.
transcription: {transcription}
transcription_sha256: {transcription_sha256}
accession_no: {accession}
page_sha256: {page_sha256}
reviewed_by:  # your name, without a date. Not the person who transcribed
reviewed_at:  # date and time, for example 2026-01-31 14:05
decision: pending  # approve, reject or pending
notes: ""
values:
"""


def begin_reviews(
    connection: Connection,
    name: str,
    companies: Sequence[CompanyRow],
    metrics: MetricsConfig,
    config_dir: Path,
    evidence: Path,
) -> list[Path]:
    """A sheet for each filing of a transcription that has no review in force."""
    rules = load_rules(config_dir)
    everything = load_expected(config_dir, rules).values()
    found = next((e for e in everything if name in {f.file for f in e.filings}), None)
    if found is None:
        raise EvidenceFileError(f"{name} is not a transcription in force in {config_dir}")
    company = next((c for c in companies if c.ticker == found.ticker), None)
    if company is None:
        raise EvidenceFileError(f"{found.ticker} is not in the database")
    expected = against_pages(found, evidence)
    mine = [f for f in expected.filings if f.file == name]
    open_ = [f for f in mine if f.review is None or f.void is not None]
    if not open_:
        files = ", ".join(sorted({str(f.review_file) for f in mine}))
        raise EvidenceFileError(f"{name} has a review in force, which is kept: {files}")
    for filing in open_:
        Page(evidence, filing.source)  # nobody can review against a page that is not there
    tags = tags_by_figure(company, rules, metrics)
    amounts = Amounts(connection, company.id, tags)
    directory = config_dir / "validation" / "reviews"
    names = {f.key: f.name for f in rules.figures}
    written: list[Path] = []
    for filing in open_:
        checks = check_filing(connection, filing, evidence, tags, amounts, words(expected))
        stem = name.removesuffix(".yaml")
        if filing.accession_no not in stem:
            stem = f"{stem}.{filing.accession_no}"
        sheet = partial(_sheet, filing, checks, amounts, names, evidence)
        written.append(_write_new(directory, f"{stem}.review", sheet))
    return written


def _sheet(
    filing: Transcription,
    checks: Sequence[Check],
    amounts: Amounts,
    names: Mapping[str, str],
    evidence: Path,
    path: Path,
) -> bytes:
    about = [filing.form, filing.fiscal_period, f"accepted {filing.accepted_at}"]
    lines = [
        _SHEET.format(
            transcription=filing.file,
            transcription_sha256=filing.sha256,
            accession=filing.accession_no,
            about=", ".join(filter(None, about)) if filing.form else "report not named",
            author=_line(filing.prepared_by),
            page=filing.source.file,
            page_sha256=filing.source.sha256,
            path=path,
            evidence=evidence,
        ).rstrip()
    ]
    for value, check in zip(filing.values, checks, strict=True):
        said = f"{value.printed}, scale {value.scale}, {value.unit}"
        if value.outflow:
            said += ", an outflow"
        program = check.detail
        if check.found is not None:
            program = f"{check.found:,f} {value.unit}, tagged {check.tag}"
        lines += [
            "",
            f"  # {names[value.figure]}: {in_words(value.start, value.end)}",
            f"  #   page        {_line(value.label)}; {_line(value.where or 'page not given')}",
            f"  #   as printed  {said}; {(value.vintage or 'vintage not given').replace('_', ' ')}",
            f"  #   that is     {check.expected:,f} {value.unit}",
            f"  #   program     {_line(program)}",
            f"  #   result      {check.outcome.replace('_', ' ')}",
        ]
        others = amounts.of(value.figure, value.span, UNITS[value.unit])
        own = others.pop(filing.accession_no, None)
        for other in sorted(others.values(), key=lambda a: a.accepted_at):
            same = own is not None and own.same_as(other)
            lines.append(
                f"  #   also in     {other.accession_no}, accepted {other.accepted_at.date()}: "
                f"{other.value:,f}, " + ("the same" if same else "ANOTHER AMOUNT")
            )
        lines += [
            f"  - figure: {value.figure}",
            f"    start: {value.start or 'null'}",
            f"    end: {value.end}",
            "    decision: pending",
            "    discrepancy: none",
            '    notes: ""',
        ]
    return ("\n".join(lines) + "\n").encode()


def _line(typed: str) -> str:
    """One line of a comment, whatever somebody typed."""
    return " ".join(typed.split())
