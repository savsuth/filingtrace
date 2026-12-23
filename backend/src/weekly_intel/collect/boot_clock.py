"""Elapsed time that no clock adjustment can change, and the boot it belongs to.

The SEC ledger must hold a 403 pause for 600 seconds of real time, across processes,
restarts and sleep. The wall clock cannot do that: it can be set forward, and a Docker
Desktop VM resets its own wall clock on wake. A boot clock can:

- **macOS:** ``CLOCK_MONOTONIC``, seconds since boot that keep counting during sleep, never
  set back. The boot is named by ``kern.bootsessionuuid``.
- **Linux, a container included:** ``CLOCK_BOOTTIME``, the same, named by
  ``/proc/sys/kernel/random/boot_id``. Containers share the kernel's clock and boot id, so
  every container on one Docker VM measures the same time, and a container restart changes
  neither. Restarting Docker Desktop restarts its VM: a new boot.

Verified on this project's machine on 2026-12-21 (``docs/spikes/real-execution.md``
section 5): both clocks are shared by every process of a boot. The Docker Desktop VM's boot
clock stopped while the Mac slept, so it can run behind real time, never ahead. Running
behind only makes a pause longer. Frequency corrections (NTP slews them by at most 500 parts
per million) are covered by ``RATE_MARGIN``.

The boot clock's zero is the boot, so two boots' readings cannot be compared. The ledger
records which boot each reading came from (``collect/campaign.py``). Any other platform, or
a boot id that cannot be read, raises ``BootClockError``: real traffic is then refused.
"""

from __future__ import annotations

import ctypes
import functools
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

RATE_MARGIN = 0.001  # twice the largest NTP frequency correction
LINUX_BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
_BOOT_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class BootClockError(Exception):
    """No boot clock that can be trusted."""


@dataclass(frozen=True)
class BootTime:
    boot: str  # which boot, e.g. "linux:<boot_id>"
    seconds: float  # since that boot, sleep included where the platform counts it


BootClock = Callable[[], BootTime]


def system_boot() -> BootTime:
    """This machine's boot clock now. Raises ``BootClockError`` if it cannot be trusted."""
    seconds = time.clock_gettime(_clock_id())
    return BootTime(boot_id(), seconds)


def _clock_id() -> int:
    if sys.platform == "darwin":
        return time.CLOCK_MONOTONIC
    if sys.platform == "linux":
        return time.CLOCK_BOOTTIME
    raise BootClockError(f"no trusted boot clock on {sys.platform}")


@functools.cache
def boot_id() -> str:
    """The current boot. A process cannot outlive its boot, so it is read once."""
    if sys.platform == "darwin":
        raw = _sysctl_string(b"kern.bootsessionuuid")
    elif sys.platform == "linux":
        try:
            raw = LINUX_BOOT_ID.read_text(encoding="ascii")
        except (OSError, UnicodeDecodeError) as exc:
            raise BootClockError(f"cannot read the boot id: {exc}") from None
    else:
        raise BootClockError(f"no boot id on {sys.platform}")
    return check_boot_id(sys.platform, raw)


def check_boot_id(platform: str, raw: str) -> str:
    value = raw.strip().lower()
    if not _BOOT_ID.fullmatch(value):
        raise BootClockError("the boot id is not a UUID")
    return f"{platform}:{value}"


def _sysctl_string(name: bytes) -> str:
    libc = ctypes.CDLL(None, use_errno=True)
    size = ctypes.c_size_t(64)
    buffer = ctypes.create_string_buffer(size.value)
    if libc.sysctlbyname(name, buffer, ctypes.byref(size), None, ctypes.c_size_t(0)) != 0:
        raise BootClockError(f"sysctl {name.decode()} failed (errno {ctypes.get_errno()})")
    return buffer.value.decode("ascii", errors="replace")
