"""Where the SEC ledger lives, and what a real run checks about that place before any request.

The ledger (``collect/campaign.py``) is security-critical state: campaign budgets, pauses
and which authorizations were used or revoked. Losing it, or letting two copies diverge,
could give a campaign a fresh budget. So it lives apart from evidence and temporary files:

| Kind | What | Where |
|---|---|---|
| Security-critical | The SEC ledger | ``WI_SEC_STATE_DIR``, default below |
| Evidence, written once | Run journals and documents | the run root; ``WI_DOCUMENTS_DIR`` |
| Temporary | The store's temporary files; edgartools' data | the store; ``WI_EDGAR_DATA_DIR`` |

**Default:** on macOS ``~/Library/Application Support/weekly-intel/sec``; elsewhere
``$XDG_STATE_HOME/weekly-intel/sec``, or ``~/.local/state/weekly-intel/sec``. Both are local
and not synced. ``WI_SEC_STATE_DIR`` overrides it; the container image sets ``/data/sec``.

**What a real run requires** (``check_state_dir``), before any network or database use:
an absolute path to an existing directory, owned by this user, that nobody else can write,
readable and writable (a read-only mount fails), and not under a folder that iCloud or a
file provider may sync, unless ``WI_SEC_STATE_SYNC_EXCEPTION`` names exactly that directory
after a person reviewed it. Symbolic links are resolved first: where the files really are
decides. Ledger files there must be plain files that only this user can write.

A mock run keeps its own ledger with its runs and is not checked.
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Mapping
from pathlib import Path

from weekly_intel.collect.campaign import HEAD, LOCK, LOG
from weekly_intel.collect.refusal import SecRefusalError

APP = "weekly-intel"
SYNC_EXCEPTION_ENV = "WI_SEC_STATE_SYNC_EXCEPTION"


class StateDirError(SecRefusalError):
    """The SEC state directory cannot hold a real campaign's ledger. Nothing was sent."""


def default_state_dir(env: Mapping[str, str] | None = None, platform: str = sys.platform) -> Path:
    """The local, unsynced default for ``WI_SEC_STATE_DIR``."""
    source = os.environ if env is None else env
    home = Path(source.get("HOME") or Path.home())
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP / "sec"
    xdg = source.get("XDG_STATE_HOME", "")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else home / ".local" / "state"
    return base / APP / "sec"


def synced_folders(home: Path, platform: str = sys.platform) -> tuple[Path, ...]:
    """Folders whose contents iCloud or a file provider (Dropbox, OneDrive...) may sync.

    On macOS, Desktop and Documents count even when "Desktop & Documents Folders" is off:
    whether it is on cannot be read reliably, and turning it on later would sync the ledger.
    """
    folders = [home / "Library" / "Mobile Documents", home / "Library" / "CloudStorage"]
    if platform == "darwin":
        folders += [home / "Documents", home / "Desktop"]
    return tuple(folders)


def check_state_dir(
    directory: Path,
    *,
    exception: str | None = None,
    home: Path | None = None,
    platform: str = sys.platform,
    uid: int | None = None,
) -> Path:
    """The resolved directory, if a real campaign's ledger may live there."""
    owner = os.getuid() if uid is None else uid
    resolved = check_private_dir(
        directory,
        setting="WI_SEC_STATE_DIR",
        exception=exception,
        home=home,
        platform=platform,
        uid=owner,
    )
    for name in (LOG, HEAD, LOCK):
        try:
            found = (resolved / name).lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(found.st_mode):
            raise StateDirError(f"{resolved / name} is not a plain file")
        if found.st_uid != owner or found.st_mode & 0o022:
            raise StateDirError(f"{resolved / name} must be this user's and not writable by others")
    return resolved


def check_run_root(
    directory: Path, *, home: Path | None = None, platform: str = sys.platform
) -> Path:
    """The resolved root of real runs, their journals and documents. They are evidence, so
    the root gets the ledger directory's checks, with no synced exception, and must exist."""
    setting = "the run root (--root or WI_SPIKE_A_ROOT)"
    return check_private_dir(directory, setting=setting, home=home, platform=platform)


def check_private_dir(
    directory: Path,
    *,
    setting: str,
    exception: str | None = None,
    home: Path | None = None,
    platform: str = sys.platform,
    uid: int | None = None,
) -> Path:
    """An existing, absolute, local directory that only this user can change."""
    owner = os.getuid() if uid is None else uid
    if not directory.is_absolute():
        raise StateDirError(f"{setting} must be an absolute path, not {directory}")
    try:
        resolved = directory.resolve(strict=True)
        info = resolved.stat()
    except FileNotFoundError:
        raise StateDirError(
            f"{directory} does not exist: create it (mode 700), or mount the shared one"
        ) from None
    except OSError as exc:
        raise StateDirError(f"{directory} cannot be reached: {exc.strerror}") from None
    if not stat.S_ISDIR(info.st_mode):
        raise StateDirError(f"{resolved} is not a directory")
    if info.st_uid != owner:
        raise StateDirError(f"{resolved} belongs to uid {info.st_uid}, not {owner}")
    if info.st_mode & 0o022:
        raise StateDirError(f"others can write to {resolved}: chmod 700 it")
    if not os.access(resolved, os.R_OK | os.W_OK | os.X_OK):
        raise StateDirError(f"{resolved} is not readable and writable (a read-only mount?)")
    _refuse_synced(resolved, exception, home or Path.home(), platform)
    return resolved


def check_new_state_dir(
    directory: Path,
    *,
    exception: str | None = None,
    home: Path | None = None,
    platform: str = sys.platform,
) -> None:
    """Before creating ``directory``: refused if it is relative or would be synced."""
    if not directory.is_absolute():
        raise StateDirError(f"WI_SEC_STATE_DIR must be an absolute path, not {directory}")
    resolved = directory.resolve()
    _refuse_synced(resolved, exception, home or Path.home(), platform)


def _refuse_synced(resolved: Path, exception: str | None, home: Path, platform: str) -> None:
    for folder in synced_folders(home, platform):
        for candidate in {folder, folder.resolve()}:
            if (resolved == candidate or candidate in resolved.parents) and (
                exception != str(resolved)
            ):
                raise StateDirError(
                    f"{resolved} is inside {candidate}, which may be synced. Use a local "
                    f"directory, or set {SYNC_EXCEPTION_ENV} to exactly this path after review"
                )
