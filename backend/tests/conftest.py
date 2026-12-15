"""Shared fixtures. Database tests use a real PostgreSQL server, never SQLite.

Set WI_TEST_ADMIN_DATABASE_URL to a superuser URL, for example
postgresql+psycopg://weekly_intel:<password>@127.0.0.1:55432/postgres
Each test that needs a database gets its own freshly created one.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, make_url, text

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent
ADMIN_URL_ENV = "WI_TEST_ADMIN_DATABASE_URL"


@pytest.fixture(scope="session")
def admin_url() -> str:
    url = os.environ.get(ADMIN_URL_ENV)
    if not url:
        pytest.fail(
            f"{ADMIN_URL_ENV} is not set. Start PostgreSQL with "
            "`docker compose --env-file .env -f deploy/compose.yaml -f deploy/compose.dev.yaml "
            "up -d db`, or deselect database tests with `-m 'not db'`."
        )
    return url


@pytest.fixture
def empty_database(admin_url: str) -> Iterator[str]:
    """A new, empty database; dropped after the test."""
    name = f"wi_test_{uuid.uuid4().hex[:12]}"
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def alembic_config(database_url: str) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.attributes["database_url"] = database_url
    return config


@pytest.fixture
def migrated_database(empty_database: str) -> str:
    command.upgrade(alembic_config(empty_database), "head")
    return empty_database


@pytest.fixture
def engine(migrated_database: str) -> Iterator[Engine]:
    db_engine = create_engine(migrated_database)
    try:
        yield db_engine
    finally:
        db_engine.dispose()
