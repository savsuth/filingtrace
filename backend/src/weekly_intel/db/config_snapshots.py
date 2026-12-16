"""Configuration snapshots: every config file, byte for byte (ADR 0001 revision 6, 6.1).

A snapshot is written inside a knowledge transaction, and its files only in that same
transaction. Historical analysis loads the snapshot of the run that produced it, never the
current files.
"""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from sqlalchemy import Connection, text

from weekly_intel.db.knowledge import ChangeSet
from weekly_intel.universe import Universe, load_universe


def _file_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def read_config_files(config_dir: Path) -> dict[str, str]:
    """Every file under ``config_dir``, keyed by relative POSIX path.

    Hidden files (for example ``.DS_Store``) are not configuration and are skipped.
    Files must be UTF-8; bytes are decoded without newline translation.
    """
    files: dict[str, str] = {}
    for path in sorted(p for p in config_dir.rglob("*") if p.is_file()):
        relative = path.relative_to(config_dir)
        if any(part.startswith(".") for part in relative.parts):
            continue
        files[relative.as_posix()] = path.read_bytes().decode("utf-8")
    return files


def snapshot_sha256(files: Mapping[str, str]) -> str:
    """Hash over the sorted (path, file sha256) pairs (ADR service check S4)."""
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(f"{path}\0{_file_sha256(files[path])}\n".encode())
    return digest.hexdigest()


def find_snapshot(connection: Connection, sha: str) -> int | None:
    found = connection.execute(
        text("SELECT id FROM config_snapshot WHERE sha256 = :sha"), {"sha": sha}
    ).scalar_one_or_none()
    return None if found is None else int(found)


def insert_snapshot(
    connection: Connection, change_set_id: int, files: Mapping[str, str], loader_version: str
) -> int:
    """Insert the snapshot in ``change_set_id`` unless another transaction already has.

    ``ON CONFLICT (sha256) DO NOTHING`` waits for a concurrent uncommitted insert of the
    same hash and then does nothing; the id is read back by hash. Only the transaction that
    inserted the snapshot writes its files (ADR 0001, 6.1).
    """
    sha = snapshot_sha256(files)
    inserted = connection.execute(
        text(
            "INSERT INTO config_snapshot (sha256, loader_version, created_change_set_id) "
            "VALUES (:sha, :loader, :cs) ON CONFLICT (sha256) DO NOTHING RETURNING id"
        ),
        {"sha": sha, "loader": loader_version, "cs": change_set_id},
    ).scalar_one_or_none()
    if inserted is None:
        existing = find_snapshot(connection, sha)
        if existing is None:  # the conflicting row is committed by the time we read
            raise LookupError(f"config snapshot {sha} conflicted but cannot be read")
        return existing
    for path in sorted(files):
        connection.execute(
            text(
                "INSERT INTO config_snapshot_file (snapshot_id, path, sha256, content) "
                "VALUES (:s, :path, :sha, :content)"
            ),
            {"s": inserted, "path": path, "sha": _file_sha256(files[path]), "content": files[path]},
        )
    return int(inserted)


def capture_snapshot(change_set: ChangeSet, files: Mapping[str, str], loader_version: str) -> int:
    """Return the snapshot for ``files``, inserting it only if its hash is new."""
    existing = find_snapshot(change_set.connection, snapshot_sha256(files))
    if existing is not None:
        return existing
    return insert_snapshot(change_set.connection, change_set.id, files, loader_version)


def snapshot_files(connection: Connection, snapshot_id: int) -> dict[str, str]:
    rows = connection.execute(
        text("SELECT path, content FROM config_snapshot_file WHERE snapshot_id = :s ORDER BY path"),
        {"s": snapshot_id},
    ).all()
    files = dict(rows)
    if not files:
        raise LookupError(f"config snapshot {snapshot_id} does not exist or has no files")
    return files


def export_snapshot(connection: Connection, snapshot_id: int, out_dir: Path) -> None:
    """Write the snapshot's files back exactly (``wi config export``)."""
    for path, content in snapshot_files(connection, snapshot_id).items():
        relative = PurePosixPath(path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"unsafe path in snapshot {snapshot_id}: {path!r}")
        target = out_dir.joinpath(*relative.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))


def load_universe_from_snapshot(connection: Connection, snapshot_id: int) -> Universe:
    """The same validated objects ``load_universe`` builds from the directory."""
    with tempfile.TemporaryDirectory(prefix="wi-config-") as directory:
        export_snapshot(connection, snapshot_id, Path(directory))
        return load_universe(Path(directory))
