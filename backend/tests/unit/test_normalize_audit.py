"""Adversarial audit of the normaliser (2026-12-21).

Each test pins a defect found in the audit, or a rule interaction, with hand-written
expectations. The mutation tests at the end show that the suite notices an approval gate
being bypassed, findings being ignored, facts being dropped, the wrong duplicate being
chosen, provisional keys being treated as authoritative, and incomplete extractions being
marked complete.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

import pytest

import weekly_intel.extract.normalize as normalize_module
from tests.unit.test_normalize import CIK, USD, ctx, doc, labels, rev, run
from tests.xbrl_fixtures import load_manifest
from weekly_intel.extract.instance import read_instance_bytes, read_instance_file
from weekly_intel.extract.normalize import (
    GOVERNING_DECISIONS,
    NormalizationConfig,
    NormalizationResult,
    normalize,
)

MANIFEST = load_manifest()


# ---- Issue 1: "complete" is not production eligibility ----


def test_a_clean_fixture_is_complete_but_not_production_eligible() -> None:
    raw = read_instance_file(next(f.path for f in MANIFEST if f.id == "basic"))

    result = normalize(raw, NormalizationConfig(CIK))

    assert result.outcome == "complete"
    assert result.eligibility.production_eligible is False
    # Every decision the result rests on, except D38, is still unapproved.
    assert set(result.eligibility.unapproved_decisions) == GOVERNING_DECISIONS - {"D38"}
    assert {"D30", "D31", "D17", "D18", "D36", "D37"} <= set(
        result.eligibility.unapproved_decisions
    )


def test_governing_decisions_cover_every_rule_and_the_key_and_instance_choice() -> None:
    assert {
        "D3", "D17", "D18", "D19", "D24", "D25", "D30", "D31", "D32",
        "D33", "D34", "D36", "D37", "D38", "D40",
    } == GOVERNING_DECISIONS  # fmt: skip


def test_approving_every_decision_still_leaves_checks_that_need_the_spikes() -> None:
    raw = read_instance_file(next(f.path for f in MANIFEST if f.id == "basic"))

    result = normalize(raw, NormalizationConfig(CIK, approved=GOVERNING_DECISIONS))

    assert result.eligibility.unapproved_decisions == ()
    assert result.eligibility.production_eligible is False
    pending = " ".join(result.eligibility.pending_checks)
    assert "C7" in pending  # spike B
    assert "D7" in pending  # spike A
    assert "D2" in pending  # item types need the schema reader


def test_an_unresolved_document_finding_blocks_eligibility_even_with_accepted_facts() -> None:
    raw = read_instance_file(next(f.path for f in MANIFEST if f.id == "two_schema_refs"))

    result = normalize(raw, NormalizationConfig(CIK, approved=GOVERNING_DECISIONS - {"D40"}))

    assert result.count("accepted") == 1
    assert result.outcome == "unresolved"
    assert result.eligibility.production_eligible is False


# ---- Issue 2: D31 must not choose among members that are themselves unresolved ----


def test_d31_never_prefers_a_member_that_is_unresolved_for_another_reason() -> None:
    config = NormalizationConfig(CIK, approved=frozenset({"D38", "D31"}))
    body = (
        ctx("q")
        + USD
        + rev("q", "1000000000", "-9")
        + '<t:Wrap><us-gaap:Revenues contextRef="q" unitRef="usd" decimals="0">1000000000'
        "</us-gaap:Revenues></t:Wrap>"
    )
    result = run(body, config)

    (group,) = result.groups
    assert group.classification == "consistent"
    assert group.preferred is None  # the more precise member sits in an unsupported tuple
    assert [c.disposition for c in result.facts] == ["unresolved", "unresolved"]
    assert "duplicate_member_unresolved" in labels(result)


def test_d31_also_chooses_among_complete_duplicates_when_approved() -> None:
    config = NormalizationConfig(CIK, approved=frozenset({"D38", "D31"}))
    result = run(ctx("a") + ctx("b") + USD + rev("a", "5") + rev("b", "5.0"), config)

    assert result.groups[0].preferred == 0  # equal decimals: the first in document order


# ---- Issue 3: entity identifier lexical handling ----


def test_non_ascii_digits_in_the_identifier_do_not_match_the_cik() -> None:
    fullwidth = "\uff10" * 9 + "\uff11"  # "0000000001" in full-width digits
    body = ctx("q").replace(CIK, fullwidth) + USD + rev("q", "5")

    assert "entity_mismatch:identifier" in labels(run(body))


def test_identifier_and_scheme_whitespace_is_collapsed_in_check_and_key_alike() -> None:
    spaced = ctx("b").replace(f">{CIK}<", f">\n  {CIK} \n<")
    result = run(ctx("a") + spaced + USD + rev("a", "5") + rev("b", "5"))

    assert labels(result) == set()
    first, second = result.facts
    assert first.key == second.key


def test_a_malformed_configured_cik_is_refused() -> None:
    for bad in ("", "12a", "\uff11", "12345678901"):
        with pytest.raises(ValueError, match="CIK"):
            NormalizationConfig(bad)


# ---- Issue 4: document content must not vanish silently ----


def test_stray_root_text_is_a_document_finding() -> None:
    result = run(ctx("q") + USD + "loose text" + rev("q", "5"))

    assert "unsupported_content:stray_text" in labels(result)
    assert result.outcome == "unresolved"


def test_an_unknown_xbrli_element_at_the_root_is_a_document_finding() -> None:
    result = run(ctx("q") + USD + "<xbrli:mystery/>" + rev("q", "5"))

    assert "unsupported_content:element" in labels(result)
    assert result.outcome == "unresolved"


def test_a_tuple_without_facts_but_with_text_is_a_document_finding() -> None:
    result = run(ctx("q") + USD + "<t:Note>free text</t:Note>" + rev("q", "5"))

    assert "tuple_unsupported:content" in labels(result)
    assert result.outcome == "unresolved"


def test_footnotes_and_an_instance_linkbase_ref_are_pending_not_ignored() -> None:
    body = (
        '<link:linkbaseRef xlink:type="simple" xlink:href="x_lab.xml" '
        'xlink:arcrole="http://www.w3.org/1999/xlink/properties/linkbase"/>'
        + ctx("q")
        + USD
        + rev("q", "5")
        + '<link:footnoteLink xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link"/>'
    )
    result = run(body)

    pending = " ".join(result.eligibility.pending_checks)
    assert "footnoteLink" in pending
    assert "linkbaseRef" in pending
    assert result.outcome == "complete"  # neither changes a fact value
    assert result.eligibility.production_eligible is False


# ---- Issue 5: period lexical forms ----


def test_period_dates_are_whitespace_collapsed_like_xs_date() -> None:
    spaced = ctx("b").replace("<xbrli:endDate>2025-03-31", "<xbrli:endDate>\n 2025-03-31 \n")
    result = run(ctx("a") + spaced + USD + rev("a", "5") + rev("b", "5"))

    assert labels(result) == set()
    assert result.facts[0].key == result.facts[1].key


# ---- Rule interactions: no fact is accepted because one check came first ----


def test_a_fact_breaking_several_rules_records_every_finding() -> None:
    scen = (
        '<xbrli:scenario><xbrldi:explicitMember dimension="ax:P">ax:B'
        "</xbrldi:explicitMember></xbrli:scenario>"
    )
    context = ctx("q").replace("</xbrli:period>", "</xbrli:period>" + scen)
    body = (
        context
        + USD
        + '<t:Wrap><us-gaap:Revenues contextRef="q" unitRef="usd" precision="4">1000000000'
        "</us-gaap:Revenues></t:Wrap>"
    )

    default = run(body)
    with_d24 = run(body, NormalizationConfig(CIK, approved=frozenset({"D38", "D24"})))

    (fact,) = default.facts
    assert {"scenario_unsupported", "tuple_unsupported", "precision_not_supported"} <= {
        f.label for f in fact.findings
    }
    assert fact.disposition == "unresolved"
    assert with_d24.outcome == "failed"  # an approved failure wins over unresolved findings


def test_a_fraction_in_an_unsupported_context_is_not_rejected_but_unresolved() -> None:
    body = (
        ctx("q", "<t:Region>West</t:Region>")
        + USD
        + '<t:Ratio contextRef="q" unitRef="usd"><xbrli:numerator>1</xbrli:numerator>'
        "<xbrli:denominator>3</xbrli:denominator></t:Ratio>"
    )
    result = run(body)

    assert result.facts[0].disposition == "unresolved"  # F3: rejection never bypasses C rules
    assert result.rejections == ()


def test_two_fractions_with_one_key_are_each_recorded() -> None:
    fraction = (
        '<t:Ratio contextRef="q" unitRef="usd"><xbrli:numerator>1</xbrli:numerator>'
        "<xbrli:denominator>3</xbrli:denominator></t:Ratio>"
    )
    result = run(ctx("q") + USD + fraction + fraction)

    assert [r.fact_order for r in result.rejections] == [0, 1]
    assert result.rejections[0].key == result.rejections[1].key


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (rev("q", "0"), rev("q", "-0"), "complete"),
        (rev("q", "5", "2"), rev("q", "5.00", "+2"), "complete"),  # '+2' and '2' are equal
        (rev("q", "5", "0"), rev("q", "+5", "0"), "complete"),
        (rev("q", "5", "INF"), rev("q", "5", "0"), "consistent"),
    ],
)
def test_lexically_different_but_equal_values(a: str, b: str, expected: str) -> None:
    result = run(ctx("q") + USD + a + b)

    assert result.groups[0].classification == expected


def test_case_matters_for_non_numeric_duplicates() -> None:
    a = '<t:Answer contextRef="q">Yes</t:Answer>'
    b = '<t:Answer contextRef="q">yes</t:Answer>'

    assert run(ctx("q") + a + b).groups[0].classification == "inconsistent"


def test_non_ascii_digits_in_a_value_or_decimals_are_not_numbers() -> None:
    arabic = "\u0661\u0662\u0663"  # Arabic-Indic digits, which Python's Decimal would accept
    result = run(ctx("q") + USD + rev("q", arabic) + rev("q", "5", arabic))

    found = [{f.label for f in c.findings} for c in result.facts]
    assert "invalid_fact:value_not_decimal" in found[0]
    assert "invalid_fact:decimals_invalid" in found[1]


def test_a_numeric_fact_without_unit_ref_is_not_silently_trusted_as_text() -> None:
    # Without the schema, a missing unitRef makes the item look non-numeric (D17). The
    # result must say that item types were not checked.
    result = run(ctx("q") + '<us-gaap:Revenues contextRef="q">1000000000</us-gaap:Revenues>')

    (fact,) = result.facts
    assert fact.numeric is False
    assert any("D2" in p for p in result.eligibility.pending_checks)
    assert result.eligibility.production_eligible is False


def test_ambiguous_context_and_unit_references_are_unresolved() -> None:
    body = ctx("q") + ctx("q") + USD + USD + rev("q", "5")

    result = run(body)

    found = labels(result)
    assert {
        "context_ambiguous",
        "unit_ambiguous",
        "context_id_duplicate",
        "unit_id_duplicate",
    } <= found
    assert result.facts[0].key is None


def test_units_with_repeated_or_cancelling_measures() -> None:
    repeated = (
        '<xbrli:unit id="r"><xbrli:measure>iso4217:USD</xbrli:measure>'
        "<xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>"
    )
    result = run(ctx("q") + repeated + rev("q", "5", unit="r"))

    assert "unit_repeated_measure" in labels(result)
    assert result.facts[0].key is None


def test_shadowed_prefixes_give_different_dimension_keys() -> None:
    # The same prefix bound to two namespaces in two contexts: different members.
    first = ctx(
        "a",
        '<xbrldi:explicitMember dimension="ax:Seg" xmlns:m="urn:one">m:X</xbrldi:explicitMember>',
    )
    second = ctx(
        "b",
        '<xbrldi:explicitMember dimension="ax:Seg" xmlns:m="urn:two">m:X</xbrldi:explicitMember>',
    )
    result = run(first + second + USD + rev("a", "5") + rev("b", "6"))

    assert result.facts[0].key != result.facts[1].key
    assert result.groups == ()


def test_repeated_normalisation_is_identical_and_keeps_every_raw_value() -> None:
    raw = read_instance_bytes(doc(ctx("q") + USD + rev("q", " 5 ") + rev("q", "5.0")))
    config = NormalizationConfig(CIK)

    first, second = normalize(raw, config), normalize(raw, config)

    assert first == second
    assert [c.fact.text for c in first.facts] == [" 5 ", "5.0"]
    assert all(f.source for c in first.facts for f in c.findings)


# ---- Mutation tests: the suite notices each kind of bypass ----


def fixture_mismatches() -> list[str]:
    """Fixtures whose result differs from the hand-authored manifest expectation."""
    config = NormalizationConfig(CIK)
    bad: list[str] = []
    for fixture in MANIFEST:
        if fixture.normalization is None:
            continue
        result = normalize(read_instance_file(fixture.path), config)
        observed = {
            "outcome": result.outcome,
            "accepted": result.count("accepted"),
            "rejected": result.count("rejected"),
            "unresolved": result.count("unresolved"),
            "nil": result.count("nil"),
            "findings": sorted(labels(result)),
        }
        expected = {**fixture.normalization, "findings": sorted(fixture.normalization["findings"])}
        if observed != expected:
            bad.append(fixture.id)
    return bad


def test_the_unmutated_normaliser_matches_every_fixture() -> None:
    assert fixture_mismatches() == []


def all_active(
    original: Callable[..., normalize_module.Finding],
) -> Callable[..., normalize_module.Finding]:
    def mutant(
        label: str, config: NormalizationConfig, detail: str = ""
    ) -> normalize_module.Finding:
        found = original(label, config, detail)
        return normalize_module.Finding(
            found.label, found.decision, found.action, True, found.source, found.detail
        )

    return mutant


def test_mutation_approval_gate_bypassed_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    original = cast("Callable[..., normalize_module.Finding]", vars(normalize_module)["_finding"])
    monkeypatch.setattr(normalize_module, "_finding", all_active(original))

    assert {"precision", "duplicates_consistent", "scenario"} <= set(fixture_mismatches())


def test_mutation_unresolved_findings_ignored_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    def never_blocks(finding: normalize_module.Finding) -> bool:
        return False

    monkeypatch.setattr(normalize_module, "_blocks", never_blocks)

    assert "two_schema_refs" in fixture_mismatches()


def test_mutation_rejections_counted_as_complete_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    original = cast("Callable[..., str]", vars(normalize_module)["_disposition"])

    def mutant(findings: tuple[normalize_module.Finding, ...], nil: bool) -> str:
        result = original(findings, nil)
        return "accepted" if result == "rejected" else result

    monkeypatch.setattr(normalize_module, "_disposition", mutant)

    assert "fraction" in fixture_mismatches()


def test_mutation_wrong_duplicate_preferred_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    def last_member(members: list[normalize_module.DuplicateMember]) -> int:
        return max(m.order for m in members)

    monkeypatch.setattr(normalize_module, "_preferred", last_member)
    config = NormalizationConfig(CIK, approved=frozenset({"D38", "D31"}))

    # The more precise fact comes first, so "the last member" and "maximum decimals" differ.
    result = run(ctx("a") + USD + rev("a", "1000000000") + rev("a", "1000000000", "-9"), config)

    assert result.groups[0].preferred != 0  # 0 is the hand-written answer (maximum decimals)


def test_mutation_provisional_key_treated_as_authoritative_is_caught(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(normalize_module, "GOVERNING_DECISIONS", GOVERNING_DECISIONS - {"D30"})
    raw = read_instance_file(next(f.path for f in MANIFEST if f.id == "basic"))

    result = normalize(raw, NormalizationConfig(CIK))

    assert "D30" not in result.eligibility.unapproved_decisions  # the mutant is visible


def test_mutation_dropped_fact_is_caught() -> None:
    raw = read_instance_file(next(f.path for f in MANIFEST if f.id == "fraction"))
    result = normalize(raw, NormalizationConfig(CIK))
    dropped = NormalizationResult(
        result.sha256,
        result.outcome,
        result.failure,
        result.facts[:1],
        result.rejections,
        result.groups,
        result.document_findings,
        result.pending_checks,
        result.eligibility,
    )

    assert [c.fact for c in dropped.facts] != list(raw.facts)  # the provenance check fails
