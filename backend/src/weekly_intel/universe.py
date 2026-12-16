"""The company universe: which companies the shared pipeline covers, and how.

All per-company differences are data in ``config/universe.yaml`` and
``config/peer_groups.yaml``. No code path is specific to one company.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Literal, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

# Version of this loader. Bump it whenever loading could produce different objects from
# the same files; a test pins it to this file's hash (ADR 0001 revision 6, section 3.2).
CONFIG_LOADER_VERSION = "config-loader/1"

Archetype = Literal["standard", "bank"]
Flag = Literal["captive_finance"]


class PeerGroup(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)


class Company(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ticker: str = Field(pattern=r"^[A-Z][A-Z.]{0,5}$")
    name: str = Field(min_length=1)
    cik: str = Field(pattern=r"^\d{10}$", description="Ten-digit, zero-padded SEC CIK")
    archetype: Archetype
    peer_groups: tuple[str, ...] = Field(min_length=1)
    flags: tuple[Flag, ...] = ()
    other_tickers: tuple[str, ...] = ()
    enabled: bool = True


class Universe(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    peer_groups: tuple[PeerGroup, ...]
    companies: tuple[Company, ...]

    @model_validator(mode="after")
    def _consistent(self) -> Universe:
        slugs = [group.slug for group in self.peer_groups]
        _require_unique("peer group slug", slugs)
        _require_unique("ticker", [c.ticker for c in self.companies])
        _require_unique("CIK", [c.cik for c in self.companies])
        known = set(slugs)
        for company in self.companies:
            unknown = sorted(set(company.peer_groups) - known)
            if unknown:
                raise ValueError(f"{company.ticker}: unknown peer group(s) {unknown}")
        unused = sorted(known - {g for c in self.companies for g in c.peer_groups})
        if unused:
            raise ValueError(f"peer group(s) with no members: {unused}")
        return self

    @property
    def enabled(self) -> tuple[Company, ...]:
        return tuple(c for c in self.companies if c.enabled)

    def members(self, peer_group: str) -> tuple[Company, ...]:
        return tuple(c for c in self.enabled if peer_group in c.peer_groups)


def _require_unique(label: str, values: list[str]) -> None:
    duplicates = sorted(value for value, count in Counter(values).items() if count > 1)
    if duplicates:
        raise ValueError(f"duplicate {label}: {duplicates}")


def load_universe(config_dir: Path) -> Universe:
    """Load and validate the universe from ``config_dir``."""
    peer_groups = _read_yaml(config_dir / "peer_groups.yaml", "peer_groups")
    companies = _read_yaml(config_dir / "universe.yaml", "companies")
    return Universe.model_validate({"peer_groups": peer_groups, "companies": companies})


def _read_yaml(path: Path, key: str) -> object:
    with path.open(encoding="utf-8") as handle:
        document: object = yaml.safe_load(handle)
    mapping = cast("dict[object, object]", document) if isinstance(document, dict) else None
    if mapping is None or set(mapping) != {key}:
        raise ValueError(f"{path.name} must contain exactly one top-level key: {key!r}")
    return mapping[key]
