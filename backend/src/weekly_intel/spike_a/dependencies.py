"""What each filing of a run depends on before its facts can be used, and whether it is held.

Three kinds: the instance and the schemas, the linkbases that facts depend on
(``extract/linkbase_needs``), and the standard documents the filing's own schemas name. The
last are never collected; a person supplies them. ``ingest`` still decides whether a filing
can be read; this says only what the collection could and could not give it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from weekly_intel.document_store import DocumentStore
from weekly_intel.extract.linkbase_needs import needed_linkbases
from weekly_intel.extract.locations import is_url
from weekly_intel.extract.schema import read_schema_bytes
from weekly_intel.spike_a.journal import RunRecord
from weekly_intel.spike_a.observe import CompanyDocuments, FilingDocuments
from weekly_intel.spike_a.plan import DEFINITION

State = Callable[[FilingDocuments, str, frozenset[str]], str]


def filing_dependencies(
    companies: Iterable[CompanyDocuments], record: RunRecord, store: DocumentStore
) -> list[dict[str, Any]]:
    outcomes = {
        (r.accession, r.filename): record.outcomes.get(rid) for rid, r in record.planned.items()
    }

    def state(filing: FilingDocuments, name: str, held: frozenset[str]) -> str:
        if name in held:
            return "collected"
        key = (filing.filing.accession, name)
        if key not in outcomes:
            return "not listed" if name not in filing.names else "not requested"
        outcome = outcomes[key]
        if outcome is None:
            return "never requested"
        return "unreadable in the store" if outcome.status == "downloaded" else outcome.status

    return [_filing(c.company.ticker, f, state, store) for c in companies for f in c.filings]


def _filing(
    ticker: str, filing: FilingDocuments, state: State, store: DocumentStore
) -> dict[str, Any]:
    schemas = {d.name: store.read(d.sha256) for d in filing.schemas}
    needed = needed_linkbases(schemas)
    local = {n for n in needed if not is_url(n)} | {
        n for n in filing.names if n.endswith(DEFINITION)
    }
    held = frozenset(d.name for d in filing.linkbases)
    linkbases = {name: state(filing, name, held) for name in sorted(local)}
    imported = {
        item.location
        for data in schemas.values()
        for item in read_schema_bytes(data).imports
        if item.location is not None and is_url(item.location)
    }
    return {
        "ticker": ticker,
        "accession": filing.filing.accession,
        "form": filing.filing.form,
        "period_end": str(filing.filing.report_date),
        "instance": filing.instance.name if filing.instance else None,
        "schemas": sorted(schemas),
        "linkbases": linkbases,
        "standard_documents": sorted(imported | {n for n in needed if is_url(n)}),
        "complete": filing.instance is not None
        and bool(schemas)
        and not (set(_listed_schemas(filing)) - set(schemas))
        and all(s == "collected" for s in linkbases.values()),
    }


def _listed_schemas(filing: FilingDocuments) -> list[str]:
    return [n for n in filing.names if n.endswith(".xsd")]
