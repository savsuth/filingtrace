"""The smaller campaigns beside the six-company one, which they must not change."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest

from tests.conftest import REPO_DIR
from tests.spike_a_helpers import (
    CORPUS,
    PLENTY,
    REAL_IDENTITY,
    OfflineReal,
    authorization,
    host,
    sec,
)
from weekly_intel.cli import main
from weekly_intel.collect.campaign import SecLedger
from weekly_intel.spike_a import runner
from weekly_intel.spike_a.authorization import (
    PLANNER,
    AuthorizationError,
    plan_hash,
    template,
)
from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF, MockSec, synthetic_corpus
from weekly_intel.spike_a.pilot import FIVE_COMPANIES, NVDA_PILOT, SCOPES
from weekly_intel.spike_a.runner import (
    RunRefusedError,
    describe_primary,
    resume_run,
    start_run,
)
from weekly_intel.spike_a.scope import SPIKE_A, check_scope
from weekly_intel.spike_a.walk import DryRun

pytestmark = pytest.mark.usefixtures("no_network")

NVDA = SPIKE_A.company("NVDA")
CAMPAIGN = "nvda-pilot-test"


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("WI_CONFIG_DIR", str(REPO_DIR / "config"))
    monkeypatch.setenv("WI_DOCUMENTS_DIR", str(tmp_path / "real-documents"))

    def disk_usage(path: Path) -> SimpleNamespace:
        return SimpleNamespace(free=PLENTY)

    monkeypatch.setattr(runner.shutil, "disk_usage", disk_usage)


def spike(*arguments: str) -> int:
    return main(["spike-a", *arguments])


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    directory = tmp_path / "ledger"
    directory.mkdir()
    SecLedger.create(directory, ledger_id="test-real-ledger")
    return directory


@pytest.fixture
def root(tmp_path: Path) -> Path:
    directory = tmp_path / "root"
    directory.mkdir(mode=0o700)
    return directory


def test_the_pilot_is_what_was_agreed_and_stays_inside_the_approved_scope() -> None:
    assert check_scope(NVDA_PILOT) == NVDA_PILOT
    assert NVDA_PILOT.companies == (NVDA,)
    assert (NVDA_PILOT.max_requests, NVDA_PILOT.max_file_bytes) == (40, 50_000_000)
    assert NVDA_PILOT.min_free_bytes == SPIKE_A.min_free_bytes == 20 * 1024**3


def test_the_six_company_plan_does_not_depend_on_the_pilot(ledger: Path) -> None:
    assert SCOPES["six-companies"] is SPIKE_A
    assert "pilot.py" not in PLANNER  # so adding or changing a pilot leaves its hash alone
    real, held = OfflineReal(sec(), ledger), SecLedger(ledger)
    six = describe_primary(real, held, CAMPAIGN, CORPUS_AS_OF)
    pilot = describe_primary(real, held, CAMPAIGN, CORPUS_AS_OF, NVDA_PILOT)
    assert plan_hash(six) != plan_hash(pilot)
    for plan, limit in ((six, 600), (pilot, 40)):
        assert (plan["limits"]["campaign_requests"], plan["limits"]["run_requests"]) == (limit,) * 2
        assert template(plan)["max_requests"] == f"REPLACE: at most {limit}"
    assert len(six["companies"]) == 6
    assert six["window"]["quarters"] == 16


@pytest.mark.parametrize(
    ("cutoff", "forms"),
    [
        # Three 10-Qs have followed the 10-K by late December, not two.
        (date(2026, 12, 23), ["10-Q", "10-K", "10-Q", "10-Q", "10-Q"]),
        (date(2024, 9, 15), ["10-Q", "10-Q", "10-K", "10-Q", "10-Q"]),
    ],
)
def test_the_pilot_takes_thirty_requests(cutoff: date, forms: list[str]) -> None:
    plan = DryRun(NVDA_PILOT, cutoff, synthetic_corpus((NVDA,), as_of=cutoff))
    assert [f.form for f in plan.windows["NVDA"].filings] == forms
    assert (len(plan.requests), list(plan.gaps)) == (30, [])


def test_the_command_line_shows_the_pilot(capsys: pytest.CaptureFixture[str]) -> None:
    assert spike("plan", "--scope", "nvda-pilot") == 0
    out = capsys.readouterr().out
    for text in (
        "companies: NVDA\n",
        "30 requests",
        "10 of 40 attempts",
        "39 requests in stage 1",
        "download limit:   2 GB",
        "21474836480",
    ):
        assert text in out
    assert "stage 2" not in out
    assert spike("dry-run", "--mock", "--scope", "nvda-pilot") == 0
    assert "planned requests: 30, gaps: 0, sent: 0" in capsys.readouterr().out


def test_a_mock_run_of_the_pilot(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = ["--root", str(tmp_path / "x")]
    assert spike("run", "--mock", "--scope", "nvda-pilot", "--run-id", "one", *root) == 0
    out = capsys.readouterr().out
    assert "companies:  NVDA\n" in out
    assert "30 attempted of 40 allowed" in out


def test_an_authorization_for_the_six_companies_does_not_fit_the_pilot(
    root: Path, ledger: Path, tmp_path: Path
) -> None:
    mock = sec()
    real = OfflineReal(mock, ledger)
    six = describe_primary(real, SecLedger(ledger), CAMPAIGN, CORPUS_AS_OF)
    with pytest.raises(AuthorizationError, match="companies, window"):
        start_run(
            root,
            real,
            scope=NVDA_PILOT,
            identity=REAL_IDENTITY,
            campaign=CAMPAIGN,
            authorization=authorization(tmp_path, six),
            host=host(),
        )
    assert SecLedger(ledger).state.campaigns == {}
    assert not (root / "runs").exists()


def test_no_authorization_raises_the_limit_of_forty(
    root: Path, ledger: Path, tmp_path: Path
) -> None:
    """Every answer is a failure worth a retry: the ledger still never records a 41st attempt."""
    real = OfflineReal(MockSec(CORPUS, lambda _: httpx2.Response(503)), ledger)
    plan = describe_primary(real, SecLedger(ledger), CAMPAIGN, CORPUS_AS_OF, NVDA_PILOT)
    grant = authorization(tmp_path, plan)  # allows 600
    view = start_run(
        root,
        real,
        scope=NVDA_PILOT,
        identity=REAL_IDENTITY,
        run_id="one",
        campaign=CAMPAIGN,
        authorization=grant,
        host=host(),
    )
    for _ in range(40):
        if not view.record.resumable:
            break
        view = resume_run(
            view.run_dir, real, identity=REAL_IDENTITY, authorization=grant, host=host()
        )
    found = SecLedger(ledger).state.campaigns[CAMPAIGN]
    assert (found.limit, found.attempts, view.record.stop_reason) == (40, 40, "request_budget")


def test_a_file_over_fifty_megabytes_stops_the_run(root: Path) -> None:
    large = b" " * (NVDA_PILOT.max_file_bytes + 1)
    mock = MockSec(CORPUS, lambda _: httpx2.Response(200, content=large))
    view = start_run(root, mock, scope=NVDA_PILOT, run_id="one", host=host())
    assert (view.record.stop_reason, view.record.attempts) == ("file_too_large", 1)


def test_the_pilot_keeps_the_floor_of_free_disk_space(root: Path) -> None:
    short = NVDA_PILOT.min_free_bytes - 1
    with pytest.raises(RunRefusedError, match="bytes free"):
        start_run(root, sec(), scope=NVDA_PILOT, host=host(lambda: short))


def test_the_five_companies_are_the_approved_ones_beside_nvidia() -> None:
    assert check_scope(FIVE_COMPANIES) == FIVE_COMPANIES
    assert [c.ticker for c in FIVE_COMPANIES.companies] == ["MSFT", "AMZN", "ORCL", "CAT", "JPM"]
    assert FIVE_COMPANIES.quarters == 13
    assert (FIVE_COMPANIES.max_requests, FIVE_COMPANIES.max_file_bytes) == (480, 100_000_000)
    assert FIVE_COMPANIES.min_free_bytes == SPIKE_A.min_free_bytes


def test_the_five_company_plan_is_its_own(ledger: Path) -> None:
    real, held = OfflineReal(sec(), ledger), SecLedger(ledger)
    plans = [
        describe_primary(real, held, CAMPAIGN, CORPUS_AS_OF, scope)
        for scope in (SPIKE_A, NVDA_PILOT, FIVE_COMPANIES)
    ]
    assert len({plan_hash(plan) for plan in plans}) == 3
    five = plans[2]
    assert "NVDA" not in {c["ticker"] for c in five["companies"]}
    assert five["limits"]["campaign_requests"] == five["limits"]["run_requests"] == 480
    assert template(five)["max_requests"] == "REPLACE: at most 480"


def test_the_five_companies_get_whole_years_for_every_fourth_quarter() -> None:
    """A fourth quarter is the year less nine months, so the 10-Q before each 10-K is needed."""
    cutoff = date(2026, 12, 28)
    companies = FIVE_COMPANIES.companies
    plan = DryRun(FIVE_COMPANIES, cutoff, synthetic_corpus(companies, as_of=cutoff))
    for company in companies:
        filings = plan.windows[company.ticker].filings
        forms = [f.form for f in filings if not f.form.endswith("/A")]
        assert len(forms) == 13
        assert forms.count("10-K") == 3
        assert forms[0] == "10-Q", company.ticker
    assert list(plan.gaps) == []
    assert len(plan.requests) < FIVE_COMPANIES.max_requests


def test_a_mock_run_of_the_five_companies(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert spike("plan", "--scope", "five-companies") == 0
    assert "310 requests" in capsys.readouterr().out
    root = ["--root", str(tmp_path / "x")]
    assert spike("run", "--mock", "--scope", "five-companies", "--run-id", "one", *root) == 0
    out = capsys.readouterr().out
    assert "companies:  MSFT, AMZN, ORCL, CAT, JPM\n" in out
    assert "of 480 allowed" in out
