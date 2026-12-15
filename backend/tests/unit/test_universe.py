from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from tests.conftest import REPO_DIR
from weekly_intel.universe import load_universe

CONFIG_DIR = REPO_DIR / "config"


def test_initial_universe_has_twenty_unique_companies() -> None:
    universe = load_universe(CONFIG_DIR)

    assert len(universe.enabled) == 20
    assert len({c.cik for c in universe.companies}) == 20
    assert len({c.ticker for c in universe.companies}) == 20


def test_reporting_structures_are_configuration() -> None:
    universe = load_universe(CONFIG_DIR)
    by_ticker = {c.ticker: c for c in universe.companies}

    assert by_ticker["JPM"].archetype == "bank"
    assert by_ticker["CAT"].flags == ("captive_finance",)
    assert by_ticker["GOOGL"].other_tickers == ("GOOG",)
    standard = [c.ticker for c in universe.companies if c.archetype == "standard"]
    assert len(standard) == 19


def test_peer_groups_have_expected_members() -> None:
    universe = load_universe(CONFIG_DIR)

    assert len(universe.peer_groups) == 9
    assert {c.ticker for c in universe.members("semiconductors")} == {
        "NVDA",
        "AMD",
        "AVGO",
        "QCOM",
        "TXN",
        "INTC",
    }
    assert {c.ticker for c in universe.members("cloud_platforms")} == {
        "MSFT",
        "AMZN",
        "GOOGL",
        "ORCL",
    }


def _write(tmp_path: Path, companies: list[dict[str, object]]) -> Path:
    groups = [{"slug": "semiconductors", "name": "Semis", "description": "Chips"}]
    (tmp_path / "peer_groups.yaml").write_text(yaml.safe_dump({"peer_groups": groups}))
    (tmp_path / "universe.yaml").write_text(yaml.safe_dump({"companies": companies}))
    return tmp_path


def _company(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "ticker": "NVDA",
        "name": "NVIDIA",
        "cik": "0001045810",
        "archetype": "standard",
        "peer_groups": ["semiconductors"],
    }
    return base | overrides


@pytest.mark.parametrize(
    ("companies", "message"),
    [
        ([_company(), _company(ticker="AMD")], "duplicate CIK"),
        ([_company(peer_groups=["unknown"])], "unknown peer group"),
        ([_company(cik="1045810")], "cik"),
        ([_company(archetype="insurer")], "archetype"),
        ([_company(flags=["mystery"])], "flags"),
        ([_company(sector="tech")], "sector"),
    ],
)
def test_invalid_universe_is_rejected(
    tmp_path: Path, companies: list[dict[str, object]], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        load_universe(_write(tmp_path, companies))


def test_peer_group_without_members_is_rejected(tmp_path: Path) -> None:
    config_dir = _write(tmp_path, [_company()])
    groups = [
        {"slug": "semiconductors", "name": "Semis", "description": "Chips"},
        {"slug": "banking", "name": "Banks", "description": "Banks"},
    ]
    (config_dir / "peer_groups.yaml").write_text(yaml.safe_dump({"peer_groups": groups}))

    with pytest.raises(ValidationError, match="no members"):
        load_universe(config_dir)


def test_unexpected_top_level_key_is_rejected(tmp_path: Path) -> None:
    config_dir = _write(tmp_path, [_company()])
    (config_dir / "universe.yaml").write_text("companies: []\nextra: 1\n")

    with pytest.raises(ValueError, match="exactly one top-level key"):
        load_universe(config_dir)
