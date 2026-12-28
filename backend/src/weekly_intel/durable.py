"""Asking the operating system to make written bytes durable: the one place that does it.

- **Linux** (the containers): ``fsync`` writes a file's data and metadata to the device and
  asks the device to flush its cache.
- **macOS**: ``fsync`` only hands the data to the drive, which may keep it in its own cache
  (``man 2 fsync``). ``fcntl(F_FULLFSYNC)`` asks the drive to flush that cache too, and is
  used here for every file and directory. Measured on the development Mac: about 3 ms a
  call, against 0.02 ms for ``fsync``.
- **Failure raises** ``OSError``. Nothing falls back to a weaker call: a filesystem that
  refuses ``F_FULLFSYNC`` (some network and virtual filesystems do) is refused, and the
  caller treats the write as failed.

This is what the platforms document. No power loss was tested.
"""

from __future__ import annotations

import fcntl
import os
import sys
from pathlib import Path

FULL_SYNC: int | None = getattr(fcntl, "F_FULLFSYNC", None) if sys.platform == "darwin" else None


def sync(descriptor: int) -> None:
    """Make the open file's data and metadata durable, or raise ``OSError``."""
    if FULL_SYNC is not None:
        fcntl.fcntl(descriptor, FULL_SYNC)
    else:
        os.fsync(descriptor)


def replace_file(path: Path, data: bytes) -> None:
    """Put ``data`` at ``path``, whole or not at all: a failure leaves what was there."""
    partial = path.with_name(f".{path.name}.partial")
    try:
        with partial.open("wb") as handle:
            handle.write(data)
            handle.flush()
            sync(handle.fileno())
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


def sync_directory(directory: Path) -> None:
    """Make the directory's entries durable: a new file, a link or a rename outlives a crash."""
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        sync(descriptor)
    finally:
        os.close(descriptor)
