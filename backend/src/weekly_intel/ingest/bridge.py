"""From a completed collection run to filing packages: verified, deterministic, offline.

The run's journal says what was requested, from which URL, when, and with which hash; its
document store holds the bytes. This module reads both and changes neither. It sends no
request, and it judges nothing about the accounts: ``ingest.filings`` records the packages
and ``ingest.extract_facts`` decides whether a filing can be read.

- Only a completed, primary run in real mode is packaged. A mock run is invented data under
  real company numbers, so it can be inspected and never packaged.
- Every byte is checked against the journal's hash. A filing with a missing, failed or
  altered document that it cannot do without becomes a package that says why it is
  unavailable, and is retried by packaging a later run into the same directory.
- Packages are a function of the runs: packaging again changes nothing, and a later run only
  adds files. A file that differs from the packaged one is refused.
"""

from __future__ import annotations

import hashlib
import os
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from weekly_intel.document_store import DocumentStore
from weekly_intel.extract.facts import ExtractionError, extract_instance
from weekly_intel.extract.filing_taxonomy import FilingTaxonomy
from weekly_intel.extract.locations import is_url
from weekly_intel.extract.taxonomy_library import TaxonomyLibrary
from weekly_intel.ingest.extract_facts import ANNUAL, TAXONOMY_TYPES, check_library
from weekly_intel.ingest.filings import (
    FilingPackage,
    FilingPackageError,
    PackageFile,
    PackageRetrieval,
)
from weekly_intel.spike_a.journal import read_events
from weekly_intel.spike_a.observe import FilingDocuments
from weekly_intel.spike_a.plan import choose_instance
from weekly_intel.spike_a.report import primary_documents
from weekly_intel.spike_a.runner import RunView, inspect_run
from weekly_intel.spike_a.scope import SpikeCompany, archive_url

_LINKBASES = {"cal": "EX-101.CAL", "def": "EX-101.DEF", "lab": "EX-101.LAB", "pre": "EX-101.PRE"}


class BridgeError(RuntimeError):
    """The run cannot be packaged at all. Nothing was written."""


@dataclass(frozen=True)
class BridgedFiling:
    ticker: str
    package: FilingPackage
    not_collected: tuple[str, ...]  # schemas and linkbases the filing lists but the run lacks


@dataclass(frozen=True)
class Collection:
    """A run as the bridge sees it."""

    run_id: str
    mode: str
    state: str
    refusal: str | None  # why it cannot be packaged, if it cannot
    filings: tuple[BridgedFiling, ...]
    store: DocumentStore


def read_collection(run_dir: Path) -> Collection:
    """Every filing of a run, its files verified against the journal. Read only."""
    view = inspect_run(run_dir)
    store = DocumentStore(view.run_dir.parent.parent / "documents")
    refusal = _refusal(view)
    filings: list[BridgedFiling] = []
    if not view.record.supplemental:
        fetched = {
            str(e.data["request"]): e.at
            for e in read_events(view.run_dir)
            if e.event == "downloaded"
        }
        by_url = {r.url: fetched[rid] for rid, r in view.record.planned.items() if rid in fetched}
        documents, unreadable = primary_documents(view.record, view.scope, store)
        problems = _problems(view, unreadable)
        for company in documents:
            for filing in company.filings:
                found = problems.get(filing.filing.accession, {})
                filings.append(_bridged(company.company, filing, by_url, found, view.run_dir.name))
    return Collection(
        view.run_dir.name,
        str(view.record.header.get("mode")),
        view.state,
        refusal,
        tuple(filings),
        store,
    )


def _refusal(view: RunView) -> str | None:
    if view.record.supplemental:
        return "a supplemental run holds instances only, without their taxonomies"
    if view.record.header.get("mode") != "real":
        return "a mock run is invented data under real company numbers"
    if view.state != "completed":
        return f"the run is {view.state}, not completed"
    return None


def _problems(view: RunView, unreadable: list[str]) -> dict[str, dict[str, str]]:
    """Per filing, the planned files the run does not hold, and why."""
    found: dict[str, dict[str, str]] = defaultdict(dict)
    for rid, request in view.record.planned.items():
        if request.accession is None:
            continue
        outcome = view.record.outcomes.get(rid)
        if rid in unreadable:
            reason = "the stored bytes no longer match the journal"
        elif outcome is None:
            reason = "never requested"
        elif outcome.status != "downloaded":
            reason = f"{outcome.status}: {outcome.reason}"
        else:
            continue
        found[request.accession][str(request.filename)] = reason
    return found


def _sec_type(kind: str, filename: str) -> str:
    """The document type. The listing does not give it, so it follows from why the file was
    requested, and for a linkbase from its name. One with another name was requested because
    it may hold definitions."""
    if kind == "instance":
        return "XML" if filename.endswith("_htm.xml") else "EX-101.INS"
    if kind == "schema":
        return "EX-101.SCH"
    return _LINKBASES.get(filename.removesuffix(".xml").rpartition("_")[2], "EX-101.DEF")


def _bridged(
    company: SpikeCompany,
    documents: FilingDocuments,
    fetched: Mapping[str, str],
    problems: Mapping[str, str],
    run_id: str,
) -> BridgedFiling:
    filing = documents.filing
    held = [
        *(("instance", d) for d in (documents.instance,) if d),
        *(("schema", d) for d in documents.schemas),
        *(("linkbase", d) for d in documents.linkbases),
    ]
    unavailable = None
    if documents.instance is None or not documents.schemas:
        what = "instance" if documents.instance is None else "schema"
        why = "; ".join(f"{name}: {reason}" for name, reason in sorted(problems.items()))
        candidates = choose_instance(documents.names).candidates
        unavailable = f"no {what} was collected: " + (
            why
            or ("ambiguous: " + ", ".join(candidates) if len(candidates) > 1 else "none is listed")
        )
    files: list[PackageFile] = []
    for kind, document in () if unavailable else held:
        url = archive_url(company.cik, filing.accession, document.name)
        files.append(
            PackageFile(
                filename=document.name,
                sec_type=_sec_type(kind, document.name),
                description=f"collected by run {run_id}; type inferred, not stated by SEC",
                sha256=document.sha256,
                retrieval=PackageRetrieval.model_validate({"url": url, "fetched_at": fetched[url]}),
            )
        )
    suffixes = (".xsd", *(f"_{kind}.xml" for kind in _LINKBASES))
    listed = {name for name in documents.names if name.endswith(suffixes)}
    xbrl = not documents.names or bool(choose_instance(documents.names).candidates)
    package = FilingPackage(
        origin="sec_edgar",
        cik=company.cik,
        accession_no=filing.accession,
        form=filing.form,
        filed_at=filing.filing_date,
        accepted_at=filing.accepted_at,
        period_of_report=filing.report_date,
        primary_document=filing.primary_document,
        is_xbrl=xbrl,
        is_inline_xbrl=any(n.endswith("_htm.xml") for n in documents.names) or not documents.names,
        unavailable=unavailable,
        files=tuple(files),
    )
    return BridgedFiling(company.ticker, package, tuple(sorted(listed - {d.name for _, d in held})))


@dataclass(frozen=True)
class Assessment:
    text: str
    not_supplied: tuple[str, ...] = ()  # standard documents a person has to add to the library


def assess(collection: Collection, filing: BridgedFiling, library: TaxonomyLibrary) -> Assessment:
    """What extraction would say of the filing, without a database."""
    package = filing.package
    if package.unavailable is not None:
        return Assessment(f"unavailable: {package.unavailable}")
    data = {f.filename: collection.store.read(f.sha256) for f in package.files}
    [instance] = (f.filename for f in package.files if f.sec_type in ("XML", "EX-101.INS"))
    try:
        check_library(library, package.cik)
        read = extract_instance(
            data[instance],
            cik=package.cik,
            files={
                f.filename: data[f.filename] for f in package.files if f.sec_type in TAXONOMY_TYPES
            },
            library=library,
            annual=package.form in ANNUAL,
        )
    except ExtractionError as exc:
        return Assessment(f"refused: {exc}", _not_supplied(exc.taxonomy))
    text = f"readable: taxonomy {read.taxonomy.status}, {len(read.facts)} facts"
    if read.unread_count:
        text += f", {read.unread_count} not read (typed dimensions)"
    return Assessment(text, _not_supplied(read.taxonomy))


def _not_supplied(taxonomy: FilingTaxonomy | None) -> tuple[str, ...]:
    if taxonomy is None:
        return ()
    missing = (
        f.subject
        for f in taxonomy.findings
        if f.code in ("missing_schema", "missing_linkbase") and is_url(f.subject)
    )
    return tuple(dict.fromkeys(missing))


Written = Literal["written", "extended", "unchanged"]


def write_packages(collection: Collection, out: Path) -> dict[str, Written]:
    """Write ``<out>/<cik>/<accession>/`` for every filing; return what happened to each.

    ``filing.json`` is written last, so an interrupted package is not one yet and the next
    call finishes it.
    """
    if collection.refusal is not None:
        raise BridgeError(f"run {collection.run_id} is not packaged: {collection.refusal}")
    return {
        filing.package.accession_no: _write_package(collection.store, filing.package, out)
        for filing in collection.filings
    }


def _write_package(store: DocumentStore, package: FilingPackage, out: Path) -> Written:
    directory = out / package.cik / package.accession_no
    manifest = directory / "filing.json"
    before = None
    if manifest.exists():
        before = FilingPackage.model_validate_json(manifest.read_text("utf-8"))
        package = _union(before, package)
    directory.mkdir(parents=True, exist_ok=True)
    for item in package.files:
        path = directory / item.filename
        if path.exists():
            if hashlib.sha256(path.read_bytes()).hexdigest() != item.sha256:
                raise FilingPackageError(f"{path} does not match its sha256")
            continue
        _write(path, store.read(item.sha256))
    if package == before:
        return "unchanged"
    _write(manifest, (package.model_dump_json(indent=2, exclude_none=True) + "\n").encode())
    return "written" if before is None else "extended"


def _union(before: FilingPackage, now: FilingPackage) -> FilingPackage:
    """What both runs know of a filing. The earlier retrieval of a file is kept."""
    if not now.files:
        return before if before.files else now
    if not before.files:
        return now
    files = {f.filename: f for f in before.files}
    for item in now.files:
        if files.setdefault(item.filename, item).sha256 != item.sha256:
            raise FilingPackageError(f"{now.accession_no}: {item.filename} changed between runs")
    return before.model_copy(update={"files": tuple(files.values())})


def _write(path: Path, data: bytes) -> None:
    """Whole or not at all."""
    temporary = path.with_name(f".{path.name}.partial")
    with temporary.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)
