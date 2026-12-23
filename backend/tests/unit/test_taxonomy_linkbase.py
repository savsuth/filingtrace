"""Offline linkbase reading and the C7/D35 dimension-default investigation.

Expectations are hand-written from tests/fixtures/taxonomy/synthetic/syn-2025_def.xml.
Nothing here decides which default member applies: the report stays unresolved.
"""

from __future__ import annotations

import hashlib
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from weekly_intel.extract.dimension_defaults import (
    DIMENSION_DEFAULT,
    TAXONOMY_CHECKS,
    investigate_dimension_defaults,
)
from weekly_intel.extract.linkbase import (
    LinkbaseReadError,
    RawLinkbase,
    find_cycles,
    read_linkbase_bytes,
    read_linkbase_file,
    relationships,
    resolve_endpoint,
)
from weekly_intel.extract.schema import RawSchema, read_schema_file
from weekly_intel.extract.xmlsafe import QName, ReadLimits

TAX = Path(__file__).resolve().parents[1] / "fixtures" / "taxonomy" / "synthetic"
ROLE = "http://synthetic.example/role/"
DIM = "http://xbrl.org/int/dim/arcrole/"
GAAP = "http://fasb.org/us-gaap/2024"
SYN = "http://synthetic.example/2025"
XBRLDT = "http://xbrl.org/2005/xbrldt"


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


def definition() -> RawLinkbase:
    return read_linkbase_file(TAX / "syn-2025_def.xml")


def schemas() -> dict[str, RawSchema]:
    return {
        "standard-mini.xsd": read_schema_file(TAX / "standard-mini.xsd"),
        "syn-2025.xsd": read_schema_file(TAX / "syn-2025.xsd"),
    }


# ---- Reading ----


def test_extended_links_keep_role_locators_and_arcs_in_order() -> None:
    linkbase = definition()

    assert [
        (lk.role, len(lk.locators), len(lk.resources), len(lk.arcs)) for lk in linkbase.links
    ] == [
        (ROLE + "Segments", 9, 0, 12),
        (ROLE + "Other", 2, 0, 1),
        (ROLE + "Cycle", 3, 0, 3),
        (ROLE + "Segments", 2, 0, 1),
    ]
    assert [r.attribute("roleURI") for r in linkbase.role_refs] == [ROLE + "Segments"]
    assert [r.attribute("arcroleURI") for r in linkbase.arcrole_refs] == [DIM + "dimension-default"]


def test_arcs_keep_arcrole_order_use_priority_and_xbrldt_attributes_as_written() -> None:
    arcs = definition().links[0].arcs

    first = arcs[0]
    assert (first.arcrole, first.from_label, first.to_label, first.order_attr) == (
        DIM + "all", "Revenues", "Table", "1",
    )  # fmt: skip
    assert first.attribute("contextElement", XBRLDT) == "segment"
    assert first.attribute("closed", XBRLDT) == "true"
    prohibited = arcs[8]
    assert (prohibited.arcrole, prohibited.use, prohibited.priority) == (
        DIM + "dimension-default", "prohibited", "1",
    )  # fmt: skip
    assert (arcs[6].use, arcs[6].priority) == (None, None)


def test_locators_keep_href_document_and_fragment() -> None:
    locator = definition().links[0].locators[2]

    assert (locator.label, locator.href) == (
        "SegmentAxis",
        "standard-mini.xsd#us-gaap_StatementBusinessSegmentsAxis",
    )


def test_xlink_attributes_are_found_by_namespace_whatever_the_prefix() -> None:
    data = (
        b'<lb:linkbase xmlns:lb="http://www.xbrl.org/2003/linkbase" '
        b'xmlns:xl="http://www.w3.org/1999/xlink">'
        b'<lb:definitionLink xl:type="extended" xl:role="urn:r">'
        b'<lb:loc xl:type="locator" xl:href="a.xsd#x" xl:label="X"/>'
        b'<lb:loc xl:type="locator" xl:href="a.xsd#y" xl:label="Y"/>'
        b'<lb:definitionArc xl:type="arc" xl:arcrole="urn:ar" xl:from="X" xl:to="Y"/>'
        b"</lb:definitionLink></lb:linkbase>"
    )

    (link,) = read_linkbase_bytes(data).links
    assert (link.role, link.arcs[0].arcrole, link.arcs[0].to_label) == ("urn:r", "urn:ar", "Y")


# ---- Relationships ----


def test_every_arc_becomes_relationships_and_missing_labels_are_kept() -> None:
    rels = relationships(definition())

    assert len(rels) == 17  # each label is unique within its link here
    missing = [r for r in rels if r.problems]
    assert [(r.arc.to_label, r.target, r.problems) for r in missing] == [
        ("NoSuchLabel", None, ("to_label_missing",))
    ]


def test_a_label_shared_by_two_locators_fans_out() -> None:
    data = (
        b'<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" '
        b'xmlns:xlink="http://www.w3.org/1999/xlink">'
        b'<link:definitionLink xlink:type="extended" xlink:role="urn:r">'
        b'<link:loc xlink:type="locator" xlink:href="a.xsd#p" xlink:label="P"/>'
        b'<link:loc xlink:type="locator" xlink:href="a.xsd#c1" xlink:label="C"/>'
        b'<link:loc xlink:type="locator" xlink:href="a.xsd#c2" xlink:label="C"/>'
        b'<link:definitionArc xlink:type="arc" xlink:arcrole="urn:ar" xlink:from="P" xlink:to="C"/>'
        b"</link:definitionLink></link:linkbase>"
    )

    rels = relationships(read_linkbase_bytes(data))

    assert [
        (r.source.href if r.source else None, r.target.href if r.target else None) for r in rels
    ] == [
        ("a.xsd#p", "a.xsd#c1"),
        ("a.xsd#p", "a.xsd#c2"),
    ]


def test_endpoints_resolve_only_through_supplied_schemas() -> None:
    rels = relationships(definition())
    by_to = {r.arc.to_label: r.target for r in rels if r.link_index == 0 and r.target is not None}
    axis_end, missing_end = by_to["SegmentAxis"], by_to["MissingId"]
    assert axis_end is not None
    assert missing_end is not None

    axis = resolve_endpoint(axis_end, schemas())
    missing = resolve_endpoint(missing_end, schemas())
    unsupplied = resolve_endpoint(axis_end, {})

    assert (axis.qname, axis.problem) == (QName(None, "StatementBusinessSegmentsAxis", GAAP), None)
    assert (missing.qname, missing.problem) == (None, "fragment_not_found")
    assert (unsupplied.qname, unsupplied.problem) == (None, "schema_not_supplied")


def test_an_xpointer_fragment_is_unsupported_not_guessed() -> None:
    rels = relationships(definition())
    xptr = next(r for r in rels if r.arc.to_label == "XPtr")

    assert xptr.target is not None
    assert resolve_endpoint(xptr.target, schemas()).problem == "fragment_unsupported"


def test_hrefs_resolve_against_the_linkbase_location_as_strings_only() -> None:
    location = "https://www.sec.gov/Archives/edgar/data/1/000000000125000001/syn-2025_def.xml"
    linkbase = read_linkbase_bytes((TAX / "syn-2025_def.xml").read_bytes(), location=location)

    target = relationships(linkbase)[1].target  # Table -> SegmentAxis (standard stand-in)
    assert target is not None
    assert target.document == (
        "https://www.sec.gov/Archives/edgar/data/1/000000000125000001/standard-mini.xsd"
    )


def test_cycles_are_found_per_role_and_reported_not_broken() -> None:
    cycles = find_cycles(relationships(definition()), DIM + "domain-member", schemas())

    assert cycles == ((ROLE + "Cycle", (f"{{{SYN}}}ComputeMember", f"{{{SYN}}}GraphicsMember")),)


# ---- The dimension-default investigation (C7 / D35) ----


def test_every_dimension_default_arc_is_evidence_prohibited_and_duplicates_included() -> None:
    report = investigate_dimension_defaults([definition()], schemas())

    assert [
        (e.link_role, e.dimension.lexical(), e.member.lexical(), e.use) for e in report.evidence
    ] == [
        (
            ROLE + "Segments",
            f"{{{GAAP}}}StatementBusinessSegmentsAxis",
            f"{{{GAAP}}}SegmentDomain",
            None,
        ),
        (
            ROLE + "Segments",
            f"{{{GAAP}}}StatementBusinessSegmentsAxis",
            f"{{{GAAP}}}SegmentDomain",
            None,
        ),
        (
            ROLE + "Segments",
            f"{{{GAAP}}}StatementBusinessSegmentsAxis",
            f"{{{GAAP}}}SegmentDomain",
            "prohibited",
        ),
        (ROLE + "Segments", f"{{{SYN}}}ProductAxis", f"{{{SYN}}}ProductDomain", None),
        (ROLE + "Segments", f"{{{SYN}}}ProductAxis", "unresolved:syn-2025.xsd#syn_Missing", None),
        (
            ROLE + "Other",
            f"{{{GAAP}}}StatementBusinessSegmentsAxis",
            f"{{{SYN}}}ComputeMember",
            None,
        ),
        (ROLE + "Segments", f"{{{SYN}}}ProductAxis", f"{{{SYN}}}GraphicsMember", None),
    ]


def test_observations_describe_the_evidence_without_choosing_a_default() -> None:
    report = investigate_dimension_defaults([definition()], schemas())

    by_dimension: dict[str, set[str]] = {}
    for observation in report.observations:
        by_dimension.setdefault(observation.dimension, set()).add(observation.code)
    assert by_dimension == {
        f"{{{GAAP}}}StatementBusinessSegmentsAxis": {
            "duplicate_arcs", "prohibited_arc", "multiple_roles", "conflicting_members",
        },
        f"{{{SYN}}}ProductAxis": {
            "unresolved_member", "conflicting_members", "conflicting_members_in_role",
        },
    }  # fmt: skip
    assert report.status == "unresolved"
    assert report.open_questions
    assert not hasattr(report, "defaults")


def test_without_the_schemas_every_endpoint_is_unresolved_evidence() -> None:
    report = investigate_dimension_defaults([definition()], {})

    assert len(report.evidence) == 7
    assert all(e.dimension.problem == "schema_not_supplied" for e in report.evidence)
    assert {o.code for o in report.observations} >= {"unresolved_dimension", "unresolved_member"}


def test_the_dimension_default_arcrole_is_the_dimensions_1_0_uri() -> None:
    assert DIMENSION_DEFAULT == "http://xbrl.org/int/dim/arcrole/dimension-default"


def test_taxonomy_checks_remain_unresolved_because_a_parser_exists() -> None:
    assert {c.id for c in TAXONOMY_CHECKS} == {"C7/D35", "D7/D9", "item-types/D2"}
    assert all(c.status == "unresolved" for c in TAXONOMY_CHECKS)
    assert all(c.needs for c in TAXONOMY_CHECKS)


# ---- Security and failure ----


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"", "empty_document"),
        (b"<link:linkbase xmlns:link='http://www.xbrl.org/2003/linkbase'>", "malformed_xml"),
        (b"<linkbase/>", "not_a_linkbase"),
        (
            b"<!DOCTYPE l SYSTEM 'http://example.com/l.dtd'>"
            b"<link:linkbase xmlns:link='http://www.xbrl.org/2003/linkbase'/>",
            "doctype_forbidden",
        ),
        (
            b"<link:linkbase xmlns:link='http://www.xbrl.org/2003/linkbase'><zz:x/></link:linkbase>",
            "unbound_prefix",
        ),
    ],
)
def test_bad_linkbases_fail_closed(data: bytes, code: str) -> None:
    with pytest.raises(LinkbaseReadError) as raised:
        read_linkbase_bytes(data)

    assert raised.value.code == code


def test_linkbase_limits_apply() -> None:
    with pytest.raises(LinkbaseReadError) as raised:
        read_linkbase_bytes((TAX / "syn-2025_def.xml").read_bytes(), limits=ReadLimits(max_depth=2))

    assert raised.value.code == "too_deep"


def test_reading_and_investigating_are_deterministic() -> None:
    data = (TAX / "syn-2025_def.xml").read_bytes()

    assert read_linkbase_bytes(data) == read_linkbase_bytes(data)
    first = investigate_dimension_defaults([read_linkbase_bytes(data)], schemas())
    second = investigate_dimension_defaults([read_linkbase_bytes(data)], schemas())
    assert first == second


# ---- Fixture provenance and isolation ----

BANNER = b"<!-- SYNTHETIC fixture for weekly-intel tests. Hand-written; not SEC data. -->"


def test_taxonomy_fixtures_are_listed_pinned_and_marked_synthetic() -> None:
    root = TAX.parent
    manifest = yaml.safe_load((root / "manifest.yaml").read_text(encoding="utf-8"))
    rows = {row["file"]: row for row in manifest["fixtures"]}

    on_disk = sorted(
        str(p.relative_to(root)) for p in root.rglob("*") if p.suffix in (".xsd", ".xml")
    )
    assert sorted(rows) == on_disk
    for name, row in rows.items():
        data = (root / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == row["sha256"], name
        assert row["provenance"] == "synthetic"
        assert BANNER in data, name
