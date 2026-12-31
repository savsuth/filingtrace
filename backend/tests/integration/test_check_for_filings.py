"""The daily check: what a listed company files later arrives, and nothing else is asked for."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from tests.integration.added import BANK, NOW, OWNER, Bench, host_from, interrupted
from tests.spike_a_helpers import OfflineReal
from weekly_intel.onboard.add import AddError, BusyError, alone
from weekly_intel.onboard.definitions import RefusedError
from weekly_intel.onboard.permission import PermissionMissingError, write_permission
from weekly_intel.onboard.update import Checked, check_for_filings
from weekly_intel.spike_a.mock_sec import MockSec
from weekly_intel.spike_a.runner import RunRefusedError, list_runs
from weekly_intel.spike_a.scope import SpikeCompany, submissions_url
from weekly_intel.synthetic.dataset import COMPANIES

pytestmark = pytest.mark.db


def hold_back(bench: Bench, company: SpikeCompany, count: int) -> dict[str, bytes]:
    """SEC's documents from before the company's last ``count`` reports were filed."""
    url = submissions_url(company.cik)
    listing = json.loads(bench.mock.documents[url])
    recent = listing["filings"]["recent"]
    newest = sorted(range(len(recent["form"])), key=lambda i: recent["acceptanceDateTime"][i])
    left_out = set(newest[-count:])
    listing["filings"]["recent"] = {
        k: [x for i, x in enumerate(v) if i not in left_out] for k, v in recent.items()
    }
    return {**bench.mock.documents, url: json.dumps(listing).encode()}


def ledger_of(bench: Bench) -> Any:
    return bench.at.data / "ledger"


def add_as_of_before(bench: Bench, company: SpikeCompany, count: int) -> None:
    before = MockSec(hold_back(bench, company, count))
    bench.add(company.ticker, sec=OfflineReal(before, ledger_of(bench)))
    bench.said.clear()


def check(bench: Bench, now: datetime = NOW, **changes: Any) -> Checked:
    bench.mock.seen.clear()
    at = replace(bench.at, host=host_from(now), **changes)
    return check_for_filings(at, say=bench.said.append)


def test_nothing_new_costs_one_request_per_company(bench: Bench) -> None:
    bench.add("OWNR")
    bench.add("OWN.B")
    values = bench.values("OWNR")
    bench.said.clear()
    checked = check(bench)
    assert (checked.companies, checked.new, checked.failed) == (2, [], {})
    assert bench.mock.seen == [submissions_url(OWNER.cik), submissions_url(BANK.cik)]
    assert bench.values("OWNR") == values
    assert bench.said == []


@pytest.mark.parametrize("missed", [1, 3])
def test_what_was_filed_since_arrives(bench: Bench, missed: int) -> None:
    add_as_of_before(bench, OWNER, missed)
    before = bench.values("OWNR")
    checked = check(bench)
    assert len(checked.new) == missed
    assert checked.failed == {}
    after = bench.values("OWNR")
    assert before.items() <= after.items()  # what was known stays
    latest = max(end for _, end in after)
    assert latest == max(f.period for f in checked.new)
    assert latest > max(end for _, end in before)
    listings = [u for u in bench.mock.seen if u.endswith("index.json")]
    assert len(listings) == missed  # none of the reports already here
    assert check(bench).new == []
    assert len(bench.mock.seen) == 1


def test_the_figures_are_those_of_a_company_added_at_once(bench: Bench) -> None:
    add_as_of_before(bench, OWNER, 2)
    check(bench)
    revenue = COMPANIES[3].revenue
    growth = {e: v for (key, e), v in bench.values("OWNR").items() if key == "revenue_growth_yoy"}
    newest = {
        COMPANIES[3].bounds(i)[1]: revenue[i] / revenue[i - 4] - 1 for i in range(4, len(revenue))
    }
    assert max(growth) == max(newest)
    for end, value in growth.items():
        assert float(value) == pytest.approx(newest[end], abs=1e-9)


def test_a_report_filed_today_waits_for_tomorrow(bench: Bench) -> None:
    add_as_of_before(bench, OWNER, 1)
    url = submissions_url(OWNER.cik)
    listing = json.loads(bench.mock.documents[url])
    recent = listing["filings"]["recent"]
    newest = recent["filingDate"].index(max(recent["filingDate"]))
    recent["filingDate"][newest] = f"{NOW:%Y-%m-%d}"
    today = MockSec({**bench.mock.documents, url: json.dumps(listing).encode()})
    sec = OfflineReal(today, ledger_of(bench))
    assert check(bench, sec=sec).new == []
    assert len(check(bench, NOW + timedelta(days=1), sec=sec).new) == 1


def test_an_interrupted_check_continues(bench: Bench) -> None:
    add_as_of_before(bench, OWNER, 1)
    broken = MockSec(bench.mock.documents, interrupted("_htm.xml", 500))
    failed = check(bench, sec=OfflineReal(broken, ledger_of(bench)))
    assert failed.new == []
    assert "did not finish" in failed.failed["OWNR"]
    runs = len(list_runs(bench.at.collection))
    again = check(bench, NOW + timedelta(hours=1))
    assert len(again.new) == 1
    assert len(list_runs(bench.at.collection)) == runs  # the same download, continued
    assert not any("companyfacts" in url for url in bench.mock.seen)


def test_a_download_that_was_not_taken_in_is_used(
    bench: Bench,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    add_as_of_before(bench, OWNER, 1)

    def stopped(*_: Any) -> None:
        raise OSError("the power went")

    with monkeypatch.context() as patch:
        patch.setattr("weekly_intel.onboard.update.load", stopped)
        with pytest.raises(OSError, match="power"):
            check(bench)
    assert len(check(bench).new) == 1
    assert len(bench.mock.seen) == 1  # only the list


def test_one_company_that_fails_does_not_stop_the_others(bench: Bench) -> None:
    bench.add("OWN.B")
    add_as_of_before(bench, OWNER, 1)
    documents = {**bench.mock.documents, submissions_url(BANK.cik): b"<html>busy</html>"}
    checked = check(bench, sec=OfflineReal(MockSec(documents), ledger_of(bench)))
    assert list(checked.failed) == ["OWN.B"]
    assert [f.ticker for f in checked.new] == ["OWNR"]


def test_a_refusal_ends_the_check(bench: Bench) -> None:
    bench.add("OWNR")
    bench.add("OWN.B")
    refusing = MockSec(bench.mock.documents, interrupted("submissions", 403))
    with pytest.raises(RefusedError):
        check(bench, sec=OfflineReal(refusing, ledger_of(bench)))
    assert len(refusing.seen) == 1


def test_the_permission_and_the_daily_number_hold(bench: Bench) -> None:
    bench.add("OWNR")
    write_permission(bench.at.data, bench.ledger().state, now=NOW, daily_requests=1)
    with pytest.raises(RunRefusedError, match="in the last 24 hours"):
        check(bench)
    (bench.at.data / "sec-permission.json").unlink()
    with pytest.raises(PermissionMissingError):
        check(bench)
    assert bench.mock.seen == []


def test_only_one_works_at_a_time(bench: Bench) -> None:
    bench.add("OWNR")
    with alone(bench.at):
        with pytest.raises(BusyError):
            check(bench)
        with pytest.raises(BusyError):
            bench.add("OWN.B")
    assert bench.mock.seen == []
    assert check(bench).failed == {}


def test_no_company_means_no_request(bench: Bench) -> None:
    assert check(bench).companies == 0
    assert bench.mock.seen == []
    assert not issubclass(BusyError, AddError)
