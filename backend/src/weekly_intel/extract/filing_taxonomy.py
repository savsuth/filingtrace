"""Does a filing's taxonomy resolve? One explicit answer per filing (spike B).

An instance that parses is not enough: what its facts mean is declared in the schemas and
definition linkbases it depends on. ``resolve_filing_taxonomy`` discovers that set from the
instance's one ``schemaRef`` (C12), using only the filing's own files and the local library
of standard taxonomies. **It never fetches anything.** The answer is one of:

- ``resolved``: every document was found and nothing below was observed;
- ``partial``: everything a fact's meaning depends on resolved. What is missing or damaged
  serves only display or arithmetic checks: label, presentation, calculation and reference
  linkbases. No value is ever taken from those (D39). Or some facts have a typed member and
  the normaliser set them aside, so nothing is read from them (D19);
- ``unresolved``: a schema or definition linkbase the facts depend on is not at hand;
- ``unsupported``: it uses something these rules do not interpret, such as a redefine, a
  typed member on a fact that was not set aside, or a prohibited dimension default;
- ``invalid``: documents contradict each other, themselves or the facts.

Only the first two may be read into facts (``USABLE``). The worst finding decides.

**What is applied, and what is not.** C7 is applied in one direction only: a context that
names a dimension's declared default is refused. How defaults interact with prohibition
and link roles (D35) stays undecided, so those cases are refused as unsupported or invalid
rather than settled here. Prohibition and priority of other arcs are reported and not
applied: no stored fact depends on them.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from weekly_intel.extract.dimension_defaults import (
    DIMENSION_DOMAIN,
    DOMAIN_MEMBER,
    HYPERCUBE_DIMENSION,
)
from weekly_intel.extract.graphs import cyclic_components
from weekly_intel.extract.instance import RawInstance
from weekly_intel.extract.linkbase import (
    XBRLDT,
    Arc,
    LinkbaseReadError,
    Relationship,
    find_cycles,
    read_linkbase_bytes,
)
from weekly_intel.extract.linkbase_needs import facts_depend_on
from weekly_intel.extract.locations import is_url
from weekly_intel.extract.normalize import NormalizationResult
from weekly_intel.extract.taxonomy_check import assess_facts
from weekly_intel.extract.taxonomy_set import TaxonomySet, build_taxonomy_set
from weekly_intel.extract.xmlsafe import XLINK

RESOLVER_VERSION = "filing-taxonomy/2"

Status = Literal["resolved", "partial", "unresolved", "unsupported", "invalid"]
Severity = Literal["note", "partial", "unresolved", "unsupported", "invalid"]
USABLE: frozenset[Status] = frozenset({"resolved", "partial"})
_ORDER: tuple[Severity, ...] = ("note", "partial", "unresolved", "unsupported", "invalid")

PARENT_CHILD = "http://www.xbrl.org/2003/arcrole/parent-child"
SUMMATION = (
    "http://www.xbrl.org/2003/arcrole/summation-item",
    "https://xbrl.org/2023/arcrole/summation-item",
)
_DIMENSION_NETWORK = frozenset({HYPERCUBE_DIMENSION, DIMENSION_DOMAIN, DOMAIN_MEMBER})

# Findings of the taxonomy set itself. ``missing_document`` is judged by what refers to it.
_SET_FINDINGS: dict[str, Severity] = {
    "document_unreadable": "invalid",
    "import_namespace_mismatch": "invalid",
    "include_namespace_mismatch": "invalid",
    "duplicate_concept": "invalid",
    "duplicate_type": "invalid",
    "duplicate_id": "invalid",
    "linkbase_ref_not_linkbase": "invalid",
    "schema_ref_not_schema": "invalid",
    "unsupported_document": "unsupported",
    "import_without_location": "unsupported",
    "chameleon_include": "unsupported",
    "redefine_unsupported": "unsupported",
    "embedded_linkbase": "note",
    "dependency_cycle": "note",
    "namespace_in_multiple_documents": "note",
    "identical_documents": "note",
}
_FACT_FINDINGS: dict[str, Severity] = {
    "context_unavailable": "invalid",
    "period_type_missing": "invalid",
    "typed_member_not_assessed": "unsupported",
    "concept_not_declared": "invalid",  # unresolved when its schema is not at hand
    "concept_ambiguous": "invalid",
    "concept_unresolved": "unresolved",
    "not_an_item": "invalid",
    "tuple_used_as_item": "unsupported",
    "abstract_concept": "invalid",
    "period_type_mismatch": "invalid",
    "numeric_mismatch": "invalid",
    "axis_not_declared": "invalid",  # as concept_not_declared
    "axis_ambiguous": "invalid",
    "axis_not_a_dimension": "invalid",
    "member_not_declared": "invalid",  # as concept_not_declared
    "member_ambiguous": "invalid",
}


@dataclass(frozen=True)
class ResolutionFinding:
    code: str
    severity: Severity
    subject: str
    detail: str
    count: int = 1

    def as_json(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "subject": self.subject,
            "detail": self.detail,
            "count": self.count,
        }


@dataclass(frozen=True)
class ResolvedDocument:
    location: str
    kind: Literal["schema", "linkbase"]
    source: Literal["filing", "library"]
    sha256: str

    def as_json(self) -> dict[str, str]:
        return dict(vars(self))


@dataclass(frozen=True)
class FilingTaxonomy:
    status: Status
    entry_point: str | None
    fingerprint: str | None  # of every discovered document; None when discovery never began
    documents: tuple[ResolvedDocument, ...]
    findings: tuple[ResolutionFinding, ...]  # worst first
    relationships: Mapping[str, int]  # arcrole to number of relationships
    defaults: Mapping[str, str]  # dimension to its one declared default member, Clark names

    @property
    def usable(self) -> bool:
        return self.status in USABLE

    @property
    def explanation(self) -> str:
        """The findings that decide the status, causes before the facts they affect, short
        enough for an error column."""
        deciding = sorted(
            (f for f in self.findings if f.severity == self.status),
            key=lambda f: f.code in _FACT_FINDINGS,
        )
        shown = [f"{f.code} {f.subject}".strip() for f in deciding[:3]]
        more = f" and {len(deciding) - 3} more" if len(deciding) > 3 else ""
        return "; ".join(shown) + more


class _LocalDocuments(Mapping[str, bytes]):
    """The filing's files and, behind them, the library. Library bytes are read only when
    a document is discovered."""

    def __init__(self, files: Mapping[str, bytes], library: Mapping[str, bytes]) -> None:
        self._files, self._library = files, library

    def __getitem__(self, location: str) -> bytes:
        return (self._files if location in self._files else self._library)[location]

    def __iter__(self) -> Iterator[str]:
        yield from self._files
        yield from (location for location in self._library if location not in self._files)

    def __len__(self) -> int:
        return sum(1 for _ in self)

    def __contains__(self, location: object) -> bool:
        return location in self._files or location in self._library


@dataclass
class _Findings:
    counts: Counter[tuple[Severity, str, str, str]] = field(
        default_factory=Counter[tuple[Severity, str, str, str]]
    )

    def add(self, severity: Severity, code: str, subject: object, detail: object = "") -> None:
        self.counts[severity, code, str(subject), str(detail)] += 1

    def ordered(self) -> tuple[ResolutionFinding, ...]:
        found = (
            ResolutionFinding(code, severity, subject, detail, count)
            for (severity, code, subject, detail), count in self.counts.items()
        )
        return tuple(
            sorted(
                found,
                key=lambda f: (-_ORDER.index(f.severity), f.code, f.subject, f.detail),
            )
        )

    @property
    def status(self) -> Status:
        worst = max((_ORDER.index(severity) for severity, *_ in self.counts), default=0)
        severity = _ORDER[worst]
        return "resolved" if severity == "note" else severity


def resolve_filing_taxonomy(
    raw: RawInstance,
    normalized: NormalizationResult,
    files: Mapping[str, bytes],
    library: Mapping[str, bytes],
) -> FilingTaxonomy:
    """Resolve the taxonomy of ``raw``. ``files`` are the filing's schemas and linkbases, by
    name; ``library`` maps absolute URLs to standard documents supplied locally."""
    found = _Findings()
    hrefs = [ref.href for ref in raw.schema_refs]
    entry = hrefs[0] if len(hrefs) == 1 else None
    if entry is None or is_url(entry) or entry not in files:
        code = "entry_point_missing" if len(hrefs) == 1 else "entry_point_count"
        found.add("unresolved", code, ", ".join(map(str, hrefs)), "one local schemaRef is needed")
        return FilingTaxonomy(found.status, entry, None, (), found.ordered(), {}, {})
    if raw.linkbase_refs:
        found.add("note", "instance_linkbase_ref_ignored", len(raw.linkbase_refs), "C12")
    taxonomy = build_taxonomy_set(_LocalDocuments(files, library), [entry])
    _documents(taxonomy, files, found)
    relationships = taxonomy.relationships()
    _relationships(taxonomy, relationships, found)
    defaults = _defaults(taxonomy, found)
    _facts(raw, normalized, taxonomy, defaults, found)
    return FilingTaxonomy(
        status=found.status,
        entry_point=entry,
        fingerprint=taxonomy.fingerprint,
        documents=tuple(
            ResolvedDocument(
                d.location, d.kind, "filing" if d.location in files else "library", d.sha256
            )
            for d in taxonomy.documents
        ),
        findings=found.ordered(),
        relationships=dict(sorted(Counter(str(r.arcrole) for r in relationships).items())),
        defaults=defaults,
    )


# --- Documents ---------------------------------------------------------------------------


def _definitional(taxonomy: TaxonomySet, linkbase: str) -> bool:
    return any(link.qname.local == "definitionLink" for link in taxonomy.linkbases[linkbase].links)


def _documents(taxonomy: TaxonomySet, files: Mapping[str, bytes], found: _Findings) -> None:
    for finding in taxonomy.findings:
        if severity := _SET_FINDINGS.get(finding.code):
            detail = f"{finding.location}: {finding.detail}" if finding.location else finding.detail
            found.add(severity, finding.code, finding.subject, detail)
    needed_refs = {  # one href may be referred to twice, with a role and without
        (location, ref.href)
        for location, schema in taxonomy.schemas.items()
        for ref in schema.linkbase_refs
        if facts_depend_on(ref.role)
    }
    for ref in taxonomy.references:
        if ref.status in ("resolved", "no_location"):
            continue
        subject, detail = ref.resolved or str(ref.raw), f"{ref.kind} in {ref.source}"
        if ref.status != "missing":  # it leaves the filing, or is no href at all
            found.add("invalid", "reference_invalid", subject, f"{detail}: {ref.status}")
        elif ref.kind == "linkbaseRef":
            needed = (ref.source, ref.raw) in needed_refs
            found.add("unresolved" if needed else "partial", "missing_linkbase", subject, detail)
        elif ref.kind in ("roleRef", "arcroleRef"):
            found.add("partial", "missing_role_definition", subject, detail)
        elif ref.kind == "locator" and not _definitional(taxonomy, ref.source):
            found.add("partial", "missing_schema", subject, detail)
        else:
            found.add("unresolved", "missing_schema", subject, detail)
    discovered = {d.location for d in taxonomy.documents}
    for name in sorted(set(files) - discovered):
        if any(f.code == "document_unreadable" and f.subject == name for f in taxonomy.findings):
            continue
        try:
            links = read_linkbase_bytes(files[name], location=name).links
        except LinkbaseReadError as exc:
            if exc.code != "not_a_linkbase":
                found.add("invalid", "document_unreadable", name, exc)
                continue
            links = ()
        needed = any(link.qname.local == "definitionLink" for link in links)
        found.add("unresolved" if needed else "note", "document_not_referenced", name)


# --- Relationships -----------------------------------------------------------------------


def _relationships(
    taxonomy: TaxonomySet, relationships: tuple[Relationship, ...], found: _Findings
) -> None:
    grouped: dict[tuple[str, ...], list[Relationship]] = defaultdict(list)
    dimensions: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    for rel in relationships:
        definitional = rel.link_qname.local == "definitionLink"
        broken: Severity = "invalid" if definitional else "partial"
        where = f"{rel.link_qname.local} {rel.link_role}"
        for problem in rel.problems:
            found.add(broken, f"arc_{problem}", rel.arcrole, where)
        if rel.source is None or rel.target is None:
            continue
        names: list[str] = []
        for endpoint in (rel.source, rel.target):
            concept = taxonomy.resolve(endpoint)
            names.append(concept.lexical() if endpoint.kind == "locator" else "(resource)")
            if concept.problem == "fragment_unsupported":
                severity: Severity = "unsupported" if definitional else "partial"
                found.add(severity, "locator_unsupported", concept.href, where)
            elif concept.problem not in (None, "resource", "schema_not_supplied"):
                found.add(broken, "locator_unresolved", concept.href, f"{where}: {concept.problem}")
        if rel.target.kind == "resource":  # a label or a reference
            continue
        source, target = names
        role = rel.link_role or ""
        grouped[str(rel.arcrole), role, source, target].append(rel)
        if rel.arcrole in _DIMENSION_NETWORK and rel.arc.use != "prohibited":
            next_role = rel.arc.attribute("targetRole", XBRLDT) or role
            dimensions[role, source].add((next_role, target))
        if rel.arcrole in SUMMATION and _weight(rel.arc) is None:
            found.add("partial", "calculation_weight_invalid", source, f"weight {rel.arc.weight!r}")
    for (arcrole, role, source, target), group in sorted(grouped.items()):
        _competing(arcrole, role, f"{source} -> {target}", group, found)
    for arcrole in (PARENT_CHILD, *SUMMATION):
        active = [r for r in relationships if r.arc.use != "prohibited"]
        for role, members in find_cycles(active, arcrole, taxonomy.schemas):
            found.add("partial", "relationship_cycle", " -> ".join(members), f"{arcrole} {role}")
    for component in cyclic_components(dimensions):
        members = " -> ".join(name for _, name in component)
        found.add("invalid", "relationship_cycle", members, "dimensional relationships")


def _weight(arc: Arc) -> Decimal | None:
    """The arc's weight, or None if it has no usable one (XBRL 2.1 5.2.5.2.1: never 0)."""
    try:
        weight = Decimal((arc.weight or "").strip())
    except InvalidOperation:
        return None
    return weight if weight.is_finite() and weight else None


def _stated(arc: Arc) -> tuple[tuple[str, str], ...]:
    """What the arc says about its ends. The xlink labels only name them, and ``order`` only
    sorts siblings."""
    own = (a for a in arc.attributes if a.qname.namespace != XLINK and a.qname.local != "order")
    return tuple(sorted((a.qname.clark, a.value) for a in own))


def _competing(
    arcrole: str, role: str, subject: str, group: list[Relationship], found: _Findings
) -> None:
    """Arcs that say something about the same pair in the same role. None is applied."""
    detail = f"{arcrole} {role}"
    if any(r.arc.use == "prohibited" for r in group):
        found.add("note", "prohibited_relationship", subject, detail)
    active = [r.arc for r in group if r.arc.use != "prohibited"]
    if len(active) < 2:
        return
    if arcrole in SUMMATION and len({_weight(a) for a in active}) > 1:
        found.add("partial", "conflicting_relationships", subject, detail)
    elif len({_stated(arc) for arc in active}) > 1:
        found.add("note", "competing_relationships", subject, detail)
    else:
        found.add("note", "duplicate_relationships", subject, detail)


# --- Dimension defaults ------------------------------------------------------------------


def _defaults(taxonomy: TaxonomySet, found: _Findings) -> dict[str, str]:
    """Every dimension's one declared default. Cases D35 would have to settle are refused."""
    report = taxonomy.dimension_default_report()
    for item in report.observations:
        if item.code == "prohibited_arc":
            found.add("unsupported", "dimension_default_prohibited", item.dimension, item.detail)
        elif item.code == "conflicting_members":
            found.add("invalid", "dimension_default_conflict", item.dimension, item.detail)
        elif item.code in ("multiple_roles", "duplicate_arcs"):
            found.add("note", "dimension_default_repeated", item.dimension, item.detail)
        # Unresolved ends were already reported, as locators or missing schemas.
    defaults: dict[str, str] = {}
    for arc in report.evidence:
        dimension, member = arc.dimension.qname, arc.member.qname
        if dimension is None or member is None:
            continue
        declared = taxonomy.resolve_concept(dimension.namespace or "", dimension.local)
        if declared.status == "resolved" and declared.typed_domain is not None:
            found.add("invalid", "dimension_default_on_typed_axis", dimension.clark, member.clark)
        elif declared.status == "resolved" and not declared.is_dimension:
            found.add("invalid", "dimension_default_not_on_axis", dimension.clark, member.clark)
        defaults[dimension.clark] = member.clark
    return defaults


# --- Facts -------------------------------------------------------------------------------


def _facts(
    raw: RawInstance,
    normalized: NormalizationResult,
    taxonomy: TaxonomySet,
    defaults: Mapping[str, str],
    found: _Findings,
) -> None:
    supplied = {schema.target_namespace for schema in taxonomy.schemas.values()}
    facts = {candidate.fact.order: candidate for candidate in normalized.facts}
    for evidence in assess_facts(normalized, raw, taxonomy).facts:
        concept = evidence.concept
        for item in evidence.observations:
            severity = _FACT_FINDINGS[item.code]
            if item.code.endswith("_not_declared"):
                namespace = item.detail[1:].partition("}")[0]
                severity = "invalid" if namespace in supplied else "unresolved"
            subject = concept.qname.clark
            detail = "" if item.detail == subject else item.detail
            if item.code.startswith(("axis", "member")):
                subject, detail = item.detail, ""
            if (
                item.code == "typed_member_not_assessed"
                and facts[evidence.fact_order].disposition == "rejected"
            ):
                severity, detail = "partial", f"not read: typed dimension {item.detail}"
            found.add(severity, item.code, subject, detail)
        numeric = facts[evidence.fact_order].fact.unit_ref is not None
        # A union or list type is never numeric; anything else must reach a built-in type.
        known = {"builtin"} if numeric else {"builtin", "union", "list"}
        if concept.status == "resolved" and concept.type_terminal not in known:
            found.add("unresolved", "type_not_verified", concept.qname.clark, concept.type_terminal)
    used = {f.fact.context_ref for f in facts.values()}
    for context in raw.contexts:
        if context.id not in used:
            continue
        for explicit in context.explicit_members:
            axis, member = explicit.dimension.qname, explicit.member.qname
            if axis is None or member is None:
                continue
            declared = taxonomy.resolve_concept(axis.namespace or "", axis.local)
            if declared.status == "resolved" and declared.typed_domain is not None:
                found.add("invalid", "explicit_member_on_typed_axis", axis.clark, member.clark)
            if defaults.get(axis.clark) == member.clark:
                found.add("invalid", "default_member_in_context", axis.clark, member.clark)
            elif axis.clark not in defaults:
                found.add("note", "dimension_without_default", axis.clark)
