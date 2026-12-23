"""The outputs of a run: summary.json, observations.jsonl and report.md. A primary run also
gets dependencies.json: per filing, what its facts depend on and whether the run holds it.

The report holds counts, accession numbers and short identifiers, never filing text (spec
section 6). Outputs are written to a new directory each time; earlier ones are kept.

A primary run (stage 1) is reported from its own documents alone, however late the report is
written. A supplemental run (stage 2) also gets ``combined.json`` and ``combined.md``, which
set both stages side by side. Nothing is ever written into the other run.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any, Literal

from weekly_intel.document_store import DocumentStore, DocumentStoreError
from weekly_intel.spike_a.assess import (
    SUPPLEMENT_OBSERVATIONS,
    Assessment,
    Stage,
    assess,
    combine,
    timeline,
)
from weekly_intel.spike_a.dependencies import bounds_line, filing_dependencies, totals
from weekly_intel.spike_a.journal import Outcome, RunRecord
from weekly_intel.spike_a.observe import (
    QUESTIONS,
    CompanyDocuments,
    Document,
    FilingDocuments,
    Observation,
    observe_company,
)
from weekly_intel.spike_a.plan import (
    Filing,
    PlannedRequest,
    SupplementPlan,
    latest_reports,
    parse_index,
)
from weekly_intel.spike_a.scope import O18_TARGET, Scope, ScopeError, SpikeCompany
from weekly_intel.spike_a.walk import AtHand, DryRun, Source, walk_supplement

BANNERS = {
    "mock": "SYNTHETIC: made against the offline mock. This is not evidence about SEC filings.",
    "real": "Collected from SEC EDGAR by an authorized run. Evidence for review, not decisions.",
}
BANNER = BANNERS["mock"]


def banner(mode: str) -> str:
    return BANNERS[mode]


# A run that completed, one that a session may still complete, and one that never will be.
Result = Literal["complete", "unfinished", "closed_incomplete"]
Downloaded = dict[str, tuple[PlannedRequest, Outcome]]


def _downloaded(record: RunRecord, store: DocumentStore) -> tuple[Downloaded, list[str]]:
    """The downloads whose stored bytes still verify, and the requests whose do not."""
    good: Downloaded = {}
    unreadable: list[str] = []
    for rid, outcome in record.outcomes.items():
        if outcome.status != "downloaded" or outcome.sha256 is None:
            continue
        try:
            store.verify(outcome.sha256, byte_size=outcome.byte_size)
            good[rid] = (record.planned[rid], outcome)
        except DocumentStoreError:
            unreadable.append(rid)
    return good, unreadable


def _filing_documents(
    company: SpikeCompany,
    filing: Filing,
    own: Sequence[tuple[PlannedRequest, Document]],
    store: DocumentStore,
    *,
    linkbases_expected: bool,
) -> FilingDocuments:
    def of(kind: str) -> tuple[Document, ...]:
        return tuple(d for r, d in own if r.kind == kind)

    listing = next(iter(of("index")), None)
    names: tuple[str, ...] = ()
    if listing is not None:
        names = parse_index(store.read(listing.sha256), company, filing.accession)
    return FilingDocuments(
        filing=filing,
        listing=listing,
        names=names,
        instance=next(iter(of("instance")), None),
        schemas=of("schema"),
        linkbases=of("linkbase"),
        linkbases_expected=linkbases_expected,
    )


def _by_accession(downloaded: Downloaded) -> dict[str, list[tuple[PlannedRequest, Document]]]:
    files: dict[str, list[tuple[PlannedRequest, Document]]] = defaultdict(list)
    for request, outcome in downloaded.values():
        if request.accession is not None:
            document = Document(str(request.filename), str(outcome.sha256))
            files[request.accession].append((request, document))
    return files


def _submission_lists(downloaded: Downloaded, ticker: str) -> tuple[Document, ...]:
    return tuple(
        Document(r.id, str(o.sha256))
        for r, o in downloaded.values()
        if r.ticker == ticker and r.kind in ("submissions", "submissions_page")
    )


def primary_documents(
    record: RunRecord, scope: Scope, store: DocumentStore
) -> tuple[tuple[CompanyDocuments, ...], list[str]]:
    """A primary run's verified documents by company and filing, and what no longer verifies."""
    downloaded, unreadable = _downloaded(record, store)
    by_url = {
        r.url: store.read(str(o.sha256))
        for r, o in downloaded.values()
        if r.kind in ("submissions", "submissions_page")
    }
    files = _by_accession(downloaded)
    windows = DryRun(scope, date.fromisoformat(record.header["as_of"]), by_url).windows
    found: list[CompanyDocuments] = []
    for company in scope.companies:
        window = windows.get(company.ticker)
        latest = latest_reports(window) if window else frozenset[str]()
        facts = downloaded.get(f"R2:{company.ticker}")
        found.append(
            CompanyDocuments(
                company,
                _submission_lists(downloaded, company.ticker),
                Document("companyfacts", str(facts[1].sha256)) if facts else None,
                tuple(
                    _filing_documents(
                        company,
                        filing,
                        files[filing.accession],
                        store,
                        linkbases_expected=filing.accession in latest,
                    )
                    for filing in (window.filings if window else ())
                ),
            )
        )
    return tuple(found), unreadable


@dataclass(frozen=True)
class Basis:
    """What a supplemental run takes from stage 1: NVIDIA's part of it, nothing else."""

    company: CompanyDocuments
    cutoff: date

    @property
    def collected(self) -> frozenset[str]:
        """The filings whose instance stage 1 holds. They are never fetched again."""
        return frozenset(f.filing.accession for f in self.company.filings if f.instance)

    @property
    def reaches(self) -> str | None:
        """Stage 1's latest annual report, which a newer filing list must still go back to."""
        annual = [f.filing.accession for f in self.company.filings if f.filing.form == "10-K"]
        return annual[-1] if annual else None

    @property
    def documents(self) -> dict[str, str]:
        """The stored documents relied on, by a readable name."""
        lists = {d.name: d.sha256 for d in self.company.submissions}
        instances = {
            f"{f.filing.accession}:{f.instance.name}": f.instance.sha256
            for f in self.company.filings
            if f.instance is not None
        }
        return {**lists, **instances}

    def walk(self, as_of: date, source: Source) -> SupplementPlan:
        return walk_supplement(
            O18_TARGET,
            cutoff=self.cutoff,
            collected=self.collected,
            reaches=self.reaches,
            as_of=as_of,
            source=source,
        )


def basis_of(documents: Sequence[CompanyDocuments], record: RunRecord) -> Basis | None:
    """Stage 1's NVIDIA documents, if NVIDIA was in its scope."""
    cutoff = date.fromisoformat(record.header["as_of"])
    own = [d for d in documents if d.company.ticker == O18_TARGET.ticker]
    return Basis(own[0], cutoff) if own else None


def _supplemental_documents(
    record: RunRecord, store: DocumentStore, basis: Basis
) -> tuple[CompanyDocuments, SupplementPlan, list[str]]:
    """Stage 1's NVIDIA documents together with those of the supplemental run."""
    downloaded, unreadable = _downloaded(record, store)
    by_url = {r.url: store.read(str(o.sha256)) for r, o in downloaded.values()}
    plan = basis.walk(date.fromisoformat(record.header["as_of"]), AtHand(by_url))
    files = _by_accession(downloaded)
    company = basis.company.company
    filings = {
        f.filing.accession: replace(f, schemas=(), linkbases=(), linkbases_expected=False)
        for f in basis.company.filings
    }
    for filing in plan.filings:
        filings[filing.accession] = _filing_documents(
            company, filing, files[filing.accession], store, linkbases_expected=False
        )
    ordered = sorted(filings.values(), key=lambda f: (f.filing.accepted_at, f.filing.accession))
    lists = (*basis.company.submissions, *_submission_lists(downloaded, company.ticker))
    return CompanyDocuments(company, lists, None, tuple(ordered)), plan, unreadable


def unanswered(record: RunRecord) -> int:
    """Planned requests that have neither their document nor SEC's answer that there is none."""
    return len(record.planned) - record.count("downloaded") - record.count("missing")


def result(record: RunRecord) -> Result:
    if record.state == "completed":
        return "complete"
    return "unfinished" if record.resumable else "closed_incomplete"


def verdict(record: RunRecord) -> str:
    """What may be made of a run. A part of a campaign must never pass for the whole."""
    planned, open_ = len(record.planned), unanswered(record)
    answered = f"{planned - open_} of {planned} planned requests answered, {open_} not"
    if result(record) == "complete":
        absent = record.count("missing")
        return f"COMPLETE: every planned request was answered; SEC does not have {absent} of them"
    bounds = record.bounds
    known = bounds is not None and not bounds["unread"] and not bounds["unlisted"]
    if not record.supplemental and not known:
        answered += ", and the plan itself was not known in full"
    if result(record) == "unfinished":
        return f"UNFINISHED: {answered}. It can be resumed"
    closed = f"CLOSED INCOMPLETE: {answered}. It can never be resumed or completed"
    if record.supplemental:
        return f"{closed}. Stage 1 is unchanged. Another attempt needs a new authorization"
    return (
        f"{closed}. What it holds is a part of the window: it is not packaged and is no stage 1. "
        "Another attempt needs a new campaign and a new authorization"
    )


def summary(run_id: str, record: RunRecord, scope: Scope) -> dict[str, Any]:
    """The operator's view of a run, also printed by the command line."""
    return {
        "run_id": run_id,
        "role": record.header["role"],
        "campaign": record.header["campaign"],
        "plan_hash": record.header["plan_hash"],
        "authorizations": [a["authorization_id"] for a in record.authorizations],
        "parent": record.header.get("parent"),
        "mode": record.header["mode"],
        "state": record.state,
        "stop_reason": record.stop_reason,
        "detail": record.detail,
        "resumable": record.resumable,
        "result": result(record),
        "verdict": verdict(record),
        "sessions": record.sessions,
        "as_of": record.header["as_of"],
        "companies": [c.ticker for c in scope.companies],
        "filings": sum(1 for r in record.planned.values() if r.kind == "index"),
        "requests": {
            "planned": len(record.planned),
            "limit": scope.max_requests,
            "attempts": record.attempts,
            "refused_before_sending": record.refused,
            "answered": record.answered,
            "http_statuses": {str(k): v for k, v in sorted(record.statuses.items())},
        },
        "documents": {
            "downloaded": record.count("downloaded"),
            "missing": record.count("missing"),
            "failed": record.count("failed"),
            "reused": record.reused,
            "bytes": sum(o.byte_size or 0 for o in record.outcomes.values()),
            "unanswered": unanswered(record),
        },
        "limits": {
            "max_file_bytes": scope.max_file_bytes,
            "min_free_bytes": scope.min_free_bytes,
        },
        "bounds": record.bounds,
        "gaps": [g.as_json() for g in record.gaps],
        "not_downloaded": [
            {"request": rid, "status": o.status, "reason": o.reason}
            for rid, o in sorted(record.outcomes.items())
            if o.status != "downloaded"
        ],
    }


def _table(rows: Iterable[tuple[object, ...]], *heading: str) -> list[str]:
    lines = [f"| {' | '.join(heading)} |", f"|{'---|' * len(heading)}"]
    cells = ([str(c).replace("|", "\\|") for c in row] for row in rows)
    return [*lines, *(f"| {' | '.join(row)} |" for row in cells)]


_NO_DECISION = (
    "No ADR decision is resolved by this report. It lists evidence for a person to review. "
    "Complete evidence is not an approved decision."
)


def _dates(dates: dict[str, Any]) -> list[str]:
    def shown(value: Any) -> str:
        return "-" if value is None else value if isinstance(value, str) else json.dumps(value)

    rows = [(name.replace("_", " "), shown(value)) for name, value in dates.items()]
    return ["## Dates", "", *_table(rows, "Date", "Value")]


def _markdown(
    overview: dict[str, Any],
    observations: Sequence[Observation],
    assessment: dict[str, Assessment],
) -> str:
    stopped = f" ({overview['stop_reason']}: {overview['detail']})"
    by_id: dict[str, list[Observation]] = defaultdict(list)
    for observation in observations:
        by_id[observation.id].append(observation)
    lines = [
        f"# Spike A run {overview['run_id']}",
        "",
        f"**{banner(overview['mode'])}**",
        "",
        f"Role: {overview['role']}. State: {overview['state']}"
        + (stopped if overview["stop_reason"] else ""),
        "",
        f"**{overview['verdict']}**",
        "",
        *_table(
            [
                ("Companies", ", ".join(overview["companies"])),
                ("Filings", overview["filings"]),
                (
                    "Requests",
                    f"{overview['requests']['attempts']} of {overview['requests']['limit']}",
                ),
                ("Documents", json.dumps(overview["documents"])),
                *(
                    [
                        ("Filings with every collectable dependency", found["complete"]),
                        ("Filings with unsupported constructs", len(found["unsupported"])),
                    ]
                    if (found := overview.get("dependencies"))
                    else []
                ),
                *(
                    [("Cost of the whole plan", bounds_line(overview["bounds"]))]
                    if overview["bounds"]
                    else []
                ),
                ("Gaps", len(overview["gaps"])),
            ],
            "Item",
            "Value",
        ),
        "",
        *_dates(overview["timeline"]),
        "",
        _NO_DECISION,
        "",
        "## Coverage",
        "",
        *_table(
            [
                (
                    oid,
                    QUESTIONS[oid][0],
                    ", ".join(QUESTIONS[oid][1]) or "-",
                    a.completion,
                    "; ".join(a.reasons) or "-",
                )
                for oid, a in assessment.items()
            ],
            "Id",
            "Question",
            "Informs",
            "Evidence",
            "Open",
        ),
    ]
    for oid, (question, _) in QUESTIONS.items():
        if not by_id[oid]:
            continue
        rows: list[tuple[object, ...]] = []
        for o in by_id[oid]:
            brief = json.dumps(o.calculated, default=str, sort_keys=True)
            brief = brief if len(brief) <= 300 else brief[:297] + "..."
            rows.append((o.ticker, o.accession or "all", o.status, f"`{brief}`"))
        heading = ("Company", "Filing", "Status", "Calculated")
        lines += ["", f"## {oid}: {question}", "", *_table(rows, *heading)]
    return "\n".join(lines) + "\n"


def _combined_markdown(combined: dict[str, Any]) -> str:
    first, second = combined["stage_1"], combined["stage_2"]
    reproduced = {True: "yes", False: "NO: review before use", None: "not recorded"}
    lines = [
        "# Spike A: combined assessment of both stages",
        "",
        f"**{banner(combined['mode'])}**",
        "",
        f"Stage 1 is run {first['run_id']}. Stage 2 is run {second['run_id']}, which ended as "
        f"{second['state']}. The stage 1 column shows what was known then; it is computed "
        "from stage 1's documents alone.",
        "",
        f"Stage 1's observations reproduced exactly: "
        f"{reproduced[first['observations_reproduced']]}.",
        "",
        *_dates(combined["timeline"]),
        "",
        "## Observations",
        "",
        *_table(
            [
                (
                    oid,
                    row["question"],
                    row["stage_1"]["completion"],
                    row["combined"]["completion"],
                    "yes" if row["changed"] else "no",
                    "; ".join(row["combined"]["reasons"]) or "-",
                )
                for oid, row in combined["observations"].items()
            ],
            "Id",
            "Question",
            "Stage 1",
            "Combined",
            "Changed",
            "Open",
        ),
        "",
        _NO_DECISION,
    ]
    for title, key in (
        ("Corrections to earlier fiscal periods", "corrections"),
        ("Stage 1 filings that EDGAR now lists differently", "filings_listed_differently"),
        ("Gaps of stage 2", None),
    ):
        entries = second["gaps"] if key is None else combined[key]
        lines += ["", f"## {title}", ""]
        lines += [f"- `{json.dumps(e, sort_keys=True)}`" for e in entries] or ["None."]
    requests = combined["requests"]
    lines += [
        "",
        f"Requests: {requests['stage_1']} in stage 1 and {requests['stage_2']} in stage 2, with "
        f"{requests['limit_per_run']} allowed in each. Note: {requests['note']}.",
    ]
    return "\n".join(lines) + "\n"


def _jsonl(observations: Iterable[Observation], mode: str) -> str:
    synthetic = mode == "mock"
    return "".join(
        json.dumps({"synthetic": synthetic, **o.as_json()}, sort_keys=True, default=str) + "\n"
        for o in observations
    )


def _write(directory: Path, files: dict[str, str]) -> dict[str, str]:
    """Write a new ``directory``; it gets its name only once every file is there."""
    unfinished = directory.with_name(f".{directory.name}.unfinished")
    unfinished.mkdir(exist_ok=True)
    for name, content in files.items():
        (unfinished / name).write_text(content, encoding="utf-8")
    unfinished.rename(directory)
    return {n: hashlib.sha256(c.encode()).hexdigest() for n, c in files.items()}


def latest_summary(run_dir: Path, record: RunRecord) -> dict[str, Any] | None:
    """The newest recorded summary, if it is still the file that was recorded."""
    if not record.outputs:
        return None
    try:
        data = (run_dir / record.outputs["directory"] / "summary.json").read_bytes()
    except OSError:
        return None
    if hashlib.sha256(data).hexdigest() != record.outputs["files"]["summary.json"]:
        return None
    return json.loads(data)


def _json(document: dict[str, Any]) -> str:
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def _primary_stage(
    run_id: str, record: RunRecord, scope: Scope, store: DocumentStore
) -> tuple[Stage, tuple[CompanyDocuments, ...], list[str]]:
    documents, unreadable = primary_documents(record, scope, store)
    observations = tuple(o for d in documents for o in observe_company(d, store.read))
    filings = {d.company.ticker: tuple(f.filing for f in d.filings) for d in documents}
    return Stage(run_id, record, filings, observations), documents, unreadable


def dependency_report(
    documents: Iterable[CompanyDocuments], record: RunRecord, store: DocumentStore
) -> dict[str, Any]:
    """What dependencies.json holds. It can be made at any time, whatever the run's state."""
    return {
        "mode": record.header["mode"],
        "result": result(record),
        "bounds": record.bounds,
        "filings": filing_dependencies(documents, record, store),
    }


def write_primary_outputs(
    directory: Path, run_id: str, record: RunRecord, scope: Scope, store: DocumentStore
) -> dict[str, str]:
    """A primary run's four files, from this run's documents alone."""
    stage, documents, unreadable = _primary_stage(run_id, record, scope, store)
    assessment = assess(stage.observations, record, scope)
    dependencies = dependency_report(documents, record, store)
    overview = {
        **summary(run_id, record, scope),
        "unreadable_in_store": unreadable,
        "dependencies": totals(dependencies["filings"]),
        "timeline": timeline(stage, None, None),
        "observations": {oid: asdict(a) for oid, a in assessment.items()},
    }
    return _write(
        directory,
        {
            "summary.json": _json(overview),
            "observations.jsonl": _jsonl(stage.observations, record.header["mode"]),
            "dependencies.json": _json(dependencies),
            "report.md": _markdown(overview, stage.observations, assessment),
        },
    )


def write_supplemental_outputs(
    directory: Path,
    run_id: str,
    record: RunRecord,
    scope: Scope,
    store: DocumentStore,
    parent: tuple[str, RunRecord, Scope],
) -> dict[str, str]:
    """The run's own three files, and the assessment over both stages beside them."""
    parent_id, parent_record, parent_scope = parent
    first, documents, _ = _primary_stage(parent_id, parent_record, parent_scope, store)
    basis = basis_of(documents, parent_record)
    if basis is None:
        raise ScopeError(f"{O18_TARGET.ticker} is not in the scope of run {parent_id}")
    joint, plan, unreadable = _supplemental_documents(record, store, basis)
    new = {f.accession for f in plan.filings}
    observations = tuple(
        o
        for o in observe_company(joint, store.read)
        if o.id in SUPPLEMENT_OBSERVATIONS and (o.accession is None or o.accession in new)
    )
    second = Stage(run_id, record, {O18_TARGET.ticker: plan.filings}, observations)
    recorded = parent_record.outputs.get("files", {}).get("observations.jsonl")
    reproduced = None
    if recorded is not None:
        reproduced = (
            hashlib.sha256(
                _jsonl(first.observations, parent_record.header["mode"]).encode()
            ).hexdigest()
            == recorded
        )
    combined = combine(
        first,
        second,
        parent_scope,
        plan.target,
        plan.listed,
        stage_1_reproduced=reproduced,
    )
    assessment = {
        oid: a
        for oid, a in assess(observations, record, scope).items()
        if any(o.id == oid for o in observations)
    }
    overview = {
        **summary(run_id, record, scope),
        "unreadable_in_store": unreadable,
        "timeline": combined["timeline"],
        "observations": {oid: asdict(a) for oid, a in assessment.items()},
    }
    return _write(
        directory,
        {
            "summary.json": _json(overview),
            "observations.jsonl": _jsonl(observations, record.header["mode"]),
            "report.md": _markdown(overview, observations, assessment),
            "combined.json": _json(
                {
                    "synthetic": record.header["mode"] == "mock",
                    "mode": record.header["mode"],
                    "campaign": record.header["campaign"],
                    **combined,
                }
            ),
            "combined.md": _combined_markdown({"mode": record.header["mode"], **combined}),
        },
    )
