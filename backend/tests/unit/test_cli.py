from __future__ import annotations

import pytest

from tests.conftest import REPO_DIR
from weekly_intel.cli import main


def test_config_check_reports_the_universe(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WI_CONFIG_DIR", str(REPO_DIR / "config"))

    assert main(["config", "check"]) == 0
    assert capsys.readouterr().out.strip() == "ok: 20 enabled companies, 9 peer groups"


def test_unknown_command_exits_with_usage_error() -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["nonsense"])
    assert exit_info.value.code == 2
