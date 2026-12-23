"""Local-only XBRL taxonomy set: discovery, concept and type resolution, linkbase wiring.

``build_taxonomy_set(documents, entry_points)`` takes an explicit mapping from document
location (a path or URL string) to bytes. Starting from the entry points, it follows what
XBRL 2.1 3.2 discovery follows:
- schema imports, includes and redefines;
- schema ``linkbaseRef``s, and linkbases embedded in a schema's ``xs:appinfo``;
- ``roleRef`` and ``arcroleRef`` hrefs in linkbases;
- locator hrefs.

Each reference is resolved against its source's location as a string
(``extract.locations``) and looked up in the mapping by exact match. **Nothing is
fetched, cached or substituted.** A reference to a document that was not supplied, or
that leaves the root of the set, is a ``missing_document`` finding. An import without a
location is never resolved by namespace. Two locations are two documents, even with the
same bytes (``identical_documents`` records that) or differing only in ``http``/``https``.

Each document is read with the existing secure readers (``schema``, ``linkbase``), with
their size, depth and element limits.

**Resolution follows only the supplied declarations.**
- A substitution-group chain ends at ``xbrli:item`` or ``xbrli:tuple``. Those are the
  XBRL 2.1 5.1 definitions of an item and a tuple, recorded as ``spec_anchor`` steps.
  Any other head must be declared in a supplied schema, or the classification is
  ``unresolved``. Element names are never interpreted.
- A type chain follows named types through their derivation bases until a built-in XML
  Schema type. A type in an unsupplied namespace ends as ``unsupplied``; a type missing
  from a supplied namespace ends as ``not_found``.
- Every step keeps the document it came from, so a classification can be traced.

**Not decided here** (``checks``):
- item-type validation (D2): which types are numeric or monetary;
- namespace registry semantics (D7, D9);
- dimension-default semantics (C7, D35). The investigation stays ``unresolved``.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from types import MappingProxyType
from typing import Literal
from urllib.parse import quote

from weekly_intel.extract.dimension_defaults import (
    TAXONOMY_CHECKS,
    DimensionDefaultReport,
    TaxonomyCheck,
    investigate_dimension_defaults,
)
from weekly_intel.extract.graphs import cyclic_components
from weekly_intel.extract.linkbase import (
    LINK,
    ConceptRef,
    Endpoint,
    LinkbaseReadError,
    RawLinkbase,
    Relationship,
    embedded_linkbase,
    read_linkbase_bytes,
    relationships,
    resolve_endpoint,
)
from weekly_intel.extract.locations import check_location, resolve_href
from weekly_intel.extract.schema import (
    XBRLDT,
    XBRLI,
    XS,
    ElementDeclaration,
    RawSchema,
    SchemaReadError,
    TypeDefinition,
    read_schema_bytes,
    type_derivation,
)
from weekly_intel.extract.xmlsafe import XLINK, QName, ReadLimits

ReferenceKind = Literal[
    "import", "include", "redefine", "linkbaseRef", "roleRef", "arcroleRef", "locator"
]
Expanded = tuple[str, str]  # (namespace, local); "" for no namespace
TypeTerminal = Literal[
    "builtin", "unsupplied", "not_found", "ambiguous", "cycle", "unbound", "no_base",
    "list", "union", "none",
]  # fmt: skip

BLOCKING = frozenset(
    {
        "missing_document",
        "document_unreadable",
        "unsupported_document",
        "import_without_location",
        "import_namespace_mismatch",
        "include_namespace_mismatch",
        "chameleon_include",
        "redefine_unsupported",
        "duplicate_concept",
        "duplicate_type",
        "duplicate_id",
        "linkbase_ref_not_linkbase",
        "schema_ref_not_schema",
    }
)


@dataclass(frozen=True)
class TaxonomyDocument:
    location: str
    kind: Literal["schema", "linkbase"]
    sha256: str
    byte_size: int
    target_namespace: str | None


@dataclass(frozen=True)
class Reference:
    source: str
    kind: ReferenceKind
    raw: str | None  # as written; None for an import without schemaLocation
    resolved: str | None  # the document location, or None if it cannot be resolved
    namespace: str | None  # the import's namespace attribute
    status: Literal["resolved", "missing", "no_location", "outside_root", "invalid_href"]


@dataclass(frozen=True)
class TaxonomyFinding:
    code: str
    location: str | None  # the document where the problem was found
    subject: str  # what it is about: a location, a namespace or a Clark name
    detail: str
    blocking: bool


@dataclass(frozen=True)
class ChainStep:
    qname: QName | None
    lexical: str
    location: str | None  # the declaring document; None for anchors and unresolved steps
    status: Literal[
        "declared", "spec_anchor", "builtin", "anonymous", "unsupplied", "not_found",
        "ambiguous", "unbound", "invalid", "cycle",
    ]  # fmt: skip


@dataclass(frozen=True)
class TypedDomain:
    ref: str
    document: str | None
    fragment: str | None
    qname: QName | None
    problem: str | None  # as ConceptRef.problem


@dataclass(frozen=True)
class Declaration:
    location: str
    declaration: ElementDeclaration


@dataclass(frozen=True)
class ConceptResolution:
    qname: QName
    status: Literal["resolved", "ambiguous", "not_found"]
    declarations: tuple[Declaration, ...]
    location: str | None
    classification: Literal["item", "tuple", "not_a_concept", "unresolved"]
    substitution_chain: tuple[ChainStep, ...]
    type_chain: tuple[ChainStep, ...]
    type_terminal: TypeTerminal
    abstract: str | None
    nillable: str | None
    period_type: str | None
    balance: str | None
    typed_domain: TypedDomain | None
    declared_in_entry_point: bool

    @property
    def is_dimension(self) -> bool:
        """In the ``xbrldt:dimensionItem`` substitution group."""
        return any(
            s.qname is not None and (s.qname.namespace, s.qname.local) == (XBRLDT, "dimensionItem")
            for s in self.substitution_chain
        )


def documents_from_directory(directory: Path) -> dict[str, bytes]:
    """Every .xsd and .xml file under ``directory``, keyed by its POSIX relative path.

    Path segments are percent-encoded, as they would be written in an href.
    """
    return {
        quote(path.relative_to(directory).as_posix(), safe="/"): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file() and path.suffix in (".xsd", ".xml")
    }


@dataclass(frozen=True)
class TaxonomySet:
    entry_points: tuple[str, ...]
    documents: tuple[TaxonomyDocument, ...]
    references: tuple[Reference, ...]
    findings: tuple[TaxonomyFinding, ...]
    schemas: Mapping[str, RawSchema]
    linkbases: Mapping[str, RawLinkbase]
    checks: tuple[TaxonomyCheck, ...]

    @property
    def complete(self) -> bool:
        """No blocking finding. This says nothing about semantic checks (``checks``)."""
        return not any(f.blocking for f in self.findings)

    @cached_property
    def fingerprint(self) -> str:
        """A hash over the entry points and every document's location and content."""
        hasher = hashlib.sha256()
        for part in (*self.entry_points, *(f"{d.location}\0{d.sha256}" for d in self.documents)):
            hasher.update(part.encode() + b"\n")
        return hasher.hexdigest()

    def qname(self, namespace: str, local: str) -> QName:
        """The QName the schema reader builds for a declaration (no prefix)."""
        return QName(None, local, namespace)

    # ---- indexes, built once per set (cached; not part of equality) ----

    @cached_property
    def _elements(self) -> dict[Expanded, list[Declaration]]:
        return element_index(self.schemas)

    @cached_property
    def _types(self) -> dict[Expanded, list[tuple[str, TypeDefinition]]]:
        return type_index(self.schemas)

    @cached_property
    def _namespaces(self) -> frozenset[str]:
        return frozenset(s.target_namespace for s in self.schemas.values() if s.target_namespace)

    @cached_property
    def _entry_locations(self) -> frozenset[str]:
        """Entry-point schemas and the schemas they include (same namespace)."""
        found = {e for e in self.entry_points if e in self.schemas}
        changed = True
        while changed:
            changed = False
            for ref in self.references:
                target = ref.resolved
                if (
                    ref.kind == "include"
                    and ref.source in found
                    and target is not None
                    and target in self.schemas
                    and target not in found
                ):
                    found.add(target)
                    changed = True
        return frozenset(found)

    # ---- concepts ----

    def concepts(self) -> tuple[ConceptResolution, ...]:
        """Every declared expanded name, once, sorted by Clark name."""
        keys = sorted(self._elements, key=lambda k: f"{{{k[0]}}}{k[1]}")
        return tuple(self.resolve_concept(namespace, local) for namespace, local in keys)

    def resolve_concept(self, namespace: str, local: str) -> ConceptResolution:
        qname = self.qname(namespace, local)
        found = tuple(self._elements.get((namespace, local), []))
        if len(found) != 1:
            return ConceptResolution(
                qname, "not_found" if not found else "ambiguous", found, None, "unresolved",
                (), (), "none", None, None, None, None, None, False,
            )  # fmt: skip
        (only,) = found
        declaration = only.declaration
        classification, chain = self._substitution(declaration)
        type_chain, terminal = self._type_chain(declaration)
        return ConceptResolution(
            qname=qname,
            status="resolved",
            declarations=found,
            location=only.location,
            classification=classification,
            substitution_chain=chain,
            type_chain=type_chain,
            type_terminal=terminal,
            abstract=declaration.abstract,
            nillable=declaration.nillable,
            period_type=declaration.period_type,
            balance=declaration.balance,
            typed_domain=self._typed_domain(only.location, declaration),
            declared_in_entry_point=only.location in self._entry_locations,
        )

    def _unfound(self, qname: QName, lexical: str) -> ChainStep:
        supplied = (qname.namespace or "") in self._namespaces
        return ChainStep(qname, lexical, None, "not_found" if supplied else "unsupplied")

    def _substitution(
        self, declaration: ElementDeclaration
    ) -> tuple[Literal["item", "tuple", "not_a_concept", "unresolved"], tuple[ChainStep, ...]]:
        steps: list[ChainStep] = []
        start = declaration.qname
        seen: set[Expanded] = set()
        if start is not None:
            seen.add((start.namespace or "", start.local))
        current = declaration
        while True:
            head = current.substitution_group
            if head is None:
                return "not_a_concept", tuple(steps)
            if head.qname is None:
                status = "unbound" if head.error == "unbound_prefix" else "invalid"
                steps.append(ChainStep(None, head.lexical, None, status))
                return "unresolved", tuple(steps)
            key = (head.qname.namespace or "", head.qname.local)
            if key in ((XBRLI, "item"), (XBRLI, "tuple")):
                steps.append(ChainStep(head.qname, head.lexical, None, "spec_anchor"))
                return ("item" if key[1] == "item" else "tuple"), tuple(steps)
            if key in seen:
                steps.append(ChainStep(head.qname, head.lexical, None, "cycle"))
                return "unresolved", tuple(steps)
            heads = self._elements.get(key, [])
            if not heads:
                steps.append(self._unfound(head.qname, head.lexical))
                return "unresolved", tuple(steps)
            if len(heads) > 1:
                steps.append(ChainStep(head.qname, head.lexical, None, "ambiguous"))
                return "unresolved", tuple(steps)
            steps.append(ChainStep(head.qname, head.lexical, heads[0].location, "declared"))
            seen.add(key)
            current = heads[0].declaration

    def _type_chain(
        self, declaration: ElementDeclaration
    ) -> tuple[
        tuple[ChainStep, ...],
        TypeTerminal,
    ]:
        steps: list[ChainStep] = []
        current = declaration.type
        if current is None:
            inline = next(
                (
                    c for c in declaration.element.elements
                    if c.qname.namespace == XS and c.qname.local in ("complexType", "simpleType")
                ),
                None,
            )  # fmt: skip
            if inline is None:
                return (), "none"
            steps.append(ChainStep(None, f"anonymous {inline.qname.local}", None, "anonymous"))
            derivation, current = type_derivation(inline)
            if derivation == "list" or derivation == "union":
                return tuple(steps), derivation
            if current is None:
                return tuple(steps), "no_base"
        seen: set[Expanded] = set()
        while True:
            if current.qname is None:
                status = "unbound" if current.error == "unbound_prefix" else "invalid"
                steps.append(ChainStep(None, current.lexical, None, status))
                return tuple(steps), "unbound"
            key = (current.qname.namespace or "", current.qname.local)
            if key[0] == XS:
                steps.append(ChainStep(current.qname, current.lexical, None, "builtin"))
                return tuple(steps), "builtin"
            if key in seen:
                steps.append(ChainStep(current.qname, current.lexical, None, "cycle"))
                return tuple(steps), "cycle"
            seen.add(key)
            defined = self._types.get(key, [])
            if not defined:
                step = self._unfound(current.qname, current.lexical)
                steps.append(step)
                return tuple(steps), "not_found" if step.status == "not_found" else "unsupplied"
            if len(defined) > 1:
                steps.append(ChainStep(current.qname, current.lexical, None, "ambiguous"))
                return tuple(steps), "ambiguous"
            location, definition = defined[0]
            steps.append(ChainStep(current.qname, current.lexical, location, "declared"))
            if definition.derivation == "list" or definition.derivation == "union":
                return tuple(steps), definition.derivation
            if definition.base is None:
                return tuple(steps), "no_base"
            current = definition.base

    def _typed_domain(self, location: str, declaration: ElementDeclaration) -> TypedDomain | None:
        ref = declaration.typed_domain_ref
        if ref is None:
            return None
        target = resolve_href(location, ref)
        endpoint = Endpoint(
            "locator", 0, None, ref, target.document, target.fragment, target.problem
        )
        found = resolve_endpoint(endpoint, self.schemas)
        return TypedDomain(ref, found.document, found.fragment, found.qname, found.problem)

    # ---- linkbases ----

    def linkbase_origins(self, location: str) -> tuple[str, ...]:
        """The schemas whose linkbaseRef points at this linkbase."""
        return tuple(
            sorted(
                {
                    r.source
                    for r in self.references
                    if r.kind == "linkbaseRef" and r.resolved == location
                }
            )
        )

    def relationships(self) -> tuple[Relationship, ...]:
        """Every relationship of every linkbase in the set, by linkbase location."""
        found: list[Relationship] = []
        for location in sorted(self.linkbases):
            found.extend(relationships(self.linkbases[location]))
        return tuple(found)

    def resolve(self, endpoint: Endpoint) -> ConceptRef:
        """A locator resolved through this set's schemas only."""
        return resolve_endpoint(endpoint, self.schemas)

    def dimension_default_report(self) -> DimensionDefaultReport:
        """Evidence only: the report stays ``unresolved`` (C7, D35)."""
        return investigate_dimension_defaults(
            [self.linkbases[k] for k in sorted(self.linkbases)], self.schemas
        )


def _finding(code: str, location: str | None, subject: str, detail: str = "") -> TaxonomyFinding:
    return TaxonomyFinding(code, location, subject, detail, code in BLOCKING)


def element_index(schemas: Mapping[str, RawSchema]) -> dict[Expanded, list[Declaration]]:
    """Global element declarations by expanded name, in document-location order."""
    index: dict[Expanded, list[Declaration]] = defaultdict(list)
    for location in sorted(schemas):
        for declaration in schemas[location].elements:
            if declaration.qname is not None and declaration.qname.namespace is not None:
                key = (declaration.qname.namespace, declaration.qname.local)
                index[key].append(Declaration(location, declaration))
    return index


def type_index(
    schemas: Mapping[str, RawSchema],
) -> dict[Expanded, list[tuple[str, TypeDefinition]]]:
    """Named type definitions by expanded name, in document-location order."""
    index: dict[Expanded, list[tuple[str, TypeDefinition]]] = defaultdict(list)
    for location in sorted(schemas):
        for definition in schemas[location].types:
            if definition.qname is not None and definition.qname.namespace is not None:
                key = (definition.qname.namespace, definition.qname.local)
                index[key].append((location, definition))
    return index


def _read(
    location: str, data: bytes, limits: ReadLimits
) -> RawSchema | RawLinkbase | TaxonomyFinding:
    """Read a document as a schema, else as a linkbase, else say why it is neither."""
    try:
        return read_schema_bytes(data, limits)
    except SchemaReadError as error:
        if error.code != "not_a_schema":
            return _finding("document_unreadable", None, location, str(error))
    try:
        return read_linkbase_bytes(data, location=location, limits=limits)
    except LinkbaseReadError as error:
        if error.code != "not_a_linkbase":
            return _finding("document_unreadable", None, location, str(error))
        detail = "neither a schema nor a linkbase"
        return _finding("unsupported_document", None, location, detail)


def _outgoing(location: str, document: RawSchema | RawLinkbase) -> list[Reference]:
    refs: list[Reference] = []
    base = document.location if isinstance(document, RawLinkbase) else location

    def add(kind: ReferenceKind, raw: str | None, namespace: str | None = None) -> None:
        if raw is None:
            refs.append(Reference(location, kind, None, None, namespace, "no_location"))
            return
        target = resolve_href(base, raw)
        status = target.problem or "missing"
        refs.append(Reference(location, kind, raw, target.document, namespace, status))

    if isinstance(document, RawSchema):
        for item in document.imports:
            add(item.kind, item.location, item.namespace)
        for ref in document.linkbase_refs:
            add("linkbaseRef", ref.href)
    else:
        for role_ref in document.role_refs:
            add("roleRef", role_ref.attribute("href", XLINK))
        for arcrole_ref in document.arcrole_refs:
            add("arcroleRef", arcrole_ref.attribute("href", XLINK))
        seen: set[str] = set()
        for link in document.links:
            for locator in link.locators:
                if locator.href is None:
                    continue  # resolve_endpoint reports it as no_href
                key = resolve_href(base, locator.href).document or locator.href
                if key not in seen:  # one discovery reference per target document
                    seen.add(key)
                    add("locator", locator.href)
    return refs


def _document_findings(location: str, document: RawSchema | RawLinkbase) -> list[TaxonomyFinding]:
    if not isinstance(document, RawSchema):
        return []
    found = [
        _finding("duplicate_id", location, value, ", ".join(owners))
        for value, owners in document.id_owners.items()
        if len(owners) > 1
    ]
    if count := len(_embedded(location, document)):
        found.append(_finding("embedded_linkbase", location, str(count)))
    return found


def _embedded(location: str, schema: RawSchema) -> dict[str, RawLinkbase]:
    """The linkbases inside a schema's ``xs:appinfo``, keyed ``<schema>#linkbase-<n>``."""
    elements = [e for e in schema.appinfo_other if e.qname.clark == f"{{{LINK}}}linkbase"]
    return {
        f"{location}#linkbase-{number}": embedded_linkbase(
            element, location=location, sha256=schema.sha256, size=schema.byte_size
        )
        for number, element in enumerate(elements, start=1)
    }


def build_taxonomy_set(
    documents: Mapping[str, bytes],
    entry_points: Sequence[str],
    limits: ReadLimits | None = None,
) -> TaxonomySet:
    """Assemble a taxonomy set from explicitly supplied local documents only."""
    limits = limits or ReadLimits()
    for location in (*documents, *entry_points):
        check_location(location)
    findings: list[TaxonomyFinding] = []
    parsed: dict[str, RawSchema | RawLinkbase] = {}
    embedded: dict[str, RawLinkbase] = {}
    references: list[Reference] = []
    queue = deque(sorted(set(entry_points)))
    visited: set[str] = set()
    while queue:
        location = queue.popleft()
        if location in visited:
            continue
        visited.add(location)
        if location not in documents:
            if location in entry_points:
                findings.append(_finding("missing_document", None, location, "entry point"))
            continue
        document = _read(location, documents[location], limits)
        if isinstance(document, TaxonomyFinding):
            findings.append(document)
            continue
        parsed[location] = document
        findings.extend(_document_findings(location, document))
        outgoing = _outgoing(location, document)
        if isinstance(document, RawSchema):
            for key, inner in _embedded(location, document).items():
                embedded[key] = inner
                outgoing += _outgoing(key, inner)
        for ref in outgoing:
            target = ref.resolved
            if target is not None and target in documents:
                ref = Reference(ref.source, ref.kind, ref.raw, target, ref.namespace, "resolved")
                queue.append(target)
            references.append(ref)

    schemas = {k: v for k, v in parsed.items() if isinstance(v, RawSchema)}
    linkbases = {k: v for k, v in parsed.items() if isinstance(v, RawLinkbase)} | embedded

    edges: dict[str, set[str]] = defaultdict(set)
    for ref in references:
        if ref.status == "no_location":
            detail = "not resolved by namespace"
            findings.append(
                _finding("import_without_location", ref.source, str(ref.namespace), detail)
            )
            continue
        if ref.resolved is None:
            findings.append(_finding("missing_document", ref.source, str(ref.raw), ref.status))
            continue
        if ref.status == "missing":
            findings.append(_finding("missing_document", ref.source, ref.resolved, ref.kind))
            continue
        target = parsed.get(ref.resolved)
        if ref.kind in ("import", "include", "redefine"):
            if not isinstance(target, RawSchema):
                if target is not None:
                    findings.append(
                        _finding("schema_ref_not_schema", ref.source, ref.resolved, ref.kind)
                    )
                continue
            edges[ref.source].add(ref.resolved)
            source = schemas[ref.source]
            if ref.kind == "import" and target.target_namespace != ref.namespace:
                detail = f"imported as {ref.namespace}, declares {target.target_namespace}"
                findings.append(
                    _finding("import_namespace_mismatch", ref.source, ref.resolved, detail)
                )
            elif ref.kind == "include" and target.target_namespace is None:
                findings.append(_finding("chameleon_include", ref.source, ref.resolved))
            elif ref.kind == "include" and target.target_namespace != source.target_namespace:
                findings.append(_finding("include_namespace_mismatch", ref.source, ref.resolved))
            elif ref.kind == "redefine":
                findings.append(_finding("redefine_unsupported", ref.source, ref.resolved))
        elif (
            ref.kind == "linkbaseRef" and target is not None and not isinstance(target, RawLinkbase)
        ):
            findings.append(_finding("linkbase_ref_not_linkbase", ref.source, ref.resolved))

    for group in cyclic_components(edges):
        findings.append(
            _finding("dependency_cycle", None, " -> ".join(group), "legal in XML Schema")
        )

    by_namespace: dict[str, list[str]] = defaultdict(list)
    for location, schema in schemas.items():
        if schema.target_namespace:
            by_namespace[schema.target_namespace].append(location)
    for namespace, locations in by_namespace.items():
        if len(locations) > 1:
            findings.append(
                _finding(
                    "namespace_in_multiple_documents", None, namespace, ", ".join(sorted(locations))
                )
            )

    for key, found in element_index(schemas).items():
        if len(found) > 1:
            where = ", ".join(d.location for d in found)
            findings.append(_finding("duplicate_concept", None, f"{{{key[0]}}}{key[1]}", where))
    for key, defined in type_index(schemas).items():
        if len(defined) > 1:
            where = ", ".join(location for location, _ in defined)
            findings.append(_finding("duplicate_type", None, f"{{{key[0]}}}{key[1]}", where))

    by_hash: dict[str, list[str]] = defaultdict(list)
    for location, document in parsed.items():
        by_hash[document.sha256].append(location)
    for locations in by_hash.values():
        if len(locations) > 1:
            same = ", ".join(sorted(locations))
            findings.append(_finding("identical_documents", None, same, "kept as two documents"))

    for location in sorted(set(documents) - visited):
        findings.append(
            _finding("unreferenced_document", None, location, "supplied, not discovered")
        )

    inventory = tuple(
        TaxonomyDocument(
            location,
            "schema" if isinstance(document, RawSchema) else "linkbase",
            document.sha256,
            document.byte_size,
            document.target_namespace if isinstance(document, RawSchema) else None,
        )
        for location, document in sorted(parsed.items())
    )
    ordered_findings = tuple(
        sorted(findings, key=lambda f: (f.code, f.location or "", f.subject, f.detail))
    )
    return TaxonomySet(
        entry_points=tuple(sorted(set(entry_points))),
        documents=inventory,
        references=tuple(references),
        findings=ordered_findings,
        schemas=MappingProxyType(dict(sorted(schemas.items()))),
        linkbases=MappingProxyType(dict(sorted(linkbases.items()))),
        checks=TAXONOMY_CHECKS,
    )
