"""Offline XBRL taxonomy schema reader.

It reads one local schema document and returns what it declares, in document order:
- the target namespace, imports, includes and redefines, with their locations as written;
- the linkbase references, role types and arcrole types in ``xs:appinfo``;
- the global element declarations, with ``type``, ``substitutionGroup``, ``abstract``,
  ``nillable``, ``xbrli:periodType``, ``xbrli:balance``, ``xbrldt:typedDomainRef`` and
  every other attribute;
- the named type definitions, with their derivation base.

**Nothing is fetched or followed.** Imports and includes are recorded, not resolved; a
caller that needs another schema supplies it as another local document. Nothing is
inferred either:
- substitution groups and types are not followed to decide what is an item, a
  dimension or a monetary type (item-type checks need the whole set of schemas);
- attribute values stay as written;
- duplicate declarations are all kept.

QNames in ``type``, ``substitutionGroup`` and derivation ``base`` attributes resolve with
the namespace bindings in scope at their own element (``xmlsafe.qname_value``).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Literal

from weekly_intel.extract.xmlsafe import (
    XLINK,
    NamespaceDeclaration,
    QName,
    QNameValue,
    RawAttribute,
    RawElement,
    ReadLimits,
    SecureXmlParser,
    XmlReadError,
    check_size,
    feed_all,
    qname_value,
)

XS = "http://www.w3.org/2001/XMLSchema"
XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDT = "http://xbrl.org/2005/xbrldt"
LINK = "http://www.xbrl.org/2003/linkbase"


class SchemaReadError(XmlReadError):
    """The bytes are not a readable schema. ``code`` adds ``not_a_schema``."""


@dataclass(frozen=True)
class SchemaImport:
    kind: Literal["import", "include", "redefine"]
    namespace: str | None
    location: str | None
    element: RawElement


@dataclass(frozen=True)
class SchemaLinkbaseRef:
    href: str | None
    role: str | None
    arcrole: str | None
    element: RawElement


@dataclass(frozen=True)
class ElementDeclaration:
    """A global ``xs:element``. Every value is as written; ``qname`` uses the target namespace."""

    order: int
    name: str | None
    qname: QName | None
    id: str | None
    type: QNameValue | None
    substitution_group: QNameValue | None
    abstract: str | None
    nillable: str | None
    period_type: str | None
    balance: str | None
    typed_domain_ref: str | None
    attributes: tuple[RawAttribute, ...]
    element: RawElement
    line: int


@dataclass(frozen=True)
class TypeDefinition:
    """A named global ``xs:complexType`` or ``xs:simpleType``.

    ``derivation`` and ``base`` come from the first restriction, extension, list or union
    found in the definition.
    """

    order: int
    kind: Literal["complexType", "simpleType"]
    name: str | None
    qname: QName | None
    derivation: str | None
    base: QNameValue | None
    element: RawElement
    line: int


@dataclass(frozen=True)
class RawSchema:
    sha256: str
    byte_size: int
    target_namespace: str | None
    root_attributes: tuple[RawAttribute, ...]
    namespaces: tuple[NamespaceDeclaration, ...]
    imports: tuple[SchemaImport, ...]
    linkbase_refs: tuple[SchemaLinkbaseRef, ...]
    appinfo_other: tuple[RawElement, ...]  # embedded linkbases and anything unrecognised
    role_types: tuple[RawElement, ...]
    arcrole_types: tuple[RawElement, ...]
    elements: tuple[ElementDeclaration, ...]
    types: tuple[TypeDefinition, ...]
    other_top_level: tuple[RawElement, ...]  # attributes, groups, annotations, ...
    processing_instructions: tuple[tuple[str, str], ...]
    ids: tuple[tuple[str, str], ...]  # every id attribute with its element, in document order

    def root_attribute(self, local: str, namespace: str | None = None) -> str | None:
        for attribute in self.root_attributes:
            if attribute.qname.local == local and attribute.qname.namespace == namespace:
                return attribute.value
        return None

    @property
    def duplicate_element_names(self) -> tuple[str, ...]:
        counts = Counter(e.name for e in self.elements if e.name is not None)
        return tuple(sorted(name for name, count in counts.items() if count > 1))

    @cached_property
    def id_index(self) -> dict[str, tuple[ElementDeclaration, ...]]:
        """Global element declarations by id (several for a duplicated id)."""
        index: dict[str, tuple[ElementDeclaration, ...]] = {}
        for declaration in self.elements:
            if declaration.id is not None:
                key = declaration.id.strip(" \t\r\n")  # xs:ID collapses whitespace
                index[key] = (*index.get(key, ()), declaration)
        return index

    @cached_property
    def id_owners(self) -> dict[str, tuple[str, ...]]:
        """Every id in the document, with the Clark names of the elements that carry it."""
        owners: dict[str, tuple[str, ...]] = {}
        for value, name in self.ids:
            owners[value] = (*owners.get(value, ()), name)
        return owners

    def element_by_id(self, element_id: str) -> ElementDeclaration | None:
        """The first global element declaration with this id."""
        found = self.id_index.get(element_id, ())
        return found[0] if found else None


class _SchemaParser(SecureXmlParser):
    def _check_root(self, qname: QName) -> None:
        if (qname.namespace, qname.local) != (XS, "schema"):
            raise self.error(
                "not_a_schema", f"the root is {qname.clark}, not xs:schema", self._line()
            )


def _qname_attr(element: RawElement, local: str) -> QNameValue | None:
    value = element.attribute(local)
    return None if value is None else qname_value(value, element.namespaces)


def type_derivation(element: RawElement) -> tuple[str | None, QNameValue | None]:
    """A type definition's own derivation and base (XML Schema 1.0 Structures 3.4 and 3.14).

    - A complex type derives through its ``simpleContent`` or ``complexContent`` child.
      Without either, nothing is reported. Types nested in its content model belong to
      those nested elements and are ignored.
    - A simple type derives by its own ``restriction``, ``list`` or ``union`` child. A
      list or union has no single base, so ``base`` is None.
    """
    holder: RawElement | None = element
    if element.qname.local == "complexType":
        holder = next(
            (
                c for c in element.elements
                if c.qname.namespace == XS and c.qname.local in ("simpleContent", "complexContent")
            ),
            None,
        )  # fmt: skip
    if holder is None:
        return None, None
    for child in holder.elements:
        if child.qname.namespace != XS:
            continue
        if child.qname.local in ("restriction", "extension"):
            return child.qname.local, _qname_attr(child, "base")
        if child.qname.local in ("list", "union"):
            return child.qname.local, None
    return None, None


def _ids(root: RawElement) -> tuple[tuple[str, str], ...]:
    found: list[tuple[str, str]] = []
    stack = [root]
    while stack:
        element = stack.pop()
        value = element.attribute("id")
        if value is not None:
            found.append((value.strip(" \t\r\n"), element.qname.clark))
        stack.extend(reversed(element.elements))
    return tuple(found)


def _schema(parser: _SchemaParser) -> RawSchema:
    root_node = parser.finish_parse()
    root = parser.document_element
    if root is None:  # unreachable: finish_parse raises first
        raise parser.error("empty_document", "no root element", None)
    target = root.attribute("targetNamespace")
    imports: list[SchemaImport] = []
    refs: list[SchemaLinkbaseRef] = []
    role_types: list[RawElement] = []
    arcrole_types: list[RawElement] = []
    elements: list[ElementDeclaration] = []
    types: list[TypeDefinition] = []
    other: list[RawElement] = []
    appinfo_other: list[RawElement] = []
    for order, child in enumerate(root.elements):
        ns, local = child.qname.namespace, child.qname.local
        if ns == XS and local in ("import", "include", "redefine"):
            kind: Literal["import", "include", "redefine"] = (
                "import" if local == "import" else "include" if local == "include" else "redefine"
            )
            imports.append(
                SchemaImport(
                    kind, child.attribute("namespace"), child.attribute("schemaLocation"), child
                )
            )
        elif ns == XS and local == "element":
            name = child.attribute("name")
            elements.append(
                ElementDeclaration(
                    order=order,
                    name=name,
                    qname=None if name is None else QName(None, name, target),
                    id=child.attribute("id"),
                    type=_qname_attr(child, "type"),
                    substitution_group=_qname_attr(child, "substitutionGroup"),
                    abstract=child.attribute("abstract"),
                    nillable=child.attribute("nillable"),
                    period_type=child.attribute("periodType", XBRLI),
                    balance=child.attribute("balance", XBRLI),
                    typed_domain_ref=child.attribute("typedDomainRef", XBRLDT),
                    attributes=child.attributes,
                    element=child,
                    line=child.line,
                )
            )
        elif ns == XS and local in ("complexType", "simpleType"):
            name = child.attribute("name")
            derivation, base = type_derivation(child)
            type_kind: Literal["complexType", "simpleType"] = (
                "complexType" if local == "complexType" else "simpleType"
            )
            types.append(
                TypeDefinition(
                    order,
                    type_kind,
                    name,
                    None if name is None else QName(None, name, target),
                    derivation,
                    base,
                    child,
                    child.line,
                )
            )
        elif ns == XS and local == "annotation":
            appinfos = [c for c in child.elements if c.qname.clark == f"{{{XS}}}appinfo"]
            for item in (i for appinfo in appinfos for i in appinfo.elements):
                name = (item.qname.namespace, item.qname.local)
                if name == (LINK, "linkbaseRef"):
                    refs.append(
                        SchemaLinkbaseRef(
                            item.attribute("href", XLINK),
                            item.attribute("role", XLINK),
                            item.attribute("arcrole", XLINK),
                            item,
                        )
                    )
                elif name == (LINK, "roleType"):
                    role_types.append(item)
                elif name == (LINK, "arcroleType"):
                    arcrole_types.append(item)
                else:
                    appinfo_other.append(item)  # an embedded linkbase, or anything else
            if len(appinfos) != len(child.elements):
                other.append(child)  # documentation or other content next to appinfo
        else:
            other.append(child)
    return RawSchema(
        sha256=parser.hasher.hexdigest(),
        byte_size=parser.size,
        target_namespace=target,
        root_attributes=root_node.attributes,
        namespaces=tuple(parser.namespaces),
        imports=tuple(imports),
        linkbase_refs=tuple(refs),
        appinfo_other=tuple(appinfo_other),
        role_types=tuple(role_types),
        arcrole_types=tuple(arcrole_types),
        elements=tuple(elements),
        types=tuple(types),
        other_top_level=tuple(other),
        processing_instructions=tuple(parser.instructions),
        ids=_ids(root),
    )


def read_schema_chunks(chunks: Iterable[bytes], limits: ReadLimits | None = None) -> RawSchema:
    parser = _SchemaParser(limits or ReadLimits(), SchemaReadError)
    feed_all(parser, chunks)
    return _schema(parser)


def read_schema_bytes(data: bytes, limits: ReadLimits | None = None) -> RawSchema:
    limits = limits or ReadLimits()
    check_size(data, limits, SchemaReadError)
    return read_schema_chunks([data], limits)


def read_schema_file(
    path: Path, limits: ReadLimits | None = None, *, chunk_size: int = 1024 * 1024
) -> RawSchema:
    with path.open("rb") as handle:
        return read_schema_chunks(iter(lambda: handle.read(chunk_size), b""), limits)
