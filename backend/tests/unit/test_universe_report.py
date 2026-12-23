"""``wi universe`` on the product's configuration."""

from __future__ import annotations

import pytest

from tests.conftest import REPO_DIR
from weekly_intel.analyze.config import load_metrics
from weekly_intel.cli import main
from weekly_intel.spike_a.scope import SPIKE_A
from weekly_intel.universe import load_universe
from weekly_intel.universe_report import render_universe
from weekly_intel.validate.config import load_rules

CONFIG = REPO_DIR / "config"


def test_the_command_shows_every_company_and_what_is_not_known(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WI_CONFIG_DIR", str(CONFIG))
    assert main(["universe"]) == 0
    shown = capsys.readouterr().out
    rows = {line.split()[1].rstrip(","): line for line in shown.splitlines() if "| 000" in line}

    universe = load_universe(CONFIG)
    assert set(rows) == {c.ticker for c in universe.companies}
    for company in universe.companies:
        assert company.cik in rows[company.ticker]
        assert "not configured" not in rows[company.ticker]
    in_stage_1 = {ticker for ticker, row in rows.items() if row.endswith("| yes |")}
    assert in_stage_1 == {c.ticker for c in SPIKE_A.companies}
    assert "captive_finance" in rows["CAT"]
    assert "11-25 to 12-10, 52/53 weeks" in rows["ADBE"]
    assert "No tag mapping has been confirmed against a real filing" in shown
    for lonely in ("banking: JPM only", "industrials: CAT only"):
        assert f"- {lonely}, too small for a comparison" in shown


def test_what_does_not_apply_to_a_bank_is_named_with_the_reason() -> None:
    universe, metrics, rules = load_universe(CONFIG), load_metrics(CONFIG), load_rules(CONFIG)
    shown = render_universe(universe, metrics, rules, [])
    bank = shown.partition("\nbank (JPM)")[2].partition("## Comparisons")[0]
    for metric in metrics.metrics:
        refused = f"- {metric.key}: defined for standard companies only" in bank
        assert refused == ("bank" not in metric.applies_to), metric.key
    assert "capital_expenditure is not mapped for a bank company" in bank


def test_an_approved_mapping_is_named_and_the_others_stay_unconfirmed() -> None:
    universe, metrics, rules = load_universe(CONFIG), load_metrics(CONFIG), load_rules(CONFIG)
    first = rules.figures[0].model_copy(update={"mapping": "approved"})
    changed = rules.model_copy(update={"figures": (first, *rules.figures[1:])})
    shown = render_universe(universe, metrics, changed, [])
    assert f"approved 1 of {len(rules.figures)} mappings: revenue." in shown
    assert "No tag mapping has been confirmed" not in shown
