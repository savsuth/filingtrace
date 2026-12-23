"""The raw XBRL instance reader (stage 1 of extraction; docs/spikes/spike-a-execution.md 8).

Every expected value below is written by hand from the fixture or inline XML, never taken
from the reader's own output. The reader makes no XBRL decision, so these tests check
preservation, scoping and the XML security limits.
"""

from __future__ import annotations

import hashlib
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.xbrl_fixtures import FIXTURES_DIR, Fixture, load_manifest
from weekly_intel.extract.instance import (
    InstanceReadError,
    QName,
    RawInstance,
    ReadLimits,
    read_instance_bytes,
    read_instance_file,
)

SYN = FIXTURES_DIR / "synthetic"
XBRLI = "http://www.xbrl.org/2003/instance"
ISO = "http://www.xbrl.org/2003/iso4217"
GAAP = "http://fasb.org/us-gaap/2024"
SRT = "http://fasb.org/srt/2024"
DEI = "http://xbrl.sec.gov/dei/2024"
EXT = "http://synthetic.example/20250331"
XBRLDI = "http://xbrl.org/2006/xbrldi"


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


def read(name: str) -> RawInstance:
    return read_instance_file(SYN / name)


def wrap(body: str, extra_ns: str = "") -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<xbrli:xbrl xmlns:xbrli="{XBRLI}" xmlns:link="http://www.xbrl.org/2003/linkbase" '
        f'xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xbrldi="{XBRLDI}" '
        f'xmlns:iso4217="{ISO}" {extra_ns}>\n{body}\n</xbrli:xbrl>\n'
    ).encode()


CTX = (
    '<xbrli:context id="q"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">'
    "0000000001</xbrli:identifier></xbrli:entity><xbrli:period><xbrli:startDate>2025-01-01"
    "</xbrli:startDate><xbrli:endDate>2025-03-31</xbrli:endDate></xbrli:period></xbrli:context>"
)


# ---- Document level ----


def test_document_identity_root_and_references() -> None:
    path = SYN / "basic.xml"
    raw = read_instance_file(path)

    assert raw.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert raw.byte_size == path.stat().st_size
    assert raw.root == QName("xbrli", "xbrl", XBRLI)
    assert [r.href for r in raw.schema_refs] == ["syn-20250331.xsd"]
    assert raw.linkbase_refs == ()
    declared = {(d.prefix, d.uri) for d in raw.namespaces}
    assert ("syn", EXT) in declared
    assert ("us-gaap", GAAP) in declared
    assert all(d.element_order == 0 for d in raw.namespaces)  # all on the root


def test_two_schema_refs_are_both_kept() -> None:
    assert [r.href for r in read("two_schema_refs.xml").schema_refs] == [
        "syn-20250331.xsd",
        "other-20250331.xsd",
    ]


# ---- Contexts ----


def test_contexts_keep_entity_and_period_lexical_forms_in_document_order() -> None:
    raw = read("basic.xml")

    assert [c.id for c in raw.contexts] == ["q", "pq", "i", "ip", "cover"]
    q, _, i, _, cover = raw.contexts
    assert (q.entity_scheme, q.entity_identifier) == ("http://www.sec.gov/CIK", "0000000001")
    assert (q.period.kind, q.period.start_date, q.period.end_date) == (
        "duration",
        "2025-01-01",
        "2025-03-31",
    )
    assert (i.period.kind, i.period.instant) == ("instant", "2025-03-31")
    assert cover.period.instant == "2025-04-25"
    assert q.segment is None
    assert q.scenario is None


def test_forever_and_datetime_periods_are_kept_as_written() -> None:
    assert read("forever.xml").contexts[0].period.kind == "forever"
    assert read("datetime_period.xml").contexts[0].period.end_date == "2025-03-31T00:00:00"


def test_a_wrong_scheme_is_kept_not_judged() -> None:
    assert read("wrong_scheme.xml").contexts[0].entity_scheme == "http://example.com/id"


def test_explicit_members_keep_their_order_and_are_not_merged() -> None:
    raw = read("dimensions.xml")
    by_id = {c.id: c for c in raw.contexts}

    def members(context_id: str) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        for m in by_id[context_id].explicit_members:
            assert m.dimension.qname is not None
            assert m.member.qname is not None
            found.append((m.dimension.qname.local, m.member.qname.local))
        return found

    assert members("q_ab") == [
        ("StatementBusinessSegmentsAxis", "ComputeMember"),
        ("ProductOrServiceAxis", "ChipsMember"),
    ]
    assert members("q_ba") == [
        ("ProductOrServiceAxis", "ChipsMember"),
        ("StatementBusinessSegmentsAxis", "ComputeMember"),
    ]
    first = by_id["q_ab"].explicit_members[0]
    assert first.dimension.qname == QName("us-gaap", "StatementBusinessSegmentsAxis", GAAP)
    assert first.member.qname == QName("syn", "ComputeMember", EXT)
    assert first.container == "segment"


def test_a_repeated_dimension_keeps_both_members() -> None:
    members = read("repeated_dimension.xml").contexts[0].explicit_members

    assert [m.member.lexical for m in members] == ["syn:ComputeMember", "syn:GraphicsMember"]


def test_a_typed_member_keeps_its_raw_content_and_namespace_scope() -> None:
    context = read("typed_member.xml").contexts[0]

    assert context.explicit_members == ()
    (typed,) = context.typed_members
    assert typed.dimension.qname == QName("syn", "ContractIdAxis", EXT)
    (child,) = typed.elements
    assert child.qname == QName("syn", "ContractId", EXT)
    assert child.text == "42"
    assert child.namespaces["syn"] == EXT


def test_scenario_members_are_marked_as_scenario() -> None:
    context = read("scenario.xml").contexts[0]

    assert context.scenario is not None
    assert [(m.container, m.member.lexical) for m in context.explicit_members] == [
        ("scenario", "syn:BudgetMember")
    ]


def test_non_dimensional_segment_content_is_kept() -> None:
    context = read("segment_content.xml").contexts[0]

    (other,) = context.other_segment_content
    assert other.qname == QName("syn", "Region", EXT)
    assert other.text == "West"
    assert context.explicit_members == ()


def test_an_unbound_member_prefix_is_an_explicit_unresolved_value() -> None:
    (member,) = read("unbound_prefix.xml").contexts[0].explicit_members

    assert member.member.lexical == "zzz:ComputeMember"
    assert member.member.qname is None
    assert member.member.error == "unbound_prefix"
    assert member.dimension.error is None


# ---- Units ----


def test_simple_and_divide_units() -> None:
    usd, shares, per_share = read("basic.xml").units

    assert (usd.id, [m.qname for m in usd.measures]) == ("usd", [QName("iso4217", "USD", ISO)])
    assert [m.qname for m in shares.measures] == [QName("xbrli", "shares", XBRLI)]
    assert per_share.measures == ()
    assert per_share.numerator is not None
    assert per_share.denominator is not None
    assert [m.qname for m in per_share.numerator] == [QName("iso4217", "USD", ISO)]
    assert [m.qname for m in per_share.denominator] == [QName("xbrli", "shares", XBRLI)]


def test_a_cancelling_divide_is_kept_as_written() -> None:
    (unit,) = read("unit_not_simplest.xml").units

    assert unit.numerator is not None
    assert unit.denominator is not None
    assert [m.lexical for m in unit.numerator] == ["iso4217:USD"]
    assert [m.lexical for m in unit.denominator] == ["iso4217:USD"]


# ---- Facts ----


def test_facts_keep_lexical_values_attributes_and_document_order() -> None:
    facts = read("basic.xml").facts

    assert [f.order for f in facts] == list(range(13))
    assert facts[0].qname == QName("dei", "DocumentType", DEI)
    assert (facts[0].text, facts[0].context_ref, facts[0].unit_ref) == ("10-Q", "q", None)
    revenue = facts[6]
    assert revenue.qname == QName("us-gaap", "Revenues", GAAP)
    assert (revenue.text, revenue.context_ref, revenue.unit_ref) == ("1000000000", "q", "usd")
    assert (revenue.decimals, revenue.precision, revenue.nil) == ("-6", None, None)
    eps = facts[9]
    assert (eps.qname.local, eps.text, eps.decimals, eps.unit_ref) == (
        "EarningsPerShareBasic",
        "0.45",
        "2",
        "usdPerShare",
    )
    assert facts[12].decimals == "INF"
    assert facts[12].tuple_path == ()


def test_every_duplicate_is_kept_with_its_own_lexical_form() -> None:
    facts = read("duplicates_consistent.xml").facts

    assert [(f.text, f.decimals, f.context_ref) for f in facts] == [
        ("1000000000", "-6", "q"),
        ("1000000000.0", "-6", "q_copy"),
        ("1000000000", "-9", "q"),
    ]


def test_a_fraction_is_kept_as_numerator_and_denominator_text() -> None:
    fraction = read("fraction.xml").facts[1]

    assert fraction.text is None
    assert fraction.fraction is not None
    assert (fraction.fraction.numerator, fraction.fraction.denominator) == ("1", "3")
    assert (fraction.decimals, fraction.precision) == (None, None)


def test_precision_is_kept_and_not_turned_into_decimals() -> None:
    fact = read("precision.xml").facts[0]

    assert (fact.precision, fact.decimals) == ("4", None)


def test_nil_facts_keep_the_attribute_and_any_decimals() -> None:
    _, nil = read("nil_mixed.xml").facts
    (with_decimals,) = read("nil_with_decimals.xml").facts

    assert (nil.nil, nil.text, nil.decimals) == ("true", "", None)
    assert (with_decimals.nil, with_decimals.decimals) == ("true", "-6")


def test_invalid_lexical_values_are_kept_verbatim() -> None:
    assert read("float_lexical.xml").facts[0].text == "1.5E9"
    assert read("excess_digits.xml").facts[0].decimals == "-2"
    assert read("decimals_out_of_range.xml").facts[0].decimals == "31"
    assert read("missing_decimals.xml").facts[0].decimals is None


def test_a_fact_inside_a_tuple_is_kept_with_its_ancestry() -> None:
    raw = read("tuple.xml")

    (fact,) = raw.facts
    (tuple_,) = raw.tuples
    assert tuple_.qname == QName("syn", "SegmentTuple", EXT)
    assert (tuple_.order, tuple_.parent) == (0, None)
    assert fact.tuple_path == (0,)
    assert fact.qname == QName("us-gaap", "Revenues", GAAP)


def test_nested_tuples_record_the_full_path() -> None:
    body = (
        f"{CTX}<t:Outer><t:Middle><t:Inner>"
        '<t:Amount contextRef="q" unitRef="u" decimals="0">1</t:Amount>'
        '</t:Inner></t:Middle><t:Amount contextRef="q" unitRef="u" decimals="0">2</t:Amount>'
        "</t:Outer>"
    )
    raw = read_instance_bytes(wrap(body, 'xmlns:t="urn:t"'))

    assert [(t.qname.local, t.order, t.parent) for t in raw.tuples] == [
        ("Outer", 0, None),
        ("Middle", 1, 0),
        ("Inner", 2, 1),
    ]
    assert [(f.text, f.tuple_path) for f in raw.facts] == [("1", (0, 1, 2)), ("2", (0,))]


# ---- Namespace scope ----


def test_qnames_resolve_with_the_bindings_in_scope_at_their_own_element() -> None:
    body = (
        '<xbrli:context id="c"><xbrli:entity>'
        '<xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier>'
        '<xbrli:segment xmlns:m="urn:segment-level">'
        '<xbrldi:explicitMember dimension="m:Axis">m:A</xbrldi:explicitMember>'
        '<xbrldi:explicitMember xmlns:m="urn:member-level" dimension="m:Axis">m:B'
        "</xbrldi:explicitMember>"
        "</xbrli:segment></xbrli:entity><xbrli:period><xbrli:instant>2025-03-31</xbrli:instant>"
        "</xbrli:period></xbrli:context>"
        '<xbrli:unit id="u"><xbrli:measure xmlns:cur="urn:local-currency">cur:XYZ</xbrli:measure>'
        "</xbrli:unit>"
    )
    raw = read_instance_bytes(wrap(body, 'xmlns:m="urn:root-level"'))

    first, second = raw.contexts[0].explicit_members
    assert first.dimension.qname == QName("m", "Axis", "urn:segment-level")
    assert first.member.qname == QName("m", "A", "urn:segment-level")
    assert second.dimension.qname == QName("m", "Axis", "urn:member-level")
    assert second.member.qname == QName("m", "B", "urn:member-level")
    assert raw.units[0].measures[0].qname == QName("cur", "XYZ", "urn:local-currency")
    # The member-level declaration is recorded where it occurs, not on the root.
    assert ("m", "urn:member-level") in {(d.prefix, d.uri) for d in raw.namespaces}


def test_default_namespaces_apply_to_elements_but_not_to_attributes() -> None:
    body = (
        f"{CTX}"
        f'<Revenues xmlns="{GAAP}" contextRef="q" unitRef="usd" decimals="-6">5</Revenues>'
        '<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>'
    )
    raw = read_instance_bytes(wrap(body))

    (fact,) = raw.facts
    assert fact.qname == QName(None, "Revenues", GAAP)
    assert fact.context_ref == "q"
    assert [a.qname for a in fact.attributes][:1] == [QName(None, "contextRef", None)]


def test_an_unprefixed_member_takes_the_default_namespace_or_none() -> None:
    body = (
        '<xbrli:context id="c"><xbrli:entity>'
        '<xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier>'
        '<xbrli:segment xmlns="urn:default">'
        '<xbrldi:explicitMember dimension="d:Axis">InDefault</xbrldi:explicitMember>'
        '<xbrldi:explicitMember xmlns="" dimension="d:Axis">NoNamespace</xbrldi:explicitMember>'
        "</xbrli:segment></xbrli:entity><xbrli:period><xbrli:instant>2025-03-31</xbrli:instant>"
        "</xbrli:period></xbrli:context>"
    )
    raw = read_instance_bytes(wrap(body, 'xmlns:d="urn:d"'))

    first, second = raw.contexts[0].explicit_members
    assert first.member.qname == QName(None, "InDefault", "urn:default")
    assert second.member.qname == QName(None, "NoNamespace", None)
    assert second.member.error is None


@pytest.mark.parametrize(
    ("lexical", "error"),
    [("", "invalid_qname"), ("a:b:c", "invalid_qname"), ("1abc", "invalid_qname")],
)
def test_malformed_qname_content_is_flagged(lexical: str, error: str) -> None:
    body = '<xbrli:unit id="u"><xbrli:measure>' + lexical + "</xbrli:measure></xbrli:unit>"
    measure = read_instance_bytes(wrap(body)).units[0].measures[0]

    assert (measure.lexical, measure.qname, measure.error) == (lexical, None, error)


def test_qname_content_whitespace_is_collapsed_but_the_lexical_form_kept() -> None:
    body = '<xbrli:unit id="u"><xbrli:measure>\n  iso4217:USD \n</xbrli:measure></xbrli:unit>'
    measure = read_instance_bytes(wrap(body)).units[0].measures[0]

    assert measure.qname == QName("iso4217", "USD", ISO)
    assert measure.lexical == "\n  iso4217:USD \n"


def test_an_unbound_prefix_on_an_element_name_rejects_the_document() -> None:
    with pytest.raises(InstanceReadError) as raised:
        read_instance_bytes(wrap(f'{CTX}<zz:Revenues contextRef="q">1</zz:Revenues>'))

    assert raised.value.code == "unbound_prefix"


def test_an_unbound_prefix_on_an_attribute_name_rejects_the_document() -> None:
    with pytest.raises(InstanceReadError) as raised:
        read_instance_bytes(wrap(f'{CTX}<xbrli:unit id="u" zz:x="1"/>'))

    assert raised.value.code == "unbound_prefix"


# ---- XML rejection and limits ----


def test_malformed_xml_is_rejected_not_repaired() -> None:
    with pytest.raises(InstanceReadError) as raised:
        read("malformed.xml")

    assert raised.value.code == "malformed_xml"
    assert raised.value.line is not None


@pytest.mark.parametrize(
    "prolog",
    [
        '<!DOCTYPE xbrli:xbrl [<!ENTITY e "boom">]>',
        '<!DOCTYPE xbrli:xbrl SYSTEM "http://example.com/x.dtd">',
        '<!DOCTYPE xbrli:xbrl [<!ENTITY secret SYSTEM "file:///etc/passwd">]>',
        "<!DOCTYPE xbrli:xbrl>",
    ],
    ids=["internal-entity", "external-dtd", "external-entity", "bare"],
)
def test_any_doctype_is_rejected(prolog: str) -> None:
    data = wrap("").replace(b"?>\n", f"?>\n{prolog}\n".encode(), 1)

    with pytest.raises(InstanceReadError) as raised:
        read_instance_bytes(data)

    assert raised.value.code == "doctype_forbidden"


def test_an_entity_reference_without_a_doctype_is_malformed() -> None:
    with pytest.raises(InstanceReadError) as raised:
        read_instance_bytes(wrap("<x:y xmlns:x='urn:x'>&secret;</x:y>"))

    assert raised.value.code == "malformed_xml"


def test_the_five_predefined_entities_and_character_references_are_decoded() -> None:
    body = f'{CTX}<t:Note xmlns:t="urn:t" contextRef="q">a &amp; b &lt; &#x41;</t:Note>'

    assert read_instance_bytes(wrap(body)).facts[0].text == "a & b < A"


@pytest.mark.parametrize("data", [b"", b"   \n\t ", b'<?xml version="1.0"?>'])
def test_an_empty_document_is_rejected(data: bytes) -> None:
    with pytest.raises(InstanceReadError) as raised:
        read_instance_bytes(data)

    assert raised.value.code == "empty_document"


@pytest.mark.parametrize(
    "data",
    [
        b"<html><body/></html>",
        b"<xbrl/>",  # right local name, no namespace
        b'<x:xbrl xmlns:x="http://www.xbrl.org/2003/linkbase"/>',
    ],
)
def test_a_root_that_is_not_xbrli_xbrl_is_rejected(data: bytes) -> None:
    with pytest.raises(InstanceReadError) as raised:
        read_instance_bytes(data)

    assert raised.value.code == "not_xbrl_instance"


def test_nesting_beyond_the_limit_is_rejected() -> None:
    nested = "<t:a>" * 12 + "</t:a>" * 12
    data = wrap(nested, 'xmlns:t="urn:t"')

    with pytest.raises(InstanceReadError) as raised:
        read_instance_bytes(data, ReadLimits(max_depth=10))

    assert raised.value.code == "too_deep"
    read_instance_bytes(data, ReadLimits(max_depth=14))  # root plus 12 levels fits


def test_more_elements_than_the_limit_is_rejected() -> None:
    data = wrap(CTX)  # 7 elements: root, context, entity, identifier, period, two dates

    with pytest.raises(InstanceReadError) as raised:
        read_instance_bytes(data, ReadLimits(max_elements=5))

    assert raised.value.code == "too_many_elements"
    read_instance_bytes(data, ReadLimits(max_elements=10))


def test_a_document_larger_than_the_limit_is_rejected_from_bytes_and_files(
    tmp_path: Path,
) -> None:
    data = wrap(CTX)
    path = tmp_path / "big.xml"
    path.write_bytes(data)
    limits = ReadLimits(max_bytes=len(data) - 1)

    with pytest.raises(InstanceReadError) as from_bytes:
        read_instance_bytes(data, limits)
    with pytest.raises(InstanceReadError) as from_file:
        read_instance_file(path, limits, chunk_size=64)

    assert from_bytes.value.code == from_file.value.code == "too_large"
    read_instance_bytes(data, ReadLimits(max_bytes=len(data)))


def test_reading_is_deterministic_and_streaming_matches_in_memory(tmp_path: Path) -> None:
    path = SYN / "dimensions.xml"

    whole = read_instance_bytes(path.read_bytes())

    assert read_instance_bytes(path.read_bytes()) == whole
    assert read_instance_file(path, chunk_size=7) == whole


def test_a_byte_order_mark_and_comments_do_not_change_the_result() -> None:
    plain = wrap(CTX)
    with_bom = b"\xef\xbb\xbf" + plain.replace(b"<xbrli:context", b"<!-- note --><xbrli:context")

    first = read_instance_bytes(plain)
    second = read_instance_bytes(with_bom)

    assert first.contexts == second.contexts
    assert first.sha256 != second.sha256


# ---- Every manifest fixture through the reader ----

MANIFEST = load_manifest()


@pytest.mark.parametrize("fixture", MANIFEST, ids=lambda f: f.id)
def test_every_fixture_reads_offline_into_its_hand_counted_inventory(fixture: Fixture) -> None:
    """Parser failures (``reader_error``) are kept apart from facts the ADR rules reject.

    Only malformed XML fails here. A fixture whose expected ADR outcome is a failed
    extraction or a rejected fact still reads completely: judging it is the normaliser's job.
    """
    if fixture.reader_error is not None:
        with pytest.raises(InstanceReadError) as raised:
            read_instance_file(fixture.path)
        assert raised.value.code == fixture.reader_error
        return

    raw = read_instance_file(fixture.path)

    observed = {
        "contexts": len(raw.contexts),
        "units": len(raw.units),
        "facts": len(raw.facts),
        "explicit_members": sum(len(c.explicit_members) for c in raw.contexts),
        "typed_members": sum(len(c.typed_members) for c in raw.contexts),
        "nil_facts": sum(1 for f in raw.facts if f.nil == "true"),
        "schema_refs": len(raw.schema_refs),
    }
    assert observed == fixture.inventory
    assert raw.sha256 == fixture.sha256


def test_only_malformed_xml_is_a_reader_failure() -> None:
    assert {f.id: f.reader_error for f in MANIFEST if f.reader_error} == {
        "malformed": "malformed_xml"
    }


def test_the_namespace_scope_fixture_resolves_each_qname_in_its_own_scope() -> None:
    raw = read("namespace_scope.xml")

    (member,) = raw.contexts[1].explicit_members
    assert member.member.qname == QName("m", "ComputeMember", EXT)
    assert raw.units[0].measures[0].qname == QName("cur", "USD", ISO)
    consolidated, segment = raw.facts
    assert consolidated.qname == QName("us-gaap", "Revenues", GAAP)
    assert segment.qname == QName(None, "Revenues", GAAP)
    assert (segment.context_ref, segment.text) == ("q_seg", "700000000")


def test_a_multi_megabyte_text_value_is_kept_exactly() -> None:
    # Text blocks in 10-K instances run to megabytes and arrive in many parser callbacks.
    block = ("<p>Segment note &amp; table</p>" * 100_000)[:3_000_000]
    escaped = block.replace("&", "&amp;").replace("<", "&lt;")
    body = f'{CTX}<t:NoteTextBlock xmlns:t="urn:t" contextRef="q">{escaped}</t:NoteTextBlock>'

    (fact,) = read_instance_bytes(wrap(body)).facts

    assert fact.text == block


def test_text_inside_an_element_that_is_neither_fact_nor_tuple_is_kept() -> None:
    # Invalid XBRL (a tuple child with neither contextRef nor children); kept, not dropped.
    body = f'{CTX}<t:Outer xmlns:t="urn:t"><t:Label>free text</t:Label></t:Outer>'

    raw = read_instance_bytes(wrap(body))

    assert [(t.qname.local, t.text) for t in raw.tuples] == [("Outer", ""), ("Label", "free text")]


def test_nothing_is_inferred_or_deduplicated_at_the_document_level() -> None:
    body = (
        f"{CTX}{CTX}"  # the same context id twice
        "<?wi-note keep me?>"
        "stray"
        '<t:A xmlns:t="urn:t" contextRef="missing" unitRef="nowhere" decimals="0">1</t:A>'
        '<link:footnoteLink xlink:type="extended"/>'
    )
    raw = read_instance_bytes(wrap(body))

    assert [c.id for c in raw.contexts] == ["q", "q"]
    assert (raw.facts[0].context_ref, raw.facts[0].unit_ref) == ("missing", "nowhere")
    assert raw.processing_instructions == (("wi-note", "keep me"),)
    assert raw.stray_text == ("stray",)
    assert [e.qname.local for e in raw.other_elements] == ["footnoteLink"]


@pytest.mark.parametrize("name", [":Revenues", "t:", "t:a:b"])
def test_a_name_that_is_not_a_namespace_qname_is_malformed(name: str) -> None:
    body = f'{CTX}<{name} xmlns:t="urn:t" contextRef="q">1</{name}>'

    with pytest.raises(InstanceReadError) as raised:
        read_instance_bytes(wrap(body))

    assert raised.value.code == "malformed_xml"
