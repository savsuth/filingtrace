"""The read-only API over the synthetic dataset, connected as the role it runs with."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import ASGITransport, AsyncClient

from tests.integration.helpers import API, role_engine
from weekly_intel.api.app import create_app
from weekly_intel.pipeline import Pipeline
from weekly_intel.settings import Settings

pytestmark = pytest.mark.db

WEEK = "2026-12-14"


@pytest.fixture(scope="module")
def client(computed: Pipeline) -> Iterator[TestClient]:
    computed.briefing(date(2026, 8, 10))
    computed.briefing(date.fromisoformat(WEEK))
    url = computed.engine.url.render_as_string(hide_password=False)
    app = create_app(
        Settings(database_url=url, config_dir=Path("unused"), documents_dir=Path("unused"))
    )
    app.state.engine.dispose()
    app.state.engine = role_engine(url, API)
    with TestClient(app) as client:
        yield client
    app.state.engine.dispose()


def get(client: TestClient, path: str) -> Any:
    response = client.get(f"/api/v1/{path}")
    assert response.status_code == 200, response.text
    return response.json()


def test_status_says_the_data_is_synthetic(client: TestClient) -> None:
    assert get(client, "status") == {
        "is_synthetic": True,
        "companies": 6,
        "companies_with_data": 6,
        "filings": 40,
        "latest_briefing_week": WEEK,
    }


def test_every_claim_leads_to_filings(client: TestClient) -> None:
    """The product's promise: from a sentence to the values a filing states."""
    briefing = get(client, f"briefings/{WEEK}")
    cited = {
        identity
        for section in briefing["sections"]
        for claim in section["claims"]
        for identity in claim["evidence_ids"]
    }
    assert len(cited) > 20

    for identity in sorted(cited):
        found = get(client, f"evidence/{identity}")
        assert found["id"] == identity
        if identity.startswith("M"):
            inputs = found["metric"]["inputs"]
            assert inputs
            assert found["metric"]["cited_by"]
            assert found["metric"]["limitations"]  # nothing synthetic is ever validated
            for item in inputs:
                assert len(item["facts"]) == (2 if item["source"] == "calculated" else 1)
                assert all(f["filing"]["accession_no"] for f in item["facts"])


def test_a_restated_fact_shows_the_amount_it_replaced(client: TestClient) -> None:
    report = next(
        claim
        for section in get(client, "briefings/2026-08-10")["sections"]
        for claim in section["claims"]
        if "restated revenue for" in claim["text"]
    )
    latest = next(i for i in report["evidence_ids"] if i.startswith("X"))
    found = get(client, f"evidence/{latest}")["fact"]

    assert found["segment"] is None
    assert found["fact"]["original"]["value"] != found["fact"]["value"]
    first, now = found["fact"]["original"]["filing"], found["fact"]["filing"]
    assert first["accepted_at"] < now["accepted_at"]


def test_a_hypothesis_leads_to_filings_and_briefings(client: TestClient) -> None:
    found = {h["slug"]: h for h in get(client, "hypotheses")}["dogwood-margin-widens"]

    assert (found["status"], found["confirm_after"]) == ("confirmed", 3)
    tests = [e for e in found["events"] if e["kind"] == "test"]
    assert all(e["filing_ids"] and e["reason"] for e in tests)
    assert found["cited_by"]
    assert get(client, f"evidence/{tests[0]['filing_ids'][0]}")["filing"]["ticker"] == "ZDOGW"


def test_shares_are_not_shown_as_dollars(client: TestClient) -> None:
    metrics = {s["metric"]["key"]: s for s in get(client, "companies/ZALDR/metrics")}
    latest = metrics["diluted_share_change_yoy"]["points"][-1]
    found = get(client, f"evidence/{latest['evidence_id']}")["metric"]

    assert {i["shown"].rpartition(" ")[2] for i in found["inputs"]} == {"shares"}
    assert {f["shown"].rpartition(" ")[2] for i in found["inputs"] for f in i["facts"]} == {
        "shares"
    }


def test_segments_come_from_one_report_each(client: TestClient) -> None:
    reports = get(client, "companies/ZALDR/segments")

    assert reports[0]["withheld"] is None
    for segment in reports[0]["segments"]:
        [now, _] = (get(client, f"evidence/{i}")["fact"] for i in segment["evidence"])
        assert now["segment"] == f"{segment['segment']}Member"
        assert now["fact"]["value"] == segment["revenue"]


@pytest.mark.parametrize("ticker", ["ZALDR", "ZDOGW"])
def test_every_quarterly_figure_leads_to_what_was_filed(client: TestClient, ticker: str) -> None:
    figures = {s["key"]: s for s in get(client, f"companies/{ticker}/figures")}
    assert {"revenue", "net_income", "eps_diluted", "total_assets"} <= figures.keys()
    kinds: set[str] = set()
    for series in figures.values():
        ends = [p["period_end"] for p in series["points"]]
        assert ends == sorted(set(ends))
        for point in series["points"]:
            found = get(client, f"evidence/{point['evidence_id']}")
            kinds.add(point["evidence_id"][0])
            if (calculated := found["calculation"]) is None:
                assert found["fact"]["fact"]["value"] == point["value"]
                assert found["fact"]["fact"]["shown"] == point["shown"]
                continue
            assert (calculated["name"], calculated["quarter"]) == (series["name"], point["quarter"])
            assert (calculated["value"], calculated["shown"]) == (point["value"], point["shown"])
            longer, shorter = calculated["facts"]
            assert (longer["role"], shorter["role"]) == ("minuend", "subtrahend")
            assert int(longer["value"]) - int(shorter["value"]) == int(point["value"])
    assert kinds == {"X", "C"}


def test_a_per_share_amount_is_in_dollars_and_cents(client: TestClient) -> None:
    figures = {s["key"]: s for s in get(client, "companies/ZALDR/figures")}
    [last] = figures["eps_diluted"]["points"][-1:]
    fact = get(client, f"evidence/{last['evidence_id']}")["fact"]["fact"]

    assert fact["shown"] == f"${float(last['value']):.2f}"


def test_figures_never_checked_say_so(client: TestClient) -> None:
    assert get(client, "companies/ZALDR/validation") == {"figures": []}
    assert {str(row["checks"]) for row in get(client, "coverage")} == {"{}"}


def test_exact_values_travel_as_strings(client: TestClient) -> None:
    for series in get(client, "companies/ZALDR/metrics"):
        for point in series["points"]:
            assert (point["value"] is None) == (point["state"] != "present")
            assert isinstance(point["value"], str | None)
            assert "E" not in (point["value"] or "")


def test_a_metric_without_a_value_gives_its_reason(client: TestClient) -> None:
    points = [
        point
        for series in get(client, "companies/ZELMS/metrics")
        for point in series["points"]
        if point["state"] != "present"
    ]
    assert points
    assert all(point["reason"] for point in points)


def test_peers_are_compared_in_one_calendar_quarter(client: TestClient) -> None:
    found = get(client, "peer-groups/synthetic_chips/compare?metric=gross_margin")

    assert found["calendar_quarter"] == "2026Q3"
    assert [r["ticker"] for r in found["rows"]] == ["ZALDR", "ZBRCH", "ZCEDR"]
    assert found["median"] == found["rows"][1]["point"]["value"]
    earlier = get(client, "peer-groups/synthetic_chips/compare?metric=gross_margin&quarter=2025Q3")
    assert {r["point"]["calendar_quarter"] for r in earlier["rows"]} == {"2025Q3"}


def test_a_synthetic_filing_has_no_sec_link(client: TestClient) -> None:
    filings = get(client, "companies/ZALDR")["filing_list"]

    assert len(filings) == 7
    assert {filing["url"] for filing in filings} == {None}


def test_the_markdown_is_the_stored_briefing(client: TestClient) -> None:
    response = client.get(f"/api/v1/briefings/{WEEK}.md")

    assert response.headers["content-type"].startswith("text/markdown")
    assert f"briefing-{WEEK}.md" in response.headers["content-disposition"]
    assert "SYNTHETIC DATA" in response.text


@pytest.mark.parametrize(
    "path",
    [
        "companies/NOPE",
        "companies/NOPE/metrics",
        "briefings/2020-01-06",
        "peer-groups/none/compare?metric=gross_margin",
        "peer-groups/synthetic_chips/compare?metric=none",
        "evidence/M999999",
        "evidence/F999999",
        "evidence/H999999",
        "evidence/X999999",
        "companies/NOPE/segments",
        "companies/NOPE/validation",
        "companies/NOPE/figures",
        "companies/NOPE/report",
        "companies/ZALDR/report",  # none was written
        "evidence/C999999",
    ],
)
def test_unknown_things_are_problem_details(client: TestClient, path: str) -> None:
    response = client.get(f"/api/v1/{path}")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["title"].startswith("No ")


def test_nothing_can_be_written(client: TestClient) -> None:
    paths = client.get("/api/v1/openapi.json").json()["paths"]

    assert {method for operations in paths.values() for method in operations} == {"get"}


def test_an_empty_database_answers_everywhere(migrated_database: str) -> None:
    app = create_app(
        Settings(
            database_url=migrated_database, config_dir=Path("unused"), documents_dir=Path("unused")
        )
    )
    with TestClient(app) as empty:
        assert get(empty, "status")["latest_briefing_week"] is None
        for path in ("companies", "metrics", "peer-groups", "coverage", "briefings", "hypotheses"):
            assert get(empty, path) == []


def test_the_core_companies_are_served_with_their_limits(client: TestClient) -> None:
    found = get(client, "comparison")

    assert len(found["members"]) == 6
    assert found["limitations"]
    rows = {r["key"]: r for s in found["sections"] for r in s["rows"]}
    bank = next(c for c in rows["net_margin"]["cells"] if c["ticker"] == "ZFIRB")
    assert (bank["use"], bool(bank["why"])) == ("excluded", True)
    cited = {c["evidence"] for r in rows.values() for c in r["cells"] if c["evidence"]}
    for identity in sorted(cited)[::25]:
        assert get(client, f"evidence/{identity}")


def test_an_excluded_figure_is_shown_last_and_left_out_of_the_median(client: TestClient) -> None:
    slug = get(client, "comparison")["slug"]
    assert get(client, "peer-groups")[0]["slug"] == slug

    found = get(client, f"peer-groups/{slug}/compare?metric=net_margin")

    bank = next(r for r in found["rows"] if r["ticker"] == "ZFIRB")
    assert not bank["ranked"]
    assert bank["limit"]
    known = [r for r in found["rows"] if r["point"] and r["point"]["value"]]
    assert known[-1]["ticker"] == "ZFIRB"
    assert len(found["history_quarters"]) == len(found["history"][0]["points"])
    assert found["history_quarters"][-1] == found["calendar_quarter"]


def test_the_reader_chooses_the_companies(client: TestClient) -> None:
    every = get(client, "comparison")
    first, second = [m["ticker"] for m in every["members"]][:2]
    chosen = f"company={second}&company={first.lower()}&company={second}"
    some = get(client, f"comparison?{chosen}")
    assert [m["ticker"] for m in some["members"]] == [second, first]
    assert some["developments"] == []  # a theme is about its own companies

    def row(comparison: Any, key: str) -> dict[str, Any]:
        [found] = [r for s in comparison["sections"] for r in s["rows"] if r["key"] == key]
        return {c["ticker"]: c for c in found["cells"]}

    whole, part = row(every, "revenue"), row(some, "revenue")
    assert {t: c["value"] for t, c in part.items()} == {
        t: whole[t]["value"] for t in (second, first)
    }
    measure = get(client, f"peer-groups/chosen/compare?metric=gross_margin&{chosen}")
    assert {r["ticker"] for r in measure["rows"]} == {first, second}
    assert measure["group"]["name"] == "Selected companies"
    assert client.get("/api/v1/comparison?company=NOPE").status_code == 404
    assert client.get("/api/v1/peer-groups/chosen/compare?metric=gross_margin").status_code == 404


def test_coverage_names_missing_quarters_and_unread_facts(client: TestClient) -> None:
    rows = {r["ticker"]: r for r in get(client, "coverage")}

    assert rows["ZALDR"]["quarters"] >= 8
    assert rows["ZALDR"]["first_quarter"] != rows["ZALDR"]["latest_quarter"]
    assert all(isinstance(r["missing_quarters"], list) for r in rows.values())
    assert all(r["facts"] > r["unsupported_facts"] >= 0 for r in rows.values())


def test_an_open_hypothesis_says_what_would_settle_it(client: TestClient) -> None:
    found = {h["slug"]: h for h in get(client, "hypotheses")}

    growth = found["alder-growth-persists"]
    assert growth["supporting"]
    assert "would confirm it" in growth["strengthened_by"]
    assert "would reject it" in growth["invalidated_by"]
    assert "is an estimate and has not been announced." in growth["next_observation"]
    settled = next(h for h in found.values() if h["status"] in ("confirmed", "rejected"))
    assert settled["next_observation"] is None


def test_many_pages_at_once_all_get_an_answer(client: TestClient) -> None:
    """More requests than database connections and worker threads together. They once waited for
    a connection in the threads that the requests holding one needed to finish."""

    async def together() -> list[int]:
        transport = ASGITransport(app=client.app)
        async with AsyncClient(transport=transport, base_url="http://test") as many:
            path = "/api/v1/companies/ZALDR/validation"
            answers = await asyncio.gather(*(many.get(path) for _ in range(120)))
        return [answer.status_code for answer in answers]

    assert asyncio.run(together()) == [200] * 120
