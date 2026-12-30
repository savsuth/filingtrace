"""The rules of a comparison: which quarter, which figures, and when a move is an industry's."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import yaml

from tests.conftest import REPO_DIR
from weekly_intel.analyze.comparison import ComparisonConfig, load_comparison
from weekly_intel.analyze.config import load_metrics
from weekly_intel.publish.crosscompany import (
    Move,
    Side,
    _divergence,  # pyright: ignore[reportPrivateUsage]
    _finding,  # pyright: ignore[reportPrivateUsage]
    common_quarter,
)
from weekly_intel.universe import load_universe

CONFIG = REPO_DIR / "config"
METRICS = load_metrics(CONFIG)
SIX = ("NVDA", "MSFT", "AMZN", "ORCL", "CAT", "JPM")


def committed() -> ComparisonConfig:
    found = load_comparison(CONFIG, METRICS, load_universe(CONFIG))
    assert found is not None
    return found


def test_the_committed_comparison_covers_the_six_companies() -> None:
    config = committed()

    assert config.companies == SIX
    assert {t.key for t in config.themes} >= {
        "cloud_infrastructure_investment",
        "semiconductor_demand",
        "ai_capital_spending",
        "customer_concentration",
        "supply_chain_exposure",
        "margin_pressure",
        "guidance_changes",
    }


def test_no_banking_measure_is_asked_of_an_industrial_company_or_the_other_way() -> None:
    applies = {m.key: m.applies_to for m in METRICS.metrics}
    applies |= {c.key: c.applies_to for c in METRICS.canonical_concepts}
    banking = next(s for s in committed().table if s.title == "Banking")

    assert all(applies[key] == ("bank",) for key in banking.rows)
    for key in ("gross_margin", "operating_margin", "free_cash_flow", "capex_intensity"):
        assert applies[key] == ("standard",)


def test_a_figure_that_means_something_else_is_named_with_its_reason() -> None:
    config = committed()

    assert config.excluded("JPM", "net_margin")
    assert config.excluded("CAT", "net_debt")
    limited = config.limit("AMZN", "gross_margin")
    assert limited is not None
    assert limited.use == "limited"
    assert config.limit("NVDA", "gross_margin") is None


def _document() -> dict[str, Any]:
    return yaml.safe_load((CONFIG / "comparison.yaml").read_text("utf-8"))


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"companies": ["NVDA", "NVDA"]}, "named twice"),
        ({"companies": ["NVDA", "NOPE"]}, "unknown companies"),
        ({"table": [{"title": "Growth", "rows": ["nonsense"]}]}, "unknown measures"),
        (
            {"themes": [{"key": "x", "name": "X", "companies": ["NVDA", "MSFT"]}]},
            "say why there is none",
        ),
        (
            {"tensions": [{"key": "x", "statement": "X", "when": {"revenue": "up", "a": "up"}}]},
            "without a signal",
        ),
    ],
)
def test_a_mistake_in_the_comparison_is_refused(change: dict[str, Any], problem: str) -> None:
    document = {**_document(), **change}

    def read() -> None:
        ComparisonConfig.model_validate(document).check(METRICS, load_universe(CONFIG))

    with pytest.raises(ValueError, match=problem):
        read()


def series(*quarters: str) -> Mapping[tuple[int, int], Mapping[str, Mapping[str, Any]]]:
    return {
        (int(q[:4]), int(q[5])): {"m": {"calendar_quarter": q, "end_date": date(2026, 1, 1)}}
        for q in quarters
    }


def test_one_early_report_does_not_move_the_comparison_on() -> None:
    values = {
        "NVDA": series("2026Q2", "2026Q3"),
        "MSFT": series("2026Q2", "2026Q3"),
        "ORCL": series("2026Q2", "2026Q3", "2026Q4"),
    }

    assert common_quarter(SIX, values) == "2026Q3"
    assert common_quarter(SIX, {}) is None
    assert common_quarter(SIX, {"NVDA": series("2026Q3")}) == "2026Q3"


def move(ticker: str, way: str) -> Move:
    change = {"up": "rose", "down": "fell", "flat": "did not move"}[way]
    return Move.model_validate(
        {
            "ticker": ticker,
            "metric_key": "operating_margin",
            "name": "Operating margin",
            "moved": way,
            "direction": change,
            "tone": "neutral",
            "shown_change": "5.0 percentage points",
            "against": "year_ago",
            "materiality": str(Decimal("2.5")),
            "now": Side(evidence="M1", quarter="Q3 FY2026", shown="30.0%"),
            "before": Side(evidence="M2", quarter="Q3 FY2025", shown="25.0%"),
        }
    )


NAMES = {t: t.title() for t in SIX}


def verdict(**ways: str) -> tuple[str, str]:
    theme = next(t for t in committed().themes if t.key == "margin_pressure")
    rule = next(r for r in METRICS.signals if r.metric == "operating_margin")
    moves = {t: {"operating_margin": move(t, way)} for t, way in ways.items()}
    found = _finding(theme, rule, METRICS.metric("operating_margin"), moves, NAMES)
    return found.verdict, found.text


def test_one_company_is_never_a_development_of_an_industry() -> None:
    assert verdict()[0] == "unknown"
    alone, text = verdict(NVDA="up")
    assert alone == "single"
    assert "An industry trend cannot be established from one company." in text
    assert verdict(NVDA="up", MSFT="up")[0] == "too_few"


def test_a_development_needs_two_thirds_of_at_least_three() -> None:
    assert verdict(NVDA="up", MSFT="up", AMZN="down")[0] == "shared"
    assert verdict(NVDA="up", MSFT="up", AMZN="down", ORCL="down")[0] == "opposite"
    assert verdict(NVDA="up", MSFT="flat", AMZN="flat")[0] == "mixed"
    split = verdict(NVDA="up", MSFT="up", AMZN="down", ORCL="flat")[1]
    assert "Orcl" in split  # the company that did not move is named too


def test_one_exception_does_not_split_an_industry() -> None:
    one_each, text = verdict(NVDA="up", MSFT="down", AMZN="flat", ORCL="flat", CAT="flat")

    assert one_each == "mixed"
    assert text.startswith(
        "The five companies show no common direction. Operating margins are higher than a year "
        "earlier at Nvda, but lower than a year earlier at Msft. Change in operating margin over a "
        "year, "
    )


def test_a_divergence_needs_a_company_on_each_side() -> None:
    rule = next(r for r in METRICS.signals if r.metric == "operating_margin")
    metric = METRICS.metric("operating_margin")

    assert _divergence(rule, metric, [move("NVDA", "up"), move("MSFT", "flat")], NAMES) is None
    found = _divergence(rule, metric, [move("NVDA", "up"), move("MSFT", "down")], NAMES)
    assert found is not None
    assert found.text.startswith(
        "Operating margins are higher than a year earlier at Nvda, but lower"
    )
    assert "in percentage points: Nvda +5.0, Msft -5.0." in found.text  # the unit is said once
