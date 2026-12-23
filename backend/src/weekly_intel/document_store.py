"""Content-addressed, write-once document store on the local filesystem.

Bytes live on disk under ``<root>/sha256/ab/cd/<sha256>`` (ADR 0001 6.2). Everything
*about* the bytes (filing, filename, URL, fetch time, content type) is metadata in
PostgreSQL: ``document`` holds the hash and size, and ``filing_document`` and ``retrieval``
say where the bytes came from. This module never touches the database. The caller records
the returned ``sha256`` and ``byte_size`` in ``document``.

Guarantees:
- **Atomic.** Bytes are written to a temporary file under ``<root>/tmp``, flushed, made
  durable (``durable.sync``), made read-only, and then hard-linked to their final path. A
  path named by a hash therefore only ever holds complete bytes. An interrupted write
  leaves at most a ``*.tmp`` file, which is never read as a document (``temporary_files``
  lists them).
- **Idempotent.** Storing bytes that are already present changes nothing and reports
  ``created=False``.
- **Never overwrites.** ``os.link`` fails if the final path exists, so two writers of the
  same bytes race safely: one creates, the other verifies. A damaged existing file is
  reported as ``CorruptDocumentError``, never replaced silently. Repair is an operator
  action.
- **Verified reads.** ``read`` and ``verify`` recompute the hash (and the size, when given).

The root must be one filesystem (hard links do not cross filesystems).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from weekly_intel.durable import sync, sync_directory

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class DocumentStoreError(Exception):
    """Base class for document store failures."""


class DocumentNotFoundError(DocumentStoreError):
    pass


class CorruptDocumentError(DocumentStoreError):
    """A stored file does not hash to its name (or has the wrong size)."""


class HashMismatchError(DocumentStoreError):
    """The bytes given to ``put`` do not hash to the hash the caller expected."""


@dataclass(frozen=True)
class StoredDocument:
    sha256: str
    byte_size: int
    path: Path
    created: bool


def _checked(sha256: str) -> str:
    if not _SHA256.fullmatch(sha256):
        raise ValueError(f"not a lowercase hex sha256: {sha256!r}")
    return sha256


def _fsync_directory(path: Path) -> None:
    sync_directory(path)  # F_FULLFSYNC on macOS (``durable``)


class DocumentStore:
    def __init__(self, root: Path, *, temporary_prefix: str = ".") -> None:
        """``temporary_prefix`` marks this writer's unfinished files, so it can find them."""
        self.root = root
        self._temporary_prefix = temporary_prefix

    def path_for(self, sha256: str) -> Path:
        digest = _checked(sha256)
        return self.root / "sha256" / digest[:2] / digest[2:4] / digest

    def contains(self, sha256: str) -> bool:
        """Whether a file exists for the hash. It does not verify the bytes."""
        return self.path_for(sha256).is_file()

    def put(self, data: bytes, *, expected_sha256: str | None = None) -> StoredDocument:
        """Store ``data``. Returns its hash, size, path and whether it was new."""
        digest = hashlib.sha256(data).hexdigest()
        if expected_sha256 is not None and digest != _checked(expected_sha256):
            raise HashMismatchError(f"bytes hash to {digest}, expected {expected_sha256}")
        if self.contains(digest):
            self.verify(digest, byte_size=len(data))
            return StoredDocument(digest, len(data), self.path_for(digest), created=False)
        return self.put_stream([data], expected_sha256=expected_sha256)

    def put_file(self, source: Path, *, expected_sha256: str | None = None) -> StoredDocument:
        """Store the bytes of a local file, streamed in chunks."""
        with source.open("rb") as handle:
            return self.put_stream(
                iter(lambda: handle.read(CHUNK_SIZE), b""), expected_sha256=expected_sha256
            )

    def put_stream(
        self, chunks: Iterable[bytes], *, expected_sha256: str | None = None
    ) -> StoredDocument:
        """Store bytes arriving in chunks, without holding them all in memory."""
        if expected_sha256 is not None:
            _checked(expected_sha256)
        temp_dir = self.root / "tmp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(
            dir=temp_dir, prefix=self._temporary_prefix, suffix=".tmp"
        )
        temp = Path(temp_name)
        try:
            hasher = hashlib.sha256()
            size = 0
            with os.fdopen(descriptor, "wb") as handle:
                for chunk in chunks:
                    hasher.update(chunk)
                    handle.write(chunk)
                    size += len(chunk)
                handle.flush()
                sync(handle.fileno())
            digest = hasher.hexdigest()
            if expected_sha256 is not None and digest != expected_sha256:
                raise HashMismatchError(f"bytes hash to {digest}, expected {expected_sha256}")
            final = self.path_for(digest)
            final.parent.mkdir(parents=True, exist_ok=True)
            temp.chmod(0o444)
            try:
                os.link(temp, final)
            except FileExistsError:
                self.verify(digest, byte_size=size)
                return StoredDocument(digest, size, final, created=False)
            # The new link, and any directory created on the way (sha256/ab/cd), must
            # survive a power loss once the caller records the document in PostgreSQL.
            for directory in (final.parent, *final.parents[1:3], self.root):
                _fsync_directory(directory)
            logger.info("stored document %s (%d bytes)", digest, size)
            return StoredDocument(digest, size, final, created=True)
        finally:
            temp.unlink(missing_ok=True)

    def read(self, sha256: str) -> bytes:
        """The stored bytes, verified against their hash."""
        path = self.path_for(sha256)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise DocumentNotFoundError(sha256) from None
        if hashlib.sha256(data).hexdigest() != sha256:
            logger.error("document %s is corrupt at %s", sha256, path)
            raise CorruptDocumentError(f"{path} does not hash to {sha256}")
        return data

    def verify(self, sha256: str, *, byte_size: int | None = None) -> None:
        """Raise unless the stored file hashes to ``sha256`` (and has ``byte_size``)."""
        path = self.path_for(sha256)
        hasher = hashlib.sha256()
        size = 0
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
                    hasher.update(chunk)
                    size += len(chunk)
        except FileNotFoundError:
            raise DocumentNotFoundError(sha256) from None
        if hasher.hexdigest() != sha256 or (byte_size is not None and size != byte_size):
            logger.error("document %s is corrupt at %s", sha256, path)
            raise CorruptDocumentError(
                f"{path}: {size} bytes hashing to {hasher.hexdigest()}, expected {sha256}"
                + ("" if byte_size is None else f" and {byte_size} bytes")
            )

    def temporary_files(self) -> list[Path]:
        """Leftovers of interrupted writes. They are never documents."""
        temp_dir = self.root / "tmp"
        if not temp_dir.is_dir():
            return []
        return sorted(p for p in temp_dir.iterdir() if p.is_file() and p.suffix == ".tmp")

    def remove_own_temporary_files(self) -> list[str]:
        """Delete leftovers with this writer's prefix. Only safe if no such writer is active."""
        if self._temporary_prefix == ".":
            raise DocumentStoreError("without a prefix of its own, a writer cannot tell its files")
        own = [p for p in self.temporary_files() if p.name.startswith(self._temporary_prefix)]
        for path in own:
            path.unlink()
        return [path.name for path in own]
