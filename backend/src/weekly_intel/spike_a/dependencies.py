"""What each filing of a run depends on before its facts can be used, and whether it is held.

Three kinds: the instance and the schemas, the linkbases that facts depend on
(``extract/linkbase_needs``), and the standard documents the filing's own schemas name. The
last are never collected; a person supplies them.

What is missing is kept apart from what is ``unsupported``: a construct the taxonomy
resolution refuses even with every document at hand. More collecting cures only the first.
``ingest`` still decides whether a filing can be read; this says only what the collection
could and could not give it. It reads what a run stored, so it also explains a stopped or
interrupted one.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from weekly_intel.document_store import DocumentStore
from weekly_intel.extract.linkbase_needs import linkbase_references, need_of, needed_linkbases
from weekly_intel.extract.locations import is_url
from weekly_intel.extract.taxonomy_set import BLOCKING, build_taxonomy_set
from weekly_intel.spike_a.journal import Outcome, RunRecord
from weekly_intel.spike_a.observe import CompanyDocuments, FilingDocuments
from weekly_intel.spike_a.plan import DEFINITION, in_filing
from weekly_intel.spike_a.scope import SpikeCompany

# The states a document of a filing can be in, beside the outcomes "missing" (SEC does not
# have it) and "failed" (it did not arrive whole; a resume asks again).
COLLECTED = "collected"
UNKNOWN = "listing not collected"
NOT_LISTED = "not listed"  # the filing's directory does not have it
NOT_REQUESTED = "not requested"  # listed, but no plan of this run has asked for it
PENDING = "planned, not requested yet"
UNREADABLE = "unreadable in the store"
INVALID = "invalid"  # it arrived whole and is not a document of its kind, or is malformed
BY_URL = "named by a URL"  # a file of this filing the resolution would not find by that name

_WHY = {
    "nothing": "needs no linkbase",
    "definitions": "needs its definitions",
    "unstated": "needs linkbases whose content its schemas do not state",
    None: "need not known",
}


def filing_dependencies(
    companies: Iterable[CompanyDocuments], record: RunRecord, store: DocumentStore
) -> list[dict[str, Any]]:
    planned: dict[tuple[str | None, str | None], Outcome | None] = {
        (r.accession, r.filename): record.outcomes.get(rid) for rid, r in record.planned.items()
    }
    return [_filing(c.company, f, planned, store) for c in companies for f in c.filings]


def _state(
    filing: FilingDocuments,
    name: str,
    held: frozenset[str],
    planned: Mapping[tuple[str | None, str | None], Outcome | None],
) -> str:
    if name in held:
        return COLLECTED
    key = (filing.filing.accession, name)
    if key not in planned:
        if filing.listing is None:
            return UNKNOWN
        return NOT_REQUESTED if name in filing.names else NOT_LISTED
    outcome = planned[key]
    if outcome is None:
        return PENDING
    if outcome.status == "downloaded":
        return UNREADABLE
    return INVALID if (outcome.reason or "").startswith("invalid:") else outcome.status


def _filing(
    company: SpikeCompany,
    filing: FilingDocuments,
    planned: Mapping[tuple[str | None, str | None], Outcome | None],
    store: DocumentStore,
) -> dict[str, Any]:
    accession = filing.filing.accession
    schemas = {d.name: store.read(d.sha256) for d in filing.schemas}
    references = linkbase_references(schemas)
    taxonomy = build_taxonomy_set(schemas, sorted(schemas))

    def states(names: Iterable[str], held: Iterable[str]) -> dict[str, str]:
        at_hand = frozenset(held)
        return {name: _state(filing, name, at_hand, planned) for name in sorted(set(names))}

    imported = {
        r.resolved
        for r in taxonomy.references
        if r.kind in ("import", "include", "redefine") and r.resolved is not None
    }
    own_schemas = {n for n in filing.names if n.endswith(".xsd")} | set(schemas)
    schema_states = states(own_schemas | {n for n in imported if not is_url(n)}, schemas)
    needed = needed_linkbases(schemas)
    by_url = {n for n in needed if is_url(n) and in_filing(n, company, accession)}
    linkbases = states(
        {n for n in needed if not is_url(n)} | {n for n in filing.names if n.endswith(DEFINITION)},
        (d.name for d in filing.linkbases),
    ) | dict.fromkeys(sorted(by_url), BY_URL)
    unsupported = [
        {"code": f.code, "document": f.location or f.subject, "detail": f"{f.subject} {f.detail}"}
        for f in taxonomy.findings
        if f.code in BLOCKING - {"missing_document"}
    ]
    for ref in taxonomy.references:
        if ref.status in ("outside_root", "invalid_href"):
            unsupported.append(_unsupported("reference_invalid", ref.source, str(ref.raw)))
        elif ref.kind == "redefine" and ref.status == "missing":  # refused once it is there
            unsupported.append(_unsupported("redefine_unsupported", ref.source, str(ref.raw)))
    for name, state in schema_states.items():
        if state == INVALID and (outcome := planned[accession, name]) is not None:
            unsupported.append(_unsupported("document_unreadable", name, str(outcome.reason)))
    times = Counter((r.schema, r.target or r.href) for r in references)
    whole = bool(schemas) and all(s == COLLECTED for s in schema_states.values())
    return {
        "ticker": company.ticker,
        "accession": accession,
        "form": filing.filing.form,
        "period_end": str(filing.filing.report_date),
        "listed": filing.listing is not None,
        "instance": filing.instance.name if filing.instance else None,
        "schemas": schema_states,
        "need": need_of(references) if whole else None,
        "references": [
            {"schema": r.schema, "href": r.href, "role": r.role, "needed": r.needed}
            for r in references
        ],
        "duplicates": sorted(str(name) for (_, name), n in times.items() if n > 1),
        "embedded_linkbases": sum(
            int(f.subject) for f in taxonomy.findings if f.code == "embedded_linkbase"
        ),
        "linkbases": linkbases,
        "standard_documents": sorted(
            {n for n in (*imported, *needed) if is_url(n) and n not in by_url}
        ),
        "unsupported": unsupported,
        "complete": filing.instance is not None
        and whole
        and all(s == COLLECTED for s in linkbases.values()),
    }


def _unsupported(code: str, document: str, detail: str) -> dict[str, str]:
    return {"code": code, "document": document, "detail": detail}


def totals(filings: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The part a run's summary shows."""
    return {
        "complete": sum(1 for f in filings if f["complete"]),
        "incomplete": [f["accession"] for f in filings if not f["complete"]],
        "unsupported": [f["accession"] for f in filings if f["unsupported"]],
    }


def bounds_line(bounds: Mapping[str, Any]) -> str:
    """What a run knew of its plan's cost when it last counted (``runner._Execution.weigh``)."""
    least, most, limit, unread = (bounds[k] for k in ("least", "most", "limit", "unread"))
    if least > limit:
        verdict = "cannot fit"
    elif most is not None and most <= limit:
        verdict = f"fits, with {limit - most} left for repeats, redirects and stage 2"
    else:
        verdict = "not certain to fit"
    if not unread and not bounds["unlisted"]:
        return f"exactly {least} attempts of {limit} if nothing more is repeated: {verdict}"
    top = "an unknown number" if most is None else most
    open_ = [f"the filing list of {ticker}" for ticker in bounds["unlisted"]]
    open_ += [f"the schemas of {unread} filings"] if unread else []
    return (
        f"at least {least} and at most {top} attempts of {limit} if nothing more is repeated, "
        f"with {' and '.join(open_)} not read: {verdict}"
    )


def lines(filings: Sequence[Mapping[str, Any]]) -> list[str]:
    """One line for each filing, and what is unusual about it below."""
    found: list[str] = []
    for f in filings:
        name = f"{f['ticker']} {f['accession']} {f['form']} {f['period_end']}"
        if not f["listed"]:
            found.append(f"{name}: INCOMPLETE, {UNKNOWN}")
            continue
        roles = sum(1 for r in f["references"] if r["role"] is not None)
        embedded = f", {f['embedded_linkbases']} embedded" if f["embedded_linkbases"] else ""
        found.append(
            f"{name}: {'complete' if f['complete'] else 'INCOMPLETE'}, {_WHY[f['need']]} "
            f"({len(f['references'])} references, {roles} with a role{embedded})"
        )
        if f["instance"] is None:
            found.append("  instance: not held")
        for document, state in {**f["schemas"], **f["linkbases"]}.items():
            if state != COLLECTED:
                found.append(f"  {document}: {state}")
        found += [f"  referred to more than once: {document}" for document in f["duplicates"]]
        found += [
            f"  unsupported, {u['code']} in {u['document']}: {u['detail']}".rstrip()
            for u in f["unsupported"]
        ]
    return found
