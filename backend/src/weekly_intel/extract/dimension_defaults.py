"""Evidence for the dimension-default decision (ADR 0001 C7, D35). It decides nothing.

``investigate_dimension_defaults`` collects every ``dimension-default`` arc from the
supplied linkbases, prohibited and duplicate arcs included, with its extended link role
and provenance. It reports what the evidence shows (duplicates, prohibitions, several
roles, conflicting members, unresolved locators). It does **not** say which member is a
dimension's default, and it does not apply defaults to facts.

What is still open (``open_questions``): Dimensions 1.0 section 2.7.1 says the default is
global and that a dimension must not have more than one. How arcs from different
extended link roles, prohibitions and priorities combine, and what the extractor does on a
conflict, is decision D35 after spike B.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from weekly_intel.extract.linkbase import (
    ConceptRef,
    RawLinkbase,
    relationships,
    resolve_endpoint,
)
from weekly_intel.extract.schema import RawSchema

DIMENSION_DEFAULT = "http://xbrl.org/int/dim/arcrole/dimension-default"
HYPERCUBE_DIMENSION = "http://xbrl.org/int/dim/arcrole/hypercube-dimension"
DIMENSION_DOMAIN = "http://xbrl.org/int/dim/arcrole/dimension-domain"
DOMAIN_MEMBER = "http://xbrl.org/int/dim/arcrole/domain-member"
ALL = "http://xbrl.org/int/dim/arcrole/all"
NOT_ALL = "http://xbrl.org/int/dim/arcrole/notAll"


@dataclass(frozen=True)
class TaxonomyCheck:
    id: str
    status: Literal["unresolved"]
    needs: str


# Having parsers does not resolve these. Each needs evidence or a decision first.
TAXONOMY_CHECKS = (
    TaxonomyCheck(
        "C7/D35",
        "unresolved",
        "spike B: dimension-default arcs from real definition linkbases, then decision D35 on "
        "roles, prohibition and conflicts",
    ),
    TaxonomyCheck(
        "D7/D9",
        "unresolved",
        "spike A: the namespaces real instances use, then the registry allowlist and patterns",
    ),
    TaxonomyCheck(
        "item-types/D2",
        "unresolved",
        "spike B: the taxonomy schemas an instance depends on, supplied locally, to follow "
        "types and substitution groups; then decision D2",
    ),
)


@dataclass(frozen=True)
class DefaultArcEvidence:
    linkbase_sha256: str
    link_index: int
    link_role: str | None
    arc_order: int
    line: int
    dimension: ConceptRef
    member: ConceptRef
    use: str | None
    priority: str | None
    order: str | None
    problems: tuple[str, ...]


ObservationCode = Literal[
    "duplicate_arcs",
    "prohibited_arc",
    "multiple_roles",
    "conflicting_members",
    "conflicting_members_in_role",
    "unresolved_dimension",
    "unresolved_member",
]


@dataclass(frozen=True)
class DimensionDefaultObservation:
    dimension: str  # Clark name, or unresolved:<href>
    code: ObservationCode
    detail: str


@dataclass(frozen=True)
class DimensionDefaultReport:
    evidence: tuple[DefaultArcEvidence, ...]
    observations: tuple[DimensionDefaultObservation, ...]
    status: Literal["unresolved"]
    open_questions: tuple[str, ...]


OPEN_QUESTIONS = (
    "Dimensions 1.0 2.7.1 calls the default global: do dimension-default arcs in every "
    "extended link role count equally, and how do XBRL 2.1 prohibition and priority apply "
    "across roles (D35)?",
    "A dimension with more than one default is a Dimensions error "
    "(xbrldte:TooManyDefaultMembersError): does the extraction fail, or go to review (D35)?",
    "Defaults declared in standard taxonomy linkbases apply too: which linkbases make up "
    "the DTS of an SEC instance, supplied locally (spike B)?",
)


def investigate_dimension_defaults(
    linkbases: Sequence[RawLinkbase], schemas: Mapping[str, RawSchema]
) -> DimensionDefaultReport:
    """Every dimension-default arc as evidence, with observations. No default is chosen."""
    evidence: list[DefaultArcEvidence] = []
    for linkbase in linkbases:
        for rel in relationships(linkbase):
            if rel.arcrole != DIMENSION_DEFAULT:
                continue
            missing = ConceptRef(None, None, None, None, "no_href")
            dimension = resolve_endpoint(rel.source, schemas) if rel.source else missing
            member = resolve_endpoint(rel.target, schemas) if rel.target else missing
            evidence.append(
                DefaultArcEvidence(
                    rel.linkbase_sha256, rel.link_index, rel.link_role, rel.arc.order,
                    rel.arc.line, dimension, member, rel.arc.use, rel.arc.priority,
                    rel.arc.order_attr, rel.problems,
                )
            )  # fmt: skip

    observations: list[DimensionDefaultObservation] = []
    by_dimension: dict[str, list[DefaultArcEvidence]] = defaultdict(list)
    for item in evidence:
        by_dimension[item.dimension.lexical()].append(item)
    for dimension, items in by_dimension.items():

        def observe(code: ObservationCode, detail: str, dim: str = dimension) -> None:
            observations.append(DimensionDefaultObservation(dim, code, detail))

        if any(i.dimension.qname is None for i in items):
            observe("unresolved_dimension", str(items[0].dimension.problem))
        if any(i.member.qname is None for i in items):
            problems = sorted({str(i.member.problem) for i in items if i.member.qname is None})
            observe("unresolved_member", ", ".join(problems))
        if any(i.use == "prohibited" for i in items):
            observe("prohibited_arc", f"{sum(i.use == 'prohibited' for i in items)} arc(s)")
        signatures = [
            (i.link_role, i.member.lexical(), i.use, i.priority)
            for i in items
            if i.use != "prohibited"
        ]
        if len(signatures) != len(set(signatures)):
            observe("duplicate_arcs", "equal role, member, use and priority")
        roles = sorted({i.link_role or "" for i in items})
        if len(roles) > 1:
            observe("multiple_roles", ", ".join(roles))
        active = [i for i in items if i.use != "prohibited" and i.member.qname is not None]
        members = sorted({i.member.lexical() for i in active})
        if len(members) > 1:
            observe("conflicting_members", ", ".join(members))
        per_role: dict[str | None, set[str]] = defaultdict(set)
        for i in active:
            per_role[i.link_role].add(i.member.lexical())
        if any(len(found) > 1 for found in per_role.values()):
            observe("conflicting_members_in_role", "more than one member within one role")
    return DimensionDefaultReport(
        tuple(evidence), tuple(observations), "unresolved", OPEN_QUESTIONS
    )
