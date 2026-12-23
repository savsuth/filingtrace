"""``wi universe``: the configured companies and what may be said of each, for review.

It reads only ``config/`` and the scope of Stage 1. Nothing in it is a finding: identifiers,
year ends and tag lists are what people wrote down before any filing was read.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from weekly_intel.analyze.config import MetricsConfig
from weekly_intel.universe import Company, Universe
from weekly_intel.validate.config import FiscalYearEnd, ValidationRules

# A comparison needs another company (publish/factsheet.py shows a table from two on).
SMALLEST_GROUP = 2


def _table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    return [
        "| " + " | ".join(header) + " |",
        "|" + "---|" * len(header),
        *("| " + " | ".join(row) + " |" for row in rows),
        "",
    ]


def _year_end(window: FiscalYearEnd | None) -> str:
    if window is None:
        return "not configured"
    first, last = (f"{day[:2]}-{day[2:]}" for day in (window.from_, window.to))
    shown = first if first == last else f"{first} to {last}"
    return f"{shown}, 52/53 weeks" if window.week_based else shown


def _groups(company: Company, universe: Universe) -> str:
    return ", ".join(
        f"{group} (alone)" if len(universe.members(group)) < SMALLEST_GROUP else group
        for group in company.peer_groups
    )


def render_universe(
    universe: Universe,
    metrics: MetricsConfig,
    rules: ValidationRules,
    stage_1: Collection[str],
) -> str:
    """``stage_1``: the tickers of the approved collection scope, which is not configuration."""
    companies = universe.companies
    lines = [
        "# Configured universe",
        "",
        f"{len(universe.enabled)} enabled companies. Every entry is configuration written by "
        "hand and an expectation until a filing confirms it.",
        "",
    ]
    lines += _table(
        (
            "ticker",
            "name",
            "CIK",
            "archetype",
            "flags",
            "peer groups",
            "expected year end",
            "Stage 1",
        ),
        [
            (
                c.ticker + "".join(f", {t}" for t in c.other_tickers),
                c.name + ("" if c.enabled else " (disabled)"),
                c.cik,
                c.archetype,
                ", ".join(c.flags) or "-",
                _groups(c, universe),
                _year_end(
                    rules.companies[c.ticker].fiscal_year_end
                    if c.ticker in rules.companies
                    else None
                ),
                "yes" if c.ticker in stage_1 else "no",
            )
            for c in companies
        ],
    )
    lines += [
        f"Stage 1 collects {len(stage_1)} companies ({', '.join(sorted(stage_1))}). Its scope is "
        "approved and fixed in the code; adding a company here does not widen it.",
        "",
        "## Tag mappings",
        "",
        *_mappings(metrics, rules),
        "## Metrics",
        "",
    ]
    for archetype in dict.fromkeys(c.archetype for c in companies):
        members = [c.ticker for c in companies if c.archetype == archetype]
        usable = [m.key for m in metrics.metrics if archetype in m.applies_to]
        lines += [
            f"{archetype} ({', '.join(members)}): {len(usable)} of {len(metrics.metrics)} apply.",
            "",
            f"Apply: {', '.join(usable)}.",
            "",
        ]
        other = [m for m in metrics.metrics if archetype not in m.applies_to]
        if other:
            lines += ["Not applicable, and never calculated:", ""]
            lines += [
                f"- {m.key}: defined for {' and '.join(m.applies_to)} companies only; "
                f"{_unmapped(metrics, archetype, [i.concept for i in m.parsed.inputs])}"
                for m in other
            ]
            lines.append("")
    small = [g for g in universe.peer_groups if len(universe.members(g.slug)) < SMALLEST_GROUP]
    lines += ["## Comparisons", ""]
    lines += [
        f"- {g.slug}: {', '.join(c.ticker for c in universe.members(g.slug)) or 'nobody'} only, "
        f"too small for a comparison (needs {SMALLEST_GROUP})"
        for g in small
    ] or ["Every group has enough members for a comparison."]
    lines += [
        "",
        "A metric is compared only between companies it applies to. A captive_finance flag means "
        "that consolidated debt and cash flow include a financing business.",
    ]
    return "\n".join(lines) + "\n"


def _unmapped(metrics: MetricsConfig, archetype: str, inputs: Sequence[str]) -> str:
    missing = [
        c.key
        for c in metrics.canonical_concepts
        if c.key in inputs and archetype not in c.applies_to
    ]
    if missing:
        return f"{', '.join(missing)} is not mapped for a {archetype} company"
    return f"it does not mean the same for a {archetype} company"


def _mappings(metrics: MetricsConfig, rules: ValidationRules) -> list[str]:
    approved = [f.key for f in rules.figures if f.mapping == "approved"]
    lines = [
        f"A person approved {len(approved)} of {len(rules.figures)} mappings: "
        f"{', '.join(approved)}. All other tag lists are unconfirmed."
        if approved
        else "No tag mapping has been confirmed against a real filing: "
        f"0 of {len(rules.figures)} are approved. The tag lists are expectations.",
        "",
    ]
    overrides = [
        f"- {ticker}: {concept} from {', '.join(tags)}"
        for ticker, mapping in metrics.concept_overrides.items()
        for concept, tags in mapping.items()
    ]
    if overrides:
        lines += ["Companies with their own list, equally unconfirmed:", "", *overrides, ""]
    return lines
