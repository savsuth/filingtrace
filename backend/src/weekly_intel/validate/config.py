"""``config/validation.yaml`` and ``config/validation/<TICKER>.yaml``.

The first holds the rules per figure and the expectations per company. The second holds
expected values: numbers a person transcribed from the printed statement of a filing, each
with the row label beside it and the hash of the page it stands on. They are configuration,
so every run records exactly the ones it used.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from weekly_intel.analyze.config import Key, MetricsConfig
from weekly_intel.extract.intervals import Reported
from weekly_intel.universe import Universe

MonthDay = Annotated[str, StringConstraints(pattern=r"^(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])$")]
UNITS = {"USD": "iso4217:USD", "USD/share": "iso4217:USD/xbrli:shares"}


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Figure(_Model):
    """Something worth validating: a reported concept, or a metric calculated from some."""

    key: Key
    name: str
    concept: Key | None = None
    metric: Key | None = None
    plus: tuple[Key, ...] = ()
    minus: tuple[Key, ...] = ()
    mapping: Literal["proposed", "approved"]
    sign: str
    limits: str

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.concept is None) == (self.metric is None):
            raise ValueError(f"{self.key}: name a concept or a metric")
        if (self.metric is not None) != bool(self.plus):
            raise ValueError(f"{self.key}: a metric, and only a metric, needs its expected inputs")
        return self


class FiscalYearEnd(_Model):
    from_: MonthDay = Field(alias="from")
    to: MonthDay
    week_based: bool

    def includes(self, day: date) -> bool:
        found = f"{day:%m%d}"
        if self.from_ <= self.to:
            return self.from_ <= found <= self.to
        return found >= self.from_ or found <= self.to


class CompanyExpectation(_Model):
    fiscal_year_end: FiscalYearEnd
    first_period_end: date | None = None
    last_period_end: date | None = None
    notes: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _both_bounds(self) -> Self:
        if (self.first_period_end is None) != (self.last_period_end is None):
            raise ValueError("give both the first and the last expected period end, or neither")
        return self


class ValidationRules(_Model):
    figures: tuple[Figure, ...]
    companies: dict[str, CompanyExpectation]

    @model_validator(mode="after")
    def _inputs_exist(self) -> Self:
        concepts = {f.key for f in self.figures if f.concept is not None}
        if len({f.key for f in self.figures}) != len(self.figures):
            raise ValueError("figure keys must be unique")
        for figure in self.figures:
            if unknown := {*figure.plus, *figure.minus} - concepts:
                raise ValueError(f"{figure.key}: no such reported figure: {sorted(unknown)}")
        return self

    def check(self, metrics: MetricsConfig, universe: Universe) -> None:
        concepts = {c.key for c in metrics.canonical_concepts}
        names = {m.key for m in metrics.metrics}
        for figure in self.figures:
            if (figure.concept or figure.metric) not in (concepts if figure.concept else names):
                raise ValueError(f"{figure.key} names nothing in metrics.yaml")
        if unknown := set(self.companies) - {c.ticker for c in universe.companies}:
            raise ValueError(f"validation.yaml names unknown companies {sorted(unknown)}")


class Source(_Model):
    """The page the values were read from, relative to the evidence directory."""

    file: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]*\.html?$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _inside(self) -> Self:
        if ".." in self.file.split("/"):
            raise ValueError("the source must lie inside the evidence directory")
        return self


class ExpectedValue(_Model):
    figure: Key
    label: str = Field(min_length=1)
    printed: str = Field(pattern=r"^\(?\$?-?[0-9][0-9,]*(\.[0-9]+)?\)?$")
    scale: Literal[1, 1_000, 1_000_000, 1_000_000_000]
    unit: Literal["USD", "USD/share"]
    outflow: bool = False
    """The statement prints a payment as a negative number; the tagged fact is positive."""
    start: date | None  # None for a balance
    end: date

    @property
    def reported(self) -> Reported:
        """The value in units, with the precision it was printed with."""
        negative = self.printed.startswith("(") or "-" in self.printed
        digits = self.printed.strip("()").replace("$", "").replace(",", "").lstrip("-")
        number = Decimal(digits) * self.scale
        places = len(digits.partition(".")[2]) - (len(str(self.scale)) - 1)
        return Reported(-number if negative != self.outflow else number, places)


class ExpectedFiling(_Model):
    accession_no: str = Field(pattern=r"^\d{10}-\d{2}-\d{6}$")
    source: Source
    values: tuple[ExpectedValue, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _once_each(self) -> Self:
        keys = [(v.figure, v.start, v.end) for v in self.values]
        if len(set(keys)) != len(keys):
            raise ValueError(f"{self.accession_no}: a figure is given twice for one period")
        return self


class ExpectedValues(_Model):
    ticker: str
    origin: Literal["manual", "synthetic"]
    prepared_by: str = Field(min_length=1)
    filings: tuple[ExpectedFiling, ...]


def load_rules(config_dir: Path) -> ValidationRules:
    return ValidationRules.model_validate(
        yaml.safe_load((config_dir / "validation.yaml").read_text("utf-8"))
    )


def load_expected(config_dir: Path, rules: ValidationRules) -> dict[str, ExpectedValues]:
    """Expected values by ticker. A company without a file has none yet."""
    reported = {f.key for f in rules.figures if f.concept is not None}
    found: dict[str, ExpectedValues] = {}
    for path in sorted((config_dir / "validation").glob("*.yaml")):
        expected = ExpectedValues.model_validate(yaml.safe_load(path.read_text("utf-8")))
        if expected.ticker != path.stem or expected.ticker not in rules.companies:
            raise ValueError(f"{path.name} is for {expected.ticker}, or for no expected company")
        if unknown := {v.figure for f in expected.filings for v in f.values} - reported:
            raise ValueError(f"{path.name} names no reported figure: {sorted(unknown)}")
        found[expected.ticker] = expected
    return found
