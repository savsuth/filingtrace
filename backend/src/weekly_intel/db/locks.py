"""PostgreSQL advisory locks: at most one running instance per pipeline stage."""

from __future__ import annotations

import hashlib
from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import Connection, text


class StageLockedError(RuntimeError):
    """Another process holds the lock for this stage."""


def lock_key(name: str) -> int:
    """Stable signed 64-bit key for ``name`` (independent of PostgreSQL's hashtext)."""
    digest = hashlib.blake2b(name.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


@contextmanager
def stage_lock(connection: Connection, name: str) -> Generator[None, None, None]:
    """Hold a session-level advisory lock for ``name`` or raise ``StageLockedError``."""
    key = lock_key(name)
    acquired = connection.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key})
    if not acquired.scalar_one():
        raise StageLockedError(f"stage {name!r} is already running")
    try:
        yield
    finally:
        connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
