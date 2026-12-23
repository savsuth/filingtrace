"""Offline XBRL linkbase reader and relationship expansion.

It reads one local linkbase and keeps every extended link, with its role, and every
locator, resource and arc in document order. Elements are classified by ``xlink:type``,
not by element name, so definition, presentation, calculation, label and custom
linkbases all read the same way.

Arcs keep, as written:
- ``xlink:arcrole``, ``xlink:from`` and ``xlink:to``;
- ``order``, ``priority``, ``use`` and ``weight``;
- every other attribute, including ``xbrldt:targetRole``, ``closed``,
  ``contextElement`` and ``usable``.

**Nothing is collapsed or chosen.**
- Duplicate arcs, prohibited arcs (``use="prohibited"``) and competing arcs all stay.
  XBRL 2.1 relationship prohibition and override (section 3.5.3.9.7) are not applied.
- ``relationships`` expands each arc to every locator or resource that carries its labels.
  A missing label is kept as an explicit problem.
- ``resolve_endpoint`` maps a locator to a concept only through schemas the caller
  supplies. It never fetches anything, and it refuses XPointer fragments.
- Hrefs are resolved against the linkbase's location as strings (``locations``); an
  href that leaves a relative document set is a problem, not a guess. No request is made.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from weekly_intel.extract.graphs import cyclic_components
from weekly_intel.extract.locations import resolve_href
from weekly_intel.extract.schema import RawSchema
from weekly_intel.extract.xmlsafe import (
    XLINK,
    NamespaceDeclaration,
    QName,
    RawAttribute,
    RawElement,
    ReadLimits,
    SecureXmlParser,
    XmlReadError,
    check_size,
    feed_all,
)

LINK = "http://www.xbrl.org/2003/linkbase"
XBRLDT = "http://xbrl.org/2005/xbrldt"
_SHORTHAND_ID = re.compile(r"^[^\W\d][\w.\-\u00b7]*$")


class LinkbaseReadError(XmlReadError):
    """The bytes are not a readable linkbase. ``code`` adds ``not_a_linkbase``."""


@dataclass(frozen=True)
class Locator:
    order: int  # position among the link's children
    label: str | None
    href: str | None
    element: RawElement
    line: int


@dataclass(frozen=True)
class Resource:
    order: int
    label: str | None
    role: str | None
    element: RawElement
    line: int


@dataclass(frozen=True)
class Arc:
    order: int  # position among the link's children (document order)
    qname: QName
    arcrole: str | None
    from_label: str | None
    to_label: str | None
    order_attr: str | None  # the "order" attribute as written
    priority: str | None
    use: str | None
    weight: str | None
    attributes: tuple[RawAttribute, ...]
    element: RawElement
    line: int

    def attribute(self, local: str, namespace: str | None = None) -> str | None:
        return self.element.attribute(local, namespace)


@dataclass(frozen=True)
class ExtendedLink:
    index: int  # position among the linkbase's extended links
    qname: QName
    role: str | None
    locators: tuple[Locator, ...]
    resources: tuple[Resource, ...]
    arcs: tuple[Arc, ...]
    other: tuple[RawElement, ...]  # children without a recognised xlink:type
    line: int


@dataclass(frozen=True)
class RawLinkbase:
    sha256: str
    byte_size: int
    location: str  # the caller-supplied document location, used to resolve hrefs
    root_attributes: tuple[RawAttribute, ...]
    namespaces: tuple[NamespaceDeclaration, ...]
    role_refs: tuple[RawElement, ...]
    arcrole_refs: tuple[RawElement, ...]
    links: tuple[ExtendedLink, ...]
    other_elements: tuple[RawElement, ...]
    processing_instructions: tuple[tuple[str, str], ...]


class _LinkbaseParser(SecureXmlParser):
    def _check_root(self, qname: QName) -> None:
        if (qname.namespace, qname.local) != (LINK, "linkbase"):
            raise self.error(
                "not_a_linkbase", f"the root is {qname.clark}, not link:linkbase", self._line()
            )


def _xlink(element: RawElement, local: str) -> str | None:
    return element.attribute(local, XLINK)


def extended_link(element: RawElement, index: int) -> ExtendedLink:
    """Read one extended link element."""
    locators: list[Locator] = []
    resources: list[Resource] = []
    arcs: list[Arc] = []
    other: list[RawElement] = []
    for order, child in enumerate(element.elements):
        kind = _xlink(child, "type")
        if kind == "locator":
            locators.append(
                Locator(order, _xlink(child, "label"), _xlink(child, "href"), child, child.line)
            )
        elif kind == "resource":
            resources.append(
                Resource(order, _xlink(child, "label"), _xlink(child, "role"), child, child.line)
            )
        elif kind == "arc":
            arcs.append(
                Arc(
                    order=order,
                    qname=child.qname,
                    arcrole=_xlink(child, "arcrole"),
                    from_label=_xlink(child, "from"),
                    to_label=_xlink(child, "to"),
                    order_attr=child.attribute("order"),
                    priority=child.attribute("priority"),
                    use=child.attribute("use"),
                    weight=child.attribute("weight"),
                    attributes=child.attributes,
                    element=child,
                    line=child.line,
                )
            )
        else:
            other.append(child)
    return ExtendedLink(
        index, element.qname, _xlink(element, "role"), tuple(locators), tuple(resources),
        tuple(arcs), tuple(other), element.line,
    )  # fmt: skip


def _linkbase(parser: _LinkbaseParser, location: str) -> RawLinkbase:
    root_node = parser.finish_parse()
    root = parser.document_element
    if root is None:  # unreachable: finish_parse raises first
        raise parser.error("empty_document", "no root element", None)
    return _from_element(
        root,
        location=location,
        sha256=parser.hasher.hexdigest(),
        byte_size=parser.size,
        root_attributes=root_node.attributes,
        namespaces=tuple(parser.namespaces),
        instructions=tuple(parser.instructions),
    )


def embedded_linkbase(root: RawElement, *, location: str, sha256: str, size: int) -> RawLinkbase:
    """A ``link:linkbase`` inside a schema's ``xs:appinfo`` (XBRL 2.1 5.1.2). ``location``,
    ``sha256`` and ``size`` are the schema's: hrefs resolve against it."""
    return _from_element(
        root,
        location=location,
        sha256=sha256,
        byte_size=size,
        root_attributes=root.attributes,
        namespaces=(),
        instructions=(),
    )


def _from_element(
    root: RawElement,
    *,
    location: str,
    sha256: str,
    byte_size: int,
    root_attributes: tuple[RawAttribute, ...],
    namespaces: tuple[NamespaceDeclaration, ...],
    instructions: tuple[tuple[str, str], ...],
) -> RawLinkbase:
    role_refs: list[RawElement] = []
    arcrole_refs: list[RawElement] = []
    links: list[ExtendedLink] = []
    other: list[RawElement] = []
    for child in root.elements:
        name = (child.qname.namespace, child.qname.local)
        if name == (LINK, "roleRef"):
            role_refs.append(child)
        elif name == (LINK, "arcroleRef"):
            arcrole_refs.append(child)
        elif _xlink(child, "type") == "extended":
            links.append(extended_link(child, len(links)))
        else:
            other.append(child)
    return RawLinkbase(
        sha256=sha256,
        byte_size=byte_size,
        location=location,
        root_attributes=root_attributes,
        namespaces=namespaces,
        role_refs=tuple(role_refs),
        arcrole_refs=tuple(arcrole_refs),
        links=tuple(links),
        other_elements=tuple(other),
        processing_instructions=instructions,
    )


def read_linkbase_chunks(
    chunks: Iterable[bytes], *, location: str, limits: ReadLimits | None = None
) -> RawLinkbase:
    parser = _LinkbaseParser(limits or ReadLimits(), LinkbaseReadError)
    feed_all(parser, chunks)
    return _linkbase(parser, location)


def read_linkbase_bytes(
    data: bytes, *, location: str = "linkbase.xml", limits: ReadLimits | None = None
) -> RawLinkbase:
    limits = limits or ReadLimits()
    check_size(data, limits, LinkbaseReadError)
    return read_linkbase_chunks([data], location=location, limits=limits)


def read_linkbase_file(
    path: Path, *, location: str | None = None, limits: ReadLimits | None = None
) -> RawLinkbase:
    """Read a local linkbase. ``location`` defaults to the file name."""
    with path.open("rb") as handle:
        return read_linkbase_chunks(
            iter(lambda: handle.read(1024 * 1024), b""),
            location=location or path.name,
            limits=limits,
        )


# ---- Relationships ----


@dataclass(frozen=True)
class Endpoint:
    kind: Literal["locator", "resource"]
    order: int
    label: str | None
    href: str | None
    document: str | None  # href's document, resolved against the linkbase location
    fragment: str | None
    problem: Literal["outside_root", "invalid_href"] | None = None


@dataclass(frozen=True)
class Relationship:
    linkbase_sha256: str
    link_index: int
    link_role: str | None
    link_qname: QName
    arc: Arc
    arcrole: str | None
    source: Endpoint | None
    target: Endpoint | None
    problems: tuple[str, ...]  # from_label_missing, to_label_missing


def _endpoint(item: Locator | Resource, location: str) -> Endpoint:
    if isinstance(item, Resource):
        return Endpoint("resource", item.order, item.label, None, None, None)
    if item.href is None:
        return Endpoint("locator", item.order, item.label, None, None, None)
    target = resolve_href(location, item.href)
    return Endpoint(
        "locator",
        item.order,
        item.label,
        item.href,
        target.document,
        target.fragment,
        target.problem,
    )


def relationships(linkbase: RawLinkbase) -> tuple[Relationship, ...]:
    """Every arc expanded to its endpoint pairs, in document order; nothing is merged."""
    found: list[Relationship] = []
    for link in linkbase.links:
        by_label: dict[str | None, list[Locator | Resource]] = defaultdict(list)
        for item in sorted((*link.locators, *link.resources), key=lambda i: i.order):
            by_label[item.label].append(item)
        for arc in link.arcs:
            # An arc without xlink:from or xlink:to connects nothing; it must not pair with
            # locators that merely lack a label.
            sources = by_label.get(arc.from_label, []) if arc.from_label is not None else []
            targets = by_label.get(arc.to_label, []) if arc.to_label is not None else []
            problems = tuple(
                p
                for p, present in (("from_label_missing", sources), ("to_label_missing", targets))
                if not present
            )
            # A missing side keeps every endpoint of the other side, so no evidence is lost.
            pairs = [(s, t) for s in (sources or [None]) for t in (targets or [None])]
            for source, target in pairs:
                found.append(
                    Relationship(
                        linkbase.sha256, link.index, link.role, link.qname, arc, arc.arcrole,
                        None if source is None else _endpoint(source, linkbase.location),
                        None if target is None else _endpoint(target, linkbase.location),
                        problems,
                    )
                )  # fmt: skip
    return tuple(found)


@dataclass(frozen=True)
class ConceptRef:
    """A locator resolved through supplied schemas, or the reason it could not be."""

    href: str | None
    document: str | None
    fragment: str | None
    qname: QName | None
    problem: (
        Literal[
            "no_href",
            "schema_not_supplied",
            "fragment_unsupported",
            "fragment_not_found",
            "fragment_not_an_element",
            "fragment_ambiguous",
            "outside_root",
            "invalid_href",
            "resource",
        ]
        | None
    )

    def lexical(self) -> str:
        """The concept's Clark name, or ``unresolved:<href>``."""
        return self.qname.clark if self.qname is not None else f"unresolved:{self.href}"


def resolve_endpoint(endpoint: Endpoint, schemas: Mapping[str, RawSchema]) -> ConceptRef:
    """Resolve a locator's href to a declared element, using only ``schemas``.

    ``schemas`` maps a document location (as joined from the linkbase location) to its
    schema. A shorthand fragment is an element id; XPointer fragments are unsupported.
    """
    if endpoint.kind == "resource":
        return ConceptRef(None, None, None, None, "resource")
    if endpoint.problem is not None:
        return ConceptRef(endpoint.href, None, endpoint.fragment, None, endpoint.problem)
    if endpoint.href is None or endpoint.document is None:
        return ConceptRef(endpoint.href, None, None, None, "no_href")
    ref = (endpoint.href, endpoint.document, endpoint.fragment)
    schema = schemas.get(endpoint.document)
    if schema is None:
        return ConceptRef(*ref, None, "schema_not_supplied")
    if endpoint.fragment is None or not _SHORTHAND_ID.fullmatch(endpoint.fragment):
        return ConceptRef(*ref, None, "fragment_unsupported")
    if len(schema.id_owners.get(endpoint.fragment, ())) > 1:
        return ConceptRef(*ref, None, "fragment_ambiguous")
    matches = schema.id_index.get(endpoint.fragment, ())
    if not matches:
        owned = endpoint.fragment in schema.id_owners
        return ConceptRef(*ref, None, "fragment_not_an_element" if owned else "fragment_not_found")
    return ConceptRef(*ref, matches[0].qname, None)


def find_cycles(
    rels: Sequence[Relationship], arcrole: str, schemas: Mapping[str, RawSchema]
) -> tuple[tuple[str | None, tuple[str, ...]], ...]:
    """Cycles among ``arcrole`` relationships within each extended link role.

    Each result is a link role and the sorted concepts of one strongly connected component
    (or a self-loop). Relationships are reported, never broken. Different roles are not
    combined: see ``cycles_across_target_roles``.
    """
    graphs: dict[str | None, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for rel in rels:
        if rel.arcrole == arcrole and rel.source is not None and rel.target is not None:
            source = resolve_endpoint(rel.source, schemas).lexical()
            graphs[rel.link_role][source].add(resolve_endpoint(rel.target, schemas).lexical())
    found = [(role, group) for role, graph in graphs.items() for group in cyclic_components(graph)]
    return tuple(sorted(found, key=lambda item: (item[0] or "", item[1])))


def cycles_across_target_roles(
    rels: Sequence[Relationship], arcrole: str, schemas: Mapping[str, RawSchema]
) -> tuple[tuple[tuple[str, str], ...], ...]:
    """Cycles when an arc's ``xbrldt:targetRole`` continues in another link role.

    Nodes are (link role, concept). An arc from A to B in role R leads to B in its target
    role, or in R when it has none (Dimensions 1.0, ``xbrldt:targetRole``). This is
    evidence only: nothing decides whether such a cycle matters.
    """
    graph: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    for rel in rels:
        if rel.arcrole != arcrole or rel.source is None or rel.target is None:
            continue
        role = rel.link_role or ""
        target_role = rel.arc.attribute("targetRole", XBRLDT) or role
        source = (role, resolve_endpoint(rel.source, schemas).lexical())
        graph[source].add((target_role, resolve_endpoint(rel.target, schemas).lexical()))
    return tuple(cyclic_components(graph))
