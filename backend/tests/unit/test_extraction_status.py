"""Taxonomy evidence for facts, and the completeness model over all extraction stages.

Expectations are hand-written. The central rule under test: a stage without a result is
``not_performed``, so a missing check can never look like a passed one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_normalize import CIK, USD, ctx, doc, rev
from weekly_intel.extract.completeness import extraction_status
from weekly_intel.extract.instance import InstanceReadError, RawInstance, read_instance_bytes
from weekly_intel.extract.normalize import NormalizationConfig, normalize
from weekly_intel.extract.taxonomy_check import assess_facts
from weekly_intel.extract.taxonomy_set import (
    TaxonomySet,
    build_taxonomy_set,
    documents_from_directory,
)

SET = Path(__file__).resolve().parents[1] / "fixtures" / "taxonomy" / "set"
STD = "http://fasb.org/us-gaap/2024"
EXT = "http://synthetic.example/2025"
XS = "http://www.w3.org/2001/XMLSchema"
XBRLI = "http://www.xbrl.org/2003/instance"


@pytest.fixture(scope="module")
def taxonomy() -> TaxonomySet:
    return build_taxonomy_set(documents_from_directory(SET), entry_points=["ext.xsd"])


def instant(cid: str, day: str = "2025-03-31") -> str:
    return ctx(cid).replace(
        "<xbrli:startDate>2025-01-01</xbrli:startDate><xbrli:endDate>2025-03-31</xbrli:endDate>",
        f"<xbrli:instant>{day}</xbrli:instant>",
    )


def fact(ns: str, local: str, cid: str, value: str = "5", unit: str | None = "usd") -> str:
    attrs = f'unitRef="{unit}" decimals="0" ' if unit else ""
    return f'<x:{local} xmlns:x="{ns}" contextRef="{cid}" {attrs}>{value}</x:{local}>'


def read(body: str) -> RawInstance:
    return read_instance_bytes(doc(body))


# ---- Evidence per fact ----


def test_each_concept_problem_is_an_observation_and_nothing_is_changed(
    taxonomy: TaxonomySet,
) -> None:
    body = (
        ctx("q")
        + instant("i")
        + USD
        + fact(STD, "Revenues", "q")
        + fact(STD, "Revenues", "i")  # duration concept, instant context
        + fact(STD, "Assets", "i")
        + fact(EXT, "ComputeMember", "q")  # abstract
        + fact(EXT, "NotConcept", "q")
        + fact(EXT, "TupleThing", "q")
        + fact(EXT, "Nope", "q")
    )
    raw = read(body)
    before = normalize(raw, NormalizationConfig(CIK))

    assessment = assess_facts(before, raw, taxonomy)

    observed = {e.fact_order: [o.code for o in e.observations] for e in assessment.facts}
    assert observed == {
        0: [],
        1: ["period_type_mismatch"],
        2: [],
        3: ["abstract_concept"],
        4: ["not_an_item", "numeric_mismatch"],  # xs:string, reported with a unit
        5: ["tuple_used_as_item"],
        6: ["concept_not_declared"],
    }
    assert normalize(raw, NormalizationConfig(CIK)) == before  # evidence changes nothing


def test_dimension_axes_and_members_are_checked_against_declarations(taxonomy: TaxonomySet) -> None:
    ns = f'xmlns:s="{STD}" xmlns:e="{EXT}"'
    axis = f'<xbrldi:explicitMember {ns} dimension="{{}}">{{}}</xbrldi:explicitMember>'
    good = axis.format("s:StatementBusinessSegmentsAxis", "e:ComputeMember")
    not_axis = axis.format("s:Revenues", "e:ComputeMember")
    unknown = axis.format("s:StatementBusinessSegmentsAxis", "e:Nope")
    body = ctx("a", good) + ctx("b", not_axis) + ctx("c", unknown) + USD
    raw = read(
        body + fact(STD, "Revenues", "a") + fact(STD, "Revenues", "b") + fact(STD, "Revenues", "c")
    )

    assessment = assess_facts(normalize(raw, NormalizationConfig(CIK)), raw, taxonomy)

    assert [[o.code for o in e.observations] for e in assessment.facts] == [
        [], ["axis_not_a_dimension"], ["member_not_declared"],
    ]  # fmt: skip


def test_numeric_type_evidence_against_unit_ref() -> None:
    item = 'substitutionGroup="xbrli:item" xbrli:periodType="duration"'
    schema = (
        f'<xs:schema xmlns:xs="{XS}" xmlns:xbrli="{XBRLI}" targetNamespace="urn:n" xmlns:n="urn:n">'
        f'<xs:element name="Num" type="xs:decimal" {item}/>'
        f'<xs:element name="Str" type="xs:string" {item}/>'
        f'<xs:element name="Money" type="xbrli:monetaryItemType" {item}/>'
        "</xs:schema>"
    ).encode()
    tax = build_taxonomy_set({"n.xsd": schema}, ["n.xsd"])
    raw = read(
        ctx("q")
        + USD
        + fact("urn:n", "Num", "q")
        + fact("urn:n", "Num", "q", unit=None)
        + fact("urn:n", "Str", "q")
        + fact("urn:n", "Money", "q")
    )

    assessment = assess_facts(normalize(raw, NormalizationConfig(CIK)), raw, tax)

    assert [(e.numeric_by_type, [o.code for o in e.observations]) for e in assessment.facts] == [
        (True, []),
        (True, ["numeric_mismatch"]),  # a decimal type without unitRef
        (False, ["numeric_mismatch"]),  # a string type with unitRef
        (None, []),  # xbrli:monetaryItemType is not supplied, so the type says nothing
    ]


def test_an_unresolved_concept_is_its_own_observation(taxonomy: TaxonomySet) -> None:
    raw = read(ctx("q") + USD + fact(EXT, "Orphan", "q") + fact("urn:dup", "Same", "q"))

    assessment = assess_facts(normalize(raw, NormalizationConfig(CIK)), raw, taxonomy)

    assert [[o.code for o in e.observations] for e in assessment.facts] == [
        ["concept_unresolved", "numeric_mismatch"],  # xs:string, reported with a unit
        ["concept_ambiguous"],
    ]  # fmt: skip


# ---- The completeness model ----


def simple() -> RawInstance:
    return read(ctx("q") + USD + rev("q", "5"))


def test_every_missing_stage_is_not_performed_never_done(taxonomy: TaxonomySet) -> None:
    raw = simple()
    normalization = normalize(raw, NormalizationConfig(CIK))

    nothing = extraction_status()
    only_read = extraction_status(raw=raw)
    normalised = extraction_status(raw=raw, normalization=normalization)

    assert {s.name: s.state for s in nothing.stages} == {
        "read": "not_performed", "normalize": "not_performed", "taxonomy_set": "not_performed",
        "taxonomy_evidence": "not_performed", "semantic_checks": "not_performed",
    }  # fmt: skip
    assert only_read.stage("read").state == "done"
    assert only_read.stage("normalize").state == "not_performed"
    assert normalised.stage("normalize").state == "done"
    assert normalised.stage("taxonomy_set").state == "not_performed"
    for status in (nothing, only_read, normalised):
        assert status.production_eligible is False
        assert status.blockers


def test_a_reader_failure_blocks_everything_after_it() -> None:
    error = InstanceReadError("malformed_xml", "x")

    status = extraction_status(read_error=error)

    assert status.stage("read").state == "failed"
    assert status.stage("normalize").state == "not_performed"
    assert not status.production_eligible


def test_results_for_different_documents_do_not_combine(taxonomy: TaxonomySet) -> None:
    raw, other = simple(), read(ctx("q") + USD + rev("q", "6"))
    normalization = normalize(other, NormalizationConfig(CIK))

    status = extraction_status(raw=raw, normalization=normalization)

    assert status.stage("normalize").state == "failed"
    assert any("different document" in b for b in status.blockers)


def test_an_incomplete_taxonomy_set_and_observations_block(taxonomy: TaxonomySet) -> None:
    raw = simple()
    normalization = normalize(raw, NormalizationConfig(CIK))
    assessment = assess_facts(normalization, raw, taxonomy)

    status = extraction_status(
        raw=raw, normalization=normalization, taxonomy=taxonomy, evidence=assessment
    )

    assert status.stage("taxonomy_set").state == "incomplete"  # missing.xsd and others
    assert (
        status.stage("taxonomy_evidence").state == "unresolved"
    )  # evidence against an incomplete set proves nothing
    assert status.stage("semantic_checks").state == "not_performed"
    assert status.production_eligible is False


def test_evidence_from_another_taxonomy_set_is_refused() -> None:
    raw = simple()
    normalization = normalize(raw, NormalizationConfig(CIK))
    first = build_taxonomy_set(
        {"a.xsd": b'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>'}, ["a.xsd"]
    )
    second = build_taxonomy_set(
        {"b.xsd": b'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>'}, ["b.xsd"]
    )

    status = extraction_status(
        raw=raw,
        normalization=normalization,
        taxonomy=second,
        evidence=assess_facts(normalization, raw, first),
    )

    assert status.stage("taxonomy_evidence").state == "failed"


# ---- Second review: absence must not look like proof ----


def complete_taxonomy() -> TaxonomySet:
    """A complete set whose concepts end in unsupplied xbrli types (the usual case)."""
    item = 'substitutionGroup="xbrli:item" xbrli:periodType="duration"'
    schema = (
        f'<xs:schema xmlns:xs="{XS}" xmlns:xbrli="{XBRLI}" targetNamespace="{STD}">'
        f'<xs:element name="Revenues" type="xbrli:monetaryItemType" {item}/>'
        f'<xs:element name="NoPeriod" type="xs:decimal" substitutionGroup="xbrli:item"/>'
        "</xs:schema>"
    ).encode()
    return build_taxonomy_set({"s.xsd": schema}, ["s.xsd"])


def evidence_stage(body: str) -> tuple[str, str]:
    raw = read(body)
    normalization = normalize(raw, NormalizationConfig(CIK))
    tax = complete_taxonomy()
    status = extraction_status(
        raw=raw,
        normalization=normalization,
        taxonomy=tax,
        evidence=assess_facts(normalization, raw, tax),
    )
    stage = status.stage("taxonomy_evidence")
    return stage.state, stage.detail


def test_unverified_item_types_leave_the_evidence_unresolved() -> None:
    state, detail = evidence_stage(ctx("q") + USD + rev("q", "5"))

    assert state == "unresolved"
    assert "1 fact without a verified type" in detail


def test_facts_whose_context_cannot_be_used_are_observed() -> None:
    raw = read(ctx("q") + ctx("q") + USD + rev("q", "5"))

    (evidence,) = assess_facts(
        normalize(raw, NormalizationConfig(CIK)), raw, complete_taxonomy()
    ).facts

    assert [o.code for o in evidence.observations] == ["context_unavailable"]


def test_a_concept_without_a_period_type_is_observed() -> None:
    raw = read(ctx("q") + USD + fact(STD, "NoPeriod", "q"))

    (evidence,) = assess_facts(
        normalize(raw, NormalizationConfig(CIK)), raw, complete_taxonomy()
    ).facts

    assert [o.code for o in evidence.observations] == ["period_type_missing"]


def test_typed_members_are_observed_as_unassessed() -> None:
    typed = '<xbrldi:typedMember dimension="ax:T"><t:V>1</t:V></xbrldi:typedMember>'
    raw = read(ctx("q", typed) + USD + rev("q", "5"))

    (evidence,) = assess_facts(
        normalize(raw, NormalizationConfig(CIK)), raw, complete_taxonomy()
    ).facts

    assert "typed_member_not_assessed" in {o.code for o in evidence.observations}


def test_an_instance_without_facts_is_not_a_finished_normalisation() -> None:
    raw = read(ctx("q") + USD)

    status = extraction_status(raw=raw, normalization=normalize(raw, NormalizationConfig(CIK)))

    assert status.stage("normalize").state == "incomplete"
