"""``config/comparison.yaml``: what is compared across the core companies, and its limits."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from weekly_intel.analyze.config import Key, MetricsConfig
from weekly_intel.universe import Universe

FILE = "comparison.yaml"


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TableSection(_Model):
    title: str = Field(min_length=1)
    rows: tuple[Key, ...] = Field(min_length=1)


class Limit(_Model):
    """Why a company's figure is another measure than the others' under the same name."""

    companies: tuple[str, ...] = Field(min_length=1)
    measures: tuple[Key, ...] = Field(min_length=1)
    use: Literal["limited", "excluded"]
    why: str = Field(min_length=1)


class BusinessLine(_Model):
    company: str
    name: str = Field(min_length=1)
    axis: str
    member: str
    """``ext:`` names the company's own extension."""


class Theme(_Model):
    key: Key
    name: str = Field(min_length=1)
    companies: tuple[str, ...] = Field(min_length=2)
    signals: tuple[Key, ...] = ()
    concentration: bool = False
    limit: str | None = None
    """What the filed figures cannot say about it. A theme with no measure is only this."""

    @model_validator(mode="after")
    def _measured_or_said(self) -> Self:
        if not self.signals and not self.concentration and not self.limit:
            raise ValueError(f"{self.key}: name a signal, or say why there is none")
        return self


class Tension(_Model):
    key: Key
    statement: str = Field(min_length=1)
    when: dict[Key, Literal["up", "down"]] = Field(min_length=2)


class ComparisonConfig(_Model):
    slug: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    companies: tuple[str, ...] = Field(min_length=2)
    table: tuple[TableSection, ...]
    limits: tuple[Limit, ...] = ()
    business_lines: tuple[BusinessLine, ...] = ()
    themes: tuple[Theme, ...] = ()
    tensions: tuple[Tension, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if repeated := [t for t, n in Counter(self.companies).items() if n > 1]:
            raise ValueError(f"companies named twice: {repeated}")
        stated = Counter((c, m) for x in self.limits for c in x.companies for m in x.measures)
        if repeated := [pair for pair, n in stated.items() if n > 1]:
            raise ValueError(f"more than one limit for {repeated}")
        for kind, keys in (
            ("row", [r for s in self.table for r in s.rows]),
            ("theme", [t.key for t in self.themes]),
            ("tension", [t.key for t in self.tensions]),
        ):
            if repeated := [k for k, n in Counter(keys).items() if n > 1]:
                raise ValueError(f"{kind} repeated: {repeated}")
        return self

    def check(self, metrics: MetricsConfig, universe: Universe | None = None) -> None:
        measures = {m.key for m in metrics.metrics} | {c.key for c in metrics.canonical_concepts}
        used = {r for s in self.table for r in s.rows}
        used |= {m for limit in self.limits for m in limit.measures}
        if unknown := used - measures:
            raise ValueError(f"comparison names unknown measures {sorted(unknown)}")
        signals = {s.metric for s in metrics.signals}
        named = {k for t in self.themes for k in t.signals}
        named |= {k for t in self.tensions for k in t.when}
        if unknown := named - signals:
            raise ValueError(f"comparison names metrics without a signal {sorted(unknown)}")
        if universe is None:
            return
        tickers = {c.ticker for c in universe.companies}
        found = {*self.companies, *(b.company for b in self.business_lines)}
        found |= {c for limit in self.limits for c in limit.companies}
        found |= {c for t in self.themes for c in t.companies}
        if unknown := found - tickers:
            raise ValueError(f"comparison names unknown companies {sorted(unknown)}")

    def limit(self, ticker: str, measure: str) -> Limit | None:
        return next(
            (x for x in self.limits if ticker in x.companies and measure in x.measures), None
        )

    def excluded(self, ticker: str, measure: str) -> bool:
        found = self.limit(ticker, measure)
        return found is not None and found.use == "excluded"


def parse_comparison(content: str, metrics: MetricsConfig) -> ComparisonConfig:
    config = ComparisonConfig.model_validate(yaml.safe_load(content))
    config.check(metrics)
    return config


def load_comparison(
    config_dir: Path, metrics: MetricsConfig, universe: Universe | None = None
) -> ComparisonConfig | None:
    path = config_dir / FILE
    if not path.is_file():
        return None
    config = parse_comparison(path.read_text("utf-8"), metrics)
    config.check(metrics, universe)
    return config
