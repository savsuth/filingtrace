"""The XBRL normaliser (stage 2): keys, duplicate classes, findings, and approval gating.

Expected values are written by hand from the specifications and the fixtures. By default
only approved decisions act (D38). Every other finding leaves its fact unresolved, so
nothing provisional is silently enforced.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.xbrl_fixtures import Fixture, load_manifest
from weekly_intel.extract.instance import read_instance_bytes, read_instance_file
from weekly_intel.extract.intervals import Reported
from weekly_intel.extract.normalize import (
    APPROVED_DECISIONS,
    GOVERNING_DECISIONS,
    DuplicateMember,
    FactKey,
    NormalizationConfig,
    NormalizationResult,
    classify_duplicates,
    normalize,
)

XBRLI = "http://www.xbrl.org/2003/instance"
GAAP = "http://fasb.org/us-gaap/2024"
ISO = "http://www.xbrl.org/2003/iso4217"
CIK = "0000000001"


def doc(body: str) -> bytes:
    return (
        '<?xml version="1.0"?>\n'
        f'<xbrli:xbrl xmlns:xbrli="{XBRLI}" xmlns:link="http://www.xbrl.org/2003/linkbase" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
        f'xmlns:iso4217="{ISO}" xmlns:us-gaap="{GAAP}" xmlns:ax="urn:ax" xmlns:t="urn:t">\n'
        '<link:schemaRef xlink:type="simple" xlink:href="x.xsd"/>\n'
        f"{body}\n</xbrli:xbrl>\n"
    ).encode()


def ctx(cid: str, segment: str = "", start: str = "2025-01-01", end: str = "2025-03-31") -> str:
    seg = f"<xbrli:segment>{segment}</xbrli:segment>" if segment else ""
    return (
        f'<xbrli:context id="{cid}"><xbrli:entity><xbrli:identifier '
        f'scheme="http://www.sec.gov/CIK">{CIK}</xbrli:identifier>{seg}</xbrli:entity>'
        f"<xbrli:period><xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}"
        "</xbrli:endDate></xbrli:period></xbrli:context>"
    )


def em(axis: str, member: str) -> str:
    return f'<xbrldi:explicitMember dimension="{axis}">{member}</xbrldi:explicitMember>'


USD = '<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>'
USD2 = '<xbrli:unit id="dollars"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>'
EUR = '<xbrli:unit id="eur"><xbrli:measure>iso4217:EUR</xbrli:measure></xbrli:unit>'


def rev(cid: str, value: str, decimals: str = "0", unit: str = "usd") -> str:
    return (
        f'<us-gaap:Revenues contextRef="{cid}" unitRef="{unit}" decimals="{decimals}">'
        f"{value}</us-gaap:Revenues>"
    )


def run(body: str, config: NormalizationConfig | None = None) -> NormalizationResult:
    return normalize(read_instance_bytes(doc(body)), config or NormalizationConfig(CIK))


def labels(result: NormalizationResult) -> set[str]:
    return {f.label for c in result.facts for f in c.findings} | {
        f.label for f in result.document_findings
    }


# ---- Canonical keys ----


def test_the_key_uses_semantic_identity_not_context_or_unit_ids() -> None:
    result = run(
        ctx("a") + ctx("b") + USD + USD2 + rev("a", "5", unit="usd") + rev("b", "5", unit="dollars")
    )

    first, second = result.facts
    assert first.key is not None
    assert first.key == second.key
    assert first.key == FactKey(
        concept=(GAAP, "Revenues"),
        entity=("http://www.sec.gov/CIK", CIK),
        period=("duration", "2025-01-01", "2025-03-31"),
        dimensions=(),
        unit=(((ISO, "USD"),), ()),
        language=None,
    )


def test_dimensions_are_an_unordered_set_and_change_the_key() -> None:
    ab = em("ax:Seg", "ax:A") + em("ax:Prod", "ax:P")
    ba = em("ax:Prod", "ax:P") + em("ax:Seg", "ax:A")
    result = run(
        ctx("plain")
        + ctx("ab", ab)
        + ctx("ba", ba)
        + USD
        + rev("plain", "9")
        + rev("ab", "5")
        + rev("ba", "5")
    )

    plain, ab_fact, ba_fact = result.facts
    assert ab_fact.key == ba_fact.key
    assert plain.key != ab_fact.key
    assert ab_fact.key is not None
    assert ab_fact.key.dimensions == (
        (("urn:ax", "Prod"), ("urn:ax", "P")),
        (("urn:ax", "Seg"), ("urn:ax", "A")),
    )


def test_different_units_and_periods_give_different_keys() -> None:
    result = run(
        ctx("q")
        + ctx("y", start="2025-01-01", end="2025-12-31")
        + USD
        + EUR
        + rev("q", "5")
        + rev("q", "5", unit="eur")
        + rev("y", "5")
    )

    keys = [c.key for c in result.facts]
    assert len(set(keys)) == 3


def test_a_divide_unit_key_keeps_numerator_and_denominator_apart() -> None:
    per_share = (
        '<xbrli:unit id="ps"><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:USD'
        "</xbrli:measure></xbrli:unitNumerator><xbrli:unitDenominator><xbrli:measure>"
        "xbrli:shares</xbrli:measure></xbrli:unitDenominator></xbrli:divide></xbrli:unit>"
    )
    result = run(ctx("q") + per_share + rev("q", "0.45", "2", "ps"))

    key = result.facts[0].key
    assert key is not None
    assert key.unit == (((ISO, "USD"),), ((XBRLI, "shares"),))


def test_a_non_numeric_fact_has_no_unit_and_keeps_its_language() -> None:
    body = ctx("q") + '<t:Note contextRef="q" xml:lang="EN-us">Text</t:Note>'

    (fact,) = run(body).facts

    assert fact.numeric is False
    assert fact.key is not None
    assert (fact.key.unit, fact.key.language) == (None, "en-us")


@pytest.mark.parametrize(
    ("context", "label"),
    [
        (
            '<xbrli:context id="q"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">'
            '0000000001</xbrli:identifier><xbrli:segment><xbrldi:typedMember dimension="ax:T">'
            "<t:V>1</t:V></xbrldi:typedMember></xbrli:segment></xbrli:entity><xbrli:period>"
            "<xbrli:instant>2025-03-31</xbrli:instant></xbrli:period></xbrli:context>",
            "typed_member_unsupported",
        ),
        (ctx("q", em("ax:Seg", "zz:A")), "unbound_prefix"),
        (ctx("q", em("ax:Seg", "ax:A") + em("ax:Seg", "ax:B")), "repeated_dimension"),
        (ctx("q", "<t:Region>West</t:Region>"), "segment_content_unsupported"),
        (ctx("q", end="2025-03-31T00:00:00"), "period_unsupported:not_date_only"),
        (ctx("q", start="2025-04-01", end="2025-03-31"), "period_unsupported:end_before_start"),
    ],
)
def test_a_key_that_cannot_be_built_safely_is_unresolved(context: str, label: str) -> None:
    (fact,) = run(context + USD + rev("q", "5")).facts

    assert fact.key is None
    assert label in {f.label for f in fact.findings}
    assert fact.disposition == "unresolved"


TYPED = '<xbrldi:typedMember dimension="ax:T"><t:V>1</t:V></xbrldi:typedMember>'
DECIDED = NormalizationConfig(CIK, approved=GOVERNING_DECISIONS)


def test_only_the_facts_with_a_typed_member_are_set_aside() -> None:
    body = ctx("q") + ctx("t", TYPED) + ctx("both", em("ax:Seg", "ax:A") + TYPED) + USD
    result = run(body + rev("q", "9") + rev("t", "5") + rev("both", "4"), DECIDED)

    assert (result.outcome, result.failure) == ("incomplete", None)
    assert [f.disposition for f in result.facts] == ["accepted", "rejected", "rejected"]
    # Without its typed part a key would name another amount: here, the company's total.
    assert [(r.key, r.reason) for r in result.rejections] == [
        (None, "typed_member_unsupported")
    ] * 2
    assert result.groups == ()


@pytest.mark.parametrize(
    ("context", "fact", "code"),
    [
        (ctx("t", TYPED + em("ax:Seg", "zz:A")), rev("t", "5"), "unbound_prefix"),
        (ctx("t", TYPED + "<t:Region>West</t:Region>"), rev("t", "5"), "segment_content"),
        (ctx("t", TYPED).replace(CIK, "0000000002"), rev("t", "5"), "entity_mismatch"),
        (ctx("t", TYPED), rev("t", "5", "x"), "invalid_fact"),
    ],
)
def test_a_typed_member_excuses_no_other_fault(context: str, fact: str, code: str) -> None:
    result = run(ctx("q") + context + USD + rev("q", "9") + fact, DECIDED)

    assert result.outcome == "failed"
    assert result.failure is not None
    assert result.failure.code.startswith(code)


# ---- Duplicate classification (OIM 1.0 section 6; ADR 0001 5.5) ----


def num(order: int, value: str, decimals: int | None) -> DuplicateMember:
    return DuplicateMember(
        order, nil=False, numeric=True, accuracy=Reported(Decimal(value), decimals), text=value
    )


@pytest.mark.parametrize(
    ("members", "expected"),
    [
        ([num(0, "1000", -3), num(1, "1000.0", -3)], "complete"),  # value equality, 1 = 1.0
        ([num(0, "1000", -3), num(1, "1499", 0)], "consistent"),
        ([num(0, "1000", -3), num(1, "1500", 0)], "consistent"),  # closed intervals meet
        ([num(0, "1000", -3), num(1, "1501", 0)], "inconsistent"),
        ([num(0, "2000", -3), num(1, "3000", -3)], "inconsistent"),  # same decimals, different
        ([num(0, "2500", -2), num(1, "2000", -3), num(2, "2470", -1)], "consistent"),
        ([num(0, "1234.5", None), num(1, "1234", 0)], "consistent"),
        ([num(0, "1234.6", None), num(1, "1234", 0)], "inconsistent"),
    ],
)
def test_numeric_duplicate_classes(members: list[DuplicateMember], expected: str) -> None:
    assert classify_duplicates(members).classification == expected


def test_nil_duplicates() -> None:
    nil = DuplicateMember(0, nil=True, numeric=True, accuracy=None, text="")
    other_nil = DuplicateMember(1, nil=True, numeric=True, accuracy=None, text="")

    assert classify_duplicates([nil, other_nil]).classification == "complete"
    assert classify_duplicates([nil, num(1, "5", 0)]).classification == "inconsistent"


def test_a_member_without_usable_accuracy_leaves_the_group_unresolved() -> None:
    no_accuracy = DuplicateMember(1, nil=False, numeric=True, accuracy=None, text="5")

    outcome = classify_duplicates([num(0, "5", 0), no_accuracy])

    assert outcome.classification == "unresolved"


def test_non_numeric_duplicates_compare_after_whitespace_normalisation() -> None:
    a = DuplicateMember(0, nil=False, numeric=False, accuracy=None, text=" Yes  sir ")
    b = DuplicateMember(1, nil=False, numeric=False, accuracy=None, text="Yes sir")
    c = DuplicateMember(2, nil=False, numeric=False, accuracy=None, text="No")

    assert classify_duplicates([a, b]).classification == "complete"
    assert classify_duplicates([a, c]).classification == "inconsistent"


def test_every_duplicate_is_kept_and_no_preferred_value_is_chosen_by_default() -> None:
    result = run(ctx("a") + ctx("b") + USD + rev("a", "1000000000") + rev("b", "1000000000", "-9"))

    (group,) = result.groups
    assert (group.classification, group.members, group.preferred) == ("consistent", (0, 1), None)
    assert [c.disposition for c in result.facts] == ["unresolved", "unresolved"]
    assert "duplicate_selection_pending" in labels(result)


def test_with_d31_approved_the_maximum_decimals_member_is_preferred() -> None:
    config = NormalizationConfig(CIK, approved=frozenset({"D38", "D31"}))
    result = run(
        ctx("a")
        + USD
        + rev("a", "1000000000", "-9")
        + rev("a", "1000000000")
        + rev("a", "1000000000.0"),
        config,
    )

    (group,) = result.groups
    assert group.preferred == 1  # maximum decimals (0), first of the tie in document order
    assert [c.disposition for c in result.facts] == ["accepted"] * 3


def test_complete_duplicates_are_all_accepted_and_kept() -> None:
    result = run(ctx("a") + ctx("b") + USD + rev("a", "5") + rev("b", "5"))

    assert result.groups[0].classification == "complete"
    assert [c.disposition for c in result.facts] == ["accepted", "accepted"]
    assert result.outcome == "complete"


# ---- Validation and gating ----


def test_a_fraction_is_rejected_under_approved_d38_and_nothing_is_divided() -> None:
    body = (
        ctx("q")
        + USD
        + rev("q", "5")
        + '<t:Ratio contextRef="q" unitRef="usd"><xbrli:numerator>1</xbrli:numerator>'
        "<xbrli:denominator>3</xbrli:denominator></t:Ratio>"
    )
    result = run(body)

    revenue, fraction = result.facts
    assert (revenue.disposition, fraction.disposition) == ("accepted", "rejected")
    assert fraction.value is None
    (rejection,) = result.rejections
    assert (rejection.fact_order, rejection.reason, rejection.decision) == (
        1,
        "fraction_unsupported",
        "D38",
    )
    assert result.outcome == "incomplete"


def test_a_fraction_with_the_key_of_a_decimal_fact_fails_the_extraction() -> None:
    body = (
        ctx("q")
        + USD
        + rev("q", "5")
        + '<us-gaap:Revenues contextRef="q" unitRef="usd"><xbrli:numerator>1</xbrli:numerator>'
        "<xbrli:denominator>3</xbrli:denominator></us-gaap:Revenues>"
    )
    result = run(body)

    assert result.outcome == "failed"
    assert result.failure is not None
    assert result.failure.label == "fraction_duplicate_unverifiable"


def test_precision_is_unresolved_by_default_and_fails_once_d24_is_approved() -> None:
    body = (
        ctx("q")
        + USD
        + '<us-gaap:Revenues contextRef="q" unitRef="usd" precision="4">'
        + "1000000000</us-gaap:Revenues>"
    )

    default = run(body)
    approved = run(body, NormalizationConfig(CIK, approved=frozenset({"D38", "D24"})))

    assert default.outcome == "unresolved"
    assert default.facts[0].accuracy is None  # precision is never converted to decimals
    assert approved.outcome == "failed"
    assert approved.failure is not None
    assert approved.failure.label == "precision_not_supported"


@pytest.mark.parametrize(
    ("fact", "label"),
    [
        (
            '<us-gaap:Revenues contextRef="q" unitRef="usd">5</us-gaap:Revenues>',
            "invalid_fact:accuracy_missing",
        ),
        (rev("q", "1.5E9"), "invalid_fact:value_not_decimal"),
        (rev("q", "1234", "-2"), "invalid_fact:excess_digits"),
        (rev("q", "1", "31"), "decimals_out_of_range"),
        (rev("q", "5", "two"), "invalid_fact:decimals_invalid"),
        (
            '<us-gaap:Revenues contextRef="q" unitRef="usd" decimals="0" precision="2">'
            "5</us-gaap:Revenues>",
            "precision_not_supported:with_decimals",
        ),
        (
            '<us-gaap:Revenues contextRef="nope" unitRef="usd" decimals="0">5</us-gaap:Revenues>',
            "context_missing",
        ),
        (
            '<us-gaap:Revenues contextRef="q" unitRef="nope" decimals="0">5</us-gaap:Revenues>',
            "unit_missing",
        ),
        (
            '<us-gaap:Revenues contextRef="q" unitRef="usd" decimals="0" xsi:nil="true" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"/>',
            "invalid_fact:nil_with_accuracy",
        ),
        (
            '<t:T><us-gaap:Revenues contextRef="q" unitRef="usd" decimals="0">5'
            "</us-gaap:Revenues></t:T>",
            "tuple_unsupported",
        ),
    ],
)
def test_each_validation_finding_leaves_the_fact_unresolved(fact: str, label: str) -> None:
    result = run(ctx("q") + USD + fact)

    (candidate,) = result.facts
    assert label in {f.label for f in candidate.findings}
    assert candidate.disposition == "unresolved"
    assert result.outcome == "unresolved"


def test_a_nil_fact_is_kept_as_nil_never_as_zero() -> None:
    body = (
        ctx("q") + USD + '<us-gaap:Revenues contextRef="q" unitRef="usd" xsi:nil="true" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"/>'
    )
    (fact,) = run(body).facts

    assert (fact.disposition, fact.value) == ("nil", None)


def test_values_are_exact_decimals_from_the_lexical_form() -> None:
    (fact,) = run(ctx("q") + USD + rev("q", " 1234567890123456789012345.67 ", "2")).facts

    assert fact.value == Decimal("1234567890123456789012345.67")
    assert fact.fact.text == " 1234567890123456789012345.67 "


def test_the_entity_is_checked_only_against_a_configured_cik() -> None:
    body = ctx("q") + USD + rev("q", "5")

    other = run(body, NormalizationConfig("0000000002"))
    unchecked = run(body, NormalizationConfig(None))

    assert "entity_mismatch:identifier" in labels(other)
    assert unchecked.outcome == "complete"
    assert any("C1" in check for check in unchecked.pending_checks)


def test_pending_checks_name_what_could_not_be_checked() -> None:
    result = run(ctx("q") + USD + rev("q", "5"))

    assert any("C7" in check for check in result.pending_checks)  # needs spike B
    assert any("D7" in check for check in result.pending_checks)  # needs spike A


def test_only_d38_is_approved_by_default() -> None:
    assert frozenset({"D38"}) == APPROVED_DECISIONS


def test_normalisation_is_deterministic() -> None:
    body = ctx("a") + ctx("b") + USD + rev("a", "1000000000") + rev("b", "1000000000", "-9")
    raw = read_instance_bytes(doc(body))

    assert normalize(raw, NormalizationConfig(CIK)) == normalize(raw, NormalizationConfig(CIK))


# ---- Every manifest fixture through reader and normaliser ----

MANIFEST = load_manifest()


@pytest.mark.parametrize("fixture", MANIFEST, ids=lambda f: f.id)
def test_every_fixture_normalises_to_its_hand_authored_expectation(fixture: Fixture) -> None:
    if fixture.normalization is None:  # the reader refuses it: no normalisation happens
        assert fixture.reader_error is not None
        return
    raw = read_instance_file(fixture.path)

    result = normalize(raw, NormalizationConfig(fixture.cik))

    expected = fixture.normalization
    assert {
        "outcome": result.outcome,
        "accepted": result.count("accepted"),
        "rejected": result.count("rejected"),
        "unresolved": result.count("unresolved"),
        "nil": result.count("nil"),
        "findings": sorted(labels(result)),
    } == {**expected, "findings": sorted(expected["findings"])}


@pytest.mark.parametrize(
    "fixture", [f for f in MANIFEST if f.expected.code is not None], ids=lambda f: f.id
)
def test_findings_carry_the_adr_failure_code_recorded_earlier(fixture: Fixture) -> None:
    # `expected.code` was written in an earlier session from the ADR alone.
    result = normalize(read_instance_file(fixture.path), NormalizationConfig(fixture.cik))

    assert fixture.expected.code in {label.split(":", 1)[0] for label in labels(result)}


@pytest.mark.parametrize(
    "fixture", [f for f in MANIFEST if f.reader_error is None], ids=lambda f: f.id
)
def test_every_raw_fact_is_kept_with_its_provenance(fixture: Fixture) -> None:
    raw = read_instance_file(fixture.path)

    result = normalize(raw, NormalizationConfig(fixture.cik))

    assert [c.fact for c in result.facts] == list(raw.facts)
    assert result.sha256 == raw.sha256 == fixture.sha256
    assert len(result.rejections) == result.count("rejected")


def test_without_d38_approved_a_fraction_is_unresolved_not_rejected() -> None:
    raw = read_instance_file(next(f.path for f in MANIFEST if f.id == "fraction"))

    result = normalize(raw, NormalizationConfig(CIK, approved=frozenset()))

    assert [c.disposition for c in result.facts] == ["accepted", "unresolved"]
    assert (result.rejections, result.outcome) == ((), "unresolved")
