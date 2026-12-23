"""A look at a few filings before the rest: what do this company's schemas ask for?

How many linkbases a filing needs is only known from its schema (``extract/linkbase_needs``).
If schemas do not say what their linkbases hold, every filing needs all of them, and the plan
no longer fits the campaign's limit. Two filings of a company, its newest and its oldest
report, show that before the other listings and schemas are paid for. If they say that the
plan cannot fit, the report in the middle is read too, before the run gives up.

A ``Forecast`` is an estimate, never a plan: nothing is requested because of it, and no need is
left out. It counts per filing the least and the most files its company's samples needed. The
least is a judgement, not a proof: a filing between the samples could need fewer.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from weekly_intel.extract.linkbase_needs import Need, linkbase_references, need_of
from weekly_intel.spike_a.plan import (
    Filing,
    Window,
    dependency_requests,
    filing_requests,
    latest_reports,
)
from weekly_intel.spike_a.scope import SpikeCompany

# An instance, a schema and four linkbases: assumed where no sample could be read.
_UNKNOWN = 6


def rounds(window: Window) -> tuple[tuple[Filing, ...], tuple[Filing, ...]]:
    """The filings to look at first, and those to look at if the first say it cannot fit.

    Amendments are no samples: many hold no financial statements at all.
    """
    reports = [f for f in window.filings if not f.amended]
    if len(reports) < 2:
        return tuple(reports), ()
    middle = reports[len(reports) // 2]
    return (reports[-1], reports[0]), () if middle == reports[-1] else (middle,)


@dataclass(frozen=True)
class Sample:
    """A filing whose listing and schemas are all at hand."""

    company: SpikeCompany
    filing: Filing
    names: tuple[str, ...]
    schemas: Mapping[str, bytes]

    @property
    def need(self) -> Need:
        return need_of(linkbase_references(self.schemas))

    def files(self, *, latest: bool) -> int:
        """How many files a filing like this one needs, by the planner's own rules."""
        accession = self.filing.accession
        requests, _ = filing_requests(self.company, accession, self.names, linkbases=latest)
        planned = frozenset(str(r.filename) for r in requests)
        more, _ = dependency_requests(self.company, accession, self.names, self.schemas, planned)
        return len(requests) + len(more)


@dataclass(frozen=True)
class Forecast:
    samples: tuple[Sample, ...]
    others: Mapping[str, tuple[int, int]]  # accession -> least and most files expected

    def evidence(self) -> list[dict[str, Any]]:
        return [
            {
                "ticker": s.company.ticker,
                "accession": s.filing.accession,
                "need": s.need,
                "files": s.files(latest=False),
            }
            for s in self.samples
        ]


def forecast(
    windows: Mapping[str, Window], looked_at: Mapping[str, Sequence[Sample | None]]
) -> Forecast:
    """What the samples of each company say about its other filings.

    ``None`` stands for a filing that could not be read. Its company then gives no lower
    bound, so what is unknown never stops a run. Neither does an amendment, which may be bare.
    """
    samples: list[Sample] = []
    others: dict[str, tuple[int, int]] = {}
    for ticker, window in windows.items():
        own = [s for s in looked_at[ticker] if s is not None]
        samples += own
        done = {s.filing.accession for s in own}
        latest = latest_reports(window)
        files = {kind: [s.files(latest=kind) for s in own] for kind in (True, False)}
        for filing in window.filings:
            if filing.accession in done:
                continue
            found = files[filing.accession in latest]
            sure = bool(own) and len(own) == len(looked_at[ticker]) and not filing.amended
            others[filing.accession] = (min(found) if sure else 0, max(found, default=_UNKNOWN))
    return Forecast(tuple(samples), others)
