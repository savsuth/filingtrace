"""``wi spike-a``: what an operator can do, and that no option leads to SEC."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.conftest import REPO_DIR
from tests.spike_a_helpers import PLENTY, host, run_dir, sec, small
from weekly_intel.cli import main
from weekly_intel.spike_a import runner
from weekly_intel.spike_a.runner import start_run

pytestmark = pytest.mark.usefixtures("no_network")


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("WI_CONFIG_DIR", str(REPO_DIR / "config"))
    monkeypatch.setenv("WI_DOCUMENTS_DIR", str(tmp_path / "real-documents"))

    def disk_usage(path: Path) -> SimpleNamespace:
        return SimpleNamespace(free=PLENTY)

    monkeypatch.setattr(runner.shutil, "disk_usage", disk_usage)


def spike(*arguments: str) -> int:
    return main(["spike-a", *arguments])


def test_plan_shows_the_scope_and_the_limits(capsys: pytest.CaptureFixture[str]) -> None:
    assert spike("plan") == 0
    out = capsys.readouterr().out
    for text in ("NVDA, MSFT, AMZN, ORCL, CAT, JPM", "600", "200000000", "only with --real"):
        assert text in out
    assert out.count("https://data.sec.gov/") == 12


def test_dry_run_lists_the_plan_and_sends_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert spike("dry-run", "--mock", "--list") == 0
    out = capsys.readouterr().out
    assert "planned requests: 451, gaps: 0, sent: 0" in out
    assert "139 of 600 attempts for retries and redirects" in out
    assert out.count("https://") == 451


def test_a_dry_run_needs_the_mock(capsys: pytest.CaptureFixture[str]) -> None:
    assert spike("dry-run") == 2
    assert "refused" in capsys.readouterr().err


@pytest.mark.parametrize(
    "options",
    [
        ["--real"],
        ["--real", "--mock"],
        ["--mock", "--authorization", "a.json"],
        ["--authorization", "a.json"],
        ["--real", "--mock", "--authorization", "a.json"],
    ],
)
@pytest.mark.parametrize("command", ["run", "supplement one", "resume one"])
def test_real_mode_needs_both_flags_and_nothing_else(
    command: str, options: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = ["--root", str(tmp_path / "x")]
    assert spike(*command.split(), *options, *root) == 2
    expected = "--real needs --authorization" if options == ["--real"] else "never together"
    assert expected in capsys.readouterr().err
    assert not (tmp_path / "x").exists()


@pytest.mark.parametrize("option", ["--sec", "--live", "--force", "--max-requests=900"])
def test_there_is_no_other_way_to_real_execution(option: str) -> None:
    with pytest.raises(SystemExit) as exit_info:
        spike("run", option)
    assert exit_info.value.code == 2


def test_run_inspect_report_and_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = ["--root", str(tmp_path / "x")]
    assert spike("run", "--mock", "--run-id", "one", *root) == 0
    out = capsys.readouterr().out
    assert "SYNTHETIC" in out
    assert "451 attempted of 600 allowed" in out
    assert "451 downloaded, 0 missing, 0 failed" in out
    assert spike("inspect", "one", *root) == 0
    out = capsys.readouterr().out
    assert "state:      completed" in out
    assert "result:     COMPLETE: every planned request was answered" in out
    assert "plan cost:  exactly 451 attempts of 600" in out
    assert spike("report", "one", *root) == 0
    assert capsys.readouterr().out.strip().endswith("outputs-002")
    assert spike("inspect", *root) == 0
    assert capsys.readouterr().out == "one: completed\n"
    assert spike("resume", "one", *root) == 2
    assert "completed" in capsys.readouterr().err


def test_an_interrupted_run_is_shown_and_resumed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "x"
    with pytest.raises(KeyboardInterrupt):
        start_run(root, sec({"companyfacts": [KeyboardInterrupt()]}), run_id="r", host=host())
    assert spike("inspect", "r", "--root", str(root)) == 0
    out = capsys.readouterr().out
    assert "state:      interrupted" in out
    assert "resumable:  yes" in out
    assert spike("resume", "r", "--root", str(root)) == 0
    assert "completed after 2 session(s)" in capsys.readouterr().out


def test_a_closed_run_is_shown_as_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "x"
    start_run(root, sec(), scope=small(max_requests=17), run_id="r", host=host())
    assert spike("inspect", "r", "--root", str(root)) == 0
    out = capsys.readouterr().out
    assert "stopped by: request_budget" in out
    assert "result:     CLOSED INCOMPLETE: 4 of 18 planned requests answered, 14 not" in out
    assert "plan cost:  at least 18 and at most 18 attempts of 17" in out
    assert "cannot fit" in out
    assert spike("inspect", "--root", str(root)) == 0
    assert capsys.readouterr().out == "r: stopped, closed incomplete\n"
    assert spike("resume", "r", "--root", str(root)) == 2


def test_inspect_shows_the_limits_of_the_run_itself(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "x"
    start_run(root, sec(), scope=small(max_requests=77), run_id="r", host=host())
    assert spike("inspect", "r", "--root", str(root)) == 0
    assert "18 attempted of 77 allowed" in capsys.readouterr().out


def test_the_two_stages_from_the_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = ["--root", str(tmp_path / "x")]
    assert spike("run", "--mock", "--run-id", "one", *root) == 0
    out = capsys.readouterr().out
    assert "evidence:   pending: O18" in out
    assert "evidence:   unresolved: O13" in out
    assert spike("supplement", "one", "--real", *root) == 2
    assert "--authorization" in capsys.readouterr().err
    early = ("--mock", "--mock-date", "2027-02-10", "--run-id", "early")
    assert spike("supplement", "one", *early, *root) == 0
    out = capsys.readouterr().out
    assert "target_not_filed" in out
    assert "evidence:   pending: O18" in out
    assert spike("supplement", "one", "--mock", "--run-id", "two", *root) == 0
    out = capsys.readouterr().out
    assert "role:       supplemental to run one" in out
    assert "3 attempted of 600 allowed" in out
    assert "evidence:   complete: O1, O18" in out
    assert spike("supplement", "one", "--mock", *root) == 2
    assert "already collected" in capsys.readouterr().err
    assert spike("inspect", "one", *root) == 0  # stage 1 still says what it said
    assert "evidence:   pending: O18" in capsys.readouterr().out
    assert spike("inspect", *root) == 0
    assert "two: completed (supplemental to one)" in capsys.readouterr().out


def test_a_mock_date_must_be_a_date(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        spike("supplement", "one", "--mock", "--mock-date", "soon", "--root", str(tmp_path))


def test_a_changed_summary_is_not_shown(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "x"
    start_run(root, sec(), scope=small(), run_id="r", host=host())
    path = run_dir(root) / "outputs-001" / "summary.json"
    path.write_text(path.read_text().replace("unresolved", "complete"))
    assert spike("inspect", "r", "--root", str(root)) == 0
    assert "no readable report" in capsys.readouterr().out


def test_a_damaged_run_is_refused_not_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "x"
    start_run(root, sec(), run_id="r", host=host())
    (run_dir(root) / "head.json").write_text(json.dumps({"seq": 1, "hash": "0"}))
    assert spike("inspect", "r", "--root", str(root)) == 2
    assert spike("inspect", "--root", str(root)) == 0
    assert "r: unreadable" in capsys.readouterr().out


@pytest.mark.parametrize("relative", ["", "inside", ".."])
def test_the_mock_never_shares_the_real_document_store(
    relative: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "real-documents" / relative
    assert spike("run", "--mock", "--root", str(root)) == 2
    assert "document store" in capsys.readouterr().err


def test_a_universe_that_disagrees_refuses_every_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("universe.yaml", "peer_groups.yaml"):
        text = (REPO_DIR / "config" / name).read_text()
        (tmp_path / name).write_text(text.replace("0001045810", "0001045811"))
    monkeypatch.setenv("WI_CONFIG_DIR", str(tmp_path))
    assert spike("plan") == 2
    assert "NVDA" in capsys.readouterr().err


def test_the_help_tells_the_mock_from_real_execution(capsys: pytest.CaptureFixture[str]) -> None:
    """Real execution exists behind --real: no help text may call Spike A mock-only."""
    for arguments in (["--help"], ["spike-a", "--help"], ["spike-a", "run", "--help"]):
        with pytest.raises(SystemExit):
            main(arguments)
        shown = " ".join(capsys.readouterr().out.split())
        assert "mock only" not in shown
        assert "--real" in shown, arguments
    with pytest.raises(SystemExit):
        main(["spike-a", "--help"])
    shown = " ".join(capsys.readouterr().out.split())
    assert "offline mock by default" in shown
    assert "--authorization FILE" in shown
