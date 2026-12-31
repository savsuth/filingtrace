"""One company, from its ticker to its figures, and off the list again.

    look up -> download -> definitions -> list it -> read the filings -> calculate

Every step can be repeated. A download that was interrupted continues, one that is complete is
used again, and the database takes nothing twice. The company is listed only once its filings
are here, so a failed attempt leaves the installation as it was.
"""

from __future__ import annotations

import fcntl
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, Row, text

from weekly_intel.collect.http import PoliteClient
from weekly_intel.extract.taxonomy_library import TaxonomyLibrary
from weekly_intel.ingest.bridge import (
    BridgedFiling,
    Collection,
    assess,
    read_collection,
    write_packages,
)
from weekly_intel.onboard.definitions import (
    download,
    fetch_definitions,
    is_secs,
    permitted,
    publisher_client,
    sec_client,
)
from weekly_intel.onboard.directory import (
    TICKERS_URL,
    CompanyNotFoundError,
    Listed,
    describe,
    find,
)
from weekly_intel.onboard.permission import Permission, read_permission
from weekly_intel.onboard.scope import company_scope
from weekly_intel.onboard.workspace import (
    add_to_workspace,
    remove_from_workspace,
    require_own,
)
from weekly_intel.pipeline import Pipeline
from weekly_intel.spike_a.runner import (
    HOST,
    Backend,
    Host,
    RunView,
    errand,
    inspect_run,
    resume_run,
    start_run,
)
from weekly_intel.spike_a.scope import Scope

YEARS = 3
DEFINITION_ROUNDS = 6  # a definition file names further ones; real filings needed three
LOOKUP_REQUESTS = 5  # one, and its retries
LOCK = "busy.lock"
Say = Callable[[str], None]


class BusyError(RuntimeError):
    """Another process of this installation is at work."""


class AddError(RuntimeError):
    """The company could not be added. What was downloaded is kept for the next attempt."""


@dataclass(frozen=True)
class Installation:
    """Where one person's copy keeps things, and how it reaches the publishers."""

    pipeline: Pipeline
    sec: Backend
    data: Path
    product: Path  # the configuration the product ships with
    identity: str | None
    publishers: PoliteClient | None = None
    host: Host = HOST

    @property
    def collection(self) -> Path:
        return self.data / "collection"

    @property
    def today(self) -> date:
        return self.host.now().date()


@dataclass(frozen=True)
class Added:
    ticker: str
    name: str
    new: bool  # whether it was not listed before
    filings: int
    unread: int  # filings that could not be read
    facts: int
    values: int  # calculated values, over all quarters
    newest: tuple[int, int]  # of the latest quarter's measures: those with a value, and all
    latest: date | None
    not_supplied: tuple[str, ...]  # definitions that no publisher gave
    financial: bool


@contextmanager
def alone(at: Installation) -> Generator[None]:
    """One addition or check at a time. The lock goes with the process, however it ends."""
    with (at.data / LOCK).open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BusyError(
                "FilingTrace is already adding a company or checking for filings. "
                "Try again when it has finished"
            ) from None
        yield


def add_company(at: Installation, wanted: str, *, years: int = YEARS, say: Say = print) -> Added:
    require_own(at.pipeline.config_dir)
    permission = read_permission(at.data)
    with alone(at):
        return _add(at, permission, wanted, years, say)


def _add(at: Installation, permission: Permission, wanted: str, years: int, say: Say) -> Added:
    listed = _look_up(at, permission, wanted)
    say(f"{listed.name} ({listed.ticker}), SEC number {listed.cik}")
    view = _collect(at, permission, listed, years, say)
    collection = read_collection(view.run_dir)
    if not collection.filings:
        raise CompanyNotFoundError(
            f"{listed.name} files no 10-K or 10-Q reports with SEC, so it cannot be covered. "
            "Companies based outside the United States often file other forms"
        )
    say(f"{len(collection.filings)} filings found")
    not_supplied = supply_definitions(at, permission, collection, say)

    submissions = view.record.outcomes[f"R1:{listed.ticker}"].sha256
    described = describe(listed, collection.store.read(str(submissions)))
    new = add_to_workspace(at.pipeline.config_dir, at.product, described)
    load(at, {listed.cik: collection}, say)
    row = _count(at.pipeline.engine, listed.cik)
    return Added(
        ticker=listed.ticker,
        name=listed.name,
        new=new,
        filings=row.filings,
        unread=row.unread,
        facts=row.facts,
        values=row.present,
        newest=(row.newest_present, row.newest_all),
        latest=row.latest,
        not_supplied=not_supplied,
        financial=described.financial,
    )


def remove_company(at: Installation, ticker: str) -> None:
    """Take a company off the list. Its filings and figures are kept, unseen, so that adding it
    again downloads nothing twice."""
    require_own(at.pipeline.config_dir)
    with alone(at):
        if not remove_from_workspace(at.pipeline.config_dir, at.product, ticker.upper()):
            raise CompanyNotFoundError(f"{ticker.upper()} is not on the list")
        at.pipeline.sync_companies(today=at.today)
        at.pipeline.compute()  # the comparison without it


def _look_up(at: Installation, permission: Permission, wanted: str) -> Listed:
    with errand(
        at.collection,
        at.sec,
        name="lookup",
        urls=[TICKERS_URL],
        limit=LOOKUP_REQUESTS,
        identity=at.identity,
        permission=permission,
        host=at.host,
    ) as gateway:
        return find(download(sec_client(gateway, at.sec.sleep), TICKERS_URL), wanted)


def _collect(
    at: Installation, permission: Permission, listed: Listed, years: int, say: Say
) -> RunView:
    """A completed run for the company: an earlier one, one continued, or a new one."""
    scope = company_scope(listed.ticker, listed.cik, years=years)
    view = latest_run(at, listed.cik, lambda found: found.scope == scope)
    if view is not None and view.state == "completed":
        say(f"already downloaded, with the filings to {view.record.header['as_of']}")
        return view
    if view is None or not view.record.resumable:
        say(f"downloading {years} years of filings from SEC")
    return collect(at, permission, listed, scope, view, say)


def latest_run(at: Installation, cik: str, wanted: Callable[[RunView], bool]) -> RunView | None:
    """The company's newest run that is ``wanted``."""
    for path in sorted((at.collection / "runs").glob(f"{cik}-*"), reverse=True):
        found = inspect_run(path, sec=at.sec)
        if wanted(found):
            return found
    return None


def collect(
    at: Installation,
    permission: Permission,
    listed: Listed,
    scope: Scope,
    earlier: RunView | None,
    say: Say,
) -> RunView:
    """A completed run: ``earlier`` continued if it was interrupted, else a new one."""
    if earlier is not None and earlier.state in ("running", "unknown"):
        raise AddError(f"{listed.ticker} is being downloaded by another process")
    if earlier is not None and earlier.state != "completed" and earlier.record.resumable:
        say("continuing the download that was interrupted")
        view = resume_run(
            earlier.run_dir, at.sec, identity=at.identity, permission=permission, host=at.host
        )
    else:
        stamp = f"{at.host.now():%Y%m%d-%H%M%S-%f}"
        view = start_run(
            at.collection,
            at.sec,
            scope=scope,
            as_of=at.today,
            identity=at.identity,
            run_id=f"{listed.cik}-{stamp}",
            campaign=f"company-{listed.cik}-{stamp}",
            permission=permission,
            host=at.host,
        )
    if view.state != "completed":
        raise AddError(_why(view))
    return view


def load(at: Installation, collections: Mapping[str, Collection], say: Say) -> None:
    """From downloads, by CIK, to figures. A filing that could not be read is tried again: a new
    definition or a later filing can supply what it lacked."""
    for cik, collection in collections.items():
        packages = at.data / "packages" / cik
        write_packages(collection, packages)
        at.pipeline.ingest(packages, today=at.today)
    say("reading the filings and calculating")
    at.pipeline.extract(retry_failed=True)
    at.pipeline.compute()


def _why(view: RunView) -> str:
    if view.record.stop_reason == "http_403" or 403 in view.record.statuses:
        return (
            "SEC refused the request. Check the name and email address given at setup, "
            "wait ten minutes, and try again"
        )
    detail = view.record.detail or view.record.stop_reason
    return f"the download did not finish ({detail}). Run the same command again to continue it"


def supply_definitions(
    at: Installation, permission: Permission, collection: Collection, say: Say
) -> tuple[str, ...]:
    """Fetch what the filings refer to, and what that refers to in turn. Returns those that are
    still missing."""
    root = at.pipeline.taxonomies
    failed: dict[str, str] = {}
    waiting: list[BridgedFiling] = list(collection.filings)
    for _ in range(DEFINITION_ROUNDS):
        library = TaxonomyLibrary.open(root)
        needs = {f.package.accession_no: assess(collection, f, library) for f in waiting}
        waiting = [f for f in waiting if needs[f.package.accession_no].not_supplied]
        wanted = dict.fromkeys(u for a in needs.values() for u in a.not_supplied)
        asked = [u for u in wanted if u not in failed]
        if not asked:
            break
        failed |= {u: "unknown publisher" for u in asked if not permitted(u)}
        asked = [u for u in asked if permitted(u)]
        if asked:
            say(f"fetching {len(asked)} standard definition files")
            failed |= _fetch(at, permission, asked, root)
    for location, why in failed.items():
        say(f"not available: {location} ({why})")
    return tuple(failed)


def _fetch(
    at: Installation, permission: Permission, locations: list[str], root: Path
) -> dict[str, str]:
    """Those that could not be had, and why."""
    secs = [u for u in locations if is_secs(u)]
    others = [u for u in locations if not is_secs(u)]
    failed: dict[str, str] = {}
    if others:
        found = fetch_definitions(others, root, at.publishers or publisher_client())
        failed |= found.failed
    if secs:
        with errand(
            at.collection,
            at.sec,
            name="definitions",
            urls=secs,
            limit=3 * len(secs),
            identity=at.identity,
            permission=permission,
            host=at.host,
        ) as gateway:
            gateway.allow_definitions()
            found = fetch_definitions(secs, root, sec_client(gateway, at.sec.sleep))
        failed |= found.failed
    return failed


def _count(engine: Engine, cik: str) -> Row[Any]:
    with engine.connect() as connection:
        return connection.execute(
            text(
                "WITH newest AS (SELECT state FROM (SELECT m.state, p.end_date, "
                "max(p.end_date) OVER () AS last FROM metric_value m "
                "JOIN fiscal_period p ON p.id = m.period_id JOIN company c ON c.id = m.company_id "
                "WHERE c.cik = :cik AND m.ended_change_set_id IS NULL "
                "AND m.state <> 'not_applicable') q WHERE end_date = last) "
                "SELECT (SELECT count(*) FROM filing f WHERE f.company_id = c.id) AS filings, "
                "(SELECT count(*) FROM filing f WHERE f.company_id = c.id AND NOT EXISTS "
                "(SELECT 1 FROM fact x WHERE x.filing_id = f.id)) AS unread, "
                "(SELECT count(*) FROM fact x WHERE x.company_id = c.id) AS facts, "
                "(SELECT count(*) FROM metric_value m WHERE m.company_id = c.id "
                "AND m.ended_change_set_id IS NULL AND m.state = 'present') AS present, "
                "(SELECT count(*) FROM newest WHERE state = 'present') AS newest_present, "
                "(SELECT count(*) FROM newest) AS newest_all, "
                "(SELECT max(f.period_of_report) FROM filing f WHERE f.company_id = c.id) "
                "AS latest "
                "FROM company c WHERE c.cik = :cik"
            ),
            {"cik": cik},
        ).one()
