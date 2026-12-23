"""Runtime settings read from environment variables.

Only values the application itself needs live here. The Anthropic SDK reads
``ANTHROPIC_API_KEY`` on its own, so the key never passes through this module.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from weekly_intel.collect.sec_state import SYNC_EXCEPTION_ENV, default_state_dir


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    database_url: str = Field(description="SQLAlchemy URL, postgresql+psycopg://...")
    config_dir: Path = Field(default=Path("config"), description="Holds universe.yaml etc.")
    documents_dir: Path = Field(default=Path("data/documents"), description="Document store root")
    taxonomies_dir: Path = Field(
        default=Path("data/taxonomies"),
        description="Standard taxonomies a person supplied (extract/taxonomy_library.py)",
    )
    sec_user_agent: str | None = Field(
        default=None, repr=False, description="Declared SEC User-Agent, never logged"
    )
    edgar_data_dir: Path = Field(
        default=Path("data/edgar"), description="EDGAR_LOCAL_DATA_DIR for edgartools"
    )
    sec_state_dir: Path = Field(
        default_factory=default_state_dir,
        description="The SEC ledger: campaign budgets and pauses. Local, never synced",
    )
    sec_state_sync_exception: str | None = Field(
        default=None, description="A synced state directory a person reviewed and accepted"
    )
    log_level: str = "INFO"

    @field_validator("database_url")
    @classmethod
    def _postgres_psycopg_only(cls, value: str) -> str:
        if not value.startswith("postgresql+psycopg://"):
            raise ValueError("database_url must use the postgresql+psycopg:// driver")
        return value


_ENV = {
    "database_url": "WI_DATABASE_URL",
    "config_dir": "WI_CONFIG_DIR",
    "documents_dir": "WI_DOCUMENTS_DIR",
    "taxonomies_dir": "WI_TAXONOMIES_DIR",
    "sec_user_agent": "WI_SEC_USER_AGENT",
    "edgar_data_dir": "WI_EDGAR_DATA_DIR",
    "sec_state_dir": "WI_SEC_STATE_DIR",
    "sec_state_sync_exception": SYNC_EXCEPTION_ENV,
    "log_level": "WI_LOG_LEVEL",
}


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build settings from ``env`` (defaults to the process environment)."""
    source = os.environ if env is None else env
    values: dict[str, object] = {
        field: source[name] for field, name in _ENV.items() if source.get(name)
    }
    values.setdefault("sec_state_dir", default_state_dir(source))
    return Settings.model_validate(values)
