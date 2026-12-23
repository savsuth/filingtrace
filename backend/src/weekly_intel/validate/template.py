"""``wi transcription-template``: an empty form for reading one filing's printed statements.

The form names the figures and the exact periods, and nothing else. It never shows an amount,
a label, a scale or a tag that the program extracted: a person who sees the answer no longer
gives an independent one. It is written beside the pages, where `wi validate` does not read
it; ``wi validation-check --submit`` hands the finished form in.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import UTC, date
from pathlib import Path

from sqlalchemy import Connection, text

from weekly_intel.analyze.config import MetricsConfig
from weekly_intel.db.facts import company_calendar
from weekly_intel.extract.periods import FiscalCalendar
from weekly_intel.ingest.filings import SYNTHETIC_CIK_PREFIX
from weekly_intel.validate.config import Source, ValidationRules
from weekly_intel.validate.reconcile import Span

UNIT_KINDS = {"monetary": "USD", "per_share": "USD/share", "shares": "shares"}
_HEAD = """\
# Transcription of {accession}: {form} of {ticker}, {fiscal_period}, period ended {period}.
#
# You need this file and the saved page of the report ({file}). You need nothing else. Do not
# look at this program's numbers, its database, the XBRL files or another website: a number
# copied from there would confirm nothing. Another person will compare your work with the page.
#
# 1. Compare form, period_of_report and the company with the first page of the report. If they
#    differ, stop: this is the form for another report.
# 2. Fill in your name and the date, then each entry below. Every entry is one number: one row,
#    in the one column whose heading has exactly the dates given. Delete an entry that the
#    statement does not print. Never calculate a number yourself.
#
#    label    the words at the start of the row, exactly as printed
#    where    the title of the statement and the page number, as printed
#    printed  the number exactly as printed, in quotes, with commas and parentheses: "(1,234)"
#    scale    what the statement says its numbers are in. "In thousands" is 1000, "in millions"
#             is 1000000, "in billions" is 1000000000, nothing is 1. An amount per share is 1,
#             whatever the statement says. Look twice at numbers of shares: they can have a
#             scale of their own.
#    unit     filled in. USD is US dollars. If the statement is in another currency, stop.
#    outflow  true if the row is money paid out and is printed in parentheses or with a minus
#             only for that reason, as "Purchases of property" is in a cash flow statement.
#             Otherwise false. A loss is not an outflow: write "(1,234)" and false.
#    vintage  first_reported: this report is the first to print it. comparative: an earlier
#             period, repeated beside the new one. restated: an earlier period whose heading or
#             notes say restated, revised, recast or adjusted. Filled in as the period suggests;
#             change it to restated where the page says so.
#    start    the first and last day of the period. null means a balance on the last day.
#
# 3. Check it as often as you like. The check compares it with the page only, and says what is
#    empty or not found:
#
#        wi validation-check {path} --evidence {evidence}
#
# 4. When it says complete, hand it in with the same command and --submit. That puts a copy that
#    cannot be edited in config/validation/. Your part ends there.
#
# To correct a transcription that was handed in, change this file, remove the first # from each of
# the next three lines, write the reason, and hand it in again. The old one is kept.
#corrects:
#  file: {ticker}.{accession}.yaml  # the one to correct
#  reason:
ticker: {ticker}
origin: {origin}
prepared_by:  # your name, without a date
prepared_on:  # YYYY-MM-DD
filings:
  - accession_no: {accession}
    form: {form}
    fiscal_period: {fiscal_period}
    period_of_report: {period}
    accepted_at: {accepted}  # when the SEC took it in, UTC
    source:  # the saved page, relative to the evidence directory
      file: {file}
      sha256: {sha256}
    values:
"""


class TemplateError(ValueError):
    """No form can be written for this filing."""


def periods(
    calendar: FiscalCalendar, end: date, *, annual: bool, comparatives: bool
) -> tuple[Span, ...]:
    """The quarter and the year to date that end on ``end``, and the balances of that day.

    The statements of an ``annual`` report cover years, so it is not asked for a quarter.
    Comparatives are what statements print beside them: the same periods a year earlier, and
    the balances of the last fiscal year end."""
    wanted: list[Span] = []
    for position, year in enumerate(calendar.years):
        for quarter in (1, 2, 3, 4):
            if year.quarter_bounds(quarter)[1] != end:
                continue
            if not annual:
                wanted.append(year.quarter_bounds(quarter))
            wanted += [(year.start, end), (None, end)]
            if comparatives and position > 0:
                before = calendar.years[position - 1]
                start, last = before.quarter_bounds(quarter)
                if not annual:
                    wanted.append((start, last))
                wanted += [(before.start, last), (None, before.end)]
    if not wanted:
        raise TemplateError(f"no fiscal quarter of the filings read so far ends on {end}")
    return tuple(dict.fromkeys(wanted))


def fiscal_period(calendar: FiscalCalendar, end: date) -> str:
    for year in calendar.years:
        for quarter in (1, 2, 3):
            if year.quarter_bounds(quarter)[1] == end:
                return f"Q{quarter} FY{year.label}"
        if year.end == end:
            return f"FY{year.label}"
    raise TemplateError(f"no fiscal quarter of the filings read so far ends on {end}")


def in_words(start: date | None, end: date) -> str:
    """A period as a column heading would put it."""
    if start is None:
        return f"balance on {end}"
    months = round(((end - start).days + 1) / (365.25 / 12))
    return f"{months} months, {start} to {end}"


def _values(
    rules: ValidationRules,
    metrics: MetricsConfig,
    archetype: str,
    spans: Sequence[Span],
    period: date,
    form: str,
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
            vintage = "comparative" if end != period else "first_reported"
            if form.endswith("/A"):
                vintage = ""  # an amendment can repeat or restate anything
            lines += [
                "",
                f"      # {figure.name}: {in_words(start, end)}",
                f"      # Sign: {figure.sign}.",
                f"      - figure: {figure.key}",
                "        label:",
                "        where:",
                "        printed:",
                "        scale:",
                f"        unit: {UNIT_KINDS.get(concept.unit_kind, '')}".rstrip(),
                "        outflow:",
                f"        vintage: {vintage}".rstrip(),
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
    path: Path | None = None,
) -> tuple[str, str]:
    """The ticker and the form, to be written to ``path``. ``page`` is hashed, not read."""
    filing = (
        connection.execute(
            text(
                "SELECT c.id, c.ticker, c.cik, c.archetype, f.form, f.period_of_report, "
                "f.accepted_at "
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
    spans = periods(
        calendar,
        filing["period_of_report"],
        annual=filing["form"].startswith("10-K"),
        comparatives=comparatives,
    )
    sha256 = ""
    if page is not None:
        source = Source(file=page, sha256="0" * 64)  # refuses a path outside the directory
        sha256 = hashlib.sha256((evidence / source.file).read_bytes()).hexdigest()
    head = _HEAD.format(
        accession=accession,
        form=filing["form"],
        ticker=filing["ticker"],
        fiscal_period=fiscal_period(calendar, filing["period_of_report"]),
        period=filing["period_of_report"],
        accepted=filing["accepted_at"].astimezone(UTC).isoformat(),
        origin="synthetic" if filing["cik"].startswith(SYNTHETIC_CIK_PREFIX) else "manual",
        file=page or "",
        sha256=sha256,
        path=path or evidence / f"{filing['ticker']}.{accession}.yaml",
        evidence=evidence,
    )
    lines = [line.rstrip() for line in head.splitlines()]
    lines += _values(
        rules, metrics, filing["archetype"], spans, filing["period_of_report"], filing["form"]
    )
    return filing["ticker"], "\n".join(lines) + "\n"


def write_template(path: Path, content: str) -> None:
    """Refuse to replace a file: it may hold somebody's work."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(content)
    except FileExistsError as exc:
        raise TemplateError(f"{path} exists and is left as it is") from exc
