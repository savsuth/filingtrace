"""What a plan costs against the campaign's 600 attempts, which every retry, redirect and
later run also uses. The limit itself is enforced by the runner and the SEC ledger; this only
adds up, so that a person can see the margin before authorizing anything."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from weekly_intel.collect.campaign import POLICY_LIMIT
from weekly_intel.collect.http import RetryPolicy
from weekly_intel.collect.sec import MAX_REDIRECTS
from weekly_intel.spike_a.plan import PlannedRequest
from weekly_intel.spike_a.scope import SPIKE_A

# Stage 2: the filing list and one older page of it, then the listing and the instance of
# NVIDIA's 10-K and of at most three 10-Qs.
STAGE_2 = 2 + 4 * 2
# A company's latest 10-K and 10-Q: three more linkbases and FilingSummary.xml, each.
LATEST = 2 * 4
# A filing whose schema does not say what its linkbases hold: the calculation, label and
# presentation linkbases too. The latest reports have them already.
UNSTATED = 3
# One request at its worst: every try fails, after all its redirects.
WORST_REQUEST = RetryPolicy().max_attempts * (1 + MAX_REDIRECTS)


@dataclass(frozen=True)
class Budget:
    requests: dict[str, int]  # by resource, R1 to R6
    limit: int = POLICY_LIMIT
    stage_2: int = STAGE_2

    @property
    def planned(self) -> int:
        return sum(self.requests.values())

    @property
    def spare(self) -> int:
        """Attempts left for retries and redirects. Negative: the plan does not fit."""
        return self.limit - self.planned - self.stage_2

    def lines(self) -> list[str]:
        parts = ", ".join(f"{rid} {n}" for rid, n in self.requests.items())
        return [
            f"stage 1:          {self.planned} requests ({parts})",
            f"stage 2:          at most {self.stage_2}",
            f"margin:           {self.spare} of {self.limit} attempts for retries and redirects",
            f"worst case:       a request may take {WORST_REQUEST} attempts, so no plan is certain "
            f"to finish; attempt {self.limit + 1} is never sent",
        ]


def budget(requests: Iterable[PlannedRequest]) -> Budget:
    """The cost of a plan whose filings are known."""
    counts = Counter(r.id.partition(":")[0] for r in requests)
    return Budget(dict(sorted(counts.items())))


def expected(filings: int, pages: int, *, unstated: bool = False) -> Budget:
    """The cost before anything is known: every filing with one schema and one definition
    linkbase, and ``pages`` older submissions pages in all. ``unstated``: as if no schema said
    what its linkbases hold."""
    companies = len(SPIKE_A.companies)
    return Budget(
        {
            "R1": companies + pages,
            "R2": companies,
            "R3": filings,
            "R4": filings,
            "R5": filings,
            "R6": filings
            + companies * LATEST
            + (UNSTATED * (filings - 2 * companies) if unstated else 0),
        }
    )
