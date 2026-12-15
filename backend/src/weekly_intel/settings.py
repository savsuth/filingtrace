"""Runtime settings read from environment variables.

Only values the application itself needs live here. The Anthropic SDK reads
``ANTHROPIC_API_KEY`` on its own, so the key never passes through this module.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    database_url: str = Field(description="SQLAlchemy URL, postgresql+psycopg://...")
    config_dir: Path = Field(default=Path("config"), description="Holds universe.yaml etc.")
    documents_dir: Path = Field(default=Path("data/documents"), description="Document store root")
    sec_user_agent: str | None = Field(default=None, description="Declared SEC User-Agent")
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
    "sec_user_agent": "WI_SEC_USER_AGENT",
    "log_level": "WI_LOG_LEVEL",
}


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build settings from ``env`` (defaults to the process environment)."""
    source = os.environ if env is None else env
    values = {field: source[name] for field, name in _ENV.items() if source.get(name)}
    return Settings.model_validate(values)
