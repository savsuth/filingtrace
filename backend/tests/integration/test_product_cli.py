"""The ``wi`` product commands as an operator runs them, from dataset to Markdown."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.conftest import REPO_DIR
from tests.integration.helpers import scalar
from weekly_intel import product_cli
from weekly_intel.cli import main
from weekly_intel.llm.gateway import (
    ModelReply,
    ModelRequest,
    ModelUnavailableError,
    Transport,
)
from weekly_intel.reports import coverage_report
from weekly_intel.universe import load_universe

pytestmark = pytest.mark.db


def test_a_weekly_cycle_from_the_command_line(
    migrated_database: str,
    engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data = tmp_path / "synthetic"
    monkeypatch.setenv("WI_DATABASE_URL", migrated_database)
    monkeypatch.setenv("WI_DOCUMENTS_DIR", str(tmp_path / "documents"))
    monkeypatch.setenv("WI_CONFIG_DIR", str(REPO_DIR / "config"))
    assert main(["synthetic", "write", "--out", str(data)]) == 0

    assert main(["synthetic", "load", "--data", str(data)]) == 1  # the real universe is configured
    assert capsys.readouterr().err.startswith("refused: ")

    assert main(["weekly"]) == 1  # nothing is loaded yet
    assert "wi ingest" in capsys.readouterr().err

    monkeypatch.setenv("WI_CONFIG_DIR", str(data / "config"))
    monkeypatch.setenv("WI_TAXONOMIES_DIR", str(data / "taxonomies"))
    assert main(["ingest", "--from", str(data / "filings"), "--until", "2026-03-01"]) == 0
    weekly = ["weekly", "--week", "2026-02-23", "--out", str(tmp_path / "briefing.md")]
    assert main(weekly) == 0
    assert "revision 1: written" in capsys.readouterr().out
    assert main(weekly) == 0
    assert "revision 1: unchanged" in capsys.readouterr().out
    assert "SYNTHETIC DATA" in (tmp_path / "briefing.md").read_text("utf-8")
    assert scalar(engine, "SELECT count(*) FROM briefing") == 1
    assert scalar(engine, "SELECT count(*) FROM fact_extraction WHERE status = 'failed'") == 0
    assert scalar(engine, "SELECT count(*) FROM run WHERE status <> 'succeeded'") == 0

    # The model cannot be reached: the week is there all the same, and the command says so.
    def unreachable() -> Transport:
        def send(_: ModelRequest) -> ModelReply:
            raise ModelUnavailableError("no Anthropic credentials were found")

        return send

    monkeypatch.setattr(product_cli, "anthropic_transport", unreachable)
    monkeypatch.setattr(product_cli, "has_credentials", lambda: False)
    assert main([*weekly, "--ai"]) == 1
    captured = capsys.readouterr()
    assert "no interpretation was added: no Anthropic credentials" in captured.err
    assert "revision 1: unchanged" in captured.out
    assert scalar(engine, "SELECT count(*) FROM llm_call") == 0
    assert main(["ai-check", "--week", "2026-02-23"]) == 1
    checked = capsys.readouterr().out
    assert "claude-opus-5-6" in checked
    assert "none found" in checked
    assert "Nothing was sent." in checked

    monkeypatch.setenv("WI_CONFIG_DIR", str(REPO_DIR / "config"))
    assert main(["weekly"]) == 1  # the real universe over synthetic rows
    assert capsys.readouterr().err.startswith("refused: ")


def test_the_dataset_is_replayed_with_its_own_taxonomies(
    migrated_database: str, engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "synthetic"
    monkeypatch.setenv("WI_DATABASE_URL", migrated_database)
    monkeypatch.setenv("WI_DOCUMENTS_DIR", str(tmp_path / "documents"))
    monkeypatch.setenv("WI_CONFIG_DIR", str(REPO_DIR / "config"))
    assert main(["synthetic", "write", "--out", str(data)]) == 0
    for package in sorted((data / "filings").glob("*/*"))[2:]:
        shutil.rmtree(package)  # two filings are enough here

    monkeypatch.setenv("WI_CONFIG_DIR", str(data / "config"))
    assert main(["synthetic", "load", "--data", str(data)]) == 0
    assert scalar(engine, "SELECT count(*) FROM fact_extraction WHERE status = 'succeeded'") == 2


def test_a_week_must_be_a_monday(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["briefing", "--week", "2026-12-15"])
    assert "not a Monday" in capsys.readouterr().err


def test_coverage_names_every_company_without_data(engine: Engine) -> None:
    """The real universe, of which nothing has been collected."""
    universe = load_universe(REPO_DIR / "config")

    report = coverage_report(engine, universe)

    assert len(universe.enabled) == 20
    assert report.count("no filings collected") == 20
    assert report.endswith("0 of 20 companies have data")
