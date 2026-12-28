"""The scopes a primary run can be asked for by name.

A pilot is a small campaign of its own inside the approved scope: fewer companies and
quarters, lower limits, and never another floor of free disk space. ``check_scope`` holds it to
that. It lives apart from ``scope.py`` because that file is part of every plan's hash: a pilot
must not change the plan of the six companies. Its own plan carries its companies, window and
limits, so an authorization for one scope never fits another.
"""

from __future__ import annotations

from weekly_intel.spike_a.scope import SPIKE_A, Scope

SIX_COMPANIES = "six-companies"

# Five quarters, although the aim is the latest 10-K and the 10-Qs after it. The 10-Q before
# the 10-K is there for its nine months: without it only a later report states them, a
# restatement in between would not show, and the fourth quarter would be withheld.
NVDA_PILOT = Scope(
    companies=(SPIKE_A.company("NVDA"),),
    quarters=5,
    max_requests=40,
    max_file_bytes=50_000_000,
)

# The five companies beside NVIDIA. Thirteen quarters give twelve whole ones: the first report is
# there for its nine months, so that the fourth quarter after it is not withheld.
FIVE_COMPANIES = Scope(
    companies=tuple(SPIKE_A.company(t) for t in ("MSFT", "AMZN", "ORCL", "CAT", "JPM")),
    quarters=13,
    max_requests=480,
    max_file_bytes=100_000_000,
)

SCOPES = {SIX_COMPANIES: SPIKE_A, "nvda-pilot": NVDA_PILOT, "five-companies": FIVE_COMPANIES}
