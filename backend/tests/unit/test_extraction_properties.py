"""Property-based checks over generated cases, and mutation checks of the gates.

Cases come from ``random.Random`` with fixed seeds, so every run is identical. Each
property has an oracle written independently of the code under test (Fractions,
reachability, path normalisation, hand-built expectations); none is computed by the
implementation it checks.
"""

from __future__ import annotations

import posixpath
import random
from collections import Counter
from decimal import Decimal
from fractions import Fraction
from itertools import product
from pathlib import Path

import pytest

import weekly_intel.extract.completeness as completeness_module
import weekly_intel.extract.linkbase as linkbase_module
import weekly_intel.extract.taxonomy_set as taxonomy_set_module
from tests.unit.test_normalize import CIK, USD, ctx, doc, em, rev
from tests.unit.test_taxonomy_hardening import AR, arc, dlink, linkbase, loc, schema
from weekly_intel.extract.completeness import StageStatus, extraction_status
from weekly_intel.extract.graphs import cyclic_components
from weekly_intel.extract.instance import InstanceReadError, ReadLimits, read_instance_bytes
from weekly_intel.extract.intervals import Reported, difference
from weekly_intel.extract.linkbase import relationships
from weekly_intel.extract.locations import ResolvedHref, resolve_href
from weekly_intel.extract.normalize import (
    DuplicateMember,
    NormalizationConfig,
    NormalizationResult,
    classify_duplicates,
    normalize,
)
from weekly_intel.extract.taxonomy_set import build_taxonomy_set, documents_from_directory

SET = Path(__file__).resolve().parents[1] / "fixtures" / "taxonomy" / "set"
CASES = 300


def seeded(seed: int) -> random.Random:
    """Reproducible test data; nothing here is cryptographic."""
    return random.Random(seed)  # noqa: S311


def half_unit(decimals: int | None) -> Fraction:
    return Fraction(0) if decimals is None else Fraction(1, 2) * Fraction(10) ** (-decimals)


def random_reported(rng: random.Random) -> tuple[Reported, Fraction, int | None]:
    decimals = rng.choice([None, *range(-9, 7)])
    scale = Fraction(10) ** (-(decimals if decimals is not None else rng.randint(0, 6)))
    exact = rng.randint(-(10**9), 10**9) * scale
    text = format(Decimal(exact.numerator) / Decimal(exact.denominator), "f")
    return Reported(Decimal(text), decimals), exact, decimals


# ---- Intervals and duplicates against exact fractions ----


def test_intervals_and_differences_match_exact_fractions() -> None:
    rng = seeded(1)
    for _ in range(CASES):
        (a, av, ad), (b, bv, bd) = random_reported(rng), random_reported(rng)
        assert Fraction(a.low) == av - half_unit(ad)
        assert Fraction(a.high) == av + half_unit(ad)
        derived = difference(a, b)
        assert Fraction(derived.value) == av - bv
        assert Fraction(derived.low) == (av - half_unit(ad)) - (bv + half_unit(bd))
        assert Fraction(derived.high) == (av + half_unit(ad)) - (bv - half_unit(bd))


def test_a_value_with_a_digit_beyond_its_decimals_is_always_refused() -> None:
    rng = seeded(2)
    for _ in range(CASES):
        decimals = rng.randint(-9, 9)
        extra = Fraction(rng.randint(1, 9)) * Fraction(10) ** (-(decimals + 1))
        exact = rng.randint(-1000, 1000) * Fraction(10) ** (-decimals) + extra
        value = Decimal(exact.numerator) / Decimal(exact.denominator)
        with pytest.raises(ValueError, match="excess digits"):
            Reported(value, decimals)


def oracle_class(items: list[tuple[Fraction, int | None]]) -> str:
    """Consistent iff some interval endpoint lies in every interval (independent form)."""
    if len(set(items)) == 1:
        return "complete"
    for decimals in {d for _, d in items}:
        if len({v for v, d in items if d == decimals}) > 1:
            return "inconsistent"
    spans = [(v - half_unit(d), v + half_unit(d)) for v, d in items]
    points = [end for span in spans for end in span]
    shared = any(all(lo <= p <= hi for lo, hi in spans) for p in points)
    return "consistent" if shared else "inconsistent"


def test_duplicate_classes_match_an_independent_oracle() -> None:
    rng = seeded(3)
    seen: Counter[str] = Counter()
    for _ in range(3 * CASES):
        base = rng.randint(-50, 50) * 1000
        members: list[DuplicateMember] = []
        items: list[tuple[Fraction, int | None]] = []
        for order in range(rng.randint(2, 4)):
            decimals = rng.choice([-3, -2, -1, 0, None])
            step = Fraction(1) if decimals is None else Fraction(10) ** (-decimals)
            offset = rng.choice([0, 0, Fraction(1, 2) * step, rng.randint(-3, 3) * step])
            exact = Fraction(round(Fraction(base) / step)) * step + offset
            if decimals is not None and (exact / step).denominator != 1:
                exact = Fraction(round(exact / step)) * step
            text = format(Decimal(exact.numerator) / Decimal(exact.denominator), "f")
            members.append(
                DuplicateMember(order, False, True, Reported(Decimal(text), decimals), text)
            )
            items.append((exact, decimals))
        expected = oracle_class(items)
        seen[expected] += 1
        assert classify_duplicates(members).classification == expected, items
    assert min(seen.values()) >= 30, seen  # every class is really exercised


# ---- Document order, namespaces, whitespace and Unicode ----


def facts_summary(result: NormalizationResult) -> Counter[tuple[str | None, str, str | None]]:
    return Counter(
        (
            c.fact.text,
            c.disposition,
            None if c.group is None else result.groups[c.group].classification,
        )
        for c in result.facts
    )


def test_normalisation_does_not_depend_on_the_order_of_facts() -> None:
    rng = seeded(4)
    contexts = ctx("a") + ctx("b") + ctx("s", em("ax:Seg", "ax:A")) + USD
    values = ["5", "5.0", "7", "1000000000"]
    for _ in range(60):
        facts = [
            rev(rng.choice("abs"), rng.choice(values), rng.choice(["0", "-9", "INF"]))
            for _ in range(rng.randint(2, 7))
        ]
        first = normalize(
            read_instance_bytes(doc(contexts + "".join(facts))), NormalizationConfig(CIK)
        )
        rng.shuffle(facts)
        second = normalize(
            read_instance_bytes(doc(contexts + "".join(facts))), NormalizationConfig(CIK)
        )
        assert facts_summary(first) == facts_summary(second)
        assert first.outcome == second.outcome


def test_keys_do_not_depend_on_prefixes_even_when_prefixes_are_shadowed() -> None:
    rng = seeded(5)
    names = ["p", "q", "ns1", "ax"]  # "ax" is already bound to urn:ax on the root
    for _ in range(CASES):
        axis, member = rng.choice(names), rng.choice(names)
        attributes = f'xmlns:{axis}="urn:axis" dimension="{axis}:Seg"'
        if member != axis:
            attributes += f' xmlns:{member}="urn:member"'
        prefix = member if member != axis else axis
        segment = f"<xbrldi:explicitMember {attributes}>{prefix}:M</xbrldi:explicitMember>"
        (fact,) = normalize(
            read_instance_bytes(doc(ctx("c", segment) + USD + rev("c", "5"))),
            NormalizationConfig(CIK),
        ).facts
        expected_member = "urn:member" if member != axis else "urn:axis"
        assert fact.key is not None
        assert fact.key.dimensions == ((("urn:axis", "Seg"), (expected_member, "M")),)


def test_xml_whitespace_around_values_never_changes_the_value() -> None:
    rng = seeded(6)
    for _ in range(100):
        pad = "".join(rng.choice(" \t\r\n") for _ in range(rng.randint(0, 5)))
        raw = read_instance_bytes(doc(ctx("c") + USD + rev("c", f"{pad}5{pad}")))
        (fact,) = normalize(raw, NormalizationConfig(CIK)).facts
        assert fact.value == Decimal(5)
        assert fact.fact.text == pad.replace("\r\n", "\n").replace("\r", "\n") + "5" + (
            pad.replace("\r\n", "\n").replace("\r", "\n")
        )  # XML line-end normalisation, nothing else


@pytest.mark.parametrize("digits", ["\u0665", "\uff15", "\u096b", "\u2075"])
def test_non_ascii_digits_are_never_read_as_numbers(digits: str) -> None:
    raw = read_instance_bytes(doc(ctx("c") + USD + rev("c", digits)))

    (fact,) = normalize(raw, NormalizationConfig(CIK)).facts
    assert fact.value is None
    assert fact.disposition == "unresolved"


# ---- XML limits at their exact boundaries ----


def read_error(data: bytes, limits: ReadLimits) -> str | None:
    try:
        read_instance_bytes(data, limits)
    except InstanceReadError as error:
        return error.code
    return None


def test_the_depth_and_element_limits_are_exact() -> None:
    rng = seeded(7)
    for _ in range(100):
        depth, limit = rng.randint(1, 12), rng.randint(2, 14)
        data = doc("<t:a>" * depth + "</t:a>" * depth)
        deepest = max(2, depth + 1)  # the wrapper's schemaRef is at depth 2
        expected = None if deepest <= limit else "too_deep"
        assert read_error(data, ReadLimits(max_depth=limit)) == expected, (depth, limit)
        elements = depth + 2  # root, schemaRef, and the nested elements
        for cap in (elements - 1, elements):
            expected = None if elements <= cap else "too_many_elements"
            assert read_error(data, ReadLimits(max_elements=cap)) == expected, (elements, cap)


# ---- Graphs and locations against independent oracles ----


def oracle_components(edges: dict[str, set[str]]) -> list[tuple[str, ...]]:
    nodes = sorted(set(edges) | {t for targets in edges.values() for t in targets})
    reach = {(a, b): b in edges.get(a, set()) for a, b in product(nodes, nodes)}
    for k, i, j in product(nodes, nodes, nodes):  # Floyd-Warshall reachability
        reach[i, j] = reach[i, j] or (reach[i, k] and reach[k, j])
    groups: list[tuple[str, ...]] = []
    used: set[str] = set()
    for node in nodes:
        if node in used or not reach[node, node]:
            continue
        group = tuple(n for n in nodes if n == node or (reach[node, n] and reach[n, node]))
        used.update(group)
        groups.append(group)
    return groups


def test_cyclic_components_match_mutual_reachability() -> None:
    rng = seeded(8)
    cyclic = 0
    for _ in range(CASES):
        nodes = [chr(ord("a") + i) for i in range(rng.randint(1, 7))]
        density = rng.random()
        edges = {n: {m for m in nodes if rng.random() < density} for n in nodes}
        expected = oracle_components(edges)
        cyclic += bool(expected)
        assert cyclic_components(edges) == expected, edges
    assert cyclic > 50


def test_relative_locations_match_posix_normalisation_and_flag_escapes() -> None:
    rng = seeded(9)
    parts = ["a", "b", "c.xsd", "..", ".", "d"]
    escapes = 0
    for _ in range(3 * CASES):
        base = "/".join(rng.choice("xyz") for _ in range(rng.randint(0, 3))) + "/ext.xsd"
        base = base.lstrip("/")
        href = "/".join(rng.choice(parts) for _ in range(rng.randint(1, 5))) + "/std.xsd"
        normalised = posixpath.normpath(posixpath.join(posixpath.dirname(base), href))
        resolved = resolve_href(base, href)
        if normalised.startswith(".."):
            escapes += 1
            assert resolved == ResolvedHref(None, None, "outside_root"), (base, href)
        else:
            assert resolved == ResolvedHref(normalised, None, None), (base, href)
    assert escapes > 50


def test_the_taxonomy_set_is_the_same_for_any_supply_order() -> None:
    rng = seeded(10)
    items = list(documents_from_directory(SET).items())
    reference = build_taxonomy_set(dict(items), ["ext.xsd"])
    for _ in range(8):
        rng.shuffle(items)
        other = build_taxonomy_set(dict(items), ["ext.xsd"])
        assert other == reference
        assert other.fingerprint == reference.fingerprint
        assert other.concepts() == reference.concepts()


# ---- Mutation checks of the gates ----


def test_mutation_clamping_locations_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    def clamping(base: str, href: str) -> ResolvedHref:
        body, _, fragment = href.partition("#")
        path = posixpath.normpath(posixpath.join(posixpath.dirname(base), body)).lstrip("./")
        return ResolvedHref(path, fragment or None, None)

    good = resolve_href("ext.xsd", "../std.xsd")
    monkeypatch.setattr("tests.unit.test_extraction_properties.resolve_href", clamping)

    assert good.problem == "outside_root"
    assert clamping("ext.xsd", "../std.xsd").document == "std.xsd"  # the mutant matches
    with pytest.raises(AssertionError):
        test_relative_locations_match_posix_normalisation_and_flag_escapes()


def test_mutation_clamping_inside_the_taxonomy_set_matches_the_wrong_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    documents = {
        "ext.xsd": schema('<xs:import namespace="urn:s" schemaLocation="../std.xsd"/>'),
        "std.xsd": schema("", target="urn:s"),
    }

    def clamping(base: str, href: str) -> ResolvedHref:
        resolved = resolve_href(base, href)
        if resolved.problem == "outside_root":
            return ResolvedHref(href.replace("../", ""), None, None)
        return resolved

    honest = {d.location for d in build_taxonomy_set(documents, ["ext.xsd"]).documents}
    monkeypatch.setattr(taxonomy_set_module, "resolve_href", clamping)
    mutant = {d.location for d in build_taxonomy_set(documents, ["ext.xsd"]).documents}

    assert honest == {"ext.xsd"}
    assert mutant == {"ext.xsd", "std.xsd"}  # what the hardening test refuses


def test_mutation_not_performed_treated_as_done_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    def optimistic(result: object, *_: object) -> StageStatus:
        return StageStatus("normalize", "done", "mutant")

    monkeypatch.setattr(completeness_module, "_normalize_stage", optimistic)

    status = extraction_status(raw=read_instance_bytes(doc(ctx("q") + USD + rev("q", "5"))))

    assert status.stage("normalize").state == "done"  # the mutant is visible to the test
    assert status.production_eligible is False  # and other stages still block


def test_cycle_detection_in_linkbases_uses_every_arc() -> None:
    names = ["A", "B", "C"]
    data = linkbase(
        dlink(
            "urn:r",
            *(loc(f"s.xsd#{n}", n) for n in names),
            arc("A", "B"),
            arc("B", "C"),
            arc("C", "A"),
        )
    )
    rels = relationships(linkbase_module.read_linkbase_bytes(data))

    cycles = linkbase_module.find_cycles(rels, AR, {})
    assert cycles == (("urn:r", tuple(f"unresolved:s.xsd#{n}" for n in names)),)
