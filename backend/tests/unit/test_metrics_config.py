from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from tests.conftest import REPO_DIR
from weekly_intel.analyze.config import MetricsConfig, load_metrics
from weekly_intel.reason.hypotheses import load_hypotheses
from weekly_intel.universe import load_universe

CONFIG = REPO_DIR / "config"


def document() -> dict[str, Any]:
    return yaml.safe_load((CONFIG / "metrics.yaml").read_text("utf-8"))


def test_the_committed_configuration_is_valid() -> None:
    config = load_metrics(CONFIG)

    config.check_universe(load_universe(CONFIG))
    assert {m.category for m in config.metrics} == {
        "growth",
        "margin",
        "cash_flow",
        "balance_sheet",
        "investment",
    }


def test_the_tracked_hypotheses_name_companies_of_the_universe_and_set_their_end() -> None:
    found = load_hypotheses(CONFIG, load_metrics(CONFIG))
    known = {c.ticker for c in load_universe(CONFIG).companies}
    assert found
    for hypothesis in found:
        named = {hypothesis.ticker, *(i.ticker or hypothesis.ticker for i in hypothesis.indicators)}
        assert named <= known
        assert hypothesis.since < hypothesis.identified_on < hypothesis.resolution.by


def test_a_company_override_replaces_the_list_for_one_concept_only() -> None:
    config = load_metrics(CONFIG)

    assert config.tags("revenue", "standard", "WMT") == ("us-gaap:Revenues",)
    assert len(config.tags("revenue", "standard", "MSFT")) == 2
    assert config.tags("capital_expenditure", "standard", "WMT") == config.tags(
        "capital_expenditure", "standard", "MSFT"
    )


def test_identity_of_a_metric_is_what_it_computes() -> None:
    metric = load_metrics(CONFIG).metric("gross_margin")

    assert metric.model_copy(update={"name": "Other"}).sha256 == metric.sha256
    assert metric.model_copy(update={"formula": "revenue / revenue"}).sha256 != metric.sha256


def _unknown_input(d: dict[str, Any]) -> None:
    d["metrics"][0]["formula"] = "sales / revenue"


def _bank_metric_on_standard_input(d: dict[str, Any]) -> None:
    margin = next(m for m in d["metrics"] if m["key"] == "operating_margin")
    margin["applies_to"] = ["standard", "bank"]


def _duplicate(d: dict[str, Any]) -> None:
    d["metrics"].append(d["metrics"][0])


def _extension_for_everyone(d: dict[str, Any]) -> None:
    d["concept_map"]["standard"]["revenue"] = ["ext:Sales"]


def _unmapped(d: dict[str, Any]) -> None:
    del d["concept_map"]["bank"]["deposits"]


def _unknown_signal(d: dict[str, Any]) -> None:
    d["signals"][0]["metric"] = "nothing"


@pytest.mark.parametrize(
    "damage",
    [
        _unknown_input,
        _bank_metric_on_standard_input,
        _duplicate,
        _extension_for_everyone,
        _unmapped,
        _unknown_signal,
    ],
)
def test_inconsistent_configuration_is_refused(damage: Any) -> None:
    config = document()
    damage(config)

    with pytest.raises(ValidationError):
        MetricsConfig.model_validate(config)


def test_an_override_for_an_unknown_company_is_refused(tmp_path: Path) -> None:
    config = document()
    config["concept_overrides"] = {"ZZZZ": {"revenue": ["us-gaap:Revenues"]}}

    with pytest.raises(ValueError, match="ZZZZ"):
        MetricsConfig.model_validate(config).check_universe(load_universe(CONFIG))
