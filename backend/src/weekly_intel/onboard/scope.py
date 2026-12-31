"""What a collection for one added company may request.

Separate from ``spike_a.scope``, whose six companies and limits are part of the hash of plans
that people authorized one by one. The limits here are the installation's own: they apply to
whichever company its owner names.
"""

from __future__ import annotations

import re

from weekly_intel.collect.campaign import POLICY_LIMIT
from weekly_intel.spike_a.scope import Scope, ScopeError, SpikeCompany

# A header and a plan carry this when the installation's permission allows the run, and not an
# authorization written for that one plan.
STANDING = "standing"
MAX_YEARS = 10
MAX_FILE_BYTES = 200_000_000
MIN_FREE_BYTES = 2 * 1024**3
_CIK = re.compile(r"^[0-9]{10}$")
_ANY_YEAR_END = ("0101", "1231")  # the filings say when the year ends


def company_scope(ticker: str, cik: str, *, years: int) -> Scope:
    """One company, over ``years`` whole years. The report before them is there for its nine
    months, without which the first fourth quarter could not be worked out."""
    return update_scope(ticker, cik, quarters=4 * years + 1)


def update_scope(ticker: str, cik: str, *, quarters: int) -> Scope:
    """One company, over its last ``quarters`` reports and every amendment since the first."""
    return check_company_scope(
        Scope(
            companies=(SpikeCompany(ticker, cik, _ANY_YEAR_END, week_based=False),),
            quarters=quarters,
            max_requests=POLICY_LIMIT,
            max_file_bytes=MAX_FILE_BYTES,
            min_free_bytes=MIN_FREE_BYTES,
        )
    )


def check_company_scope(scope: Scope) -> Scope:
    """Return ``scope`` if it is one company within the limits; else raise ``ScopeError``."""
    if len(scope.companies) != 1 or not _CIK.fullmatch(scope.companies[0].cik):
        raise ScopeError("one company at a time, with its ten-digit CIK")
    if not 1 <= scope.quarters <= 4 * MAX_YEARS + 1:
        raise ScopeError(f"the history is 1 to {MAX_YEARS} years")
    if not 1 <= scope.max_requests <= POLICY_LIMIT:
        raise ScopeError(f"the request limit cannot exceed {POLICY_LIMIT}")
    if not 1 <= scope.max_file_bytes <= MAX_FILE_BYTES:
        raise ScopeError(f"the file limit cannot exceed {MAX_FILE_BYTES} bytes")
    if scope.min_free_bytes < MIN_FREE_BYTES:
        raise ScopeError(f"the free-space floor cannot go below {MIN_FREE_BYTES} bytes")
    return scope
