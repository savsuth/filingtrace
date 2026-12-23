"""Raw XBRL instance reader: stage 1 of extraction (docs/spikes/spike-a-execution.md 8).

It reads local instance bytes and returns what the document says, in document order. It
makes no XBRL decision and loses nothing a later stage may need:
- lexical values, ``decimals``, ``precision`` and ``xsi:nil`` stay strings;
- fractions keep their numerator and denominator text;
- every duplicate fact, and every fact inside a tuple with its tuple path, is kept;
- explicit members keep their written order, typed members keep their raw XML, and
  non-dimensional segment and scenario content is kept;
- dimension defaults are not applied, dimensions are not merged, and missing contexts or
  units are not inferred.

The normaliser (ADR 0001 4.4, 5.4 to 5.6) decides all of that later.

**Security.**
- The parser is the standard library's expat, fed in chunks.
- Any DOCTYPE is refused before its contents are processed, so no entity can be declared,
  no external entity or DTD can be fetched, and no internal entity can be expanded.
  Parameter entity parsing is off. An undeclared entity reference is a well-formedness
  error.
- The document size, nesting depth and element count are capped (``ReadLimits``).
- Malformed XML is rejected, never repaired. Nothing here opens a socket.

**Namespaces.**
- Namespace processing is done here, not by expat, so the bindings in scope at every
  element are known.
- Element and attribute names are resolved with those bindings. An unbound prefix in a
  name makes the document not namespace-well-formed, and it is rejected.
- QNames that appear as *content* (``dimension`` attributes, member text, measures) are
  resolved with the bindings in scope at their own element. An unbound or malformed one is
  kept as an explicit unresolved ``QNameValue`` for the normaliser (ADR 0001 C5).

Comments are dropped. They carry no XBRL information.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from weekly_intel.extract.xmlsafe import (
    XLINK,
    XML_NS,
    XSI,
    NamespaceDeclaration,
    Node,
    QName,
    QNameValue,
    RawAttribute,
    RawElement,
    ReadLimits,
    SecureXmlParser,
    XmlReadError,
    check_size,
    feed_all,
)
from weekly_intel.extract.xmlsafe import qname_value as _qname_value

__all__ = [
    "LINK",
    "XBRLDI",
    "XBRLI",
    "XLINK",
    "XML_NS",
    "XSI",
    "ExplicitMember",
    "InstanceReadError",
    "NamespaceDeclaration",
    "QName",
    "QNameValue",
    "RawAttribute",
    "RawContext",
    "RawElement",
    "RawFact",
    "RawFraction",
    "RawInstance",
    "RawPeriod",
    "RawReference",
    "RawTuple",
    "RawUnit",
    "ReadLimits",
    "TypedMember",
    "read_instance_bytes",
    "read_instance_chunks",
    "read_instance_file",
]

XBRLI = "http://www.xbrl.org/2003/instance"
LINK = "http://www.xbrl.org/2003/linkbase"
XBRLDI = "http://xbrl.org/2006/xbrldi"
_REFERENCES = {"schemaRef", "linkbaseRef", "roleRef", "arcroleRef"}
_ROOT = (XBRLI, "xbrl")


class InstanceReadError(XmlReadError):
    """The bytes are not a readable XBRL instance. Nothing is returned for them.

    This is a parser failure, distinct from facts the normaliser later rejects. ``code``
    is a shared ``XmlReadError`` code or ``not_xbrl_instance``.
    """


@dataclass(frozen=True)
class RawReference:
    """``link:schemaRef``, ``linkbaseRef``, ``roleRef`` or ``arcroleRef`` on the root."""

    kind: str
    href: str | None
    element: RawElement
    order: int


@dataclass(frozen=True)
class RawPeriod:
    """The period as written.

    ``kind`` is ``unrecognized`` when the children are not exactly an instant, a
    start/end pair or forever.
    """

    kind: Literal["instant", "duration", "forever", "unrecognized"]
    instant: str | None
    start_date: str | None
    end_date: str | None
    element: RawElement | None


@dataclass(frozen=True)
class ExplicitMember:
    dimension: QNameValue
    member: QNameValue
    container: Literal["segment", "scenario"]
    position: int  # among the container's child elements
    element: RawElement


@dataclass(frozen=True)
class TypedMember:
    dimension: QNameValue
    elements: tuple[RawElement, ...]  # the member's child elements, unnormalised
    container: Literal["segment", "scenario"]
    position: int
    element: RawElement


@dataclass(frozen=True)
class RawContext:
    id: str | None
    entity_scheme: str | None
    entity_identifier: str | None
    period: RawPeriod
    segment: RawElement | None
    scenario: RawElement | None
    explicit_members: tuple[ExplicitMember, ...]  # segment then scenario, in written order
    typed_members: tuple[TypedMember, ...]
    other_segment_content: tuple[RawElement, ...]
    other_scenario_content: tuple[RawElement, ...]
    element: RawElement
    order: int


@dataclass(frozen=True)
class RawUnit:
    """A unit as written.

    A simple unit has ``measures``. A divide has ``numerator`` and ``denominator``.
    Nothing is simplified or cancelled.
    """

    id: str | None
    measures: tuple[QNameValue, ...]
    numerator: tuple[QNameValue, ...] | None
    denominator: tuple[QNameValue, ...] | None
    element: RawElement
    order: int


@dataclass(frozen=True)
class RawFraction:
    numerator: str
    denominator: str


@dataclass(frozen=True)
class RawFact:
    """One item, in document order. Every value is the raw attribute or text.

    ``text`` is None when the item has child elements (a fraction, or unexpected content
    kept in ``child_elements``). ``tuple_path`` lists the orders of the enclosing tuples,
    outermost first.
    """

    order: int
    qname: QName
    attributes: tuple[RawAttribute, ...]
    id: str | None
    context_ref: str | None
    unit_ref: str | None
    decimals: str | None
    precision: str | None
    nil: str | None
    text: str | None
    fraction: RawFraction | None
    child_elements: tuple[RawElement, ...]
    tuple_path: tuple[int, ...]
    line: int


@dataclass(frozen=True)
class RawTuple:
    """A tuple, or any element that is neither an item nor a known xbrli/link element.

    ``text`` is its own character data (whitespace for a real tuple). It is kept so that
    invalid content is never dropped silently.
    """

    order: int
    qname: QName
    attributes: tuple[RawAttribute, ...]
    parent: int | None
    text: str
    line: int


@dataclass(frozen=True)
class RawInstance:
    """Everything an instance says, in document order, with its byte identity."""

    sha256: str
    byte_size: int
    root: QName
    root_attributes: tuple[RawAttribute, ...]
    namespaces: tuple[NamespaceDeclaration, ...]
    schema_refs: tuple[RawReference, ...]
    linkbase_refs: tuple[RawReference, ...]
    other_refs: tuple[RawReference, ...]  # roleRef and arcroleRef
    contexts: tuple[RawContext, ...]
    units: tuple[RawUnit, ...]
    facts: tuple[RawFact, ...]
    tuples: tuple[RawTuple, ...]
    other_elements: tuple[RawElement, ...]  # for example link:footnoteLink
    processing_instructions: tuple[tuple[str, str], ...]
    stray_text: tuple[str, ...]  # non-whitespace text directly inside the root


class _Reader(SecureXmlParser):
    def __init__(self, limits: ReadLimits) -> None:
        super().__init__(limits, InstanceReadError)
        self.refs: dict[str, list[RawReference]] = {"schemaRef": [], "linkbaseRef": [], "other": []}
        self.contexts: list[RawContext] = []
        self.units: list[RawUnit] = []
        self.facts: list[RawFact] = []
        self.tuples: list[RawTuple] = []
        self.others: list[RawElement] = []
        self.stray: list[str] = []
        self.top_order = 0

    def _check_root(self, qname: QName) -> None:
        if (qname.namespace, qname.local) != _ROOT:
            raise self.error(
                "not_xbrl_instance", f"the root is {qname.clark}, not xbrli:xbrl", self._line()
            )

    def _closed(self, node: Node) -> None:
        if not self.stack:
            self._flush_root_text(node)
            return
        element = node.element()
        if len(self.stack) == 1:
            # The root keeps no children: each child is interpreted as it ends. Text seen
            # in the root before it is kept per gap, verbatim.
            self._flush_root_text(self.stack[0])
            self._top_level(element)
        else:
            self.stack[-1].content.append(element)

    def _flush_root_text(self, root: Node) -> None:
        gap = "".join(part for part in root.content if isinstance(part, str))
        if gap.strip():
            self.stray.append(gap)
        root.content.clear()

    # ---- interpretation of the root's children ----

    def _top_level(self, element: RawElement) -> None:
        order = self.top_order
        self.top_order += 1
        namespace, local = element.qname.namespace, element.qname.local
        if namespace == LINK and local in _REFERENCES:
            href = element.attribute("href", XLINK)
            key = local if local in ("schemaRef", "linkbaseRef") else "other"
            self.refs[key].append(RawReference(local, href, element, order))
        elif namespace == XBRLI and local == "context":
            self.contexts.append(_context(element, order))
        elif namespace == XBRLI and local == "unit":
            self.units.append(_unit(element, order))
        elif element.attribute("contextRef") is not None:
            self._fact(element, ())
        elif namespace not in (XBRLI, LINK, XBRLDI):
            self._tuple(element, None, ())
        else:
            self.others.append(element)

    def _tuple(self, element: RawElement, parent: int | None, path: tuple[int, ...]) -> None:
        order = len(self.tuples)
        self.tuples.append(
            RawTuple(order, element.qname, element.attributes, parent, element.text, element.line)
        )
        inner = (*path, order)
        for child in element.elements:
            if child.attribute("contextRef") is not None:
                self._fact(child, inner)
            else:
                self._tuple(child, order, inner)

    def _fact(self, element: RawElement, path: tuple[int, ...]) -> None:
        children = element.elements
        fraction = None
        names = [(c.qname.namespace, c.qname.local) for c in children]
        if names == [(XBRLI, "numerator"), (XBRLI, "denominator")]:
            fraction = RawFraction(children[0].text, children[1].text)
        self.facts.append(
            RawFact(
                order=len(self.facts),
                qname=element.qname,
                attributes=element.attributes,
                id=element.attribute("id"),
                context_ref=element.attribute("contextRef"),
                unit_ref=element.attribute("unitRef"),
                decimals=element.attribute("decimals"),
                precision=element.attribute("precision"),
                nil=element.attribute("nil", XSI),
                text=None if children else element.text,
                fraction=fraction,
                child_elements=children,
                tuple_path=path,
                line=element.line,
            )
        )

    def finish(self) -> RawInstance:
        root = self.finish_parse()
        return RawInstance(
            sha256=self.hasher.hexdigest(),
            byte_size=self.size,
            root=root.qname,
            root_attributes=root.attributes,
            namespaces=tuple(self.namespaces),
            schema_refs=tuple(self.refs["schemaRef"]),
            linkbase_refs=tuple(self.refs["linkbaseRef"]),
            other_refs=tuple(self.refs["other"]),
            contexts=tuple(self.contexts),
            units=tuple(self.units),
            facts=tuple(self.facts),
            tuples=tuple(self.tuples),
            other_elements=tuple(self.others),
            processing_instructions=tuple(self.instructions),
            stray_text=tuple(self.stray),
        )


def _members(
    container: RawElement, kind: Literal["segment", "scenario"]
) -> tuple[list[ExplicitMember], list[TypedMember], list[RawElement]]:
    explicit: list[ExplicitMember] = []
    typed: list[TypedMember] = []
    other: list[RawElement] = []
    for position, child in enumerate(container.elements):
        dimension = _qname_value(child.attribute("dimension") or "", child.namespaces)
        if (child.qname.namespace, child.qname.local) == (XBRLDI, "explicitMember"):
            member = _qname_value(child.text, child.namespaces)
            explicit.append(ExplicitMember(dimension, member, kind, position, child))
        elif (child.qname.namespace, child.qname.local) == (XBRLDI, "typedMember"):
            typed.append(TypedMember(dimension, child.elements, kind, position, child))
        else:
            other.append(child)
    return explicit, typed, other


def _child(element: RawElement | None, local: str) -> RawElement | None:
    if element is None:
        return None
    return next(
        (c for c in element.elements if (c.qname.namespace, c.qname.local) == (XBRLI, local)),
        None,
    )


def _period(element: RawElement | None) -> RawPeriod:
    if element is None:
        return RawPeriod("unrecognized", None, None, None, None)
    names = [(c.qname.namespace, c.qname.local) for c in element.elements]
    texts = [c.text for c in element.elements]
    if names == [(XBRLI, "instant")]:
        return RawPeriod("instant", texts[0], None, None, element)
    if names == [(XBRLI, "startDate"), (XBRLI, "endDate")]:
        return RawPeriod("duration", None, texts[0], texts[1], element)
    if names == [(XBRLI, "forever")]:
        return RawPeriod("forever", None, None, None, element)
    return RawPeriod("unrecognized", None, None, None, element)


def _context(element: RawElement, order: int) -> RawContext:
    entity = _child(element, "entity")
    identifier = _child(entity, "identifier")
    segment = _child(entity, "segment")
    scenario = _child(element, "scenario")
    seg_explicit, seg_typed, seg_other = (
        _members(segment, "segment") if segment is not None else ([], [], [])
    )
    scen_explicit, scen_typed, scen_other = (
        _members(scenario, "scenario") if scenario is not None else ([], [], [])
    )
    return RawContext(
        id=element.attribute("id"),
        entity_scheme=identifier.attribute("scheme") if identifier is not None else None,
        entity_identifier=identifier.text if identifier is not None else None,
        period=_period(_child(element, "period")),
        segment=segment,
        scenario=scenario,
        explicit_members=(*seg_explicit, *scen_explicit),
        typed_members=(*seg_typed, *scen_typed),
        other_segment_content=tuple(seg_other),
        other_scenario_content=tuple(scen_other),
        element=element,
        order=order,
    )


def _measures(element: RawElement | None) -> tuple[QNameValue, ...]:
    if element is None:
        return ()
    return tuple(
        _qname_value(c.text, c.namespaces)
        for c in element.elements
        if (c.qname.namespace, c.qname.local) == (XBRLI, "measure")
    )


def _unit(element: RawElement, order: int) -> RawUnit:
    divide = _child(element, "divide")
    return RawUnit(
        id=element.attribute("id"),
        measures=_measures(element),
        numerator=_measures(_child(divide, "unitNumerator")) if divide is not None else None,
        denominator=_measures(_child(divide, "unitDenominator")) if divide is not None else None,
        element=element,
        order=order,
    )


def read_instance_chunks(chunks: Iterable[bytes], limits: ReadLimits | None = None) -> RawInstance:
    """Read an instance arriving in chunks (the size limit is checked as they arrive)."""
    reader = _Reader(limits or ReadLimits())
    feed_all(reader, chunks)
    return reader.finish()


def read_instance_bytes(data: bytes, limits: ReadLimits | None = None) -> RawInstance:
    """Read an instance held in memory."""
    limits = limits or ReadLimits()
    check_size(data, limits, InstanceReadError)
    return read_instance_chunks([data], limits)


def read_instance_file(
    path: Path, limits: ReadLimits | None = None, *, chunk_size: int = 1024 * 1024
) -> RawInstance:
    """Read an instance from a local file, streamed in chunks."""
    with path.open("rb") as handle:
        return read_instance_chunks(iter(lambda: handle.read(chunk_size), b""), limits)
