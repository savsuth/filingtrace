from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from weekly_intel.settings import load_settings


def test_settings_from_environment() -> None:
    settings = load_settings(
        {
            "WI_DATABASE_URL": "postgresql+psycopg://u:p@localhost/db",
            "WI_CONFIG_DIR": "/etc/wi",
            "UNRELATED": "ignored",
        }
    )

    assert settings.config_dir == Path("/etc/wi")
    assert settings.documents_dir == Path("data/documents")
    assert settings.sec_user_agent is None


def test_settings_require_psycopg_driver() -> None:
    with pytest.raises(ValidationError, match="postgresql\\+psycopg"):
        load_settings({"WI_DATABASE_URL": "postgresql://u:p@localhost/db"})


def test_settings_require_database_url() -> None:
    with pytest.raises(ValidationError, match="database_url"):
        load_settings({})


def test_edgar_data_dir_has_a_default_and_an_override() -> None:
    base = {"WI_DATABASE_URL": "postgresql+psycopg://u:p@localhost/db"}
    assert load_settings(base).edgar_data_dir == Path("data/edgar")
    assert load_settings({**base, "WI_EDGAR_DATA_DIR": "/data/edgar"}).edgar_data_dir == Path(
        "/data/edgar"
    )
