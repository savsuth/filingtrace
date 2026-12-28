"""Reads the printed statements of a filing's PDF, as evidence beside the two people's.

A company's site carries its filings as PDF. ``pdftotext -layout`` keeps their rows and columns.
From them this module takes the figures that ``validation.yaml`` gives a printed wording for
(``labels``), with the period each column heading states. It never sees what was extracted from
the XBRL: only which periods the report is about.

What it finds is a transcription of origin ``automated``. It is held against the database like
any other and can contradict a figure, but it can never make one ``validated``: no person has
looked. A manual transcription of the company takes its place altogether.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import yaml
from sqlalchemy import Connection, text

from weekly_intel.analyze.config import MetricsConfig
from weekly_intel.db.facts import company_calendar
from weekly_intel.durable import replace_file
from weekly_intel.validate.config import ExpectedValues, ValidationRules
from weekly_intel.validate.evidence import text_row
from weekly_intel.validate.template import UNIT_KINDS, Span, fiscal_period, periods

READER = "Weekly Intel page reader"
_TITLE = re.compile(
    r"\s*((?:Condensed )?Consolidated (?:Statements of (?:Income|Operations|Earnings|Cash Flows)"
    r"|Balance Sheets))\s*",
    re.IGNORECASE,
)
_SCALE = re.compile(r"\s*\(?in (thousands|millions|billions)\b", re.IGNORECASE)
SCALES = {"thousands": 1_000, "millions": 1_000_000, "billions": 1_000_000_000}
DATE = re.compile(r"[A-Z][a-z]{2,8}\.? \d{1,2}, \d{4}")
LENGTH = re.compile(r"\b(?:(Three|Six|Nine|Twelve) Months|(?:Fiscal )?Years?) Ended", re.IGNORECASE)
_MONTHS = {"three": 3, "six": 6, "nine": 9, "twelve": 12}
_END = re.compile(r"See accompanying notes", re.IGNORECASE)


class PrintedError(ValueError):
    """The page is not the filing, or its statements cannot be read without guessing."""


@dataclass(frozen=True)
class Column:
    end: date
    months: int | None  # None for a balance


@dataclass(frozen=True)
class Line:
    """One printed row: its words, the heading above it, and an amount for each column."""

    label: str
    heading: str
    cells: tuple[str, ...]
    columns: tuple[Column, ...]
    scale: int
    where: str


def date_of(printed: str) -> date:
    words = printed.replace(".", "")
    for form in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(words, form).replace(tzinfo=UTC).date()
        except ValueError:
            continue
    raise PrintedError(f"{printed!r} is not a date")


def months_of(line: str) -> list[int]:
    """The length of each period a heading names, in months."""
    return [_MONTHS[m[1].lower()] if m[1] else 12 for m in LENGTH.finditer(line)]


def columns_of(ends: Sequence[date], months: Sequence[int]) -> tuple[Column, ...]:
    if not months:
        return tuple(Column(end, None) for end in ends)
    if len(ends) % len(months):
        raise PrintedError(f"{len(ends)} dates stand under {len(months)} period lengths")
    each = len(ends) // len(months)
    return tuple(Column(end, months[i // each]) for i, end in enumerate(ends))


def statement_lines(printed: str) -> Iterator[Line]:
    """The rows of the primary statements. A row whose amounts do not fill its columns is left
    out: which period they belong to would be a guess."""
    for number, page in enumerate(printed.split("\f"), start=1):
        title, scale, heading = "", 0, ""
        columns: tuple[Column, ...] = ()
        months: list[int] = []
        for line in page.splitlines():
            if (found := _TITLE.fullmatch(line)) is not None:
                title, scale, heading, columns, months = found[1], 0, "", (), []
            elif not title:
                continue
            elif _END.search(line):
                title = ""
            elif not scale:
                if (stated := _SCALE.match(line)) is not None:
                    scale = SCALES[stated[1].lower()]
            elif not columns:
                months += months_of(line)
                if ends := DATE.findall(line):
                    columns = columns_of([date_of(e) for e in ends], months)
            elif (row := text_row(line)) is not None:
                label, *cells = row
                if len(cells) == len(columns):
                    where = f"{title}, page {number} of the PDF"
                    yield Line(label, heading, tuple(cells), columns, scale, where)
            elif line.strip().endswith(":"):
                heading = " ".join(line.split())


def span_of(column: Column, spans: Collection[Span]) -> Span | None:
    for start, end in spans:
        if end != column.end or (start is None) != (column.months is None):
            continue
        if start is None or round(((end - start).days + 1) / (365.25 / 12)) == column.months:
            return start, end
    return None


def read_values(
    printed: str,
    rules: ValidationRules,
    metrics: MetricsConfig,
    archetype: str,
    spans: Collection[Span],
) -> tuple[list[dict[str, object]], list[str]]:
    """The values in the form of a transcription, and the figures no row was found for."""
    concepts = {c.key: c for c in metrics.canonical_concepts}
    lines = list(statement_lines(printed))
    values: list[dict[str, object]] = []
    absent: list[str] = []
    for figure in rules.figures:
        concept = concepts.get(figure.concept or "")
        if concept is None or archetype not in concept.applies_to:
            continue
        wanted = {" ".join(words.split()).casefold() for words in figure.labels}
        unit = UNIT_KINDS[concept.unit_kind]
        found: dict[Span, dict[str, object]] = {}
        for line in lines:
            if not {line.label.casefold(), f"{line.heading} {line.label}".casefold()} & wanted:
                continue
            for column, cell in zip(line.columns, line.cells, strict=True):
                span = span_of(column, spans)
                if span is None or (span[0] is None) != (concept.period_type == "instant"):
                    continue
                value: dict[str, object] = {
                    "figure": figure.key,
                    "label": line.label,
                    "where": line.where,
                    "printed": cell,
                    "scale": 1 if unit == "USD/share" else line.scale,
                    "unit": unit,
                    # A payment is printed in parentheses and tagged as a positive number.
                    "outflow": concept.never_negative and cell.startswith("("),
                    "start": span[0],
                    "end": span[1],
                }
                if (other := found.setdefault(span, value))["printed"] != cell:
                    raise PrintedError(
                        f"{figure.key} for {span[1]} is printed as {other['printed']} and {cell}"
                    )
        values += found.values()
        if not found:
            absent.append(figure.key)
    return values, absent


def text_of(pdf: Path) -> str:
    """The PDF's text with its layout, also kept beside it: this is the page that is checked."""
    try:
        done = subprocess.run(  # noqa: S603 - a fixed program and a local file
            ["pdftotext", "-layout", "-enc", "UTF-8", str(pdf), "-"],  # noqa: S607
            capture_output=True,
            check=True,
            timeout=120,
        )
    except FileNotFoundError as exc:
        raise PrintedError("pdftotext is not installed (brew install poppler)") from exc
    except subprocess.CalledProcessError as exc:
        raise PrintedError(f"{pdf} cannot be read as a PDF") from exc
    return done.stdout.decode("utf-8")


def transcribe(
    connection: Connection,
    accession: str,
    rules: ValidationRules,
    metrics: MetricsConfig,
    *,
    evidence: Path,
    pdf: str,
    url: str | None = None,
) -> tuple[ExpectedValues, list[str]]:
    """The transcription of one stored filing, and the figures its statements do not print."""
    filing = (
        connection.execute(
            text(
                "SELECT c.id, c.ticker, c.archetype, f.form, f.period_of_report, f.accepted_at "
                "FROM filing f JOIN company c ON c.id = f.company_id WHERE f.accession_no = :a"
            ),
            {"a": accession},
        )
        .mappings()
        .one_or_none()
    )
    if filing is None:
        raise PrintedError(f"{accession} is not stored; run wi ingest first")
    calendar, end = company_calendar(connection, filing["id"]), filing["period_of_report"]
    if calendar is None or end is None:
        raise PrintedError(f"{accession}: its fiscal period is not known; run wi extract-facts")
    printed = text_of(evidence / pdf)
    cover = " ".join(printed[:20_000].split())
    ended = re.search(rf"period ended ({DATE.pattern})|year ended ({DATE.pattern})", cover)
    stated = None if ended is None else date_of(ended[1] or ended[2])
    if f"FORM {filing['form']}".casefold() not in cover.casefold() or stated != end:
        raise PrintedError(f"{pdf} is not the {filing['form']} for the period ended {end}")
    annual = filing["form"].startswith("10-K")
    spans = periods(calendar, end, annual=annual, comparatives=True)
    values, absent = read_values(printed, rules, metrics, filing["archetype"], spans)
    if not values:
        raise PrintedError(f"{pdf}: no statement with a known row was found")
    page = Path(pdf).with_suffix(".txt").as_posix()
    data = printed.encode()
    replace_file(evidence / page, data)
    return (
        ExpectedValues.model_validate(
            {
                "ticker": filing["ticker"],
                "origin": "automated",
                "prepared_by": READER,
                "filings": [
                    {
                        "accession_no": accession,
                        "form": filing["form"],
                        "fiscal_period": fiscal_period(calendar, end),
                        "period_of_report": end,
                        "accepted_at": filing["accepted_at"].astimezone(UTC),
                        "source": {
                            "file": page,
                            "sha256": hashlib.sha256(data).hexdigest(),
                            "pdf_sha256": hashlib.sha256((evidence / pdf).read_bytes()).hexdigest(),
                            "url": url,
                        },
                        "values": values,
                    }
                ],
            }
        ),
        absent,
    )


def write_transcription(expected: ExpectedValues, config_dir: Path) -> tuple[Path, bool]:
    """Into ``config/validation``; whether it was new. Another content is never replaced."""
    name = f"{expected.ticker}.{expected.filings[0].accession_no}.automated.yaml"
    path = config_dir / "validation" / name
    content = yaml.safe_dump(
        expected.model_dump(mode="json", exclude_defaults=True), sort_keys=False, width=100
    ).encode()
    if path.exists():
        if path.read_bytes() != content:
            raise PrintedError(f"{path} exists with other content; look at it, then remove it")
        return path, False
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_file(path, content)
    return path, True
