"""Stage 2, ``wi extract-facts``: stored filings to facts. No network, no model.

Resumable: each filing is one knowledge transaction, and a filing already read by this
extractor version (successfully or not) is skipped. A filing that cannot be read is recorded
as failed, with its reason, and the other filings go on.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import Engine, text

from weekly_intel.db.facts import (
    ExtractionVersions,
    FilingDocumentRef,
    store_extraction,
    store_failure,
)
from weekly_intel.db.knowledge import knowledge_transaction
from weekly_intel.document_store import DocumentStore, DocumentStoreError
from weekly_intel.extract.facts import EXTRACTOR_VERSION, ExtractionError, extract_instance
from weekly_intel.extract.filing_taxonomy import RESOLVER_VERSION
from weekly_intel.extract.taxonomies import TAXONOMY_REGISTRY_VERSION
from weekly_intel.extract.taxonomy_library import TaxonomyLibrary
from weekly_intel.ingest.filings import SYNTHETIC_CIK_PREFIX
from weekly_intel.ingest.fiscal_labels import LabelCorrection, corrected

logger = logging.getLogger(__name__)

STAGE = "extract-facts"
COMPONENTS = {
    "extractor": EXTRACTOR_VERSION,
    "taxonomy_registry": TAXONOMY_REGISTRY_VERSION,
    "taxonomy_resolver": RESOLVER_VERSION,
}
# SEC's document types for a filing's own schema and linkbases.
TAXONOMY_TYPES = ("EX-101.SCH", "EX-101.CAL", "EX-101.DEF", "EX-101.LAB", "EX-101.PRE")
ANNUAL = ("10-K", "10-K/A")
FORMS = (*ANNUAL, "10-Q", "10-Q/A")


@dataclass(frozen=True)
class _Pending:
    filing_id: int
    company_id: int
    cik: str
    form: str
    accession_no: str
    accepted_at: datetime
    files: tuple[tuple[str, str, int, str], ...]  # filename, sec_type, document id, sha256


@dataclass
class ExtractSummary:
    extracted: int = 0
    incomplete: int = 0
    failed: int = 0


def _pending(engine: Engine, retry_failed: bool) -> list[_Pending]:
    statuses = ["succeeded"] if retry_failed else ["succeeded", "failed"]
    with engine.connect() as connection:
        filings = connection.execute(
            text(
                "SELECT f.id, f.company_id, c.cik, f.form, f.accession_no, f.accepted_at "
                "FROM filing f JOIN company c ON c.id = f.company_id "
                "WHERE f.collection_status = 'collected' AND f.is_xbrl AND f.form = ANY(:forms) "
                "AND NOT EXISTS (SELECT 1 FROM fact_extraction e WHERE e.filing_id = f.id "
                "  AND e.extraction_version = :v AND e.status = ANY(:statuses) "
                # A file that arrived after a failure is a reason to try again.
                "  AND (e.status = 'succeeded' OR NOT EXISTS (SELECT 1 FROM filing_document d "
                "    WHERE d.filing_id = f.id "
                "    AND d.created_change_set_id > e.created_change_set_id))) "
                "ORDER BY f.accepted_at, f.accession_no"
            ),
            {"forms": list(FORMS), "v": EXTRACTOR_VERSION, "statuses": statuses},
        ).all()
        files = connection.execute(
            text(
                "SELECT d.filing_id, d.filename, d.sec_type, d.document_id, o.sha256 "
                "FROM filing_document d JOIN document o ON o.id = d.document_id "
                "WHERE d.filing_id = ANY(:ids) ORDER BY d.sequence, d.filename"
            ),
            {"ids": [row.id for row in filings]},
        ).all()
    return [
        _Pending(*row, files=tuple((f[1], f[2], int(f[3]), f[4]) for f in files if f[0] == row.id))
        for row in filings
    ]


def choose_instance(files: Sequence[tuple[str, str, int, str]]) -> tuple[str, str, int, str]:
    """The one authoritative instance (D3, provisional): SEC's extracted ``*_htm.xml`` of an
    inline filing, otherwise the ``EX-101.INS``."""
    extracted = [f for f in files if f[0].endswith("_htm.xml")]
    candidates = extracted or [f for f in files if f[1] == "EX-101.INS"]
    if len(candidates) != 1:
        code = "no_instance" if not candidates else "ambiguous_instance"
        raise ExtractionError(code, ", ".join(f[0] for f in candidates) or "no candidate")
    return candidates[0]


def _read(store: DocumentStore, filing: _Pending) -> tuple[FilingDocumentRef, bytes]:
    filename, _, document_id, sha = choose_instance(filing.files)
    return (
        FilingDocumentRef(
            filing.filing_id, filing.company_id, filing.accepted_at, filename, document_id
        ),
        store.read(sha),
    )


def _taxonomy_files(store: DocumentStore, filing: _Pending) -> dict[str, bytes]:
    return {
        name: store.read(sha)
        for name, sec_type, _, sha in filing.files
        if sec_type in TAXONOMY_TYPES or name.endswith(".xsd")
    }


def check_library(library: TaxonomyLibrary, cik: str) -> None:
    """Stand-in taxonomies say nothing about a real filing, nor real ones about an invented one."""
    fictional = cik.startswith(SYNTHETIC_CIK_PREFIX)
    if library.origin is not None and fictional != (library.origin == "synthetic"):
        raise ExtractionError(
            "taxonomy_library_origin", f"{library.origin} taxonomies for CIK {cik}"
        )


def extract_facts(
    engine: Engine,
    store: DocumentStore,
    library: TaxonomyLibrary,
    *,
    run_id: int,
    labels: Mapping[str, LabelCorrection],
    retry_failed: bool = False,
) -> ExtractSummary:
    versions = ExtractionVersions(run_id, EXTRACTOR_VERSION, TAXONOMY_REGISTRY_VERSION)
    summary = ExtractSummary()
    for filing in _pending(engine, retry_failed):
        with engine.connect() as connection:
            started = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        try:
            source, data = _read(store, filing)
            check_library(library, filing.cik)
            instance = extract_instance(
                data,
                cik=filing.cik,
                files=_taxonomy_files(store, filing),
                library=library,
                annual=filing.form in ANNUAL,
            )
            instance = replace(
                instance, cover=corrected(instance.cover, filing.accession_no, labels)
            )
            with knowledge_transaction(engine, run_id=run_id, stage=STAGE) as change_set:
                store_extraction(change_set, source, versions, started, instance)
        except (ExtractionError, DocumentStoreError) as exc:
            logger.warning("%s could not be read: %s", filing.accession_no, exc)
            _record_failure(engine, filing, versions, started, exc)
            summary.failed += 1
        else:
            summary.extracted += 1
            summary.incomplete += bool(instance.rejections or instance.unread_count)
    return summary


def _record_failure(
    engine: Engine,
    filing: _Pending,
    versions: ExtractionVersions,
    started: datetime,
    exc: ExtractionError | DocumentStoreError,
) -> None:
    if not filing.files:  # nothing to attach the failure to; the run log has it
        return
    filename, _, document_id, _ = next(
        (f for f in filing.files if f[0].endswith("_htm.xml") or f[1] == "EX-101.INS"),
        filing.files[0],
    )
    source = FilingDocumentRef(
        filing.filing_id, filing.company_id, filing.accepted_at, filename, document_id
    )
    with knowledge_transaction(engine, run_id=versions.run_id, stage=STAGE) as change_set:
        store_failure(
            change_set,
            source,
            versions,
            started,
            f"{type(exc).__name__}: {exc}",
            exc.taxonomy if isinstance(exc, ExtractionError) else None,
        )
