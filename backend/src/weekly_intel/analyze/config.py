"""``config/metrics.yaml``: canonical concepts, their XBRL tags, and metric definitions."""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from weekly_intel.analyze.formula import FORMULA_ENGINE_VERSION, Formula, parse_formula
from weekly_intel.extract.facts import ConceptRef
from weekly_intel.extract.taxonomies import extension_id
from weekly_intel.universe import Archetype, Universe

Key = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]
# ``ext:`` names the company's own extension and is allowed only in its override.
Tag = Annotated[str, StringConstraints(pattern=r"^(us-gaap|srt|dei|ext):[A-Za-z][A-Za-z0-9]*$")]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CanonicalConcept(_Model):
    key: Key
    name: str = Field(min_length=1)
    period_type: Literal["duration", "instant"]
    unit_kind: Literal["monetary", "per_share", "shares", "pure"]
    applies_to: tuple[Archetype, ...] = Field(min_length=1)
    never_negative: bool = False
    """An amount below zero is a sign or tagging error, not a figure to calculate with."""


# "a / a[-4] - b / b[-4]": one ratio less another.
_DIFFERENCE = re.compile(r"/ \w+(?:\[-\d\])? - \w+(?:\[-\d\])? /")


class Metric(_Model):
    key: Key
    name: str = Field(min_length=1)
    category: Literal["growth", "margin", "cash_flow", "balance_sheet", "investment"]
    applies_to: tuple[Archetype, ...] = Field(min_length=1)
    unit: Literal["ratio", "multiple", "USD"]
    formula: str
    direction: Literal["up", "down", "none"]

    @property
    def parsed(self) -> Formula:
        return parse_formula(self.formula)

    @property
    def shown_unit(self) -> Literal["ratio", "points", "multiple", "USD"]:
        """The unit a reader sees. The difference of two ratios is in percentage points."""
        return "points" if _DIFFERENCE.search(self.formula) else self.unit

    @property
    def sha256(self) -> str:
        """Identity of what is computed; a change of name or direction does not recompute."""
        body = json.dumps([FORMULA_ENGINE_VERSION, self.formula, self.unit])
        return hashlib.sha256(body.encode()).hexdigest()


class SignalRule(_Model):
    metric: Key
    against: Literal["previous_quarter", "year_ago", "zero"]
    threshold: Decimal = Field(gt=0)
    up: str = Field(min_length=1)
    down: str = Field(min_length=1)


class MetricsConfig(_Model):
    canonical_concepts: tuple[CanonicalConcept, ...]
    concept_map: dict[Archetype, dict[Key, tuple[Tag, ...]]]
    concept_overrides: dict[str, dict[Key, tuple[Tag, ...]]] = {}
    metrics: tuple[Metric, ...]
    signals: tuple[SignalRule, ...] = ()
    comparisons: tuple[Key, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        concepts = {c.key: c for c in self.canonical_concepts}
        metrics = {m.key: m for m in self.metrics}
        if len(concepts) != len(self.canonical_concepts) or len(metrics) != len(self.metrics):
            raise ValueError("canonical concept and metric keys must be unique")
        for archetype, mapping in self.concept_map.items():
            expected = {c.key for c in self.canonical_concepts if archetype in c.applies_to}
            if set(mapping) != expected:
                raise ValueError(f"concept_map.{archetype} must map exactly {sorted(expected)}")
        for scope, mapping in (*self.concept_map.items(), *self.concept_overrides.items()):
            for key, tags in mapping.items():
                if key not in concepts or not tags or len(set(tags)) != len(tags):
                    raise ValueError(f"{scope}.{key}: unknown concept, or empty or repeated tags")
        for mapping in self.concept_map.values():
            if any(t.startswith("ext:") for tags in mapping.values() for t in tags):
                raise ValueError("an extension tag is only possible for one company")
        for metric in self.metrics:
            for item in metric.parsed.inputs:
                concept = concepts.get(item.concept)
                if concept is None or not set(metric.applies_to) <= set(concept.applies_to):
                    raise ValueError(f"{metric.key}: {item.concept} is not available")
        if unknown := {*(s.metric for s in self.signals), *self.comparisons} - set(metrics):
            raise ValueError(f"signals or comparisons name unknown metrics {sorted(unknown)}")
        return self

    def check_universe(self, universe: Universe) -> None:
        if unknown := set(self.concept_overrides) - {c.ticker for c in universe.companies}:
            raise ValueError(f"concept_overrides name unknown companies {sorted(unknown)}")

    def tags(self, canonical: str, archetype: Archetype, ticker: str) -> tuple[Tag, ...]:
        """The tags that report ``canonical`` for a company, best first (ADR 6.3)."""
        override = self.concept_overrides.get(ticker, {}).get(canonical)
        return override or self.concept_map[archetype].get(canonical, ())

    def metric(self, key: str) -> Metric:
        return next(m for m in self.metrics if m.key == key)


def concept_ref(tag: Tag, cik: str) -> ConceptRef:
    taxonomy, local = tag.split(":", 1)
    if taxonomy == "ext":
        return ConceptRef(extension_id(cik), local, True)
    return ConceptRef(taxonomy, local, False)


def parse_metrics(content: str) -> MetricsConfig:
    return MetricsConfig.model_validate(yaml.safe_load(content))


def load_metrics(config_dir: Path) -> MetricsConfig:
    return parse_metrics((config_dir / "metrics.yaml").read_text("utf-8"))
