"""Engine and session helpers shared by the pipeline and the API (sync, psycopg 3)."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session


def create_db_engine(database_url: str) -> Engine:
    return create_engine(database_url, pool_pre_ping=True)


def session_scope(engine: Engine) -> Iterator[Session]:
    """Yield one session; FastAPI uses this as a ``yield`` dependency."""
    with Session(engine) as session:
        yield session
