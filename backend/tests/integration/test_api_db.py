from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from weekly_intel.api.app import create_app
from weekly_intel.settings import Settings

pytestmark = pytest.mark.db


def test_ready_when_database_answers(migrated_database: str) -> None:
    settings = Settings(
        database_url=migrated_database,
        config_dir=Path("config"),
        documents_dir=Path("data/documents"),
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/v1/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}
