"""Alembic environment: online migrations only, against PostgreSQL via psycopg 3."""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy import Connection, create_engine

from weekly_intel.db.models import Base

config = context.config


def _database_url() -> str:
    url = config.attributes.get("database_url") or os.environ.get("WI_DATABASE_URL")
    if not url:
        raise RuntimeError("Set WI_DATABASE_URL to run migrations")
    return str(url)


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    existing = config.attributes.get("connection")
    if isinstance(existing, Connection):
        _run(existing)
        return
    engine = create_engine(_database_url())
    try:
        with engine.connect() as connection:
            _run(connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline (SQL script) migrations are not supported")
run_migrations_online()
