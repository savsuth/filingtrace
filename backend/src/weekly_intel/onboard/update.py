"""What the listed companies have filed since they were added or last checked.

One request per company asks SEC for its list of filings. Only for a company with a report that
the database lacks does anything else happen: a download of as many recent quarters as it takes
to include those reports, which is one unless the computer was off for long. So a check that
finds nothing costs one small request per company, and nothing is missed, however late it runs.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import text

from weekly_intel.ingest.bridge import Collection, read_collection
from weekly_intel.onboard.add import (
    AddError,
    Installation,
    Say,
    alone,
    collect,
    latest_run,
    load,
    supply_definitions,
)
from weekly_intel.onboard.definitions import DownloadError, RefusedError, download, sec_client
from weekly_intel.onboard.directory import Listed
from weekly_intel.onboard.permission import Permission, read_permission
from weekly_intel.onboard.scope import MAX_YEARS, update_scope
from weekly_intel.onboard.workspace import require_own
from weekly_intel.spike_a.plan import Filing, ResponseInvalidError, parse_submissions, select_window
from weekly_intel.spike_a.runner import RunView, errand
from weekly_intel.spike_a.scope import Scope, submissions_url

# A report can be listed before its files are, so one without them is asked for again, for this
# long. After that it stays recorded as unavailable.
RETRY = timedelta(days=7)
# An interrupted download is continued within this time. An older one is begun again, as its
# list of filings is out of date.
CONTINUE = timedelta(days=7)


@dataclass(frozen=True)
class NewFiling:
    ticker: str
    form: str
    period: date
    filed: date


@dataclass
class Checked:
    companies: int = 0
    new: list[NewFiling] = field(default_factory=list[NewFiling])
    failed: dict[str, str] = field(default_factory=dict[str, str])  # ticker: why


def check_for_filings(at: Installation, *, say: Say = print) -> Checked:
    """Look for new reports of every listed company, and take them in. A company that fails is
    reported and does not hold up the others; the next check finds what it missed."""
    require_own(at.pipeline.config_dir)
    permission = read_permission(at.data)
    companies = [
        Listed(c.ticker, c.cik, c.name) for c in at.pipeline.universe.companies if c.enabled
    ]
    checked = Checked(companies=len(companies))
    if not companies:
        return checked
    with alone(at):
        collections: dict[str, Collection] = {}
        for company, filings in _listings(at, permission, companies, checked).items():
            try:
                wanted = _unknown(at, company, filings)
                if not wanted:
                    continue
                say(f"{company.name}: {_describe(wanted)}")
                collection = _collect(at, permission, company, filings, wanted, say)
            except AddError as exc:
                checked.failed[company.ticker] = str(exc)
                continue
            supply_definitions(at, permission, collection, say)
            collections[company.cik] = collection
            held = {f.package.accession_no for f in collection.filings if f.package.files}
            checked.new += [
                NewFiling(company.ticker, f.form, f.report_date, f.filing_date)
                for f in wanted
                if f.accession in held
            ]
        if collections:
            load(at, collections, say)
    return checked


def _listings(
    at: Installation, permission: Permission, companies: list[Listed], checked: Checked
) -> dict[Listed, tuple[Filing, ...]]:
    """What SEC lists for each company today: its recent filings, at least a year of them."""
    found: dict[Listed, tuple[Filing, ...]] = {}
    urls = [submissions_url(c.cik) for c in companies]
    with errand(
        at.collection,
        at.sec,
        name="check",
        urls=urls,
        limit=3 * len(urls),
        identity=at.identity,
        permission=permission,
        host=at.host,
    ) as gateway:
        client = sec_client(gateway, at.sec.sleep)
        for company, url in zip(companies, urls, strict=True):
            [asked] = _scope(company, 1).companies
            try:
                found[company] = parse_submissions(download(client, url), asked).filings
            except RefusedError:
                raise  # for one company or for all, SEC wants the program to stop
            except (DownloadError, ResponseInvalidError) as exc:
                checked.failed[company.ticker] = str(exc)
    return found


def _unknown(at: Installation, company: Listed, filings: Iterable[Filing]) -> list[Filing]:
    """The reports since the company's first one here that the database lacks."""
    with at.pipeline.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT f.accession_no, f.collection_status, f.filed_at, f.accepted_at "
                "FROM filing f JOIN company c ON c.id = f.company_id WHERE c.cik = :cik"
            ),
            {"cik": company.cik},
        ).all()
    if not rows:
        raise AddError(f"{company.ticker} is listed without filings: run wi add {company.ticker}")
    first = min(r.accepted_at for r in rows)
    settled = {r.accession_no for r in rows if r.collection_status == "collected"}
    known = {r.accession_no for r in rows}
    return [
        f
        for f in filings
        if f.accepted_at >= first
        and f.filing_date < at.today  # the plan of a run leaves out the day it is made
        and f.accession not in settled
        and (f.accession not in known or at.today - f.filing_date <= RETRY)
    ]


def _describe(filings: list[Filing]) -> str:
    return ", ".join(f"new {f.form} for the period to {f.report_date}" for f in filings)


def _scope(company: Listed, quarters: int) -> Scope:
    return update_scope(company.ticker, company.cik, quarters=quarters)


def _collect(
    at: Installation,
    permission: Permission,
    company: Listed,
    filings: tuple[Filing, ...],
    wanted: list[Filing],
    say: Say,
) -> Collection:
    """The smallest download with every wanted report, or an earlier one that has them."""
    needed = {f.accession for f in wanted}
    held = latest_run(at, company.cik, lambda run: run.state == "completed")
    if held is not None:  # it was downloaded, and not taken in before something stopped
        collection = read_collection(held.run_dir)
        if needed <= {f.package.accession_no for f in collection.filings if f.package.files}:
            return collection

    for quarters in range(1, 4 * MAX_YEARS + 2):
        scope = _scope(company, quarters)
        window = select_window(filings, scope.companies[0], scope, at.today)
        if needed <= {f.accession for f in window.filings}:
            break
    else:
        raise AddError("SEC's list does not place the new report among the recent quarters")

    def interrupted(run: RunView) -> bool:
        begun = date.fromisoformat(run.record.header["as_of"])
        return run.scope == scope and run.state != "completed" and at.today - begun <= CONTINUE

    return read_collection(
        collect(
            at, permission, company, scope, latest_run(at, company.cik, interrupted), say
        ).run_dir
    )
