"""Adding, removing and following companies from the site, over invented companies."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from tests.conftest import REPO_DIR
from tests.integration.added import NOW, Bench
from weekly_intel.api.app import create_app
from weekly_intel.onboard import cli
from weekly_intel.onboard.add import Installation, remove_company
from weekly_intel.onboard.directory import TICKERS_URL, CompanyNotFoundError
from weekly_intel.onboard.site import create_site
from weekly_intel.onboard.worker import KEPT, Worker
from weekly_intel.settings import Settings

pytestmark = pytest.mark.db
HERE = {"X-Site-Host": "localhost:8080"}


class Site:
    """The management service of a bench. ``work`` does what is waiting."""

    def __init__(self, bench: Bench, **settings: Any) -> None:
        @contextmanager
        def opened() -> Generator[Installation]:
            yield bench.at

        self.settings = Settings(
            database_url=bench.at.pipeline.engine.url.render_as_string(hide_password=False),
            config_dir=bench.at.pipeline.config_dir,
            data_dir=bench.at.data,
            **settings,
        )
        self.worker = Worker(opened, cli.TRY_AGAIN, bench.said.append)
        self.app = create_site(cli.own_copy(self.settings, self.worker))
        self.client = TestClient(self.app, base_url="http://127.0.0.1", headers=HERE)

    def work(self) -> None:
        """Until nothing waits, however slow the computer is."""
        while any(job.state == "waiting" for job in self.worker.jobs()):
            self.worker.wait(0.05)

    def details(self) -> Any:
        return self.client.get("/manage/v1/state").json()["details"]


@pytest.fixture
def site(bench: Bench) -> Site:
    return Site(bench)


def test_a_company_is_added_and_its_steps_are_shown(bench: Bench, site: Site) -> None:
    before = site.details()
    assert (before["ready"], before["companies"], before["activity"]) == (True, [], [])
    asked = site.client.post("/manage/v1/companies", json={"company": "ownr"})
    assert (asked.status_code, asked.json()["state"]) == (202, "waiting")
    twice = site.client.post("/manage/v1/companies", json={"company": "OWNR"})
    assert twice.json()["id"] == asked.json()["id"]
    site.work()
    after = site.details()
    assert after["companies"] == [{"ticker": "OWNR", "name": "Owner Devices Inc"}]
    [job] = after["activity"]
    assert (job["state"], job["ticker"], job["problem"]) == ("done", "OWNR", None)
    assert "downloading 3 years of filings from SEC" in job["steps"]
    assert bench.values("OWNR")


def test_what_goes_wrong_is_said_and_the_next_job_goes_on(bench: Bench, site: Site) -> None:
    for company in ("NOPE", "ELSE", "OWNR"):
        site.client.post("/manage/v1/companies", json={"company": company})
    site.work()
    unknown, foreign, good = site.details()["activity"]
    assert (unknown["state"], foreign["state"], good["state"]) == ("failed", "failed", "done")
    assert "SEC lists no company" in unknown["problem"]
    assert "files no 10-K or 10-Q" in foreign["problem"]
    assert bench.listed == ["OWNR"]


def test_a_removed_company_is_gone_from_the_site_but_not_from_the_records(
    bench: Bench, site: Site
) -> None:
    bench.add("OWNR")
    bench.add("OWN.B")
    values = bench.values("OWNR")
    with TestClient(create_app(site.settings)) as api:
        whole = api.get("/api/v1/comparison").json()
        assert (whole["name"], [m["ticker"] for m in whole["members"]]) == (
            "All companies",
            ["OWNR", "OWN.B"],
        )
        assert site.client.delete("/manage/v1/companies/OWNR").status_code == 202
        site.work()
        [job] = site.details()["activity"]
        assert (job["kind"], job["state"]) == ("remove", "done")
        assert [c["ticker"] for c in api.get("/api/v1/companies").json()] == ["OWN.B"]
        assert api.get("/api/v1/companies/OWNR").status_code == 404
        assert api.get("/api/v1/comparison").json() is None  # one company is no comparison
        assert bench.values("OWNR") == values  # kept, unseen

        site.client.post("/manage/v1/companies", json={"company": "OWNR"})
        bench.mock.seen.clear()
        site.work()
        assert bench.mock.seen == [TICKERS_URL]  # nothing is downloaded twice
        assert bench.values("OWNR") == values
        again = api.get("/api/v1/comparison").json()
        assert {m["ticker"] for m in again["members"]} == {"OWNR", "OWN.B"}


def test_the_last_company_can_be_removed_and_one_not_listed_cannot(bench: Bench) -> None:
    bench.add("OWNR")
    with pytest.raises(CompanyNotFoundError, match="not on the list"):
        remove_company(bench.at, "OWN.B")
    remove_company(bench.at, "ownr")
    assert bench.listed == []
    bench.add("OWN.B")
    assert bench.listed == ["OWN.B"]


def test_the_comparison_keeps_only_rules_that_apply(bench: Bench) -> None:
    bench.add("OWNR")
    written = bench.at.pipeline.config_dir / "comparison.yaml"
    assert not written.exists()
    bench.add("OWN.B")
    rules = yaml.safe_load(written.read_text())
    shipped = yaml.safe_load((REPO_DIR / "config" / "comparison.yaml").read_text())
    assert rules["table"] == shipped["table"]
    assert (rules["limits"], rules["business_lines"]) == ([], [])
    assert {t["key"] for t in rules["themes"]} == {"margin_pressure", "cash_conversion"}


def test_only_the_last_finished_jobs_are_shown(site: Site) -> None:
    for number in range(KEPT + 2):
        site.client.delete(f"/manage/v1/companies/X{number}")
    site.work()
    assert [j["company"] for j in site.details()["activity"]] == [f"X{n}" for n in range(2, 7)]


def test_others_see_nothing_and_change_nothing(bench: Bench, site: Site) -> None:
    for headers in ({"X-Site-Host": "filings.example.org"}, {"X-Site-Host": ""}):
        seen = site.client.get("/manage/v1/state", headers=headers).json()
        assert seen == {"access": "off", "details": None}
        for method, path, body in (
            ("POST", "/manage/v1/companies", {"company": "OWNR"}),
            ("DELETE", "/manage/v1/companies/OWNR", None),
            ("POST", "/manage/v1/setup", {"name": "Pat", "email": "p@x.org", "agreed": True}),
        ):
            refused = site.client.request(method, path, json=body, headers=headers)
            assert refused.status_code == 401
    # A web page whose own name was pointed at this computer.
    assert site.client.get("/manage/v1/state", headers={"Host": "evil.org"}).status_code == 400
    assert site.worker.jobs() == []


def test_online_the_owner_signs_in(bench: Bench) -> None:
    site = Site(bench, http_bind="0.0.0.0", owner_password="correct horse battery")  # noqa: S104
    there = {"X-Site-Host": "filings.example.org"}
    assert site.client.get("/manage/v1/state", headers=there).json()["access"] == "password"
    wrong = site.client.post("/manage/v1/sign-in", json={"password": "guess"}, headers=there)
    assert wrong.status_code == 401
    right = site.client.post(
        "/manage/v1/sign-in", json={"password": "correct horse battery"}, headers=there
    )
    signed = {**there, "X-Owner-Token": right.json()["token"]}
    assert site.client.get("/manage/v1/state", headers=signed).json()["access"] == "allowed"
    added = site.client.post("/manage/v1/companies", json={"company": "OWNR"}, headers=signed)
    assert added.status_code == 202


def test_the_daily_check_is_shown(bench: Bench, site: Site) -> None:
    bench.add("OWNR")
    assert site.details()["check"]["tried"] is None
    checked = site.worker.check()
    cli.record_check(bench.at.data, NOW, complete=not checked.failed)
    shown = site.details()["check"]
    assert shown["result"] == "no new filings, 1 company checked"
    assert datetime.fromisoformat(shown["next"]) == datetime(2026, 12, 22, 12, tzinfo=UTC)
    assert shown["running"] is False


@pytest.mark.parametrize("company", ["", "../x", "A B", "TOOLONGTICKER", "<b>"])
def test_only_a_ticker_or_number_is_taken(site: Site, company: str) -> None:
    asked = site.client.post("/manage/v1/companies", json={"company": company})
    assert asked.status_code == 422


def test_the_contact_is_never_shown(bench: Bench, site: Site, tmp_path: Path) -> None:
    (bench.at.data / cli.CONTACT).write_text("Pat Tester pat@tester-mail.org\n")
    seen = site.client.get("/manage/v1/state")
    assert seen.json()["details"]["contact_known"] is True
    assert "pat@" not in seen.text
    assert "Pat Tester" not in seen.text
