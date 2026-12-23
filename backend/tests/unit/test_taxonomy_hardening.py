"""Adversarial tests for the taxonomy readers and the taxonomy set.

Every expectation is written by hand from the specifications or from the inline
documents. Each test names the defect or rule it guards.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from weekly_intel.extract.linkbase import (
    cycles_across_target_roles,
    find_cycles,
    read_linkbase_bytes,
    relationships,
    resolve_endpoint,
)
from weekly_intel.extract.locations import resolve_href
from weekly_intel.extract.schema import read_schema_bytes
from weekly_intel.extract.taxonomy_set import build_taxonomy_set, documents_from_directory

XS = "http://www.w3.org/2001/XMLSchema"
XBRLI = "http://www.xbrl.org/2003/instance"
NS = f'xmlns:xs="{XS}" xmlns:xbrli="{XBRLI}"'
LINK_NS = (
    'xmlns:link="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink" '
    'xmlns:xbrldt="http://xbrl.org/2005/xbrldt"'
)
AR = "urn:arcrole:x"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    attempts: list[str] = []

    def refuse(*args: object, **kwargs: object) -> None:
        attempts.append(repr(args)[:80])
        raise OSError("network blocked by test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    yield
    assert attempts == []


def schema(body: str, target: str = "urn:e", extra: str = "") -> bytes:
    return (
        f'<xs:schema {NS} xmlns:e="{target}" targetNamespace="{target}" {extra}>{body}</xs:schema>'
    ).encode()


def linkbase(body: str) -> bytes:
    return f"<link:linkbase {LINK_NS}>{body}</link:linkbase>".encode()


def loc(href: str, label: str) -> str:
    return f'<link:loc xlink:type="locator" xlink:href="{href}" xlink:label="{label}"/>'


def arc(frm: str | None, to: str | None, extra: str = "", arcrole: str = AR) -> str:
    ends = (f' xlink:from="{frm}"' if frm else "") + (f' xlink:to="{to}"' if to else "")
    return f'<link:definitionArc xlink:type="arc" xlink:arcrole="{arcrole}"{ends} {extra}/>'


def dlink(role: str, *children: str) -> str:
    return (
        f'<link:definitionLink xlink:type="extended" xlink:role="{role}">'
        + "".join(children)
        + "</link:definitionLink>"
    )


# ---- Locations: never the wrong document ----


@pytest.mark.parametrize(
    ("base", "href", "document", "fragment", "problem"),
    [
        ("ext.xsd", "std.xsd#a", "std.xsd", "a", None),
        ("a/b/ext.xsd", "../std.xsd", "a/std.xsd", None, None),
        ("a/b/ext.xsd", "./sub/../std.xsd", "a/b/std.xsd", None, None),
        ("ext.xsd", "../std.xsd#a", None, "a", "outside_root"),  # not silently std.xsd
        ("a/ext.xsd", "../../std.xsd", None, None, "outside_root"),
        ("ext.xsd", "#local", "ext.xsd", "local", None),
        ("ext.xsd", "", "ext.xsd", None, None),
        ("a/ext.xsd", "std.xsd?v=1#x", "a/std.xsd?v=1", "x", None),
        ("a/ext.xsd", "my%20file.xsd", "a/my%20file.xsd", None, None),
        ("a/ext.xsd", "..\\std.xsd", None, None, "invalid_href"),
        ("https://x.org/a/ext.xsd", "../std.xsd", "https://x.org/std.xsd", None, None),
        ("https://x.org/ext.xsd", "../std.xsd", "https://x.org/std.xsd", None, None),  # RFC 3986
        ("a/ext.xsd", "https://y.org/z.xsd#i", "https://y.org/z.xsd", "i", None),
        ("a/ext.xsd", "/root.xsd", None, None, "outside_root"),
    ],
)
def test_hrefs_resolve_without_clamping_or_rewriting(
    base: str, href: str, document: str | None, fragment: str | None, problem: str | None
) -> None:
    resolved = resolve_href(base, href)

    assert (resolved.document, resolved.fragment, resolved.problem) == (document, fragment, problem)


def test_a_reference_outside_the_set_root_does_not_match_a_document_inside_it() -> None:
    documents = {
        "ext.xsd": schema('<xs:import namespace="urn:s" schemaLocation="../std.xsd"/>'),
        "std.xsd": schema('<xs:element name="X"/>', target="urn:s"),
    }

    tax = build_taxonomy_set(documents, entry_points=["ext.xsd"])

    assert ("missing_document", "ext.xsd", "../std.xsd") in {
        (f.code, f.location, f.subject) for f in tax.findings
    }
    assert "std.xsd" not in {d.location for d in tax.documents}


def test_document_locations_must_be_urls_or_posix_relative_paths() -> None:
    for bad in ("C:\\tax\\ext.xsd", "a\\b.xsd", "", "/abs/ext.xsd", "../up.xsd"):
        with pytest.raises(ValueError, match="location"):
            build_taxonomy_set({bad: b""}, entry_points=[])


def test_directory_keys_are_posix_uri_references(tmp_path: Path) -> None:
    (tmp_path / "sub dir").mkdir()
    (tmp_path / "sub dir" / "a.xsd").write_bytes(b"x")

    assert list(documents_from_directory(tmp_path)) == ["sub%20dir/a.xsd"]


# ---- Type derivation: the declaration's own derivation only ----


def test_a_nested_element_type_is_not_taken_as_the_outer_types_base() -> None:
    body = (
        '<xs:complexType name="Outer"><xs:sequence><xs:element name="Inner"><xs:simpleType>'
        '<xs:restriction base="xs:integer"/></xs:simpleType></xs:element></xs:sequence>'
        "</xs:complexType>"
        '<xs:element name="X" type="e:Outer"/>'
    )
    schema_doc = read_schema_bytes(schema(body))

    assert (schema_doc.types[0].derivation, schema_doc.types[0].base) == (None, None)
    concept = build_taxonomy_set({"e.xsd": schema(body)}, ["e.xsd"]).resolve_concept("urn:e", "X")
    assert (concept.type_terminal, [s.status for s in concept.type_chain]) == (
        "no_base",
        ["declared"],
    )


@pytest.mark.parametrize(
    ("definition", "derivation"),
    [
        ('<xs:list itemType="xs:decimal"/>', "list"),
        ('<xs:union memberTypes="xs:decimal xs:string"/>', "union"),
    ],
)
def test_list_and_union_types_are_not_a_single_base(definition: str, derivation: str) -> None:
    body = f'<xs:simpleType name="T">{definition}</xs:simpleType><xs:element name="X" type="e:T"/>'

    (kind,) = read_schema_bytes(schema(body)).types
    concept = build_taxonomy_set({"e.xsd": schema(body)}, ["e.xsd"]).resolve_concept("urn:e", "X")

    assert (kind.derivation, kind.base) == (derivation, None)
    assert concept.type_terminal == derivation


def test_complex_content_extension_is_a_derivation() -> None:
    body = (
        '<xs:complexType name="T"><xs:complexContent><xs:extension base="xs:anyType"/>'
        "</xs:complexContent></xs:complexType>"
    )

    (kind,) = read_schema_bytes(schema(body)).types
    assert kind.derivation == "extension"
    assert kind.base is not None
    assert kind.base.lexical == "xs:anyType"


# ---- Schema content is not dropped ----


def test_unrecognised_appinfo_is_kept_next_to_a_linkbase_ref() -> None:
    body = (
        "<xs:annotation><xs:appinfo>"
        '<link:linkbaseRef xlink:type="simple" xlink:href="l.xml"/>'
        '<link:linkbase><link:definitionLink xlink:type="extended" xlink:role="urn:r"/>'
        "</link:linkbase><custom xmlns='urn:custom'/>"
        "</xs:appinfo></xs:annotation>"
    )
    doc = read_schema_bytes(schema(body, extra=LINK_NS))

    assert [r.href for r in doc.linkbase_refs] == ["l.xml"]
    assert [e.qname.local for e in doc.appinfo_other] == ["linkbase", "custom"]


def test_an_embedded_linkbase_is_read_against_its_schema() -> None:
    link = (
        '<link:definitionLink xlink:type="extended" xlink:role="urn:role">'
        f"{loc('#e_A', 'a')}{loc('#e_B', 'b')}"
        f'<link:definitionArc xlink:type="arc" xlink:arcrole="{AR}" xlink:from="a" xlink:to="b"/>'
        "</link:definitionLink>"
    )
    body = (
        f"<xs:annotation><xs:appinfo><link:linkbase>{link}</link:linkbase></xs:appinfo>"
        '</xs:annotation><xs:element id="e_A" name="A"/><xs:element id="e_B" name="B"/>'
    )

    tax = build_taxonomy_set({"e.xsd": schema(body, extra=LINK_NS)}, ["e.xsd"])

    assert ("embedded_linkbase", "e.xsd") in {(f.code, f.location) for f in tax.findings}
    [relationship] = tax.relationships()
    assert relationship.source is not None
    assert relationship.target is not None
    ends = [tax.resolve(e).lexical() for e in (relationship.source, relationship.target)]
    assert ends == ["{urn:e}A", "{urn:e}B"]


def test_duplicate_xml_ids_within_a_document_are_reported() -> None:
    body = '<xs:element id="i" name="A"/><xs:element id="i" name="B"/>'

    tax = build_taxonomy_set({"e.xsd": schema(body)}, ["e.xsd"])

    assert ("duplicate_id", "e.xsd", "i") in {(f.code, f.location, f.subject) for f in tax.findings}


# ---- Linkbase relationships ----


def test_an_arc_without_from_or_to_does_not_match_unlabelled_locators() -> None:
    unlabelled = '<link:loc xlink:type="locator" xlink:href="s.xsd#a"/>'
    data = linkbase(dlink("urn:r", unlabelled, loc("s.xsd#b", "B"), arc(None, "B"), arc("B", None)))

    rels = relationships(read_linkbase_bytes(data))

    assert [(r.source, r.problems) for r in rels if r.source is None] == [
        (None, ("from_label_missing",))
    ]
    assert [(r.target, r.problems) for r in rels if r.target is None] == [
        (None, ("to_label_missing",))
    ]


def test_ids_that_exist_on_other_elements_are_not_reported_as_absent() -> None:
    body = (
        "<xs:annotation><xs:appinfo><link:roleType id='R' roleURI='urn:r'/>"
        "</xs:appinfo></xs:annotation><xs:element id='E' name='X'/>"
    )
    data = linkbase(dlink("urn:r", loc("s.xsd#R", "R"), loc("s.xsd#E", "E"), arc("E", "R")))
    (rel,) = relationships(read_linkbase_bytes(data))
    schemas = {"s.xsd": read_schema_bytes(schema(body, extra=LINK_NS))}

    assert rel.target is not None
    assert resolve_endpoint(rel.target, schemas).problem == "fragment_not_an_element"


def test_cycles_are_components_and_stay_fast_on_dense_graphs() -> None:
    # 14 nodes, every node to every other: far too many simple cycles to enumerate.
    names = [f"N{i:02d}" for i in range(14)]
    children = [loc(f"s.xsd#{n}", n) for n in names]
    children += [arc(a, b) for a in names for b in names if a != b]
    schemas = {
        "s.xsd": read_schema_bytes(
            schema("".join(f'<xs:element id="{n}" name="{n}"/>' for n in names))
        )
    }

    cycles = find_cycles(
        relationships(read_linkbase_bytes(linkbase(dlink("urn:r", *children)))), AR, schemas
    )

    assert cycles == (("urn:r", tuple(f"{{urn:e}}{n}" for n in names)),)


def test_a_self_loop_and_separate_roles_are_separate_cycles() -> None:
    data = linkbase(
        dlink("urn:a", loc("s.xsd#x", "X"), arc("X", "X"))
        + dlink("urn:b", loc("s.xsd#x", "X"), loc("s.xsd#y", "Y"), arc("X", "Y"))
        + dlink("urn:c", loc("s.xsd#x", "X"), loc("s.xsd#y", "Y"), arc("Y", "X"))
    )
    schemas = {
        "s.xsd": read_schema_bytes(
            schema('<xs:element id="x" name="X"/><xs:element id="y" name="Y"/>')
        )
    }
    rels = relationships(read_linkbase_bytes(data))

    assert find_cycles(rels, AR, schemas) == (("urn:a", ("{urn:e}X",)),)  # b and c do not combine


def test_a_cycle_through_target_role_is_reported_separately() -> None:
    # urn:a X -> Y continues in urn:b (targetRole), where Y -> X: a cycle only across roles.
    data = linkbase(
        dlink(
            "urn:a",
            loc("s.xsd#x", "X"),
            loc("s.xsd#y", "Y"),
            arc("X", "Y", 'xbrldt:targetRole="urn:b"'),
        )
        + dlink(
            "urn:b",
            loc("s.xsd#x", "X"),
            loc("s.xsd#y", "Y"),
            arc("Y", "X", 'xbrldt:targetRole="urn:a"'),
        )
    )
    schemas = {
        "s.xsd": read_schema_bytes(
            schema('<xs:element id="x" name="X"/><xs:element id="y" name="Y"/>')
        )
    }
    rels = relationships(read_linkbase_bytes(data))

    assert find_cycles(rels, AR, schemas) == ()
    assert cycles_across_target_roles(rels, AR, schemas) == (
        (("urn:a", "{urn:e}X"), ("urn:b", "{urn:e}Y")),
    )


# ---- Taxonomy-set structure ----


def test_a_long_import_chain_does_not_exhaust_recursion() -> None:
    documents = {
        f"s{i}.xsd": schema(
            f'<xs:import namespace="urn:n{i + 1}" schemaLocation="s{i + 1}.xsd"/>'
            if i < 2999
            else "",
            target=f"urn:n{i}",
        )
        for i in range(3000)
    }

    tax = build_taxonomy_set(documents, entry_points=["s0.xsd"])

    assert len(tax.documents) == 3000
    assert tax.complete


def test_two_entry_points_share_one_dependency_read_once() -> None:
    documents = {
        "a.xsd": schema('<xs:import namespace="urn:s" schemaLocation="std.xsd"/>', target="urn:a"),
        "b.xsd": schema('<xs:import namespace="urn:s" schemaLocation="std.xsd"/>', target="urn:b"),
        "std.xsd": schema('<xs:element name="S" substitutionGroup="xbrli:item"/>', target="urn:s"),
    }

    tax = build_taxonomy_set(documents, entry_points=["b.xsd", "a.xsd"])

    assert [d.location for d in tax.documents] == ["a.xsd", "b.xsd", "std.xsd"]
    assert sum(r.resolved == "std.xsd" for r in tax.references) == 2
    assert tax.resolve_concept("urn:s", "S").classification == "item"


def test_an_include_cycle_is_reported_like_an_import_cycle() -> None:
    documents = {
        "a.xsd": schema('<xs:include schemaLocation="b.xsd"/>'),
        "b.xsd": schema('<xs:include schemaLocation="a.xsd"/>'),
    }

    tax = build_taxonomy_set(documents, entry_points=["a.xsd"])

    assert ("dependency_cycle", "a.xsd -> b.xsd") in {(f.code, f.subject) for f in tax.findings}


def test_identical_bytes_at_two_locations_are_flagged_and_not_merged() -> None:
    same = schema('<xs:element name="S"/>', target="urn:s")
    documents = {
        "e.xsd": schema(
            '<xs:import namespace="urn:s" schemaLocation="http://x.org/s.xsd"/>'
            '<xs:import namespace="urn:s" schemaLocation="https://x.org/s.xsd"/>'
        ),
        "http://x.org/s.xsd": same,
        "https://x.org/s.xsd": same,
    }

    tax = build_taxonomy_set(documents, entry_points=["e.xsd"])

    codes = {(f.code, f.subject) for f in tax.findings}
    assert ("identical_documents", "http://x.org/s.xsd, https://x.org/s.xsd") in codes
    assert tax.resolve_concept("urn:s", "S").status == "ambiguous"  # not silently merged


def test_the_same_id_in_two_documents_resolves_within_its_own_document() -> None:
    documents = {
        "e.xsd": schema(
            '<xs:import namespace="urn:s" schemaLocation="s.xsd"/><xs:element id="i" name="FromE"/>'
        ),
        "s.xsd": schema('<xs:element id="i" name="FromS"/>', target="urn:s"),
        "l.xml": linkbase(dlink("urn:r", loc("e.xsd#i", "E"), loc("s.xsd#i", "S"), arc("E", "S"))),
    }

    tax = build_taxonomy_set(documents, entry_points=["e.xsd", "l.xml"])

    (rel,) = tax.relationships()
    assert rel.source is not None
    assert rel.target is not None
    assert tax.resolve(rel.source).qname == tax.qname("urn:e", "FromE")
    assert tax.resolve(rel.target).qname == tax.qname("urn:s", "FromS")


def test_unusual_but_valid_ids_resolve() -> None:
    documents = {
        "s.xsd": schema('<xs:element id="_a.b-c\u00b7\u00e9" name="X"/>', target="urn:s"),
        "l.xml": linkbase(dlink("urn:r", loc("s.xsd#_a.b-c\u00b7\u00e9", "X"), arc("X", "X"))),
    }

    tax = build_taxonomy_set(documents, entry_points=["l.xml"])

    (rel,) = tax.relationships()
    assert rel.source is not None
    assert tax.resolve(rel.source).qname == tax.qname("urn:s", "X")


def test_a_missing_label_keeps_every_endpoint_on_the_other_side() -> None:
    data = linkbase(
        dlink(
            "urn:r", loc("s.xsd#a", "T"), loc("s.xsd#b", "T"), arc("Gone", "T"), arc("Gone", "Too")
        )
    )

    rels = relationships(read_linkbase_bytes(data))

    assert [(r.source, r.target.href if r.target else None) for r in rels] == [
        (None, "s.xsd#a"),
        (None, "s.xsd#b"),
        (None, None),
    ]


def test_href_whitespace_collapses_and_document_keys_carry_no_fragment() -> None:
    assert resolve_href("a/ext.xsd", "  std.xsd#x \n") == resolve_href("a/ext.xsd", "std.xsd#x")
    with pytest.raises(ValueError, match="location"):
        build_taxonomy_set({"a.xsd#frag": b""}, entry_points=[])


def test_an_id_with_surrounding_whitespace_resolves_like_xs_id() -> None:
    schemas = {"s.xsd": read_schema_bytes(schema('<xs:element id=" i " name="X"/>'))}
    (rel,) = relationships(
        read_linkbase_bytes(linkbase(dlink("urn:r", loc("s.xsd#i", "X"), arc("X", "X"))))
    )

    assert rel.source is not None
    assert resolve_endpoint(rel.source, schemas).problem is None
