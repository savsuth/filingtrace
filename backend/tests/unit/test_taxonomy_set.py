"""The local taxonomy-set resolver. Expectations are hand-written from tests/fixtures/taxonomy/set.

Every document comes from the supplied mapping; a reference to anything else is a
finding. Nothing is fetched, and nothing semantic (D2, D7, D9, D35, C7) is resolved.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from weekly_intel.extract.dimension_defaults import TAXONOMY_CHECKS
from weekly_intel.extract.taxonomy_set import (
    TaxonomySet,
    build_taxonomy_set,
    documents_from_directory,
)

SET = Path(__file__).resolve().parents[1] / "fixtures" / "taxonomy" / "set"
XS = "http://www.w3.org/2001/XMLSchema"
XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDT = "http://xbrl.org/2005/xbrldt"
STD = "http://fasb.org/us-gaap/2024"
EXT = "http://synthetic.example/2025"
TYPES = "http://synthetic.example/2025/types"
INSTANCE_SCHEMA = "http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd"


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


def taxonomy() -> TaxonomySet:
    return build_taxonomy_set(documents_from_directory(SET), entry_points=["ext.xsd"])


# ---- Discovery and dependency resolution ----


def test_the_inventory_holds_every_discovered_supplied_document_sorted() -> None:
    tax = taxonomy()

    assert [(d.location, d.kind) for d in tax.documents] == [
        ("chameleon.xsd", "schema"), ("cyc-1.xsd", "schema"), ("cyc-2.xsd", "schema"),
        ("dup-a.xsd", "schema"), ("dup-b.xsd", "schema"), ("ext-redef.xsd", "schema"),
        ("ext-types.xsd", "schema"), ("ext.xsd", "schema"), ("ext_def.xml", "linkbase"),
        ("ext_pre.xml", "linkbase"), ("mismatch.xsd", "schema"), ("std-a-part.xsd", "schema"),
        ("std-a.xsd", "schema"), ("xbrldt-mini.xsd", "schema"),
    ]  # fmt: skip
    by_location = {d.location: d for d in tax.documents}
    assert by_location["std-a.xsd"].target_namespace == STD
    assert by_location["chameleon.xsd"].target_namespace is None
    assert len(by_location["ext.xsd"].sha256) == 64


def test_references_keep_their_written_and_resolved_locations() -> None:
    refs = [r for r in taxonomy().references if r.source == "ext.xsd"]

    assert [(r.kind, r.raw, r.resolved, r.status) for r in refs] == [
        ("import", "std-a.xsd", "std-a.xsd", "resolved"),
        ("import", "ext-types.xsd", "ext-types.xsd", "resolved"),
        ("import", "dup-a.xsd", "dup-a.xsd", "resolved"),
        ("import", "mismatch.xsd", "mismatch.xsd", "resolved"),
        ("import", "cyc-1.xsd", "cyc-1.xsd", "resolved"),
        ("import", "missing.xsd", "missing.xsd", "missing"),
        ("import", None, None, "no_location"),
        ("redefine", "ext-redef.xsd", "ext-redef.xsd", "resolved"),
        ("linkbaseRef", "ext_def.xml", "ext_def.xml", "resolved"),
        ("linkbaseRef", "ext_pre.xml", "ext_pre.xml", "resolved"),
    ]


def test_findings_name_every_unresolved_dependency_without_inventing_one() -> None:
    blocking = {(f.code, f.location, f.subject) for f in taxonomy().findings if f.blocking}

    assert blocking == {
        ("missing_document", "ext.xsd", "missing.xsd"),
        ("missing_document", "xbrldt-mini.xsd", INSTANCE_SCHEMA),
        ("missing_document", "ext_def.xml", "https://xbrl.example.org/unsupplied-2024.xsd"),
        ("import_without_location", "ext.xsd", "urn:nolocation"),
        ("import_namespace_mismatch", "ext.xsd", "mismatch.xsd"),
        ("redefine_unsupported", "ext.xsd", "ext-redef.xsd"),
        ("chameleon_include", "ext-types.xsd", "chameleon.xsd"),
        ("duplicate_concept", None, "{urn:dup}Same"),
        ("duplicate_type", None, f"{{{TYPES}}}dupType"),
    }


def test_informational_findings_record_cycles_and_shared_namespaces() -> None:
    info = {(f.code, f.subject) for f in taxonomy().findings if not f.blocking}

    assert info == {
        ("dependency_cycle", "cyc-1.xsd -> cyc-2.xsd"),
        ("namespace_in_multiple_documents", STD),
        ("namespace_in_multiple_documents", "urn:dup"),
        ("namespace_in_multiple_documents", EXT),
    }


def test_the_set_is_incomplete_while_anything_blocks() -> None:
    assert taxonomy().complete is False


def test_a_supplied_but_unreferenced_document_is_reported_not_silently_used() -> None:
    documents = documents_from_directory(SET)
    documents["stray.xsd"] = (
        b'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" targetNamespace="urn:stray"/>'
    )

    tax = build_taxonomy_set(documents, entry_points=["ext.xsd"])

    assert "stray.xsd" not in {d.location for d in tax.documents}
    assert ("unreferenced_document", "stray.xsd") in {(f.code, f.subject) for f in tax.findings}


def test_a_missing_entry_point_and_an_unreadable_document_are_findings() -> None:
    tax = build_taxonomy_set(
        {"bad.xsd": b"<xs:schema xmlns:xs='http://www.w3.org/2001/XMLSchema'>", "x.txt": b"<p/>"},
        entry_points=["nope.xsd", "bad.xsd", "x.txt"],
    )

    found = {(f.code, f.subject) for f in tax.findings}
    assert ("missing_document", "nope.xsd") in found
    assert ("document_unreadable", "bad.xsd") in found
    assert ("unsupported_document", "x.txt") in found
    assert tax.documents == ()


def test_resolution_does_not_depend_on_supplied_order() -> None:
    documents = documents_from_directory(SET)
    reversed_documents = dict(reversed(list(documents.items())))

    assert build_taxonomy_set(documents, entry_points=["ext.xsd"]) == build_taxonomy_set(
        reversed_documents, entry_points=["ext.xsd"]
    )


# ---- Concepts, substitution groups and types ----


def test_an_inherited_substitution_group_is_an_item_with_its_full_chain() -> None:
    concept = taxonomy().resolve_concept(EXT, "SegmentRevenue")

    assert (concept.status, concept.location, concept.classification) == (
        "resolved",
        "ext.xsd",
        "item",
    )
    assert [(s.lexical, s.location, s.status) for s in concept.substitution_chain] == [
        ("ext:customItem", "ext.xsd", "declared"),
        ("xbrli:item", None, "spec_anchor"),
    ]
    assert (concept.period_type, concept.balance, concept.declared_in_entry_point) == (
        "duration", "credit", True,
    )  # fmt: skip


def test_a_dimension_item_resolves_through_the_supplied_dimensions_schema() -> None:
    concept = taxonomy().resolve_concept(STD, "StatementBusinessSegmentsAxis")

    assert concept.classification == "item"
    assert [(s.lexical, s.location, s.status) for s in concept.substitution_chain] == [
        ("xbrldt:dimensionItem", "xbrldt-mini.xsd", "declared"),
        ("xbrli:item", None, "spec_anchor"),
    ]
    assert (concept.abstract, concept.declared_in_entry_point) == ("true", False)


def test_an_included_declaration_resolves_to_the_included_document() -> None:
    concept = taxonomy().resolve_concept(STD, "CostOfRevenue")

    assert (concept.status, concept.location, concept.classification) == (
        "resolved", "std-a-part.xsd", "item",
    )  # fmt: skip


def test_the_same_local_name_in_two_namespaces_is_two_concepts() -> None:
    tax = taxonomy()

    standard, extension = tax.resolve_concept(STD, "Revenues"), tax.resolve_concept(EXT, "Revenues")
    assert (standard.location, extension.location) == ("std-a.xsd", "ext.xsd")
    assert standard.balance == extension.balance == "credit"


@pytest.mark.parametrize(
    ("local", "classification", "last_step"),
    [
        ("TupleThing", "tuple", ("xbrli:tuple", "spec_anchor")),
        ("NotConcept", "not_a_concept", None),
        ("Orphan", "unresolved", ("zz:head", "unsupplied")),
        ("SelfHead", "unresolved", ("ext:SelfHead", "cycle")),
    ],
)
def test_only_the_xbrli_item_and_tuple_groups_make_a_concept(
    local: str, classification: str, last_step: tuple[str, str] | None
) -> None:
    concept = taxonomy().resolve_concept(EXT, local)

    assert concept.classification == classification
    chain = concept.substitution_chain
    assert ((chain[-1].lexical, chain[-1].status) if chain else None) == last_step


def test_a_type_chain_crosses_schemas_and_stops_where_documents_stop() -> None:
    concept = taxonomy().resolve_concept(EXT, "Ratio")

    assert [(s.lexical, s.location, s.status) for s in concept.type_chain] == [
        ("t:ratioType", "ext-types.xsd", "declared"),
        ("std:percentItemType", "std-a.xsd", "declared"),
        ("xbrli:decimalItemType", None, "unsupplied"),
    ]
    assert concept.type_terminal == "unsupplied"


@pytest.mark.parametrize(
    ("local", "terminal", "statuses"),
    [
        ("MissingType", "not_found", ["not_found"]),
        ("AmbiguousType", "ambiguous", ["ambiguous"]),
        ("LoopType", "cycle", ["declared", "declared", "cycle"]),
        ("NotConcept", "builtin", ["builtin"]),
        ("TupleThing", "none", []),
    ],
)
def test_type_chains_report_missing_ambiguous_cyclic_and_builtin_ends(
    local: str, terminal: str, statuses: list[str]
) -> None:
    concept = taxonomy().resolve_concept(EXT, local)

    assert concept.type_terminal == terminal
    assert [s.status for s in concept.type_chain] == statuses


def test_typed_domain_references_resolve_or_say_why_not() -> None:
    tax = taxonomy()

    good = tax.resolve_concept(EXT, "ContractIdAxis").typed_domain
    broken = tax.resolve_concept(EXT, "BrokenTypedAxis").typed_domain
    assert good is not None
    assert broken is not None
    assert (good.document, good.qname, good.problem) == (
        "ext-types.xsd",
        tax.qname(TYPES, "ContractId"),
        None,
    )
    assert (broken.qname, broken.problem) == (None, "fragment_not_found")
    assert tax.resolve_concept(TYPES, "ContractId").classification == "not_a_concept"


def test_a_concept_declared_twice_is_ambiguous_and_an_absent_one_not_found() -> None:
    tax = taxonomy()

    same = tax.resolve_concept("urn:dup", "Same")
    absent = tax.resolve_concept(EXT, "Nope")
    assert (same.status, [d.location for d in same.declarations]) == (
        "ambiguous",
        ["dup-a.xsd", "dup-b.xsd"],
    )
    assert (same.classification, absent.status, absent.classification) == (
        "unresolved",
        "not_found",
        "unresolved",
    )


def test_concepts_lists_every_declared_expanded_name_once_sorted() -> None:
    names = [c.qname.clark for c in taxonomy().concepts()]

    assert names == sorted(set(names))
    assert f"{{{EXT}}}Revenues" in names
    assert f"{{{STD}}}Revenues" in names
    assert "{urn:dup}Same" in names


# ---- Linkbases ----


def test_linkbases_are_tied_to_the_schemas_that_reference_them() -> None:
    tax = taxonomy()

    assert tax.linkbase_origins("ext_def.xml") == ("ext.xsd",)
    assert tax.linkbase_origins("ext_pre.xml") == ("ext.xsd",)


def test_relationships_keep_roles_target_roles_duplicates_and_competing_arcs() -> None:
    rels = taxonomy().relationships()

    assert len(rels) == 10
    domain = next(r for r in rels if r.arcrole and r.arcrole.endswith("dimension-domain"))
    assert domain.arc.attribute("targetRole", XBRLDT) == "http://synthetic.example/role/Domains"
    presentation = [r for r in rels if r.link_role == "http://synthetic.example/role/Statement"]
    assert [(r.arc.order_attr, r.arc.priority, r.arc.use) for r in presentation] == [
        ("1", "0", None),
        ("2", "1", "optional"),
    ]


def test_locators_resolve_only_within_the_set() -> None:
    tax = taxonomy()
    rels = tax.relationships()

    targets = {r.arc.to_label: tax.resolve(r.target) for r in rels if r.target is not None}
    assert targets["Compute"].qname == tax.qname(EXT, "ComputeMember")
    assert targets["Nope"].problem == "fragment_not_found"
    assert targets["Remote"].problem == "schema_not_supplied"


def test_the_dimension_default_investigation_stays_unresolved_over_the_set() -> None:
    report = taxonomy().dimension_default_report()

    assert report.status == "unresolved"
    assert len(report.evidence) == 4
    codes = {
        o.code
        for o in report.observations
        if o.dimension == f"{{{STD}}}StatementBusinessSegmentsAxis"
    }
    assert codes == {"duplicate_arcs", "prohibited_arc", "multiple_roles", "conflicting_members"}


def test_semantic_checks_stay_unresolved_when_local_resolution_works() -> None:
    assert taxonomy().checks == TAXONOMY_CHECKS
    assert all(c.status == "unresolved" for c in taxonomy().checks)


# ---- No substitution, no name guessing ----

XSD = 'xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xbrli="http://www.xbrl.org/2003/instance"'


def test_a_missing_document_is_not_replaced_by_another_with_the_same_namespace() -> None:
    documents = {
        "entry.xsd": (
            f'<xs:schema {XSD} targetNamespace="urn:e" xmlns:s="urn:std">'
            '<xs:import namespace="urn:std" schemaLocation="std-2024.xsd"/>'
            '<xs:element name="X" type="xs:string" substitutionGroup="s:head"/></xs:schema>'
        ).encode(),
        "std-2023.xsd": (  # the same namespace at another location: not what was asked for
            f'<xs:schema {XSD} targetNamespace="urn:std">'
            '<xs:element name="head" abstract="true" substitutionGroup="xbrli:item"/></xs:schema>'
        ).encode(),
    }

    tax = build_taxonomy_set(documents, entry_points=["entry.xsd"])

    found = {(f.code, f.subject) for f in tax.findings}
    assert ("missing_document", "std-2024.xsd") in found
    assert ("unreferenced_document", "std-2023.xsd") in found
    assert tax.resolve_concept("urn:e", "X").classification == "unresolved"


def test_a_head_named_item_in_another_namespace_is_not_the_xbrl_item() -> None:
    documents = {
        "entry.xsd": (
            f'<xs:schema {XSD} targetNamespace="urn:e" xmlns:e="urn:e">'
            '<xs:element name="item" abstract="true"/>'
            '<xs:element name="X" type="xs:string" substitutionGroup="e:item"/></xs:schema>'
        ).encode()
    }

    concept = build_taxonomy_set(documents, entry_points=["entry.xsd"]).resolve_concept(
        "urn:e", "X"
    )

    assert concept.classification == "not_a_concept"
    assert [(s.lexical, s.status) for s in concept.substitution_chain] == [("e:item", "declared")]
