"""Taxonomy evidence about normalised facts. It observes; it changes and decides nothing.

``assess_facts`` compares each fact in a ``NormalizationResult`` with the concepts a local
``TaxonomySet`` declares, and records observations:
- the concept is not declared, ambiguous, or cannot be classified;
- it is outside the item group, or is a tuple used as an item;
- it is abstract, and abstract elements cannot appear in an instance (XML Schema);
- its ``xbrli:periodType`` contradicts the fact's context period (XBRL 2.1 5.1.1.1);
- its type chain ends in a built-in type that contradicts the ``unitRef`` (XBRL 2.1 4.6.2);
- an axis is not in the ``xbrldt:dimensionItem`` group, or a member is not declared.

The normalisation result is never modified: dispositions, outcome and eligibility stay as
they were. Whether an observation should reject a fact is a decision not yet made. An empty
observation list means only that these comparisons found nothing; it is not item-type
validation (D2), nor a namespace-registry (D7, D9) or dimension-default (C7, D35) check.

Traceability: the assessment carries the instance hash and the taxonomy set's
fingerprint, and each concept resolution names the document that declares it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from weekly_intel.extract.instance import RawContext, RawFact, RawInstance
from weekly_intel.extract.normalize import NormalizationResult
from weekly_intel.extract.schema import XBRLDT, XS
from weekly_intel.extract.taxonomy_set import ConceptResolution, TaxonomySet

# Built-in types derived from decimal, float or double (XML Schema Part 2); XBRL 2.1 1.4
# defines numeric items by these.
NUMERIC_BUILTINS = frozenset(
    {
        "decimal", "float", "double", "integer", "nonPositiveInteger", "negativeInteger",
        "long", "int", "short", "byte", "nonNegativeInteger", "unsignedLong", "unsignedInt",
        "unsignedShort", "unsignedByte", "positiveInteger",
    }
)  # fmt: skip

ObservationCode = Literal[
    "context_unavailable",
    "period_type_missing",
    "typed_member_not_assessed",
    "concept_not_declared",
    "concept_ambiguous",
    "concept_unresolved",
    "not_an_item",
    "tuple_used_as_item",
    "abstract_concept",
    "period_type_mismatch",
    "numeric_mismatch",
    "axis_not_declared",
    "axis_ambiguous",
    "axis_not_a_dimension",
    "member_not_declared",
    "member_ambiguous",
]


@dataclass(frozen=True)
class FactObservation:
    code: ObservationCode
    detail: str


@dataclass(frozen=True)
class FactTaxonomyEvidence:
    fact_order: int
    concept: ConceptResolution
    numeric_by_type: bool | None  # None when the type chain cannot tell
    observations: tuple[FactObservation, ...]


@dataclass(frozen=True)
class TaxonomyAssessment:
    instance_sha256: str
    taxonomy_fingerprint: str
    facts: tuple[FactTaxonomyEvidence, ...]

    @property
    def observed(self) -> bool:
        return any(e.observations for e in self.facts)

    @property
    def unverified_types(self) -> int:
        """Facts whose declared type chain could not show whether they are numeric."""
        return sum(e.numeric_by_type is None for e in self.facts)


def numeric_by_type(concept: ConceptResolution) -> bool | None:
    """Whether the declared type is numeric, when its chain reaches a built-in type."""
    if concept.type_terminal != "builtin":
        return None
    last = concept.type_chain[-1].qname
    if last is None or last.namespace != XS:
        return None
    return last.local in NUMERIC_BUILTINS


def _is_dimension(concept: ConceptResolution) -> bool:
    return any(
        s.qname is not None and (s.qname.namespace, s.qname.local) == (XBRLDT, "dimensionItem")
        for s in concept.substitution_chain
    )


def _period_kind(context: RawContext | None) -> str | None:
    if context is None or context.period.kind == "unrecognized":
        return None
    return "instant" if context.period.kind == "instant" else "duration"  # forever is a duration


def _concept_observations(
    concept: ConceptResolution, fact: RawFact, context: RawContext | None
) -> Iterable[FactObservation]:
    if concept.status == "not_found":
        yield FactObservation("concept_not_declared", concept.qname.clark)
        return
    if concept.status == "ambiguous":
        where = ", ".join(d.location for d in concept.declarations)
        yield FactObservation("concept_ambiguous", where)
        return
    if concept.classification == "tuple":
        yield FactObservation("tuple_used_as_item", str(concept.location))
    elif concept.classification == "not_a_concept":
        yield FactObservation("not_an_item", str(concept.location))
    elif concept.classification == "unresolved":
        yield FactObservation("concept_unresolved", concept.qname.clark)
    if (concept.abstract or "").strip() in ("true", "1"):
        yield FactObservation("abstract_concept", str(concept.location))
    declared, actual = concept.period_type, _period_kind(context)
    if concept.classification == "item" and declared not in ("instant", "duration"):
        yield FactObservation("period_type_missing", str(declared))
    if declared in ("instant", "duration") and actual is not None and declared != actual:
        yield FactObservation("period_type_mismatch", f"declared {declared}, context {actual}")
    numeric = numeric_by_type(concept)
    if numeric is not None and numeric != (fact.unit_ref is not None):
        yield FactObservation("numeric_mismatch", f"type is numeric: {numeric}")


def _dimension_observations(
    context: RawContext | None, taxonomy: TaxonomySet
) -> Iterable[FactObservation]:
    if context is None:
        return
    if context.typed_members:
        yield FactObservation("typed_member_not_assessed", str(len(context.typed_members)))
    for member in context.explicit_members:
        axis = member.dimension.qname
        if axis is not None:
            resolved = taxonomy.resolve_concept(axis.namespace or "", axis.local)
            if resolved.status == "not_found":
                yield FactObservation("axis_not_declared", axis.clark)
            elif resolved.status == "ambiguous":
                yield FactObservation("axis_ambiguous", axis.clark)
            elif not _is_dimension(resolved):
                yield FactObservation("axis_not_a_dimension", axis.clark)
        value = member.member.qname
        if value is not None:
            resolved = taxonomy.resolve_concept(value.namespace or "", value.local)
            if resolved.status == "not_found":
                yield FactObservation("member_not_declared", value.clark)
            elif resolved.status == "ambiguous":
                yield FactObservation("member_ambiguous", value.clark)


def assess_facts(
    result: NormalizationResult, raw: RawInstance, taxonomy: TaxonomySet
) -> TaxonomyAssessment:
    """Evidence for every fact of ``result``, against ``taxonomy``. Nothing is modified.

    Raises ValueError if ``result`` was not normalised from ``raw``.
    """
    if result.sha256 != raw.sha256:
        raise ValueError("the normalisation result belongs to a different document")
    ids = Counter(c.id for c in raw.contexts if c.id is not None)
    contexts = {c.id: c for c in raw.contexts if c.id is not None and ids[c.id] == 1}
    dimension_cache: dict[str | None, tuple[FactObservation, ...]] = {}
    concept_cache: dict[tuple[str, str], ConceptResolution] = {}
    facts: list[FactTaxonomyEvidence] = []
    for candidate in result.facts:
        fact = candidate.fact
        key = (fact.qname.namespace or "", fact.qname.local)
        if key not in concept_cache:
            concept_cache[key] = taxonomy.resolve_concept(*key)
        concept = concept_cache[key]
        context = contexts.get(fact.context_ref) if fact.context_ref is not None else None
        if fact.context_ref not in dimension_cache:
            unavailable = (FactObservation("context_unavailable", str(fact.context_ref)),)
            found = (
                unavailable
                if context is None
                else tuple(_dimension_observations(context, taxonomy))
            )
            dimension_cache[fact.context_ref] = found
        facts.append(
            FactTaxonomyEvidence(
                fact.order,
                concept,
                numeric_by_type(concept) if concept.status == "resolved" else None,
                (
                    *_concept_observations(concept, fact, context),
                    *dimension_cache[fact.context_ref],
                ),
            )
        )
    return TaxonomyAssessment(raw.sha256, taxonomy.fingerprint, tuple(facts))
