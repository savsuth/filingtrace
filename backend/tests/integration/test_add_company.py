"""A company that the owner of an installation adds, from its ticker to its figures.

The runner, gate, ledger, readers and calculations are the real ones; SEC and the two other
publishers are mocks in this process. The company and its documents are invented. It is not one
of the product's own companies, and the installation starts with nothing.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from tests.conftest import REPO_DIR
from tests.integration.added import NOW, Bench, interrupted
from tests.spike_a_helpers import PLENTY, REAL_IDENTITY, OfflineReal
from weekly_intel.collect.campaign import SecLedger
from weekly_intel.onboard.add import AddError
from weekly_intel.onboard.directory import TICKERS_URL, CompanyNotFoundError
from weekly_intel.onboard.permission import PermissionMissingError, write_permission
from weekly_intel.onboard.workspace import WorkspaceError
from weekly_intel.spike_a.mock_sec import MockSec
from weekly_intel.spike_a.runner import Host, RunRefusedError, list_runs, resume_run
from weekly_intel.synthetic.dataset import COMPANIES
from weekly_intel.universe import load_universe

pytestmark = pytest.mark.db


def test_a_ticker_becomes_a_company_with_figures(bench: Bench) -> None:
    added = bench.add("ownr")
    assert (added.ticker, added.name, added.new) == ("OWNR", "Owner Devices Inc", True)
    assert added.filings > 4
    assert (added.unread, added.not_supplied) == (0, ())
    assert added.facts > 0
    values = bench.values("OWNR")
    assert added.values == len(values) > 0
    latest = max(end for _, end in values)
    present, every = added.newest
    assert present == sum(end == latest for _, end in values)
    assert present <= every
    assert bench.listed == ["OWNR"]
    [company] = load_universe(bench.at.pipeline.config_dir).companies
    assert company.archetype == "standard"
    assert company.peer_groups == ("sic_3674_semiconductors_related_devices",)
    assert bench.asked  # the definitions came from their publishers, once each
    assert len(set(bench.asked)) == len(bench.asked)


def test_the_figures_are_those_of_the_filed_accounts(bench: Bench) -> None:
    """Worked out here from the invented accounts, not by the program."""
    bench.add("OWNR")
    revenue = COMPANIES[3].revenue
    growth = {
        end: v for (key, end), v in bench.values("OWNR").items() if key == "revenue_growth_yoy"
    }
    expected = {
        COMPANIES[3].bounds(i)[1]: revenue[i] / revenue[i - 4] - 1 for i in range(4, len(revenue))
    }
    assert growth
    for end, value in growth.items():
        assert float(value) == pytest.approx(expected[end], abs=1e-9)


def test_adding_it_again_downloads_nothing_twice(bench: Bench) -> None:
    first = bench.add("OWNR")
    values, asked = bench.values("OWNR"), list(bench.asked)
    again = bench.add("1999999")  # by its SEC number
    assert replace(again, new=True) == first
    assert again.new is False
    assert bench.mock.seen == [TICKERS_URL]
    assert bench.asked == asked
    assert bench.values("OWNR") == values
    assert bench.listed == ["OWNR"]


def test_a_second_company_leaves_the_first_as_it_was(bench: Bench) -> None:
    bench.add("OWNR")
    before = bench.values("OWNR")
    asked = len(bench.asked)
    bank = bench.add("own.b")
    assert (bank.ticker, bank.unread) == ("OWN.B", 0)
    assert bench.listed == ["OWNR", "OWN.B"]
    assert load_universe(bench.at.pipeline.config_dir).companies[1].archetype == "bank"
    assert any(key == "efficiency_ratio" for key, _ in bench.values("OWN.B"))
    assert bench.values("OWNR") == before
    assert len(bench.asked) == asked  # the definitions are shared


def test_an_interrupted_download_continues(bench: Bench) -> None:
    broken = MockSec(bench.mock.documents, interrupted("_htm.xml", 500))
    with pytest.raises(AddError, match="Run the same command again to continue"):
        bench.add("OWNR", sec=OfflineReal(broken, bench.at.data / "ledger"))
    assert bench.listed == []
    spent = len(broken.seen)
    added = bench.add("OWNR")
    assert added.unread == 0
    assert len(bench.mock.seen) < spent + added.filings  # what had arrived was not asked for again
    assert not any("companyfacts" in url for url in bench.mock.seen)
    assert len(list_runs(bench.at.collection)) == 1


def test_a_refusal_by_sec_stops_everything(bench: Bench) -> None:
    refusing = MockSec(bench.mock.documents, interrupted("index.json", 403))
    with pytest.raises(AddError, match="SEC refused the request"):
        bench.add("OWNR", sec=OfflineReal(refusing, bench.at.data / "ledger"))
    assert sum("index.json" in url for url in refusing.seen) == 1
    assert bench.listed == []


def test_a_company_without_american_reports_is_not_listed(bench: Bench) -> None:
    with pytest.raises(CompanyNotFoundError, match="files no 10-K or 10-Q"):
        bench.add("ELSE")
    assert bench.listed == []


def test_an_unknown_ticker_costs_one_request(bench: Bench) -> None:
    with pytest.raises(CompanyNotFoundError, match="no company with the ticker or number nope"):
        bench.add("nope")
    assert bench.mock.seen == [TICKERS_URL]


def test_nothing_is_sent_without_the_owners_permission(bench: Bench) -> None:
    (bench.at.data / "sec-permission.json").unlink()
    with pytest.raises(PermissionMissingError, match="run wi setup"):
        bench.add("OWNR")
    assert bench.mock.seen == []


def test_a_copied_permission_is_worth_nothing(bench: Bench, tmp_path: Path) -> None:
    other = SecLedger.create(tmp_path / "other", ledger_id="another-ledger")
    write_permission(bench.at.data, other.state, now=NOW)
    with pytest.raises(PermissionMissingError, match="another installation"):
        bench.add("OWNR")
    assert bench.mock.seen == []


def test_the_daily_number_holds_and_ends(bench: Bench) -> None:
    write_permission(bench.at.data, bench.ledger().state, now=NOW, daily_requests=20)
    with pytest.raises(AddError, match="did not finish"):
        bench.add("OWNR")
    assert len(bench.mock.seen) <= 20
    write_permission(bench.at.data, bench.ledger().state, now=NOW, daily_requests=1)
    with pytest.raises(RunRefusedError, match="in the last 24 hours"):
        bench.add("OWNR")
    assert bench.mock.seen == []


def test_the_next_day_it_continues(bench: Bench) -> None:
    write_permission(bench.at.data, bench.ledger().state, now=NOW, daily_requests=20)
    with pytest.raises(AddError):
        bench.add("OWNR")
    write_permission(bench.at.data, bench.ledger().state, now=NOW)
    later = NOW + timedelta(days=1, minutes=5)
    added = bench.add("OWNR", host=Host(now=lambda: later, free_bytes=lambda _: PLENTY))
    assert added.unread == 0


def test_a_configuration_written_by_hand_is_never_touched(bench: Bench) -> None:
    config = REPO_DIR / "config"
    before = {p: p.read_bytes() for p in config.rglob("*.yaml")}
    with pytest.raises(WorkspaceError, match="written by hand"):
        bench.add("OWNR", pipeline=replace(bench.at.pipeline, config_dir=config))
    assert {p: p.read_bytes() for p in config.rglob("*.yaml")} == before
    assert bench.mock.seen == []


def test_only_wi_add_continues_its_runs(bench: Bench) -> None:
    broken = MockSec(bench.mock.documents, interrupted("_htm.xml", 500))
    with pytest.raises(AddError):
        bench.add("OWNR", sec=OfflineReal(broken, bench.at.data / "ledger"))
    [run] = list_runs(bench.at.collection)
    with pytest.raises(RunRefusedError, match="belongs to wi add"):
        resume_run(run, bench.at.sec, identity=REAL_IDENTITY, host=bench.at.host)
