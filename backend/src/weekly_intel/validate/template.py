"""``wi transcription-template``: an empty form for reading one filing's printed statements.

The form names the figures and the exact periods, and nothing else. It never shows an amount,
a label, a scale or a tag that the program extracted: a person who sees the answer no longer
gives an independent one. It is written beside the pages, where `wi validate` does not read
it; the finished form is moved to ``config/validation/``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from sqlalchemy import Connection, text

from weekly_intel.analyze.config import MetricsConfig
from weekly_intel.db.facts import company_calendar
from weekly_intel.extract.periods import FiscalCalendar
from weekly_intel.ingest.filings import SYNTHETIC_CIK_PREFIX
from weekly_intel.validate.config import Source, ValidationRules
from weekly_intel.validate.reconcile import Span

_UNITS = {"monetary": "USD", "per_share": "USD/share", "shares": "shares"}
_HEAD = """\
# Transcription of {accession}, a {form} of {ticker} for the period ended {period}.
#
# Read every value from the printed statement in the filing, never from this program, its
# database, the XBRL file or Company Facts. Compare each period with the column heading.
#
# label    the row label exactly as printed
# printed  the number exactly as printed, in quotes, with its parentheses: "(1,234)"
# scale    1, 1000, 1000000 or 1000000000, as the statement says
# outflow  true if the row is a payment printed as a negative number, otherwise false
#
# Delete each entry that the statement does not print. When the form is complete, move it to
# config/validation/{ticker}.{accession}.yaml. A second person then compares it with the page
# and adds, under the filing (docs/validation.md, section 3):
#
#     review: {{reviewed_by: <name>, reviewed_on: <date>, notes: "", evidence: [<page number>]}}
ticker: {ticker}
origin: {origin}
prepared_by:  # name, without a date
prepared_on:  # YYYY-MM-DD
filings:
  - accession_no: {accession}
    source:  # the saved page, relative to the evidence directory
      file: {file}
      sha256: {sha256}
    values:
"""


class TemplateError(ValueError):
    """No form can be written for this filing."""


def periods(calendar: FiscalCalendar, end: date, *, comparatives: bool) -> tuple[Span, ...]:
    """The quarter and the year to date that end on ``end``, and the balances of that day.

    Comparatives are what statements print beside them: the same periods a year earlier, and
    the balances of the last fiscal year end."""
    wanted: list[Span] = []
    for position, year in enumerate(calendar.years):
        for quarter in (1, 2, 3, 4):
            if year.quarter_bounds(quarter)[1] != end:
                continue
            wanted += [year.quarter_bounds(quarter), (year.start, end), (None, end)]
            if comparatives and position > 0:
                before = calendar.years[position - 1]
                start, last = before.quarter_bounds(quarter)
                wanted += [(start, last), (before.start, last), (None, before.end)]
    if not wanted:
        raise TemplateError(f"no fiscal quarter of the filings read so far ends on {end}")
    return tuple(dict.fromkeys(wanted))


def _values(
    rules: ValidationRules, metrics: MetricsConfig, archetype: str, spans: Sequence[Span]
) -> list[str]:
    concepts = {c.key: c for c in metrics.canonical_concepts}
    lines: list[str] = []
    for figure in rules.figures:
        concept = concepts.get(figure.concept or "")
        if concept is None or archetype not in concept.applies_to:
            continue
        for start, end in spans:
            if (start is None) != (concept.period_type == "instant"):
                continue
            lines += [
                f"      - figure: {figure.key}  # {figure.name}",
                "        label:",
                "        printed:",
                "        scale:",
                f"        unit: {_UNITS.get(concept.unit_kind, '')}".rstrip(),
                "        outflow:",
                f"        start: {start or 'null'}",
                f"        end: {end}",
            ]
    return lines


def render_template(
    connection: Connection,
    accession: str,
    rules: ValidationRules,
    metrics: MetricsConfig,
    *,
    evidence: Path,
    page: str | None = None,
    comparatives: bool = False,
) -> tuple[str, str]:
    """The ticker and the form. ``page`` is hashed, not read."""
    filing = (
        connection.execute(
            text(
                "SELECT c.id, c.ticker, c.cik, c.archetype, f.form, f.period_of_report "
                "FROM filing f JOIN company c ON c.id = f.company_id WHERE f.accession_no = :a"
            ),
            {"a": accession},
        )
        .mappings()
        .one_or_none()
    )
    if filing is None:
        raise TemplateError(f"{accession} is not stored; run wi ingest first")
    if filing["ticker"] not in rules.companies:
        raise TemplateError(f"validation.yaml has no expectations for {filing['ticker']}")
    calendar = company_calendar(connection, filing["id"])
    if calendar is None or filing["period_of_report"] is None:
        raise TemplateError(f"{accession}: its fiscal period is not known; run wi extract-facts")
    spans = periods(calendar, filing["period_of_report"], comparatives=comparatives)
    sha256 = ""
    if page is not None:
        source = Source(file=page, sha256="0" * 64)  # refuses a path outside the directory
        sha256 = hashlib.sha256((evidence / source.file).read_bytes()).hexdigest()
    head = _HEAD.format(
        accession=accession,
        form=filing["form"],
        ticker=filing["ticker"],
        period=filing["period_of_report"],
        origin="synthetic" if filing["cik"].startswith(SYNTHETIC_CIK_PREFIX) else "manual",
        file=page or "",
        sha256=sha256,
    )
    lines = [line.rstrip() for line in head.splitlines()]
    lines += _values(rules, metrics, filing["archetype"], spans)
    return filing["ticker"], "\n".join(lines) + "\n"


def write_template(path: Path, content: str) -> None:
    """Refuse to replace a file: it may hold somebody's work."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(content)
    except FileExistsError as exc:
        raise TemplateError(f"{path} exists and is left as it is") from exc
