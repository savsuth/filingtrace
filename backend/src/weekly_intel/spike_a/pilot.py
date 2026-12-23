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
# the 10-K is there for its nine months: without it the fourth quarter is the year less nine
# months that only a later report states, and a restatement in between would not show.
NVDA_PILOT = Scope(
    companies=(SPIKE_A.company("NVDA"),),
    quarters=5,
    max_requests=40,
    max_file_bytes=50_000_000,
)

SCOPES = {SIX_COMPANIES: SPIKE_A, "nvda-pilot": NVDA_PILOT}
