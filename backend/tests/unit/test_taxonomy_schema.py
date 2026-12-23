"""The offline taxonomy schema reader. Expectations are hand-written from the fixtures."""

from __future__ import annotations

import hashlib
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from weekly_intel.extract.schema import (
    RawSchema,
    SchemaReadError,
    read_schema_bytes,
    read_schema_file,
)
from weekly_intel.extract.xmlsafe import QName, ReadLimits

TAX = Path(__file__).resolve().parents[1] / "fixtures" / "taxonomy" / "synthetic"
XS = "http://www.w3.org/2001/XMLSchema"
XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDT = "http://xbrl.org/2005/xbrldt"
SYN = "http://synthetic.example/2025"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    attempts: list[str] = []

    def refuse(*args: object, **kwargs: object) -> None:
        attempts.append(repr(args)[:80])
        raise OSError("network blocked by test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    yield attempts
    assert attempts == []


def ext() -> RawSchema:
    return read_schema_file(TAX / "syn-2025.xsd")


def test_identity_target_namespace_and_root() -> None:
    path = TAX / "syn-2025.xsd"
    schema = read_schema_file(path)

    assert schema.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert schema.target_namespace == SYN
    assert schema.root_attribute("elementFormDefault") == "qualified"


def test_imports_and_includes_keep_their_locations_and_are_not_fetched() -> None:
    schema = ext()

    assert [(i.kind, i.namespace, i.location) for i in schema.imports] == [
        ("import", XBRLI, "http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd"),
        ("import", "http://fasb.org/us-gaap/2024", "standard-mini.xsd"),
        ("include", None, "syn-2025-extra.xsd"),
    ]


def test_linkbase_refs_and_role_types_in_appinfo() -> None:
    schema = ext()

    assert [(r.href, r.role) for r in schema.linkbase_refs] == [
        ("syn-2025_def.xml", "http://www.xbrl.org/2003/role/definitionLinkbaseRef"),
        ("syn-2025_lab.xml", "http://www.xbrl.org/2003/role/labelLinkbaseRef"),
    ]
    (role,) = schema.role_types
    assert role.attribute("roleURI") == "http://synthetic.example/role/Segments"


def test_element_declarations_keep_every_xbrl_attribute_as_written() -> None:
    by_id = {e.id: e for e in ext().elements}

    axis = by_id["syn_ContractIdAxis"]
    assert axis.qname == QName(None, "ContractIdAxis", SYN)
    assert axis.substitution_group is not None
    assert axis.substitution_group.qname == QName("xbrldt", "dimensionItem", XBRLDT)
    assert (axis.abstract, axis.period_type, axis.typed_domain_ref) == (
        "true",
        "duration",
        "#syn_ContractId",
    )
    ratio = by_id["syn_Ratio"]
    assert ratio.type is not None
    assert ratio.type.qname == QName("syn", "ratioItemType", SYN)
    assert (ratio.period_type, ratio.balance, ratio.nillable) == ("instant", None, "true")
    domain_element = by_id["syn_ContractId"]
    assert domain_element.substitution_group is None
    assert domain_element.type is not None
    assert domain_element.type.qname == QName("xs", "integer", XS)


def test_declarations_are_kept_in_document_order_including_duplicates() -> None:
    schema = ext()

    assert [e.name for e in schema.elements] == [
        "ComputeMember", "GraphicsMember", "ProductAxis", "ProductDomain", "ContractIdAxis",
        "ContractId", "Ratio", "Duplicate", "Duplicate", "Shadowed", "Unbound",
    ]  # fmt: skip
    assert schema.duplicate_element_names == ("Duplicate",)
    first, second = (e for e in schema.elements if e.name == "Duplicate")
    assert (first.balance, first.period_type) == ("debit", "duration")
    assert (second.balance, second.period_type) == (None, "instant")


def test_a_type_qname_resolves_in_its_own_scope_and_an_unbound_one_is_flagged() -> None:
    by_name = {e.name: e for e in ext().elements}

    shadowed = by_name["Shadowed"].type
    unbound = by_name["Unbound"].type
    assert shadowed is not None
    assert unbound is not None
    assert shadowed.qname == QName("syn", "ratioItemType", "urn:shadow")  # local xmlns:syn
    assert (unbound.lexical, unbound.qname, unbound.error) == (
        "nope:thingItemType",
        None,
        "unbound_prefix",
    )


def test_named_types_keep_their_derivation() -> None:
    (ratio,) = ext().types

    assert (ratio.kind, ratio.name, ratio.derivation) == (
        "complexType",
        "ratioItemType",
        "restriction",
    )
    assert ratio.base is not None
    assert ratio.base.qname == QName("xbrli", "decimalItemType", XBRLI)


def test_the_standard_stand_in_declares_a_dimension_and_a_hypercube() -> None:
    schema = read_schema_file(TAX / "standard-mini.xsd")

    groups = {e.name: e.substitution_group.lexical for e in schema.elements if e.substitution_group}
    assert groups == {
        "Revenues": "xbrli:item",
        "StatementBusinessSegmentsAxis": "xbrldt:dimensionItem",
        "SegmentDomain": "xbrli:item",
        "StatementTable": "xbrldt:hypercubeItem",
    }
    assert schema.element_by_id("us-gaap_Revenues") is not None
    assert schema.element_by_id("nope") is None


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"", "empty_document"),
        (b"<xs:schema xmlns:xs='http://www.w3.org/2001/XMLSchema'>", "malformed_xml"),
        (b"<schema/>", "not_a_schema"),
        (
            b"<?xml version='1.0'?><!DOCTYPE s [<!ENTITY e SYSTEM 'file:///etc/passwd'>]>"
            b"<xs:schema xmlns:xs='http://www.w3.org/2001/XMLSchema'>&e;</xs:schema>",
            "doctype_forbidden",
        ),
    ],
)
def test_bad_schema_documents_fail_closed(data: bytes, code: str) -> None:
    with pytest.raises(SchemaReadError) as raised:
        read_schema_bytes(data)

    assert raised.value.code == code


def test_schema_limits_apply() -> None:
    data = (TAX / "syn-2025.xsd").read_bytes()

    with pytest.raises(SchemaReadError) as raised:
        read_schema_bytes(data, ReadLimits(max_elements=5))

    assert raised.value.code == "too_many_elements"


def test_reading_a_schema_is_deterministic() -> None:
    data = (TAX / "syn-2025.xsd").read_bytes()

    assert read_schema_bytes(data) == read_schema_bytes(data)
