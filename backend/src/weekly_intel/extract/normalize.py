"""XBRL normaliser: stage 2 of extraction (docs/spikes/spike-a-execution.md 8).

Input: a ``RawInstance`` from ``extract.instance`` and an explicit ``NormalizationConfig``.
Output: a ``NormalizationResult`` listing every raw fact, in document order, with:
- its canonical key, or the findings that stop a key from being built safely;
- its exact value and accuracy;
- its findings, its disposition, and its duplicate group.

**Findings and actions.** Each check yields a ``Finding``. The finding carries the ADR
failure code where the ADR names one, the rule it comes from, and the ADR decision that
governs its action. The checks themselves follow the specifications and SEC rules
recorded in ADR 0001 revision 9. Their actions apply only when the decision is in
``config.approved``:
- the default is ``APPROVED_DECISIONS``, that is D38 (fractions);
- any other finding leaves its fact **unresolved**, rather than silently enforcing a
  provisional decision;
- a finding with no governing decision never acts, and always leaves the fact unresolved.

**Five separate things.**
1. A check is performed.
2. It records a ``Finding``.
3. The finding's decision may or may not be in ``config.approved``.
4. Only then is its action enforced: a rejection, a failure, or a D31 choice.
5. Production eligibility (``Eligibility``) is separate again from ``outcome``: it needs
   every decision in ``GOVERNING_DECISIONS`` approved and no pending check. A result can
   be ``complete`` and still not eligible, and today every result is, because C7, D7/D9
   and the item-type check wait for the spikes.

``FactKey`` is therefore provisional until D30, D36 and D37 are approved. ``accepted`` means
the fact passed every check performed; it is not approval.

**Never done here:**
- converting ``precision`` into ``decimals``, dividing fractions, or rounding;
- turning a nil or missing fact into zero;
- applying dimension defaults (C7 needs spike B), or mapping namespaces to taxonomies
  (D7 and D9 need spike A);
- dropping a fact: every raw fact appears in the result, rejections included;
- persistence. The result is plain data, and assumes no table (D44 is not approved).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

from weekly_intel.extract.instance import (
    LINK,
    XML_NS,
    QNameValue,
    RawContext,
    RawFact,
    RawInstance,
    RawUnit,
)
from weekly_intel.extract.intervals import Reported

APPROVED_DECISIONS = frozenset({"D38"})
SEC_CIK_SCHEME = "http://www.sec.gov/CIK"
DECIMALS_RANGE = (-30, 30)  # ADR 0001 5.4 V7, a project limit (D25)

_XS_DECIMAL = re.compile(r"^[+-]?([0-9]+(\.[0-9]*)?|\.[0-9]+)$")
_DECIMALS = re.compile(r"^(INF|[+-]?[0-9]+)$")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_WHITESPACE = re.compile(r"[ \t\r\n]+")

Action = Literal["reject_fact", "fail_extraction", "select_preferred", "none"]
Disposition = Literal["accepted", "rejected", "unresolved", "nil"]
Outcome = Literal["complete", "incomplete", "unresolved", "failed"]
Classification = Literal["complete", "consistent", "inconsistent", "unresolved"]

Expanded = tuple[str, str]  # (namespace URI, local name); "" for no namespace


@dataclass(frozen=True)
class Rule:
    decision: str | None  # the ADR decision that governs the action; None: no decision
    action: Action
    source: str


# Every finding label the normaliser can produce: governing decision, the action once that
# decision is approved, and the rule's source. Labels are "<ADR code>[:<detail>]".
RULES: dict[str, Rule] = {
    "fraction_unsupported": Rule("D38", "reject_fact", "ADR 0001 5.6 F1"),
    "fraction_duplicate_unverifiable": Rule("D38", "fail_extraction", "ADR 0001 5.6 F2"),
    "precision_not_supported": Rule("D24", "fail_extraction", "ADR 0001 5.4 V5; EFM v68 6.5.17"),
    "precision_not_supported:with_decimals": Rule(
        "D24", "fail_extraction", "XBRL 2.1 4.6.3 (never both); ADR 0001 5.4 V5"
    ),
    "invalid_fact:accuracy_missing": Rule("D17", "fail_extraction", "XBRL 2.1 4.6.3; V6"),
    "invalid_fact:decimals_invalid": Rule("D17", "fail_extraction", "XBRL 2.1 4.6.5; V7"),
    "invalid_fact:value_not_decimal": Rule("D17", "fail_extraction", "xs:decimal; V4"),
    "invalid_fact:nil_with_accuracy": Rule("D17", "fail_extraction", "XBRL 2.1 4.6.3; V1"),
    "invalid_fact:accuracy_on_non_numeric": Rule("D17", "fail_extraction", "XBRL 2.1 4.6.3"),
    "invalid_fact:nil_invalid": Rule("D17", "fail_extraction", "xs:boolean lexical space"),
    "invalid_fact:excess_digits": Rule(
        "D25", "fail_extraction", "Calculations 1.1 5.3; EFM v68 6.5.37; V8"
    ),
    "invalid_fact:unexpected_content": Rule(None, "none", "XBRL 2.1 4.6: item content"),
    "decimals_out_of_range": Rule("D25", "fail_extraction", "ADR 0001 5.4 V7 (project limit)"),
    "tuple_unsupported": Rule("D34", "fail_extraction", "ADR 0001 4.4 C11"),
    "context_missing": Rule(None, "none", "XBRL 2.1 4.6.1"),
    "context_ambiguous": Rule(None, "none", "XBRL 2.1 4.7.1 (context id is an XML ID)"),
    "unit_missing": Rule(None, "none", "XBRL 2.1 4.6.2"),
    "unit_ambiguous": Rule(None, "none", "XBRL 2.1 4.8.1 (unit id is an XML ID)"),
    "entity_mismatch:missing": Rule("D33", "fail_extraction", "XBRL 2.1 4.7.3; ADR 0001 C1"),
    "entity_mismatch:scheme": Rule("D33", "fail_extraction", "ADR 0001 4.4 C1"),
    "entity_mismatch:identifier": Rule("D33", "fail_extraction", "ADR 0001 4.4 C1"),
    "period_unsupported:forever": Rule("D32", "fail_extraction", "C8; EFM v68 6.5.38"),
    "period_unsupported:not_date_only": Rule("D32", "fail_extraction", "ADR 0001 4.4 C8"),
    "period_unsupported:unrecognized": Rule("D32", "fail_extraction", "XBRL 2.1 4.7.2; C8"),
    "period_unsupported:end_before_start": Rule("D32", "fail_extraction", "XBRL 2.1 4.7.2"),
    "scenario_unsupported": Rule("D34", "fail_extraction", "ADR 0001 4.4 C2; EFM v68 6.5.4"),
    "segment_content_unsupported": Rule("D34", "fail_extraction", "ADR 0001 4.4 C3"),
    "typed_member_unsupported": Rule("D19", "fail_extraction", "ADR 0001 4.3, C3"),
    "repeated_dimension": Rule("D34", "fail_extraction", "Dimensions 1.0 3.1.4.2; C4"),
    "unbound_prefix": Rule("D36", "fail_extraction", "ADR 0001 4.4 C5"),
    "invalid_qname": Rule("D36", "fail_extraction", "xs:QName; ADR 0001 4.4 C5"),
    "unit_not_simplest": Rule("D37", "fail_extraction", "XBRL 2.1 4.8.4; C9"),
    "unit_unrecognized": Rule(None, "none", "XBRL 2.1 4.8"),
    "unit_repeated_measure": Rule(None, "none", "XBRL 2.1 4.10 (measures compared as sets)"),
    "inconsistent_duplicates": Rule("D18", "fail_extraction", "OIM 1.0 6.3; ADR 0001 5.5"),
    "duplicate_selection_pending": Rule("D31", "select_preferred", "ADR 0001 5.5, D31"),
    "duplicate_unclassifiable": Rule(None, "none", "OIM 1.0 6 (no usable accuracy)"),
    "dts_unsupported:schema_ref_count": Rule("D40", "fail_extraction", "ADR 0001 4.4 C12"),
    "duplicate_member_unresolved": Rule(None, "none", "D31 cannot choose among unresolved members"),
    "tuple_unsupported:content": Rule("D34", "fail_extraction", "ADR 0001 4.4 C11"),
    "unsupported_content:stray_text": Rule(None, "none", "XBRL 2.1 4.1 (xbrl content model)"),
    "unsupported_content:element": Rule(None, "none", "XBRL 2.1 4.1 (xbrl content model)"),
    "context_id_duplicate": Rule(None, "none", "XBRL 2.1 4.7.1"),
    "unit_id_duplicate": Rule(None, "none", "XBRL 2.1 4.8.1"),
}


# Every decision a production-eligible result would rest on: each rule's decision, plus
# D30 (canonical key semantics) and D3 (which instance in a filing is authoritative).
GOVERNING_DECISIONS = frozenset(
    {r.decision for r in RULES.values() if r.decision is not None} | {"D30", "D3"}
)
_ASCII_CIK = re.compile(r"^[0-9]{1,10}$")
_ASCII_DIGITS = re.compile(r"^[0-9]+$")


@dataclass(frozen=True)
class Finding:
    label: str
    decision: str | None
    action: Action
    active: bool  # the decision is approved, so the action applies
    source: str
    detail: str

    @property
    def code(self) -> str:
        return self.label.split(":", 1)[0]


@dataclass(frozen=True)
class NormalizationConfig:
    """``company_cik`` is the filer's CIK for the C1 identifier check (None: not checked).

    ``approved`` holds the ADR decisions whose actions may apply.
    """

    company_cik: str | None
    approved: frozenset[str] = APPROVED_DECISIONS

    def __post_init__(self) -> None:
        if self.company_cik is not None and not _ASCII_CIK.fullmatch(self.company_cik):
            raise ValueError(f"company CIK must be 1 to 10 ASCII digits: {self.company_cik!r}")


@dataclass(frozen=True, order=True)
class FactKey:
    """The semantic identity of a fact (ADR 0001 4.4 C10; XBRL 2.1 4.10; OIM 1.0 6).

    - ``entity``: (scheme, identifier) as written. XBRL 2.1 S-Equal compares them as
      strings, and the C1 check ensures there is one CIK per instance.
    - ``period``: ("duration", start, end) or ("instant", None, date), as written dates.
    - ``dimensions``: the sorted set of explicit (axis, member) pairs. No defaults are
      applied (C7 needs spike B).
    - ``unit``: sorted numerator and denominator measures; None for non-numeric facts.
    - ``language``: the lower-cased effective xml:lang, for non-numeric facts only.

    Concepts and measures are full expanded names: no taxonomy collapse (D9).
    """

    concept: Expanded
    entity: tuple[str, str]
    period: tuple[str, str | None, str]
    dimensions: tuple[tuple[Expanded, Expanded], ...]
    unit: tuple[tuple[Expanded, ...], tuple[Expanded, ...]] | None
    language: str | None


@dataclass(frozen=True)
class CandidateFact:
    fact: RawFact  # provenance: document order, line, every raw value
    numeric: bool
    key: FactKey | None
    value: Decimal | None  # exact, from the lexical form; None if nil, fraction or invalid
    accuracy: Reported | None  # value with its decimals; None without usable decimals
    findings: tuple[Finding, ...]
    disposition: Disposition
    group: int | None  # index into NormalizationResult.groups


@dataclass(frozen=True)
class DuplicateMember:
    order: int
    nil: bool
    numeric: bool
    accuracy: Reported | None
    text: str | None


@dataclass(frozen=True)
class GroupClass:
    classification: Classification
    reason: str


@dataclass(frozen=True)
class DuplicateGroup:
    key: FactKey
    members: tuple[int, ...]  # fact orders, in document order
    classification: Classification
    reason: str
    preferred: int | None  # set only when D31 is approved


@dataclass(frozen=True)
class Rejection:
    fact_order: int
    key: FactKey | None
    reason: str
    decision: str


@dataclass(frozen=True)
class Eligibility:
    """Whether the result may be used in production, kept apart from ``outcome``.

    ``outcome`` says what the checks found. Production use also needs every governing
    decision approved (``unapproved_decisions`` empty) and every check performed
    (``pending_checks`` empty). Until the spikes run, the pending checks alone keep this
    False.
    """

    production_eligible: bool
    unapproved_decisions: tuple[str, ...]
    pending_checks: tuple[str, ...]


@dataclass(frozen=True)
class NormalizationResult:
    sha256: str
    outcome: Outcome
    failure: Finding | None
    facts: tuple[CandidateFact, ...]
    rejections: tuple[Rejection, ...]
    groups: tuple[DuplicateGroup, ...]
    document_findings: tuple[Finding, ...]
    pending_checks: tuple[str, ...]
    eligibility: Eligibility

    def count(self, disposition: Disposition) -> int:
        return sum(1 for f in self.facts if f.disposition == disposition)


def _finding(label: str, config: NormalizationConfig, detail: str = "") -> Finding:
    rule = RULES[label]
    active = rule.decision is not None and rule.decision in config.approved
    return Finding(label, rule.decision, rule.action, active, rule.source, detail)


def _collapse(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip(" ")


def _expanded(value: QNameValue) -> Expanded | None:
    if value.qname is None:
        return None
    return (value.qname.namespace or "", value.qname.local)


def _qname_finding(value: QNameValue, config: NormalizationConfig, what: str) -> Finding | None:
    if value.error == "unbound_prefix":
        return _finding("unbound_prefix", config, f"{what} {value.lexical!r}")
    if value.error == "invalid_qname":
        return _finding("invalid_qname", config, f"{what} {value.lexical!r}")
    return None


@dataclass
class _ContextInfo:
    entity: tuple[str, str] | None = None
    period: tuple[str, str | None, str] | None = None
    dimensions: tuple[tuple[Expanded, Expanded], ...] | None = None
    findings: list[Finding] = field(default_factory=lambda: [])


def _check_date(text: str) -> date | None:
    if not _DATE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _context_info(context: RawContext, config: NormalizationConfig) -> _ContextInfo:
    info = _ContextInfo()
    add = info.findings.append
    if context.entity_scheme is None or context.entity_identifier is None:
        add(_finding("entity_mismatch:missing", config))
    else:
        # xs:anyURI and xs:token: whitespace collapses; the check and the key agree.
        scheme = _collapse(context.entity_scheme)
        identifier = _collapse(context.entity_identifier)
        info.entity = (scheme, identifier)
        if scheme != SEC_CIK_SCHEME:
            add(_finding("entity_mismatch:scheme", config, scheme))
        if config.company_cik is not None and not (
            _ASCII_DIGITS.fullmatch(identifier) and int(identifier) == int(config.company_cik)
        ):
            add(_finding("entity_mismatch:identifier", config, identifier))

    period = context.period
    if period.kind == "forever":
        add(_finding("period_unsupported:forever", config))
    elif period.kind == "unrecognized":
        add(_finding("period_unsupported:unrecognized", config))
    elif period.kind == "instant" and period.instant is not None:
        instant = _collapse(period.instant)  # xs:date whitespace collapses
        if _check_date(instant) is None:
            add(_finding("period_unsupported:not_date_only", config, period.instant))
        else:
            info.period = ("instant", None, instant)
    elif period.start_date is not None and period.end_date is not None:
        start_text, end_text = _collapse(period.start_date), _collapse(period.end_date)
        start, end = _check_date(start_text), _check_date(end_text)
        if start is None or end is None:
            detail = f"{period.start_date}..{period.end_date}"
            add(_finding("period_unsupported:not_date_only", config, detail))
        elif end < start:
            add(_finding("period_unsupported:end_before_start", config, f"{start}..{end}"))
        else:
            info.period = ("duration", start_text, end_text)

    blocked = False
    if context.scenario is not None:
        add(_finding("scenario_unsupported", config))
        blocked = True
    if context.other_segment_content:
        add(_finding("segment_content_unsupported", config))
        blocked = True
    if context.typed_members:
        add(_finding("typed_member_unsupported", config))
        blocked = True
    pairs: list[tuple[Expanded, Expanded]] = []
    axes: set[Expanded] = set()
    for member in context.explicit_members:
        for value, what in ((member.dimension, "dimension"), (member.member, "member")):
            problem = _qname_finding(value, config, what)
            if problem is not None:
                add(problem)
                blocked = True
        axis, value = _expanded(member.dimension), _expanded(member.member)
        if axis is None or value is None:
            continue
        if axis in axes:
            add(_finding("repeated_dimension", config, f"{axis[1]}"))
            blocked = True
        axes.add(axis)
        pairs.append((axis, value))
    if not blocked:
        info.dimensions = tuple(sorted(pairs))
    return info


@dataclass
class _UnitInfo:
    unit: tuple[tuple[Expanded, ...], tuple[Expanded, ...]] | None = None
    findings: list[Finding] = field(default_factory=lambda: [])


def _unit_info(unit: RawUnit, config: NormalizationConfig) -> _UnitInfo:
    info = _UnitInfo()
    if unit.numerator is None and unit.measures:
        groups = (unit.measures, ())
    elif unit.numerator is not None and unit.denominator and unit.numerator and not unit.measures:
        groups = (unit.numerator, unit.denominator)
    else:
        info.findings.append(_finding("unit_unrecognized", config, str(unit.id)))
        return info
    resolved: list[tuple[Expanded, ...]] = []
    for measures in groups:
        names: list[Expanded] = []
        for measure in measures:
            problem = _qname_finding(measure, config, "measure")
            name = _expanded(measure)
            if problem is not None or name is None:
                info.findings.append(problem or _finding("invalid_qname", config))
                continue
            names.append(name)
        if len(set(names)) != len(names):
            info.findings.append(_finding("unit_repeated_measure", config, str(unit.id)))
        resolved.append(tuple(sorted(names)))
    if info.findings:
        return info
    numerator, denominator = resolved
    if set(numerator) & set(denominator):
        info.findings.append(_finding("unit_not_simplest", config, str(unit.id)))
    info.unit = (numerator, denominator)
    return info


def _by_id[T: (RawContext, RawUnit)](items: Sequence[T]) -> tuple[dict[str, T], set[str]]:
    found: dict[str, T] = {}
    duplicates: set[str] = set()
    for item in items:
        if item.id is None:
            continue
        if item.id in found:
            duplicates.add(item.id)
        found[item.id] = item
    return found, duplicates


def _language(fact: RawFact, raw: RawInstance) -> str | None:
    """The effective xml:lang: on the fact, else the nearest tuple, else the root."""
    chains = [fact.attributes]
    chains += [raw.tuples[order].attributes for order in reversed(fact.tuple_path)]
    chains.append(raw.root_attributes)
    for attributes in chains:
        for attribute in attributes:
            if attribute.qname.namespace == XML_NS and attribute.qname.local == "lang":
                return _collapse(attribute.value).lower()
    return None


def _is_nil(fact: RawFact, findings: list[Finding], config: NormalizationConfig) -> bool:
    if fact.nil is None:
        return False
    value = _collapse(fact.nil)
    if value in ("true", "1"):
        return True
    if value not in ("false", "0"):
        findings.append(_finding("invalid_fact:nil_invalid", config, fact.nil))
    return False


def _accuracy(
    fact: RawFact, findings: list[Finding], config: NormalizationConfig
) -> tuple[Decimal | None, Reported | None]:
    """Value and accuracy of a numeric, non-nil, non-fraction item (V4 to V9)."""
    value: Decimal | None = None
    lexical = _collapse(fact.text or "")
    if _XS_DECIMAL.fullmatch(lexical):
        value = Decimal(lexical)
    else:
        findings.append(_finding("invalid_fact:value_not_decimal", config, repr(fact.text)))
    if fact.precision is not None:
        label = (
            "precision_not_supported"
            if fact.decimals is None
            else ("precision_not_supported:with_decimals")
        )
        findings.append(_finding(label, config, fact.precision))
        return value, None  # precision is never converted into decimals
    if fact.decimals is None:
        findings.append(_finding("invalid_fact:accuracy_missing", config))
        return value, None
    decimals_text = _collapse(fact.decimals)
    if not _DECIMALS.fullmatch(decimals_text):
        findings.append(_finding("invalid_fact:decimals_invalid", config, fact.decimals))
        return value, None
    decimals = None if decimals_text == "INF" else int(decimals_text)
    if decimals is not None and not DECIMALS_RANGE[0] <= decimals <= DECIMALS_RANGE[1]:
        findings.append(_finding("decimals_out_of_range", config, decimals_text))
        return value, None
    if value is None:
        return None, None
    try:
        return value, Reported(value, decimals)
    except ValueError:
        findings.append(_finding("invalid_fact:excess_digits", config, f"{value} at {decimals}"))
        return value, None


def classify_duplicates(members: Sequence[DuplicateMember]) -> GroupClass:
    """Classify facts sharing one key (OIM 1.0 6.1 to 6.3; ADR 0001 5.5).

    Numeric facts are compared by value and by their closed accuracy intervals. Any member
    without usable accuracy makes the group unresolved, because precision is never turned
    into decimals. Non-numeric facts compare after whitespace normalisation.
    """
    nils = [m for m in members if m.nil]
    if nils and len(nils) != len(members):
        return GroupClass("inconsistent", "nil mixed with non-nil (OIM 6.3; Calc 1.1 5.6)")
    if nils:
        return GroupClass("complete", "all nil")
    if not members[0].numeric:
        texts = {_collapse(m.text or "") for m in members}
        if len(texts) == 1:
            return GroupClass("complete", "equal after whitespace normalisation")
        return GroupClass("inconsistent", "different values")
    accuracies = [m.accuracy for m in members]
    if any(a is None for a in accuracies):
        return GroupClass("unresolved", "a member has no usable value and decimals")
    usable = [a for a in accuracies if a is not None]
    if len({(a.value, a.decimals) for a in usable}) == 1:
        return GroupClass("complete", "equal values and decimals (OIM 6.1)")
    by_decimals: dict[int | None, set[Decimal]] = defaultdict(set)
    for accuracy in usable:
        by_decimals[accuracy.decimals].add(accuracy.value)
    if any(len(values) > 1 for values in by_decimals.values()):
        return GroupClass("inconsistent", "equal decimals with different values (OIM 6.2.1)")
    if max(a.low for a in usable) <= min(a.high for a in usable):
        return GroupClass("consistent", "closed intervals share a point (OIM 6.2.1)")
    return GroupClass("inconsistent", "intervals do not meet (OIM 6.3)")


def _preferred(members: Sequence[DuplicateMember]) -> int:
    """D31: the maximum decimals (INF highest), the first in document order on a tie."""

    def rank(member: DuplicateMember) -> tuple[float, int]:
        accuracy = member.accuracy
        decimals = (
            float("inf") if accuracy is None or accuracy.decimals is None else accuracy.decimals
        )
        return (-decimals, member.order)

    return min(members, key=rank).order


def _decision_number(decision: str) -> int:
    return int(decision.lstrip("D"))


def _blocks(finding: Finding) -> bool:
    """A finding whose decision is not approved, or that no decision governs, blocks."""
    return not finding.active or finding.action == "none"


def _disposition(findings: Sequence[Finding], nil: bool) -> Disposition:
    # An approved failure fails the whole extraction; its facts are not accepted either.
    if any(_blocks(f) or f.action == "fail_extraction" for f in findings):
        return "unresolved"
    if any(f.action == "reject_fact" for f in findings):
        return "rejected"
    return "nil" if nil else "accepted"


@dataclass
class _Work:
    fact: RawFact
    numeric: bool
    nil: bool
    fraction: bool
    key: FactKey | None
    value: Decimal | None
    accuracy: Reported | None
    findings: list[Finding]
    group: int | None = None


def normalize(raw: RawInstance, config: NormalizationConfig) -> NormalizationResult:
    """Normalise a raw instance. Pure and deterministic; every raw fact is kept."""
    document: list[Finding] = []
    if len(raw.schema_refs) != 1:
        detail = f"{len(raw.schema_refs)} schemaRef elements"
        document.append(_finding("dts_unsupported:schema_ref_count", config, detail))
    contexts, duplicate_contexts = _by_id(raw.contexts)
    units, duplicate_units = _by_id(raw.units)
    document += [_finding("context_id_duplicate", config, i) for i in sorted(duplicate_contexts)]
    document += [_finding("unit_id_duplicate", config, i) for i in sorted(duplicate_units)]
    # Content the reader kept that no rule interprets must not vanish silently.
    document += [_finding("unsupported_content:stray_text", config, t) for t in raw.stray_text]
    footnotes = [
        e
        for e in raw.other_elements
        if (e.qname.namespace, e.qname.local) == (LINK, "footnoteLink")
    ]
    document += [
        _finding("unsupported_content:element", config, e.qname.clark)
        for e in raw.other_elements
        if e not in footnotes
    ]
    with_facts = {order for fact in raw.facts for order in fact.tuple_path}
    document += [
        _finding("tuple_unsupported:content", config, t.qname.clark)
        for t in raw.tuples
        if t.order not in with_facts
    ]
    context_info = {cid: _context_info(c, config) for cid, c in contexts.items()}
    unit_info = {uid: _unit_info(u, config) for uid, u in units.items()}

    work: list[_Work] = []
    for fact in raw.facts:
        findings: list[Finding] = []
        numeric = fact.unit_ref is not None  # XBRL 2.1 4.6.2 (D17)
        if fact.tuple_path:
            findings.append(_finding("tuple_unsupported", config))
        context = None
        if fact.context_ref in duplicate_contexts:
            findings.append(_finding("context_ambiguous", config, str(fact.context_ref)))
        elif fact.context_ref is not None and fact.context_ref in context_info:
            context = context_info[fact.context_ref]
            findings += context.findings
        else:
            findings.append(_finding("context_missing", config, str(fact.context_ref)))
        unit = None
        if numeric:
            if fact.unit_ref in duplicate_units:
                findings.append(_finding("unit_ambiguous", config, str(fact.unit_ref)))
            elif fact.unit_ref is not None and fact.unit_ref in unit_info:
                unit = unit_info[fact.unit_ref]
                findings += unit.findings
            else:
                findings.append(_finding("unit_missing", config, str(fact.unit_ref)))
        nil = _is_nil(fact, findings, config)
        fraction = fact.fraction is not None
        value: Decimal | None = None
        accuracy: Reported | None = None
        if not numeric and (fact.decimals is not None or fact.precision is not None):
            findings.append(_finding("invalid_fact:accuracy_on_non_numeric", config))
        if nil and (fact.decimals is not None or fact.precision is not None):
            findings.append(_finding("invalid_fact:nil_with_accuracy", config))
        elif fraction:
            findings.append(_finding("fraction_unsupported", config))  # never divided (D38)
        elif fact.child_elements:
            findings.append(_finding("invalid_fact:unexpected_content", config))
        elif numeric and not nil:
            value, accuracy = _accuracy(fact, findings, config)

        key = None
        unit_key = unit.unit if unit is not None else None
        if (
            context is not None
            and context.entity is not None
            and context.period is not None
            and context.dimensions is not None
            and (not numeric or unit_key is not None)
        ):
            key = FactKey(
                concept=(fact.qname.namespace or "", fact.qname.local),
                entity=context.entity,
                period=context.period,
                dimensions=context.dimensions,
                unit=unit_key if numeric else None,
                language=None if numeric else _language(fact, raw),
            )
        work.append(_Work(fact, numeric, nil, fraction, key, value, accuracy, findings))

    # F2: a fraction sharing its key with a non-fraction fact (approved D38).
    plain_keys = {w.key for w in work if w.key is not None and not w.fraction}
    for w in work:
        if w.fraction and w.key in plain_keys:
            w.findings.append(_finding("fraction_duplicate_unverifiable", config))

    groups: list[DuplicateGroup] = []
    by_key: dict[FactKey, list[_Work]] = defaultdict(list)
    for w in work:
        if w.key is not None and not w.fraction:
            by_key[w.key].append(w)
    for key, members in by_key.items():
        if len(members) < 2:
            continue
        dup = [
            DuplicateMember(m.fact.order, m.nil, m.numeric, m.accuracy, m.fact.text)
            for m in members
        ]
        grouped = classify_duplicates(dup)
        preferred = None
        label = {
            "inconsistent": "inconsistent_duplicates",
            "consistent": "duplicate_selection_pending",
            "unresolved": "duplicate_unclassifiable",
        }.get(grouped.classification)
        select = _finding("duplicate_selection_pending", config, grouped.reason)
        members_clean = not any(
            _blocks(f) or f.action != "none" for m in members for f in m.findings
        )
        if grouped.classification in ("complete", "consistent") and select.active:
            # D31 chooses only among members that pass every other check.
            if members_clean:
                preferred = _preferred(dup)
            else:
                unresolved = _finding("duplicate_member_unresolved", config, grouped.reason)
                for m in members:
                    m.findings.append(unresolved)
        elif label is not None:
            finding = _finding(label, config, grouped.reason)
            for m in members:
                m.findings.append(finding)
        index = len(groups)
        for m in members:
            m.group = index
        groups.append(
            DuplicateGroup(
                key,
                tuple(m.fact.order for m in members),
                grouped.classification,
                grouped.reason,
                preferred,
            )
        )

    candidates: list[CandidateFact] = []
    rejections: list[Rejection] = []
    for w in work:
        disposition = _disposition(w.findings, w.nil)
        if disposition == "rejected":
            rejecting = next(f for f in w.findings if f.action == "reject_fact")
            rejections.append(
                Rejection(w.fact.order, w.key, rejecting.label, str(rejecting.decision))
            )
        candidates.append(
            CandidateFact(
                w.fact,
                w.numeric,
                w.key,
                w.value,
                w.accuracy,
                tuple(w.findings),
                disposition,
                w.group,
            )
        )

    failure = next(
        (
            f
            for f in (*document, *(f for c in candidates for f in c.findings))
            if f.active and f.action == "fail_extraction"
        ),
        None,
    )
    if failure is not None:
        outcome: Outcome = "failed"
    elif any(c.disposition == "unresolved" for c in candidates) or any(
        _blocks(f) for f in document
    ):
        outcome = "unresolved"
    elif rejections:
        outcome = "incomplete"
    else:
        outcome = "complete"

    pending = [
        "C7 default members not checked: needs the dimension-default arcs (spike B, D35)",
        "D7 and D9 namespace registry not applied: needs spike A namespace evidence",
        "Item types not checked against the taxonomy schema: numeric is inferred from "
        "unitRef alone (D17); needs the schema reader (D2, spike B)",
    ]
    if config.company_cik is None:
        pending.append("C1 entity identifier not checked: no company CIK configured")
    if footnotes:
        pending.append(f"{len(footnotes)} footnoteLink element(s) not processed (no ADR decision)")
    if raw.linkbase_refs and "D40" not in config.approved:
        pending.append(
            f"{len(raw.linkbase_refs)} instance linkbaseRef(s) ignored under C12 (D40 not approved)"
        )
    if raw.other_refs or raw.processing_instructions:
        pending.append(
            f"{len(raw.other_refs)} roleRef/arcroleRef and {len(raw.processing_instructions)} "
            "processing instruction(s) not interpreted (no ADR decision)"
        )
    unapproved = tuple(sorted(GOVERNING_DECISIONS - config.approved, key=_decision_number))
    eligibility = Eligibility(
        production_eligible=outcome in ("complete", "incomplete")
        and not unapproved
        and not pending,
        unapproved_decisions=unapproved,
        pending_checks=tuple(pending),
    )
    return NormalizationResult(
        sha256=raw.sha256,
        outcome=outcome,
        failure=failure,
        facts=tuple(candidates),
        rejections=tuple(rejections),
        groups=tuple(groups),
        document_findings=tuple(document),
        pending_checks=tuple(pending),
        eligibility=eligibility,
    )
