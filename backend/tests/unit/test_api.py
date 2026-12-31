from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from tests.conftest import REPO_DIR
from weekly_intel import __version__
from weekly_intel.api.app import create_app, openapi_document
from weekly_intel.onboard.site import create_site
from weekly_intel.settings import Settings

UNREACHABLE = Settings(
    database_url="postgresql+psycopg://nobody:none@127.0.0.1:9/none?connect_timeout=1",
    config_dir=Path("config"),
    documents_dir=Path("data/documents"),
)


def test_health_is_live_without_a_database() -> None:
    with TestClient(create_app(UNREACHABLE)) as client:
        response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_ready_reports_problem_details_when_database_is_down() -> None:
    with TestClient(create_app(UNREACHABLE)) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["title"] == "Database unavailable"


def test_committed_openapi_contract_matches_the_code() -> None:
    committed = json.loads((REPO_DIR / "contracts" / "openapi.json").read_text())

    assert committed == openapi_document(), (
        "contracts/openapi.json is stale: run `uv run wi openapi --out ../contracts/openapi.json`"
    )


def test_the_management_contract_matches_the_code() -> None:
    committed = json.loads((REPO_DIR / "contracts" / "manage.json").read_text())

    assert committed == create_site(None).openapi(), (
        "contracts/manage.json is stale: "
        "run `uv run wi openapi --manage --out ../contracts/manage.json`"
    )
