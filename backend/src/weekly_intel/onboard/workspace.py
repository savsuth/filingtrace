"""The installation's own configuration: which companies its owner added.

``wi setup`` starts it with the product's measures and no company. From then on every file in it
is written by the program. A configuration
that a person wrote, with the rules for checking printed reports, is never rewritten.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from weekly_intel.analyze.comparison import FILE as COMPARISON
from weekly_intel.durable import replace_file
from weekly_intel.onboard.directory import Described
from weekly_intel.universe import Universe, load_universe

METRICS, UNIVERSE, GROUPS = "metrics.yaml", "universe.yaml", "peer_groups.yaml"
_BY_HAND = ("validation.yaml", COMPARISON, "hypotheses.yaml")
_NOTE = "# Written by FilingTrace: use wi add and wi remove.\n"
# The product's themes that mean the same for any company. The others name an industry.
_ANY_COMPANY = ("margin_pressure", "cash_conversion")


class WorkspaceError(RuntimeError):
    """The configuration directory cannot take a company."""


def create_workspace(directory: Path, product: Path) -> bool:
    """A configuration without companies. False if there is one already."""
    if (directory / UNIVERSE).exists():
        return False
    directory.mkdir(parents=True, exist_ok=True)
    _write(directory, product, Universe(peer_groups=(), companies=()))
    return True


def require_own(directory: Path) -> None:
    """Refuse a configuration written by hand."""
    if not (directory / UNIVERSE).is_file():
        raise WorkspaceError("there is no configuration yet: run wi setup")
    if found := [name for name in _BY_HAND if _by_hand(directory / name)]:
        raise WorkspaceError(
            f"{directory} is a configuration written by hand ({', '.join(found)}). "
            "Set WI_CONFIG_DIR to a new directory and run wi setup"
        )


def _by_hand(path: Path) -> bool:
    return path.exists() and not path.read_text("utf-8").startswith("# Written by FilingTrace")


def add_to_workspace(directory: Path, product: Path, described: Described) -> bool:
    """List the company. False if it is listed already."""
    require_own(directory)
    universe, company = load_universe(directory), described.company
    if any(c.cik == company.cik for c in universe.companies):
        return False
    groups = {g.slug: g for g in universe.peer_groups}
    groups.setdefault(described.group.slug, described.group)
    _write(
        directory,
        product,
        Universe(peer_groups=tuple(groups.values()), companies=(*universe.companies, company)),
    )
    return True


def remove_from_workspace(directory: Path, product: Path, ticker: str) -> bool:
    """Take the company off the list. False if it is not on it."""
    require_own(directory)
    universe = load_universe(directory)
    left = tuple(c for c in universe.companies if c.ticker != ticker)
    if len(left) == len(universe.companies):
        return False
    used = {slug for c in left for slug in c.peer_groups}
    groups = tuple(g for g in universe.peer_groups if g.slug in used)
    _write(directory, product, Universe(peer_groups=groups, companies=left))
    return True


def _write(directory: Path, product: Path, universe: Universe) -> None:
    """The measures are the product's, with its knowledge of the tags of the listed companies.
    The comparison is written after the list, so that it never names a company the list lacks."""
    (directory / COMPARISON).unlink(missing_ok=True)
    metrics: dict[str, Any] = yaml.safe_load((product / METRICS).read_text("utf-8"))
    listed = {c.ticker for c in universe.companies}
    known: dict[str, Any] = metrics.get("concept_overrides") or {}
    metrics["concept_overrides"] = {t: tags for t, tags in known.items() if t in listed}
    _dump(directory / METRICS, metrics)
    groups = [g.model_dump(mode="json") for g in universe.peer_groups]
    _dump(directory / GROUPS, {"peer_groups": groups})
    companies = [c.model_dump(mode="json") for c in universe.companies]
    _dump(directory / UNIVERSE, {"companies": companies})
    if len(companies) > 1:
        _dump(directory / COMPARISON, _comparison(product, [c.ticker for c in universe.companies]))


def _comparison(product: Path, listed: list[str]) -> dict[str, Any]:
    """Every listed company side by side, by the product's rules that apply to them."""
    rules: dict[str, Any] = yaml.safe_load((product / COMPARISON).read_text("utf-8"))
    limits = [
        {**x, "companies": [t for t in x["companies"] if t in listed]} for x in rules["limits"]
    ]
    return {
        "slug": "all_companies",
        "name": "All companies",
        "description": "Every company that was added.",
        "companies": listed,
        "table": rules["table"],
        "limits": [x for x in limits if x["companies"]],
        "business_lines": [x for x in rules["business_lines"] if x["company"] in listed],
        "themes": [{**x, "companies": listed} for x in rules["themes"] if x["key"] in _ANY_COMPANY],
        "tensions": rules["tensions"],
    }


def _dump(path: Path, content: object) -> None:
    text = yaml.safe_dump(content, sort_keys=False, allow_unicode=True, width=100)
    replace_file(path, (_NOTE + text).encode())
