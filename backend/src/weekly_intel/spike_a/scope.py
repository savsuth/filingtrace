"""What Spike A may request, and its hard limits (docs/spikes/spike-a-execution.md 2 to 4).

``SPIKE_A`` is the approved scope. A run may use a narrower ``Scope`` (fewer companies or
quarters, lower limits), which the tests do. ``check_scope`` refuses anything wider, so no
caller can add a company or raise a limit.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import date

from weekly_intel.universe import Universe

ORIGINAL_FORMS = ("10-K", "10-Q")
AMENDED_FORMS = ("10-K/A", "10-Q/A")
FORMS = (*ORIGINAL_FORMS, *AMENDED_FORMS)
ACCESSION = re.compile(r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")
_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")


class ScopeError(ValueError):
    """Something outside the approved Spike A scope was asked for."""


@dataclass(frozen=True)
class SpikeCompany:
    """``year_end_window`` (MMDD, inclusive) and ``week_based`` are the PLAN 1.6 expectation."""

    ticker: str
    cik: str
    year_end_window: tuple[str, str]
    week_based: bool


@dataclass(frozen=True)
class Scope:
    companies: tuple[SpikeCompany, ...]
    quarters: int = 16
    max_requests: int = 600
    max_file_bytes: int = 200_000_000
    min_free_bytes: int = 20 * 1024**3

    @property
    def fingerprint(self) -> str:
        encoded = json.dumps({**asdict(self), "forms": FORMS}, sort_keys=True).encode()
        return hashlib.sha256(encoded).hexdigest()

    def company(self, ticker: str) -> SpikeCompany:
        for company in self.companies:
            if company.ticker == ticker:
                return company
        raise ScopeError(f"{ticker} is not in the scope of this run")


SPIKE_A = Scope(
    companies=(
        SpikeCompany("NVDA", "0001045810", ("0122", "0131"), week_based=True),
        SpikeCompany("MSFT", "0000789019", ("0630", "0630"), week_based=False),
        SpikeCompany("AMZN", "0001018724", ("1231", "1231"), week_based=False),
        SpikeCompany("ORCL", "0001341439", ("0531", "0531"), week_based=False),
        SpikeCompany("CAT", "0000018230", ("1231", "1231"), week_based=False),
        SpikeCompany("JPM", "0000019617", ("1231", "1231"), week_based=False),
    )
)


@dataclass(frozen=True)
class SupplementTarget:
    """The one filing a supplemental run waits for, and the observation it answers.

    ``expected_year_end`` is an expectation for people to read. No code decides anything
    with it: only a filing that EDGAR lists can answer the observation.
    """

    observation: str
    ticker: str
    form: str
    fiscal_year: int
    expected_year_end: date


# Approved 2026-12-21: O18 stays pending in stage 1 and is answered by stage 2 (spec 11).
O18_TARGET = SupplementTarget("O18", "NVDA", "10-K", 2027, date(2027, 1, 31))


def check_scope(scope: Scope) -> Scope:
    """Return ``scope`` if it stays within ``SPIKE_A``; else raise ``ScopeError``."""
    if not scope.companies or len(set(scope.companies)) != len(scope.companies):
        raise ScopeError("a scope needs at least one company, each listed once")
    if extra := [c.ticker for c in scope.companies if c not in SPIKE_A.companies]:
        raise ScopeError(f"not approved for Spike A: {', '.join(extra)}")
    if not 1 <= scope.quarters <= SPIKE_A.quarters:
        raise ScopeError(f"the window is 1 to {SPIKE_A.quarters} quarters")
    if not 1 <= scope.max_requests <= SPIKE_A.max_requests:
        raise ScopeError(f"the request limit cannot exceed {SPIKE_A.max_requests}")
    if not 1 <= scope.max_file_bytes <= SPIKE_A.max_file_bytes:
        raise ScopeError(f"the file limit cannot exceed {SPIKE_A.max_file_bytes} bytes")
    if scope.min_free_bytes < SPIKE_A.min_free_bytes:
        raise ScopeError(f"the free-space floor cannot go below {SPIKE_A.min_free_bytes} bytes")
    return scope


def check_universe(scope: Scope, universe: Universe) -> None:
    """The scope's tickers and CIKs must be the ones ``config/universe.yaml`` enables."""
    known = {c.ticker: c.cik for c in universe.enabled}
    for company in scope.companies:
        if known.get(company.ticker) != company.cik:
            raise ScopeError(
                f"{company.ticker} (CIK {company.cik}) does not match config/universe.yaml"
            )


def submissions_url(cik: str) -> str:
    return f"https://data.sec.gov/submissions/CIK{cik}.json"


def submissions_page_url(cik: str, name: str) -> str:
    if not re.fullmatch(rf"CIK{cik}-submissions-[0-9]{{3}}\.json", name):
        raise ScopeError(f"not a submissions page of CIK {cik}: {name!r}")
    return f"https://data.sec.gov/submissions/{name}"


def companyfacts_url(cik: str) -> str:
    return f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"


def archive_directory(cik: str, accession: str) -> str:
    if not ACCESSION.fullmatch(accession):
        raise ScopeError(f"not an accession number: {accession!r}")
    return f"/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"


def archive_url(cik: str, accession: str, filename: str) -> str:
    if not _FILE_NAME.fullmatch(filename):
        raise ScopeError(f"not a plain file name: {filename!r}")
    return f"https://www.sec.gov{archive_directory(cik, accession)}/{filename}"
