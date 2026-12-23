"""Secure, namespace-aware XML reading shared by the XBRL readers.

One parser for instances, taxonomy schemas and linkbases, so the security rules live in
one place:
- expat, fed in chunks, with any DOCTYPE refused before its contents are processed;
- no entity declarations and no external entities;
- parameter entity parsing off;
- caps on size, nesting depth and element count (``ReadLimits``);
- malformed XML rejected, never repaired;
- no network access.

Namespace processing is done here, not by expat, so every element knows the bindings in
scope at it:
- element and attribute names resolve with those bindings, and an unbound prefix rejects
  the document;
- QNames written as content resolve with ``qname_value`` and the element's own scope.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal
from xml.parsers import expat

XLINK = "http://www.w3.org/1999/xlink"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
XML_NS = "http://www.w3.org/XML/1998/namespace"

_NCNAME = re.compile(r"^[^\W\d][\w.\-\u00b7]*$")


class XmlReadError(ValueError):
    """The bytes are not readable as the expected kind of XML document.

    ``code`` is one of: ``empty_document``, ``too_large``, ``too_deep``,
    ``too_many_elements``, ``doctype_forbidden``, ``malformed_xml``, ``unbound_prefix``,
    or a reader-specific root code (for example ``not_xbrl_instance``).
    """

    def __init__(self, code: str, detail: str, line: int | None = None) -> None:
        where = "" if line is None else f" (line {line})"
        super().__init__(f"{code}: {detail}{where}")
        self.code = code
        self.line = line


@dataclass(frozen=True)
class ReadLimits:
    """Caps that bound memory and time on hostile or broken input.

    A large SEC instance or taxonomy schema is tens of megabytes and a few hundred
    thousand elements.
    """

    max_bytes: int = 256 * 1024 * 1024
    max_depth: int = 64
    max_elements: int = 5_000_000


@dataclass(frozen=True)
class QName:
    """An expanded name. ``prefix`` is as written (None if unprefixed).

    ``namespace`` is None when the name is in no namespace.
    """

    prefix: str | None
    local: str
    namespace: str | None

    @property
    def clark(self) -> str:
        return self.local if self.namespace is None else f"{{{self.namespace}}}{self.local}"


@dataclass(frozen=True)
class QNameValue:
    """A QName written as content. ``lexical`` is exactly as written.

    ``qname`` is set when it resolves; otherwise ``error`` is ``unbound_prefix`` or
    ``invalid_qname``.
    """

    lexical: str
    qname: QName | None
    error: Literal["unbound_prefix", "invalid_qname"] | None


@dataclass(frozen=True)
class RawAttribute:
    qname: QName
    value: str


@dataclass(frozen=True)
class RawElement:
    """An element kept as written: attributes and content in order.

    ``namespaces`` maps prefix to URI for the bindings in scope at the element, with ``""``
    for the default namespace.
    """

    qname: QName
    attributes: tuple[RawAttribute, ...]
    content: tuple[str | RawElement, ...]
    namespaces: Mapping[str, str]
    line: int

    @property
    def text(self) -> str:
        """The element's own character data, concatenated (child elements excluded)."""
        return "".join(part for part in self.content if isinstance(part, str))

    @property
    def elements(self) -> tuple[RawElement, ...]:
        return tuple(part for part in self.content if isinstance(part, RawElement))

    def attribute(self, local: str, namespace: str | None = None) -> str | None:
        for attribute in self.attributes:
            if attribute.qname.local == local and attribute.qname.namespace == namespace:
                return attribute.value
        return None


@dataclass(frozen=True)
class NamespaceDeclaration:
    """One ``xmlns`` attribute. ``prefix`` None is the default namespace.

    A ``uri`` of ``""`` undeclares the default namespace. ``element_order`` is the
    element's pre-order position in the document (0 is the root).
    """

    prefix: str | None
    uri: str
    element_order: int
    line: int


def qname_value(lexical: str, scope: Mapping[str, str]) -> QNameValue:
    """Resolve a QName written as content (XML Schema xs:QName, whitespace collapsed)."""
    collapsed = lexical.strip(" \t\r\n")
    parts = collapsed.split(":")
    if not collapsed or len(parts) > 2 or not all(_NCNAME.fullmatch(p) for p in parts):
        return QNameValue(lexical, None, "invalid_qname")
    if len(parts) == 2:
        prefix, local = parts
        namespace = XML_NS if prefix == "xml" else scope.get(prefix)
        if namespace is None:
            return QNameValue(lexical, None, "unbound_prefix")
        return QNameValue(lexical, QName(prefix, local, namespace), None)
    return QNameValue(lexical, QName(None, collapsed, scope.get("") or None), None)


def joined(parts: list[str | RawElement]) -> tuple[str | RawElement, ...]:
    """Merge adjacent text fragments, keeping elements and their order."""
    merged: list[str | RawElement] = []
    text: list[str] = []
    for part in parts:
        if isinstance(part, str):
            text.append(part)
            continue
        if text:
            merged.append("".join(text))
            text = []
        merged.append(part)
    if text:
        merged.append("".join(text))
    return tuple(merged)


@dataclass
class Node:
    """An element being parsed: its name, attributes, scope and content so far."""

    qname: QName
    attributes: tuple[RawAttribute, ...]
    scope: Mapping[str, str]
    line: int
    content: list[str | RawElement] = field(default_factory=lambda: [])

    def element(self) -> RawElement:
        return RawElement(self.qname, self.attributes, joined(self.content), self.scope, self.line)


class SecureXmlParser:
    """Parse XML into ``RawElement`` trees under the module's security rules.

    By default the whole tree is kept, and the root is ``document_element`` after
    ``finish``. Subclasses can override ``_closed``, for example to interpret and drop each
    child of the root as it ends, and ``_check_root`` to refuse an unexpected root.
    """

    def __init__(
        self, limits: ReadLimits, error: Callable[[str, str, int | None], XmlReadError]
    ) -> None:
        self.limits = limits
        self.error = error
        self.parser = expat.ParserCreate()
        self.parser.ordered_attributes = True
        self.parser.buffer_text = True
        self.parser.buffer_size = 1024 * 1024
        self.parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
        self.parser.StartDoctypeDeclHandler = self._doctype
        self.parser.EntityDeclHandler = self._entity
        self.parser.ExternalEntityRefHandler = self._external_entity
        self.parser.StartElementHandler = self._start
        self.parser.EndElementHandler = self._end
        self.parser.CharacterDataHandler = self._characters
        self.parser.ProcessingInstructionHandler = self._processing_instruction
        self.hasher = hashlib.sha256()
        self.size = 0
        self.stack: list[Node] = []
        self.root: Node | None = None
        self.document_element: RawElement | None = None
        self.element_count = 0
        self.namespaces: list[NamespaceDeclaration] = []
        self.instructions: list[tuple[str, str]] = []
        self.root_scope: Mapping[str, str] = MappingProxyType({"xml": XML_NS})

    # ---- override points ----

    def _check_root(self, qname: QName) -> None:
        """Raise through ``self.error`` if ``qname`` is not an acceptable root."""

    def _closed(self, node: Node) -> None:
        element = node.element()
        if self.stack:
            self.stack[-1].content.append(element)
        else:
            self.document_element = element

    # ---- expat handlers ----

    def _line(self) -> int:
        return self.parser.CurrentLineNumber

    def _doctype(self, *_: object) -> None:
        raise self.error("doctype_forbidden", "a DOCTYPE is not allowed", self._line())

    def _entity(self, *_: object) -> None:
        raise self.error("doctype_forbidden", "an entity declaration", self._line())

    def _external_entity(self, *_: object) -> int:
        raise self.error("doctype_forbidden", "an external entity", self._line())

    def _processing_instruction(self, target: str, data: str) -> None:
        self.instructions.append((target, data))

    def _split(self, name: str) -> tuple[str | None, str]:
        """Split a name into prefix and local part (Namespaces in XML 1.0 QName)."""
        parts = name.split(":")
        if len(parts) > 2 or not all(_NCNAME.fullmatch(part) for part in parts):
            raise self.error("malformed_xml", f"{name!r} is not a namespace QName", self._line())
        return (parts[0], parts[1]) if len(parts) == 2 else (None, parts[0])

    def _start(self, name: str, flat: list[str]) -> None:
        self.element_count += 1
        if self.element_count > self.limits.max_elements:
            raise self.error(
                "too_many_elements", f"more than {self.limits.max_elements}", self._line()
            )
        if len(self.stack) + 1 > self.limits.max_depth:
            raise self.error(
                "too_deep", f"nesting deeper than {self.limits.max_depth}", self._line()
            )
        parent_scope = self.stack[-1].scope if self.stack else self.root_scope
        pairs = list(zip(flat[::2], flat[1::2], strict=True))
        declared = [(n, v) for n, v in pairs if n == "xmlns" or n.startswith("xmlns:")]
        scope = parent_scope
        if declared:
            updated = dict(parent_scope)
            for attr_name, uri in declared:
                prefix = None if attr_name == "xmlns" else attr_name[6:]
                if prefix is not None and not uri:
                    raise self.error(
                        "malformed_xml", f"prefix {prefix!r} bound to an empty URI", self._line()
                    )
                updated["" if prefix is None else prefix] = uri
                self.namespaces.append(
                    NamespaceDeclaration(prefix, uri, self.element_count - 1, self._line())
                )
            scope = MappingProxyType(updated)
        qname = self._resolve(name, scope, element=True)
        attributes = tuple(
            RawAttribute(self._resolve(n, scope, element=False), v)
            for n, v in pairs
            if not (n == "xmlns" or n.startswith("xmlns:"))
        )
        if self.root is None:
            self._check_root(qname)
        node = Node(qname, attributes, scope, self._line())
        if self.root is None:
            self.root = node
        self.stack.append(node)

    def _resolve(self, name: str, scope: Mapping[str, str], *, element: bool) -> QName:
        prefix, local = self._split(name)
        if prefix is None:
            # The default namespace applies to element names, never to attribute names.
            return QName(None, local, (scope.get("") or None) if element else None)
        namespace = scope.get(prefix)
        if namespace is None:
            kind = "element" if element else "attribute"
            raise self.error(
                "unbound_prefix", f"{kind} name {name!r} has an undeclared prefix", self._line()
            )
        return QName(prefix, local, namespace)

    def _characters(self, data: str) -> None:
        if self.stack:
            # Fragments are joined once, when the element closes: linear in the text.
            self.stack[-1].content.append(data)

    def _end(self, _name: str) -> None:
        self._closed(self.stack.pop())

    # ---- driving ----

    def feed(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.size > self.limits.max_bytes:
            raise self.error("too_large", f"more than {self.limits.max_bytes} bytes", None)
        self.hasher.update(chunk)
        self._parse(chunk, final=False)

    def finish_parse(self) -> Node:
        """Complete the parse and return the root node."""
        self._parse(b"", final=True)
        if self.root is None:  # unreachable: _parse raises empty_document first
            raise self.error("empty_document", "no root element", None)
        return self.root

    def _parse(self, chunk: bytes, *, final: bool) -> None:
        try:
            self.parser.Parse(chunk, final)
        except expat.ExpatError as error:
            if (
                self.root is None
                and error.code == expat.errors.codes[expat.errors.XML_ERROR_NO_ELEMENTS]
            ):
                raise self.error("empty_document", "no root element", None) from None
            raise self.error(
                "malformed_xml", expat.errors.messages[error.code], error.lineno
            ) from None


def feed_all(parser: SecureXmlParser, chunks: Iterable[bytes]) -> None:
    """Feed every chunk, refusing a document with no content at all."""
    any_content = False
    for chunk in chunks:
        if chunk.strip(b" \t\r\n\xef\xbb\xbf"):
            any_content = True
        parser.feed(chunk)
    if not any_content:
        raise parser.error("empty_document", "no content", None)


def check_size(data: bytes, limits: ReadLimits, error: Callable[..., XmlReadError]) -> None:
    if len(data) > limits.max_bytes:
        raise error("too_large", f"{len(data)} bytes, limit {limits.max_bytes}", None)
