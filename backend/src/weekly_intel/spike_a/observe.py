"""Observations O1 to O18: structured evidence from the downloaded documents, no decisions.

Every document is read with the existing extraction modules (``extract``): the raw
instance reader, the normaliser, the schema and linkbase readers, the taxonomy set and
the period resolver. This module only counts, lists and compares what they return.

An ``Observation`` keeps four things apart:
- ``observed``: what a document says;
- ``calculated``: counts and comparisons made here;
- ``interpretation``: what a reader might conclude, marked as such;
- ``unresolved``: what this evidence cannot answer.

``decisions`` names the ADR 0001 decisions an observation informs. They stay unresolved
whatever is found: collecting evidence approves nothing. Documents are cited by hash.
"""

from __future__ import annotations

import itertools
import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from weekly_intel.extract.instance import RawInstance, read_instance_bytes
from weekly_intel.extract.linkbase import read_linkbase_bytes
from weekly_intel.extract.normalize import (
    SEC_CIK_SCHEME,
    CandidateFact,
    FactKey,
    NormalizationConfig,
    NormalizationResult,
    normalize,
)
from weekly_intel.extract.periods import (
    FiscalCalendar,
    FiscalYear,
    InvalidCalendarError,
)
from weekly_intel.extract.schema import RawSchema, read_schema_bytes
from weekly_intel.extract.taxonomy_set import build_taxonomy_set
from weekly_intel.extract.xmlsafe import XmlReadError
from weekly_intel.spike_a.plan import Filing, choose_instance, is_target
from weekly_intel.spike_a.scope import O18_TARGET, SpikeCompany

# ``pending``: the source does not exist yet. It says nothing about what it will show.
Status = Literal["collected", "nothing_found", "unresolved", "missing_source", "pending"]
Expanded = tuple[str, str]

EXAMPLES = 5  # examples kept per kind of difference; the counts are always complete

QUESTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "O1": ("Which file is the instance?", ("D3",)),
    "O2": ("Which namespaces and prefixes appear?", ("D7", "D9")),
    "O3": ("Do typed members occur?", ("D19", "D8")),
    "O4": ("precision, decimals range, excess digits", ("D24", "D25")),
    "O5": ("Float lexical forms and fractions", ("D17", "D38", "D44")),
    "O6": ("Identifier schemes and period forms", ("D33", "D32")),
    "O7": ("schemaRef and linkbaseRef", ("D40",)),
    "O8": ("Duplicate groups", ("D18", "D30", "D31")),
    "O9": ("Scenario, segment content, repeated axes, tuples, units", ("D34", "D37")),
    "O10": ("Do extension declarations change between filings?", ("D42",)),
    "O11": ("Facts against Company Facts", ("D11", "D43")),
    "O12": ("Can a fiscal calendar be built from evidence?", ()),
    "O13": ("dimension-default arcs from stored files", ("D35", "D2", "C7")),
    "O14": ("Which calculation arcrole is used?", ("D39",)),
    "O15": ("Bank income statement concepts", ("D12",)),
    "O16": ("Consolidated totals and captive finance", ("D23",)),
    "O17": ("Acceptance order against period order", ("D44",)),
    "O18": ("Which quarter has 14 weeks?", ()),
}

# ADR 0001 4.1, revision 9: provisional patterns (D7, D9). Used only to sort what is seen.
_STANDARD = (
    re.compile(r"^https?://(?:xbrl\.)?fasb\.org/([a-z-]+)/([0-9]{4}(?:q[234])?)$"),
    re.compile(r"^https?://xbrl\.sec\.gov/([a-z0-9-]+)/([0-9]{4}(?:q[234])?)$"),
)
_IFRS = re.compile(r"^https?://(?:xbrl\.)?ifrs\.org/taxonomy/([0-9]{4})-[0-9]{2}-[0-9]{2}/.*$")
_SEC_ALLOWLIST = frozenset(
    {"dei", "ecd", "cyd", "country", "currency", "exch", "naics", "sic", "stpr", "snj"}
)
_XBRL_ORG = re.compile(r"^http://(?:www\.)?(?:xbrl|w3)\.org/")
_DEI = ("DocumentType", "DocumentPeriodEndDate", "DocumentFiscalYearFocus")
_DEI_FOCUS = (*_DEI, "DocumentFiscalPeriodFocus", "CurrentFiscalYearEndDate")
_BANK_NAMES = re.compile(r"Revenue|InterestIncome|InterestExpense|Noninterest|ProvisionFor|Credit")
_CORE_CONCEPTS = (
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "OperatingIncomeLoss",
    "NetIncomeLoss",
    "ProfitLoss",
    "Assets",
)
_CAPTIVE = re.compile(r"Machinery|Financial(?:Products|Services)|Energy")
_ISO4217 = "http://www.xbrl.org/2003/iso4217"
_XBRLI = "http://www.xbrl.org/2003/instance"


@dataclass(frozen=True)
class Observation:
    id: str
    ticker: str
    accession: str | None
    status: Status
    sources: tuple[str, ...] = ()
    observed: Mapping[str, Any] = field(default_factory=dict[str, Any])
    calculated: Mapping[str, Any] = field(default_factory=dict[str, Any])
    interpretation: tuple[str, ...] = ()
    unresolved: tuple[str, ...] = ()

    def as_json(self) -> dict[str, Any]:
        question, decisions = QUESTIONS[self.id]
        return {
            **vars(self),
            "question": question,
            "decisions": dict.fromkeys(decisions, "unresolved"),
        }


@dataclass(frozen=True)
class Document:
    name: str
    sha256: str


@dataclass(frozen=True)
class FilingDocuments:
    """The verified documents of one filing; ``None`` or empty where there are none."""

    filing: Filing
    listing: Document | None
    names: tuple[str, ...]
    instance: Document | None
    schemas: tuple[Document, ...]
    linkbases: tuple[Document, ...]
    linkbases_expected: bool


@dataclass(frozen=True)
class CompanyDocuments:
    company: SpikeCompany
    submissions: tuple[Document, ...]
    companyfacts: Document | None
    filings: tuple[FilingDocuments, ...]


Read = Callable[[str], bytes]


@dataclass
class _Company:
    """What the company-wide observations need from each filing, without its facts."""

    declarations: dict[str, list[tuple[str, str, dict[str, str | None]]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    dei: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])
    durations: dict[str, set[tuple[date, date]]] = field(
        default_factory=dict[str, set[tuple[date, date]]]
    )


def standard_taxonomy(namespace: str) -> tuple[str, str] | None:
    """(taxonomy, release) under the provisional patterns of ADR 0001 4.1, else None."""
    for pattern in _STANDARD:
        if match := pattern.match(namespace):
            return match.group(1), match.group(2)
    if match := _IFRS.match(namespace):
        return "ifrs-full", match.group(1)
    return None


def _clark(name: Expanded) -> str:
    return f"{{{name[0]}}}{name[1]}"


def _counted(counter: Mapping[Any, int]) -> dict[str, int]:
    return {str(k): v for k, v in sorted(counter.items(), key=lambda kv: str(kv[0]))}


def _labels(result: NormalizationResult) -> Counter[str]:
    """Findings by label: per fact, and per document."""
    counts = Counter(f.label for fact in result.facts for f in fact.findings)
    counts.update(f.label for f in result.document_findings)
    return counts


class _FilingObserver:
    def __init__(self, company: SpikeCompany, docs: FilingDocuments, read: Read) -> None:
        self.company = company
        self.docs = docs
        self._read = read
        self.raw: RawInstance | None = None
        self.result: NormalizationResult | None = None
        if docs.instance is not None:
            self.raw = read_instance_bytes(read(docs.instance.sha256))
            config = NormalizationConfig(company_cik=company.cik)
            self.result = normalize(self.raw, config)

    def make(self, oid: str, status: Status, **kwargs: Any) -> Observation:
        if "sources" not in kwargs and self.docs.instance is not None:
            kwargs["sources"] = (self.docs.instance.sha256,)
        return Observation(oid, self.company.ticker, self.docs.filing.accession, status, **kwargs)

    def _missing(self, oid: str, what: str) -> Observation:
        return self.make(oid, "missing_source", sources=(), unresolved=(f"no {what}",))

    def observe(self) -> list[Observation]:
        found = [self._o1()]
        if self.raw is None or self.result is None:
            found += [self._missing(f"O{n}", "instance document") for n in range(2, 10)]
        else:
            raw, result = self.raw, self.result
            labels = _labels(result)
            found += [
                self._o2(raw),
                self._o3(raw),
                self._o4(raw, labels),
                self._o5(raw),
                self._o6(raw, labels),
                self._o7(raw),
                self._o8(result),
                self._o9(raw, labels),
            ]
            if self.company.ticker == "JPM":
                found.append(self._o15(result))
            if self.company.ticker == "CAT":
                found.append(self._o16(raw, result))
        if self.docs.linkbases_expected:
            found += [self._o13(), self._o14()]
        return found

    def _o1(self) -> Observation:
        if self.docs.listing is None:
            return self._missing("O1", "directory listing")
        choice = choose_instance(self.docs.names)
        stem = self.docs.filing.primary_document.rsplit(".", 1)[0]
        return self.make(
            "O1",
            "unresolved" if choice.chosen is None else "collected",
            sources=(self.docs.listing.sha256,),
            observed={"form": self.docs.filing.form, "files": len(self.docs.names)},
            calculated={
                "candidates": list(choice.candidates),
                "chosen": choice.chosen,
                "rule": choice.rule,
                "matches_primary_document": choice.chosen == f"{stem}_htm.xml",
            },
            unresolved=("the listing gives file names, not document types such as EX-101.INS",),
        )

    def _o2(self, raw: RawInstance) -> Observation:
        prefixes: dict[str, set[str]] = defaultdict(set)
        for declaration in raw.namespaces:
            if declaration.uri:
                prefixes[declaration.uri].add(declaration.prefix or "")
        used = {f.qname.namespace for f in raw.facts} | {t.qname.namespace for t in raw.tuples}
        groups: dict[str, list[str]] = defaultdict(list)
        releases: set[str] = set()
        for uri in sorted(prefixes):
            if (standard := standard_taxonomy(uri)) is not None:
                releases.add(standard[1])
                sec = "xbrl.sec.gov" in uri
                known = not sec or standard[0] in _SEC_ALLOWLIST
                groups["matches_pattern" if known else "sec_not_in_allowlist"].append(uri)
            elif _XBRL_ORG.match(uri):
                groups["xbrl_or_w3"].append(uri)
            else:
                groups["other"].append(uri)
        return self.make(
            "O2",
            "collected",
            observed={
                "namespaces": {uri: sorted(p) for uri, p in sorted(prefixes.items())},
                "used_by_facts": sorted(n for n in used if n),
            },
            calculated={"releases": sorted(releases), **groups},
            unresolved=(
                "'other' holds the filer's extension and anything unknown: the registry "
                "(D7, D9) is not decided",
            ),
        )

    def _o3(self, raw: RawInstance) -> Observation:
        axes = Counter(
            _clark((t.dimension.qname.namespace or "", t.dimension.qname.local))
            if t.dimension.qname
            else t.dimension.lexical
            for c in raw.contexts
            for t in c.typed_members
        )
        return self.make(
            "O3",
            "collected" if axes else "nothing_found",
            observed={"typed_axes": _counted(axes)},
            calculated={"typed_members": axes.total()},
        )

    def _o4(self, raw: RawInstance, labels: Counter[str]) -> Observation:
        counts = {
            "precision_attributes": sum(1 for f in raw.facts if f.precision is not None),
            "decimals_out_of_range": labels["decimals_out_of_range"],
            "decimals_invalid": labels["invalid_fact:decimals_invalid"],
            "excess_digits": labels["invalid_fact:excess_digits"],
        }
        return self.make(
            "O4",
            "collected" if any(counts.values()) else "nothing_found",
            observed={
                "decimals": _counted(Counter(f.decimals for f in raw.facts if f.decimals)),
            },
            calculated=counts,
        )

    def _o5(self, raw: RawInstance) -> Observation:
        texts = [(f.text or "").strip() for f in raw.facts if f.unit_ref is not None]
        counts = {
            "exponent": sum(1 for t in texts if re.fullmatch(r"[+-]?[0-9.]+[eE][+-]?[0-9]+", t)),
            "inf_or_nan": sum(1 for t in texts if t in ("INF", "-INF", "+INF", "NaN")),
            "fractions": sum(1 for f in raw.facts if f.fraction is not None),
        }
        status: Status = "collected" if any(counts.values()) else "nothing_found"
        return self.make("O5", status, calculated={**counts, "numeric_facts": len(texts)})

    def _o6(self, raw: RawInstance, labels: Counter[str]) -> Observation:
        schemes = Counter(c.entity_scheme for c in raw.contexts)
        identifiers = Counter(c.entity_identifier for c in raw.contexts)
        dates = [
            d
            for c in raw.contexts
            for d in (c.period.instant, c.period.start_date, c.period.end_date)
            if d is not None
        ]
        odd = [d for d in dates if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", d.strip())]
        return self.make(
            "O6",
            "collected",
            observed={"schemes": _counted(schemes), "identifiers": _counted(identifiers)},
            calculated={
                "contexts": len(raw.contexts),
                "not_sec_cik_scheme": sum(v for k, v in schemes.items() if k != SEC_CIK_SCHEME),
                "not_plain_dates": len(odd),
                "examples": odd[:EXAMPLES],
                "forever": sum(1 for c in raw.contexts if c.period.kind == "forever"),
                "entity_findings": sum(
                    v for k, v in labels.items() if k.startswith("entity_mismatch")
                ),
            },
        )

    def _o7(self, raw: RawInstance) -> Observation:
        return self.make(
            "O7",
            "collected",
            observed={
                "schema_refs": [r.href for r in raw.schema_refs],
                "linkbase_refs": [r.href for r in raw.linkbase_refs],
            },
            calculated={
                "schema_ref_count": len(raw.schema_refs),
                "linkbase_ref_count": len(raw.linkbase_refs),
            },
        )

    def _o8(self, result: NormalizationResult) -> Observation:
        classes = Counter(g.classification for g in result.groups)
        inconsistent = [
            {"concept": _clark(g.key.concept), "period": list(g.key.period), "why": g.reason}
            for g in result.groups
            if g.classification == "inconsistent"
        ]
        return self.make(
            "O8",
            "collected" if result.groups else "nothing_found",
            calculated={
                "groups": _counted(classes),
                "inconsistent_examples": inconsistent[:EXAMPLES],
            },
        )

    def _o9(self, raw: RawInstance, labels: Counter[str]) -> Observation:
        counts = {
            "contexts_with_scenario": sum(1 for c in raw.contexts if c.scenario is not None),
            "contexts_with_other_segment_content": sum(
                1 for c in raw.contexts if c.other_segment_content
            ),
            "contexts_with_repeated_axis": sum(
                1
                for c in raw.contexts
                if len(axes := [m.dimension.lexical for m in c.explicit_members]) != len(set(axes))
            ),
            "tuples": len(raw.tuples),
            "facts_in_tuples": sum(1 for f in raw.facts if f.tuple_path),
            "units_not_simplest": labels["unit_not_simplest"],
        }
        return self.make(
            "O9",
            "collected" if any(counts.values()) else "nothing_found",
            calculated={
                **counts,
                "divide_units": sum(1 for u in raw.units if u.numerator is not None),
            },
        )

    def _o13(self) -> Observation:
        definitions = [d for d in self.docs.linkbases if d.name.endswith("_def.xml")]
        if not definitions:
            return self._missing("O13", "definition linkbase")
        documents = {
            d.name: self._read(d.sha256) for d in (*self.docs.schemas, *self.docs.linkbases)
        }
        taxonomy = build_taxonomy_set(documents, sorted(documents))
        report = taxonomy.dimension_default_report()
        arcs = [
            {
                "dimension": e.dimension.lexical,
                "member": e.member.lexical,
                "role": e.link_role,
                "use": e.use,
                "problems": list(e.problems),
                "linkbase": e.linkbase_sha256,
            }
            for e in report.evidence
        ]
        axes = sorted(
            {
                m.dimension.lexical
                for c in (self.raw.contexts if self.raw else ())
                for m in c.explicit_members
            }
        )
        return self.make(
            "O13",
            "unresolved",
            sources=tuple(d.sha256 for d in (*self.docs.schemas, *self.docs.linkbases)),
            observed={"dimension_default_arcs": arcs, "axes_used_in_instance": axes},
            calculated={
                "arcs": len(arcs),
                "observations": _counted(Counter(o.code for o in report.observations)),
                "taxonomy_complete": taxonomy.complete,
                "taxonomy_findings": _counted(Counter(f.code for f in taxonomy.findings)),
                "taxonomy_fingerprint": taxonomy.fingerprint,
            },
            unresolved=report.open_questions,
        )

    def _o14(self) -> Observation:
        calculations = [d for d in self.docs.linkbases if d.name.endswith("_cal.xml")]
        if not calculations:
            return self._missing("O14", "calculation linkbase")
        roles: Counter[str | None] = Counter()
        for document in calculations:
            linkbase = read_linkbase_bytes(self._read(document.sha256), location=document.name)
            roles.update(arc.arcrole for link in linkbase.links for arc in link.arcs)
        return self.make(
            "O14",
            "collected" if roles else "nothing_found",
            sources=tuple(d.sha256 for d in calculations),
            observed={"arcroles": _counted(roles)},
        )

    def _consolidated(self, result: NormalizationResult) -> list[tuple[CandidateFact, FactKey]]:
        return [(f, f.key) for f in result.facts if f.key is not None and not f.key.dimensions]

    def _o15(self, result: NormalizationResult) -> Observation:
        periods: dict[str, set[str]] = defaultdict(set)
        for fact, key in self._consolidated(result):
            if fact.numeric and key.period[0] == "duration" and _BANK_NAMES.search(key.concept[1]):
                periods[_clark(key.concept)].add(f"{key.period[1]}..{key.period[2]}")
        extension = [c for c in periods if standard_taxonomy(c[1:].split("}")[0]) is None]
        return self.make(
            "O15",
            "collected" if periods else "nothing_found",
            observed={"concepts": {c: sorted(p) for c, p in sorted(periods.items())}},
            calculated={"extension_concepts": sorted(extension)},
            interpretation=("concepts are listed because their names match a pattern",),
            unresolved=("which concept is each bank metric needs the user's approval (D12)",),
        )

    def _o16(self, raw: RawInstance, result: NormalizationResult) -> Observation:
        members: dict[str, Counter[str]] = defaultdict(Counter)
        for context in raw.contexts:
            for m in context.explicit_members:
                members[m.dimension.lexical][m.member.lexical] += 1
        core = Counter(
            key.concept[1]
            for _, key in self._consolidated(result)
            if key.concept[1] in _CORE_CONCEPTS
        )
        captive = sorted(
            {
                f"{axis} = {m}"
                for axis, found in members.items()
                for m in found
                if _CAPTIVE.search(m)
            }
        )
        return self.make(
            "O16",
            "collected",
            observed={"axes": {axis: _counted(m) for axis, m in sorted(members.items())}},
            calculated={
                "core_concepts_without_dimensions": _counted(core),
                "members_matching_captive_finance_names": captive,
            },
            interpretation=(
                "a core fact without dimensions is taken to be the consolidated total",
            ),
        )

    def summarize(self, into: _Company) -> None:
        """Keep what the company-wide observations need."""
        accession = self.docs.filing.accession
        for document in self.docs.schemas:
            schema: RawSchema = read_schema_bytes(self._read(document.sha256))
            for element in schema.elements:
                if element.name is not None:
                    into.declarations[element.name].append(
                        (accession, document.sha256, _declared(element))
                    )
        if self.raw is None or self.result is None:
            return
        dei: dict[str, str] = {}
        for fact in self.raw.facts:
            standard = standard_taxonomy(fact.qname.namespace or "")
            if standard and standard[0] == "dei" and fact.qname.local in _DEI_FOCUS:
                dei.setdefault(fact.qname.local, (fact.text or "").strip()[:40])
        into.dei[accession] = dei
        into.durations[accession] = {
            (date.fromisoformat(key.period[1]), date.fromisoformat(key.period[2]))
            for _, key in self._consolidated(self.result)
            if key.period[0] == "duration" and key.period[1] is not None
        }

    def against_company_facts(self, facts: CompanyFacts, sha256: str) -> Observation:
        if self.result is None or self.docs.instance is None:
            return self._missing("O11", "instance document")
        return self.make(
            "O11",
            "collected",
            sources=(self.docs.instance.sha256, sha256),
            calculated=facts.compare(self.docs.filing.accession, self.result),
            interpretation=(
                "a Company Facts entry that matches only a dimensional value would contradict "
                "the inference in E40",
            ),
        )


def _declared(element: Any) -> dict[str, str | None]:
    def name(value: Any) -> str | None:
        if value is None:
            return None
        return value.qname.clark if value.qname is not None else value.lexical

    return {
        "type": name(element.type),
        "substitution_group": name(element.substitution_group),
        "period_type": element.period_type,
        "balance": element.balance,
        "abstract": element.abstract,
    }


class CompanyFacts:
    """Company Facts entries by accession, with exact decimals."""

    def __init__(self, data: bytes) -> None:
        document: Any = json.loads(data, parse_float=Decimal, parse_int=Decimal)
        self.cik = str(document["cik"])
        self.taxonomies: list[str] = sorted(document["facts"])
        # accession -> (taxonomy, concept, unit, start or None, end) -> values
        self._entries: dict[str, dict[tuple[str, str, str, str | None, str], set[Decimal]]]
        self._entries = defaultdict(lambda: defaultdict(set))
        for taxonomy, concepts in document["facts"].items():
            for concept, body in concepts.items():
                for unit, rows in body["units"].items():
                    for row in rows:
                        if row["val"] is None:
                            continue
                        key = (taxonomy, concept, unit, row.get("start"), row["end"])
                        self._entries[row["accn"]][key].add(Decimal(row["val"]))

    @staticmethod
    def _unit(unit: tuple[tuple[Expanded, ...], tuple[Expanded, ...]] | None) -> str | None:
        def side(measures: tuple[Expanded, ...]) -> str:
            return "*".join(local for _, local in measures)

        if unit is None:
            return None
        return side(unit[0]) + (f"/{side(unit[1])}" if unit[1] else "")

    def compare(self, accession: str, result: NormalizationResult) -> dict[str, Any]:
        entries = self._entries.get(accession, {})
        plain: dict[tuple[str, str, str, str | None, str], set[Decimal]] = defaultdict(set)
        dimensional: dict[tuple[str, str, str, str | None, str], set[Decimal]] = defaultdict(set)
        extension = 0
        for fact in result.facts:
            unit = self._unit(fact.key.unit) if fact.key else None
            if fact.key is None or fact.value is None or unit is None:
                continue
            namespace, local = fact.key.concept
            if (standard := standard_taxonomy(namespace)) is None:
                extension += 1
                continue
            _, start, end = fact.key.period
            target = dimensional if fact.key.dimensions else plain
            target[(standard[0], local, unit, start, end)].add(fact.value)
        same = [k for k, v in plain.items() if k in entries and v & entries[k]]
        different = [k for k, v in plain.items() if k in entries and not v & entries[k]]
        absent = [k for k in plain if k not in entries]
        extra = [k for k in entries if k not in plain]
        leaked = [
            k
            for k, v in entries.items()
            if v & dimensional.get(k, set()) and not v & plain.get(k, set())
        ]

        def examples(keys: list[tuple[str, str, str, str | None, str]]) -> list[list[str | None]]:
            return [list(k) for k in sorted(keys, key=str)[:EXAMPLES]]

        return {
            "same_value": len(same),
            "different_value": len(different),
            "absent_from_company_facts": len(absent),
            "company_facts_only": len(extra),
            "matching_only_a_dimensional_fact": len(leaked),
            "extension_facts_in_instance": extension,
            "company_facts_taxonomies": self.taxonomies,
            "examples": {
                "different_value": examples(different),
                "absent_from_company_facts": examples(absent),
                "company_facts_only": examples(extra),
                "matching_only_a_dimensional_fact": examples(leaked),
            },
        }


def _o10(company: SpikeCompany, seen: _Company, missing: int) -> Observation:
    repeated = {name: d for name, d in seen.declarations.items() if len({a for a, _, _ in d}) > 1}
    changed = {
        name: [{"accession": a, "schema": sha, **declared} for a, sha, declared in declarations]
        for name, declarations in sorted(repeated.items())
        if len({json.dumps(declared, sort_keys=True) for _, _, declared in declarations}) > 1
    }
    return Observation(
        "O10",
        company.ticker,
        None,
        "collected" if seen.declarations else "missing_source",
        sources=tuple(sorted({s for d in seen.declarations.values() for _, s, _ in d})),
        observed={"changed_declarations": changed},
        calculated={
            "extension_names": len(seen.declarations),
            "repeated_names": len(repeated),
            "changed_names": len(changed),
        },
        unresolved=(f"{missing} filings have no extension schema",) if missing else (),
    )


def _build_calendar(
    filings: Sequence[Filing], seen: _Company, company: SpikeCompany
) -> tuple[FiscalCalendar | None, list[FiscalYear], list[str]]:
    """Fiscal years from the 10-Ks' own periods and labels, and the 10-Qs' period ends."""
    problems: list[str] = []
    quarter_ends: dict[tuple[str, str], str] = {}
    for f in filings:
        dei = seen.dei.get(f.accession, {})
        if f.form == "10-Q" and all(k in dei for k in _DEI_FOCUS[:4]):
            key = (dei["DocumentFiscalYearFocus"], dei["DocumentFiscalPeriodFocus"])
            quarter_ends[key] = dei["DocumentPeriodEndDate"]
    years: list[FiscalYear] = []
    for f in filings:
        if f.form != "10-K":
            continue
        dei = seen.dei.get(f.accession, {})
        try:
            label, end = dei["DocumentFiscalYearFocus"], dei["DocumentPeriodEndDate"]
            last = date.fromisoformat(end)
            starts = {
                start
                for start, finish in seen.durations.get(f.accession, set())
                if finish == last and 360 <= (finish - start).days + 1 <= 375
            }
            if len(starts) != 1:
                raise ValueError(f"{len(starts)} annual durations end on {end}")
            start = starts.pop()
            if (last - start).days + 1 in (364, 371):
                q1, q2, q3 = (
                    date.fromisoformat(quarter_ends[(label, q)]) for q in ("Q1", "Q2", "Q3")
                )
                year = FiscalYear.week_based(int(label), start, last, (q1, q2, q3))
            else:
                year = FiscalYear.month_based(int(label), start, last)
            year.check()
            years.append(year)
        except KeyError as exc:
            problems.append(f"{f.accession}: no evidence for {exc.args[0]}")
        except (ValueError, InvalidCalendarError) as exc:
            problems.append(f"{f.accession}: {exc}")
    if not years:
        return None, years, [*problems, "no fiscal year could be built"]
    try:
        return FiscalCalendar(sorted(years, key=lambda y: y.start)), years, problems
    except InvalidCalendarError as exc:
        return None, years, [*problems, str(exc)]


def _o12_o18(
    company: SpikeCompany, filings: Sequence[Filing], seen: _Company, sources: tuple[str, ...]
) -> list[Observation]:
    calendar, years, problems = _build_calendar(filings, seen, company)
    low, high = company.year_end_window
    signatures = {str(y.label): list(y.year_end_signature()) for y in years}
    mismatches = [
        f"{y.label}: ends {y.end}, week-based {y.week_based_year}"
        for y in years
        if not low <= f"{y.end:%m%d}" <= high or y.week_based_year != company.week_based
    ]
    found = [
        Observation(
            "O12",
            company.ticker,
            None,
            "missing_source" if not seen.dei else "unresolved" if problems else "collected",
            sources=sources,
            observed={"dei": dict(sorted(seen.dei.items()))},
            calculated={
                "calendar_built": calendar is not None,
                "years": [[y.label, str(y.start), str(y.end)] for y in years],
                "quarter_ends": {str(y.label): [str(q) for q in y.quarter_ends] for y in years},
                "year_end_signatures": signatures,
                "mismatches_with_plan": mismatches,
            },
            interpretation=("a mismatch is for a person to review; nothing is corrected",),
            unresolved=tuple(problems),
        )
    ]
    if company.ticker == O18_TARGET.ticker:
        found.append(_o18(company, filings, seen, sources, years))
    return found


def _o18(
    company: SpikeCompany,
    filings: Sequence[Filing],
    seen: _Company,
    sources: tuple[str, ...],
    years: Sequence[FiscalYear],
) -> Observation:
    """Which quarter has 14 weeks? Only the awaited annual report itself can answer.

    A 98-day period in a 10-Q, or the expected year end, is recorded but never enough: the
    year is not complete until its 10-K says how long it was.
    """
    target = next((f for f in filings if is_target(f, O18_TARGET)), None)
    name = f"NVIDIA's {O18_TARGET.form} for fiscal {O18_TARGET.fiscal_year}"
    long = {
        str(y.label): [f"Q{q}" for q in (1, 2, 3, 4) if y.weeks(*y.quarter_bounds(q)) == 14]
        for y in years
        if y.week_based_year
    }
    problems = _o18_problems(target, seen, years) if target is not None else ()
    status: Status
    if not seen.dei:
        status, problems = "missing_source", ("no instance document",)
    elif target is None:
        status, problems = "pending", (f"{name} is not among the filings of this evidence",)
    else:
        status = "unresolved" if problems else "collected"
    return Observation(
        "O18",
        company.ticker,
        None,
        status,
        sources=sources,
        observed={
            "reported_98_day_periods": sorted(
                {
                    f"{s}..{e}"
                    for d in seen.durations.values()
                    for s, e in d
                    if (e - s).days + 1 == 98
                }
            ),
            "annual_report": target.accession if target is not None else None,
        },
        calculated={"fourteen_week_quarters_by_year": long},
        unresolved=tuple(problems),
    )


def _o18_problems(target: Filing, seen: _Company, years: Sequence[FiscalYear]) -> tuple[str, ...]:
    """Why the annual report does not yet answer O18; nothing if it does."""
    dei = seen.dei.get(target.accession)
    if dei is None:
        return (f"{target.accession} has no instance document",)
    expected = {
        "DocumentType": O18_TARGET.form,
        "DocumentPeriodEndDate": str(target.report_date),
        "DocumentFiscalYearFocus": str(O18_TARGET.fiscal_year),
    }
    problems = [
        f"{target.accession} says {name} is {dei.get(name)}, not {value}"
        for name, value in expected.items()
        if dei.get(name) != value
    ]
    if problems:
        return tuple(problems)
    year = next((y for y in years if y.end == target.report_date), None)
    if year is None:
        return ("its fiscal year cannot be built from the filed periods (see O12)",)
    if (weeks := year.weeks(year.start, year.end)) != 53:
        return (f"the filed fiscal year has {weeks or 'no whole number of'} weeks, not 53",)
    return ()


def _o17(docs: CompanyDocuments) -> Observation:
    filings = [d.filing for d in docs.filings]
    order = sorted(filings, key=lambda f: (f.accepted_at, f.accession))
    late = [
        {"accession": newer.accession, "form": newer.form, "report_date": str(newer.report_date)}
        for older, newer in itertools.pairwise(order)
        if newer.report_date <= older.report_date
    ]
    return Observation(
        "O17",
        docs.company.ticker,
        None,
        "collected" if filings else "missing_source",
        sources=tuple(d.sha256 for d in docs.submissions),
        observed={
            "filings": [
                [f.accession, f.form, f.accepted_at.isoformat(), str(f.report_date)] for f in order
            ]
        },
        calculated={
            "amendments": sum(1 for f in filings if f.amended),
            "accepted_out_of_period_order": late,
        },
    )


def observe_company(docs: CompanyDocuments, read: Read) -> Iterable[Observation]:
    """Every observation for one company, filing by filing, then company-wide."""
    company = docs.company
    seen = _Company()
    facts: CompanyFacts | None = None
    if docs.companyfacts is not None:
        facts = CompanyFacts(read(docs.companyfacts.sha256))
    instances: list[str] = []
    for filing in docs.filings:
        try:
            observer = _FilingObserver(company, filing, read)
            yield from observer.observe()
            observer.summarize(seen)
        except XmlReadError as exc:  # validated on download, so this needs a person
            raise AssertionError(f"{filing.filing.accession}: {exc}") from exc
        if filing.instance is not None:
            instances.append(filing.instance.sha256)
        if facts is not None and docs.companyfacts is not None:
            yield observer.against_company_facts(facts, docs.companyfacts.sha256)
        else:
            yield Observation(
                "O11",
                company.ticker,
                filing.filing.accession,
                "missing_source",
                unresolved=("no Company Facts document",),
            )
    yield _o10(company, seen, sum(1 for f in docs.filings if not f.schemas))
    yield from _o12_o18(company, [f.filing for f in docs.filings], seen, tuple(instances))
    yield _o17(docs)
