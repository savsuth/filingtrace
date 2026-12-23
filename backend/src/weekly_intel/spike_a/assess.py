"""How complete the evidence is, per observation, in one run and across the two stages.

A run that ended well has not therefore answered anything. ``assess`` looks only at the
observations themselves, and at what the run could not get:

- ``complete``: every applicable company and filing gave an answer;
- ``partial``: some did, some did not, or the run or its window has a gap;
- ``pending``: the source that would answer does not exist yet;
- ``unresolved``: the evidence is there, or was looked for, and does not answer.

Complete evidence is not a decision. The ADR decisions stay unresolved in every case.

``combine`` sets stage 1 beside stage 2. Stage 1's part is computed from stage 1's own
documents alone, so it shows what was known then. Nothing learned later reaches it, and
neither run's records are changed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

from weekly_intel.spike_a.journal import RunRecord
from weekly_intel.spike_a.observe import QUESTIONS, Observation
from weekly_intel.spike_a.plan import Filing
from weekly_intel.spike_a.scope import O18_TARGET, Scope

Completion = Literal["complete", "partial", "pending", "unresolved"]

# What stage 2 can add to: the instance choice, the fiscal calendar, and O18 itself.
SUPPLEMENT_OBSERVATIONS = frozenset({"O1", "O12", "O18"})
_ONE_COMPANY = {"O15": "JPM", "O16": "CAT", "O18": O18_TARGET.ticker}
_ANSWERED = ("collected", "nothing_found")
# Gaps that leave out filings, and so touch every observation of that company. The others
# show up as missing sources in the observations they concern.
_WIDE_GAPS = frozenset({"quarters_missing", "quarter_gap", "submissions_missing", "index_missing"})
PER_RUN_LIMIT = "the request limit holds for each run; it is not a limit on the two together"


@dataclass(frozen=True)
class Assessment:
    completion: Completion
    answered: int
    not_answered: int
    reasons: tuple[str, ...]


def assess(
    observations: Iterable[Observation], record: RunRecord, scope: Scope
) -> dict[str, Assessment]:
    """The completion of each observation that applies to ``scope``."""
    rows: dict[str, list[Observation]] = defaultdict(list)
    for observation in observations:
        rows[observation.id].append(observation)
    tickers = [c.ticker for c in scope.companies]
    general = [] if record.state == "completed" else [f"the run ended as {record.state}"]
    wide = {g.ticker: g.code for g in record.gaps if g.code in _WIDE_GAPS}
    without_schema = {g.ticker for g in record.gaps if g.code == "schema_not_listed"}
    result: dict[str, Assessment] = {}
    for oid in QUESTIONS:
        applies = [t for t in tickers if _ONE_COMPANY.get(oid, t) == t]
        if not applies:
            continue
        reasons = list(general)
        reasons += [f"{t}: {wide[t]}" for t in applies if t in wide]
        if oid == "O10":
            reasons += [f"{t}: schema_not_listed" for t in applies if t in without_schema]
        present = {o.ticker for o in rows[oid]}
        reasons += [f"{t}: no observation" for t in applies if t not in present]
        open_rows = [o for o in rows[oid] if o.status not in _ANSWERED]
        kinds = sorted({(o.ticker, o.status) for o in open_rows})
        reasons += [f"{ticker}: {status}" for ticker, status in kinds]
        answered = len(rows[oid]) - len(open_rows)
        completion: Completion
        if answered:
            completion = "partial" if reasons else "complete"
        else:
            waits = any(o.status == "pending" for o in open_rows)
            completion = "pending" if waits else "unresolved"
        result[oid] = Assessment(completion, answered, len(open_rows), tuple(reasons))
    return result


@dataclass(frozen=True)
class Stage:
    """One run's part in the combined assessment."""

    run_id: str
    record: RunRecord
    filings: Mapping[str, tuple[Filing, ...]]  # in its window, or collected, by company
    observations: tuple[Observation, ...]


def _latest(filings: Sequence[Filing]) -> dict[str, str] | None:
    if not filings:
        return None
    last = max(filings, key=lambda f: (f.accepted_at, f.accession))
    return {
        "accession": last.accession,
        "form": last.form,
        "filed": str(last.filing_date),
        "accepted": last.accepted_at.isoformat(),
        "report_date": str(last.report_date),
    }


def timeline(first: Stage, second: Stage | None, target: Filing | None) -> dict[str, Any]:
    """The dates that must not be confused with each other."""
    return {
        "research_window_cutoff": first.record.header["as_of"],
        "stage_1_started": first.record.created_at,
        "stage_1_ended": first.record.ended_at,
        "latest_filing_in_stage_1": _latest([f for own in first.filings.values() for f in own]),
        f"latest_{O18_TARGET.ticker}_filing_in_stage_1": _latest(
            first.filings.get(O18_TARGET.ticker, ())
        ),
        "fiscal_year_end_expected": {
            "date": str(O18_TARGET.expected_year_end),
            "basis": "an expectation, not evidence",
        },
        "fiscal_year_end_listed_by_edgar": str(target.report_date) if target else None,
        "fiscal_year_end_in_the_filing": _filed_year_end(second, target),
        "annual_report_accession": target.accession if target else None,
        "annual_report_filed": str(target.filing_date) if target else None,
        "annual_report_accepted": target.accepted_at.isoformat() if target else None,
        "stage_2_started": second.record.created_at if second else None,
        "stage_2_ended": second.record.ended_at if second else None,
        "combined_evidence_cutoff": second.record.header["as_of"] if second else None,
    }


def _filed_year_end(second: Stage | None, target: Filing | None) -> str | None:
    """The period end the annual report itself states, if stage 2 read it."""
    if second is None or target is None:
        return None
    for o in second.observations:
        if o.id == "O12":
            return o.observed["dei"].get(target.accession, {}).get("DocumentPeriodEndDate")
    return None


def _years(observations: Iterable[Observation]) -> dict[int, list[dict[str, Any]]]:
    """NVIDIA's fiscal years as O12 built them: each label with its period or periods."""
    years: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for o in observations:
        if o.id == "O12" and o.ticker == O18_TARGET.ticker:
            ends = o.calculated.get("quarter_ends", {})
            for label, start, end in o.calculated.get("years", []):
                years[label].append({"start": start, "end": end, "quarter_ends": ends[str(label)]})
    return years


def corrections(first: Stage, second: Stage) -> list[dict[str, Any]]:
    """Fiscal years that stage 1 had, and that the later evidence describes differently."""
    before, after = _years(first.observations), _years(second.observations)
    return [
        {
            "fiscal_year": label,
            "stage_1": periods,
            "combined": after[label],
            "explanation": (
                f"with the filings of run {second.run_id}, fiscal {label} no longer has the "
                "periods stage 1 found. Stage 1's record is unchanged; a person must review this"
            ),
        }
        for label, periods in sorted(before.items())
        if after[label] != periods
    ]


def relisted(first: Stage, listed: Sequence[Filing]) -> list[dict[str, Any]]:
    """NVIDIA filings of stage 1 that EDGAR's newer list drops or describes differently."""
    now = {f.accession: f for f in listed}
    oldest = min((f.filing_date for f in listed), default=None)
    changed: list[dict[str, Any]] = []
    for filing in first.filings.get(O18_TARGET.ticker, ()):
        if oldest is None or filing.filing_date < oldest or now.get(filing.accession) == filing:
            continue
        later = now.get(filing.accession)
        changed.append(
            {
                "accession": filing.accession,
                "stage_1": _latest([filing]),
                "now": _latest([later]) if later else "not listed",
            }
        )
    return changed


def combine(
    first: Stage,
    second: Stage,
    scope: Scope,
    target: Filing | None,
    listed: Sequence[Filing],
    *,
    stage_1_reproduced: bool | None,
) -> dict[str, Any]:
    """The assessment over both stages. ``second.observations`` cover the joint evidence."""
    renewed = {
        (o.id, o.ticker) for o in second.observations if o.accession is None
    }  # company-wide rows that stage 2 computed again, over both stages' documents
    together = [
        o for o in first.observations if o.accession is not None or (o.id, o.ticker) not in renewed
    ]
    known = assess(first.observations, first.record, scope)
    combined = assess([*together, *second.observations], first.record, scope)
    return {
        "stage_1": {
            "run_id": first.run_id,
            "manifest": second.record.header["parent"],
            "observations_reproduced": stage_1_reproduced,
        },
        "stage_2": {
            "run_id": second.run_id,
            "state": second.record.state,
            "gaps": [g.as_json() for g in second.record.gaps],
            "stage_1_documents_reused": len(second.record.stage_1_documents),
        },
        "timeline": timeline(first, second, target),
        "observations": {
            oid: {
                "question": QUESTIONS[oid][0],
                "decisions": dict.fromkeys(QUESTIONS[oid][1], "unresolved"),
                "stage_1": asdict(known[oid]),
                "combined": asdict(combined[oid]),
                "changed": known[oid].completion != combined[oid].completion,
                "stage_2_contributed": any(o.id == oid for o in second.observations),
            }
            for oid in known
        },
        "corrections": corrections(first, second),
        "filings_listed_differently": relisted(first, listed),
        "requests": {
            "stage_1": first.record.attempts,
            "stage_2": second.record.attempts,
            "limit_per_run": scope.max_requests,
            "note": PER_RUN_LIMIT,
        },
    }
