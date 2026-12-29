"""The database engine shared by the pipeline and the API (sync, psycopg 3)."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine

MAX_CONNECTIONS = 15
"""Open at once, from one process."""


def create_db_engine(database_url: str) -> Engine:
    kept = 5
    return create_engine(
        database_url, pool_pre_ping=True, pool_size=kept, max_overflow=MAX_CONNECTIONS - kept
    )
