"""The read-only API over the synthetic dataset, connected as the role it runs with."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.integration.helpers import API, role_engine
from weekly_intel.api.app import create_app
from weekly_intel.pipeline import Pipeline
from weekly_intel.settings import Settings

pytestmark = pytest.mark.db

WEEK = "2026-12-14"


@pytest.fixture(scope="module")
def client(computed: Pipeline) -> Iterator[TestClient]:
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
            for item in inputs:
                assert len(item["facts"]) == (2 if item["source"] == "calculated" else 1)
                assert all(f["filing"]["accession_no"] for f in item["facts"])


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
