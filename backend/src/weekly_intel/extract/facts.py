"""One XBRL instance to storable facts, or a refusal (ADR 0001, 4.4 and 5).

The normaliser reports findings; this module decides what may be stored. It enforces every
fail-closed rule the normaliser knows, including the provisional ones: that only ever refuses
more, and approves nothing. An instance is stored only if every fact in it was read
(``complete``) or the unread ones are recorded rejections (``incomplete``). Checks that wait
for the spikes are returned in ``pending_checks`` and stored with the extraction.

A fact with a typed member (D19) has no key: without that member the key would be another
amount's, often the company's total. So it is no ``RejectedFact``. It is counted in
``unread_count``, stated in ``pending_checks``, and listed in the taxonomy's findings.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from weekly_intel.extract.calendar import Cover
from weekly_intel.extract.filing_taxonomy import FilingTaxonomy, resolve_filing_taxonomy
from weekly_intel.extract.instance import RawInstance, read_instance_bytes
from weekly_intel.extract.normalize import (
    GOVERNING_DECISIONS,
    CandidateFact,
    Expanded,
    FactKey,
    NormalizationConfig,
    NormalizationResult,
    normalize,
)
from weekly_intel.extract.schema import read_schema_bytes
from weekly_intel.extract.taxonomies import Taxonomy, UnknownNamespaceError, resolve_namespace
from weekly_intel.extract.xmlsafe import XmlReadError

EXTRACTOR_VERSION = "xbrl-instance/3"

# "D7 and D9 namespace registry not applied" is the normaliser's own statement; here the
# provisional registry is applied, so the pending part is its confirmation.
# Likewise for the taxonomy checks, which ``filing_taxonomy`` performs.
_PENDING = {
    "D7 and D9": "D7 and D9 namespace registry provisional: needs spike A namespace evidence",
    "C7": "C7 applied one way only: a named default is refused; D35 on link roles and "
    "prohibition is undecided (spike B, real definition linkbases)",
    "Item types": "D2 item types and period types checked against the declared taxonomy; the "
    "extractor split is undecided (spike B, real filings)",
}
_QUARTERS = {"Q1": 1, "Q2": 2, "Q3": 3}


class ExtractionError(ValueError):
    """The filing cannot be read safely. ``code`` is stable; no fact is stored.

    ``taxonomy`` says how far the filing's taxonomy resolved, when that was established."""

    def __init__(self, code: str, detail: str, taxonomy: FilingTaxonomy | None = None) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.taxonomy = taxonomy


@dataclass(frozen=True, order=True)
class ConceptRef:
    taxonomy: str
    local_name: str
    extension: bool

    def __str__(self) -> str:
        return f"{self.taxonomy}:{self.local_name}"


@dataclass(frozen=True)
class ClaimKey:
    concept: ConceptRef
    start: date | None
    end: date
    dimensions: tuple[tuple[ConceptRef, ConceptRef], ...]
    unit: str


@dataclass(frozen=True)
class ReadFact:
    key: ClaimKey
    value_lexical: str
    value: Decimal
    decimals_lexical: str
    decimals: int | None
    context_ref: str


@dataclass(frozen=True)
class RejectedFact:
    key: ClaimKey
    context_ref: str
    reason: str


@dataclass(frozen=True)
class ExtractedInstance:
    cover: Cover
    facts: tuple[ReadFact, ...]
    rejections: tuple[RejectedFact, ...]
    unread_count: int  # facts with a typed member
    namespaces: Mapping[str, Taxonomy]
    nil_count: int
    duplicate_count: int
    non_numeric_count: int
    pending_checks: tuple[str, ...]
    taxonomy: FilingTaxonomy


def extract_instance(
    instance: bytes,
    *,
    cik: str,
    files: Mapping[str, bytes],
    library: Mapping[str, bytes],
    annual: bool,
) -> ExtractedInstance:
    """Read ``instance``. ``files`` are the filing's schemas and linkbases, by name;
    ``library`` holds the standard taxonomies, by URL. Facts come back only if the taxonomy
    they are declared in resolved (``filing_taxonomy``)."""
    try:
        raw = read_instance_bytes(instance)
    except XmlReadError as exc:
        raise ExtractionError("instance_unreadable", str(exc)) from exc
    result = normalize(raw, NormalizationConfig(company_cik=cik, approved=GOVERNING_DECISIONS))
    if result.failure is not None:
        raise ExtractionError(result.failure.code, result.failure.detail or result.failure.source)
    if result.outcome not in ("complete", "incomplete"):
        labels = sorted(
            {f.label for f in result.document_findings}
            | {f.label for c in result.facts if c.disposition == "unresolved" for f in c.findings}
        )
        raise ExtractionError("unresolved_facts", ", ".join(labels))
    taxonomy = resolve_filing_taxonomy(raw, result, files, library)
    try:
        extracted = _extracted(raw, result, taxonomy, cik=cik, files=files, annual=annual)
    except ExtractionError as exc:
        exc.taxonomy = taxonomy
        raise
    if not taxonomy.usable:
        raise ExtractionError(f"taxonomy_{taxonomy.status}", taxonomy.explanation, taxonomy)
    return extracted


def _extracted(
    raw: RawInstance,
    result: NormalizationResult,
    taxonomy: FilingTaxonomy,
    *,
    cik: str,
    files: Mapping[str, bytes],
    annual: bool,
) -> ExtractedInstance:
    names = _Names(cik, _extension_namespace(raw.schema_refs[0].href, files))
    dropped = {
        order
        for group in result.groups
        for order in group.members
        if group.preferred is not None and order != group.preferred
    }
    stored = [
        c
        for c in result.facts
        if c.disposition == "accepted" and c.numeric and c.fact.order not in dropped
    ]
    rejected: dict[ClaimKey, RejectedFact] = {}
    by_order = {c.fact.order: c for c in result.facts}
    unread = 0
    for rejection in result.rejections:
        if rejection.reason == "typed_member_unsupported":
            unread += 1
            continue
        if rejection.key is None:
            raise ExtractionError(rejection.reason, "a rejected fact without a usable key")
        claim = names.claim(rejection.key)
        context = str(by_order[rejection.fact_order].fact.context_ref)
        rejected.setdefault(claim, RejectedFact(claim, context, rejection.reason))
    facts = tuple(names.fact(c) for c in stored)
    return ExtractedInstance(
        cover=_cover(result.facts, names, annual=annual),
        facts=facts,
        rejections=tuple(rejected.values()),
        unread_count=unread,
        namespaces=names.used,
        nil_count=result.count("nil"),
        duplicate_count=len(dropped),
        non_numeric_count=sum(
            1 for c in result.facts if c.disposition == "accepted" and not c.numeric
        ),
        pending_checks=(
            *(_pending(check) for check in result.pending_checks),
            *([_unread(unread)] if unread else []),
        ),
        taxonomy=taxonomy,
    )


def _pending(check: str) -> str:
    return next((now for prefix, now in _PENDING.items() if check.startswith(prefix)), check)


def _unread(count: int) -> str:
    facts = "1 fact was" if count == 1 else f"{count} facts were"
    return f"D19 typed dimensions are not supported: {facts} not read"


def _extension_namespace(href: str | None, files: Mapping[str, bytes]) -> str:
    """The target namespace of the one schema the instance names (C12)."""
    if href is None or href not in files:
        raise ExtractionError("dts_unsupported", f"schema {href!r} is not stored with the filing")
    try:
        target = read_schema_bytes(files[href]).target_namespace
    except XmlReadError as exc:
        raise ExtractionError("dts_unsupported", str(exc)) from exc
    if not target:
        raise ExtractionError("dts_unsupported", f"schema {href!r} has no target namespace")
    return target


class _Names:
    """Expanded names to taxonomy ids, remembering every namespace used."""

    def __init__(self, cik: str, extension_namespace: str) -> None:
        self._cik = cik
        self._extension = extension_namespace
        self.used: dict[str, Taxonomy] = {}

    def concept(self, name: Expanded) -> ConceptRef:
        namespace, local = name
        if namespace not in self.used:
            try:
                self.used[namespace] = resolve_namespace(
                    namespace, cik=self._cik, extension_namespace=self._extension
                )
            except UnknownNamespaceError as exc:
                raise ExtractionError("unknown_namespace", str(exc)) from exc
        taxonomy = self.used[namespace]
        return ConceptRef(taxonomy.id, local, taxonomy.extension)

    def unit(self, unit: tuple[tuple[Expanded, ...], tuple[Expanded, ...]]) -> str:
        sides = ["*".join(sorted(str(self.concept(m)) for m in side)) for side in unit]
        return "/".join(side for side in sides if side)

    def claim(self, key: FactKey) -> ClaimKey:
        if key.unit is None:
            raise ExtractionError("invalid_fact", f"{key.concept[1]} has no unit")
        _, start, end = key.period
        return ClaimKey(
            concept=self.concept(key.concept),
            start=date.fromisoformat(start) if start else None,
            end=date.fromisoformat(end),
            dimensions=tuple(
                sorted((self.concept(axis), self.concept(m)) for axis, m in key.dimensions)
            ),
            unit=self.unit(key.unit),
        )

    def fact(self, candidate: CandidateFact) -> ReadFact:
        fact, key, accuracy = candidate.fact, candidate.key, candidate.accuracy
        if key is None or accuracy is None or fact.text is None or fact.decimals is None:
            raise ExtractionError("invalid_fact", f"{fact.qname.local} has no key or accuracy")
        return ReadFact(
            key=self.claim(key),
            value_lexical=fact.text.strip(" \t\r\n"),
            value=accuracy.value,
            decimals_lexical=fact.decimals.strip(" \t\r\n"),
            decimals=accuracy.decimals,
            context_ref=str(fact.context_ref),
        )


def _cover(facts: tuple[CandidateFact, ...], names: _Names, *, annual: bool) -> Cover:
    """The fiscal labels and dates the filing states about itself (dei)."""
    labels: dict[str, tuple[str, FactKey]] = {}
    durations: set[tuple[date, date]] = set()
    for candidate in facts:
        key = candidate.key
        if key is None or key.dimensions or candidate.disposition != "accepted":
            continue
        kind, start, end = key.period
        if kind == "duration" and start is not None:
            durations.add((date.fromisoformat(start), date.fromisoformat(end)))
        concept = names.concept(key.concept)
        if concept.taxonomy == "dei" and candidate.fact.text is not None:
            labels[concept.local_name] = (candidate.fact.text.strip(), key)
    try:
        year = int(labels["DocumentFiscalYearFocus"][0])
        period, key = labels["DocumentFiscalPeriodFocus"]
    except (KeyError, ValueError) as exc:
        raise ExtractionError("cover_incomplete", f"dei fiscal labels: {exc}") from exc
    quarter = None if annual else _QUARTERS.get(period)
    if (annual and period != "FY") or (not annual and quarter is None):
        raise ExtractionError("cover_incomplete", f"fiscal period focus {period!r}")
    if key.period[1] is None:
        raise ExtractionError("cover_incomplete", "the cover context is not a duration")
    return Cover(
        fiscal_year=year,
        quarter=quarter,
        start=date.fromisoformat(key.period[1]),
        end=date.fromisoformat(key.period[2]),
        durations=tuple(sorted(durations)),
    )
