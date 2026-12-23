"""The real backend: SEC itself, behind the gateway. Refused unless everything allows it.

``RealSec`` is a separate object from ``MockSec`` so that nothing built for an offline run
can reach the network, and nothing real can fall back to the mock. Its session opens the
gateway with ``open_sec_gateway``, which builds the network transport only when the SEC
ledger records a valid authorization for the run, and only after the PostgreSQL lock is held.

Its ledger is the installation's, in ``WI_SEC_STATE_DIR``, checked by ``check_state_dir``
before it is opened. Every ledger operation is also held under the PostgreSQL advisory lock
``sec_ledger``: ``flock`` does not reach from the Mac into a Docker Desktop container, and
both can mount the same directory. Time comes from the system boot clock (``boot_clock``).

Tests replace ``open_gateway`` with a mock transport. Nothing in this module chooses real
mode: a caller must build ``RealSec`` and pass an authorization (``runner``).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine

from weekly_intel.collect.boot_clock import BootClock, system_boot
from weekly_intel.collect.campaign import LOCK_WAIT, CampaignGuard, Exclusive, Wall
from weekly_intel.collect.sec import (
    SecGateway,
    SecIdentity,
    SecLock,
    SecLockBusyError,
    open_sec_gateway,
)
from weekly_intel.collect.sec_state import check_state_dir
from weekly_intel.spike_a.journal import RunLockedError, RunLockUnavailableError

CONNECT_TIMEOUT = 10  # seconds, for the database connection that holds the SEC lock
SOURCE = "https://www.sec.gov and https://data.sec.gov"
LEDGER_LOCK_NAME = "sec_ledger"  # apart from the sending lock, "sec_budget"
RUN_LOCK_PREFIX = "spike_a_run:"

OpenGateway = Callable[[str, CampaignGuard], AbstractContextManager[SecGateway[Any]]]


class RealSec:
    mode = "real"
    fingerprint = SOURCE

    def __init__(
        self,
        database_url: str,
        ledger_directory: Path,
        open_gateway: OpenGateway | None = None,
        *,
        sync_exception: str | None = None,
    ) -> None:
        self._database_url = database_url
        self._ledger_directory = ledger_directory
        self._open_gateway = open_gateway or self._network
        self._sync_exception = sync_exception
        self._engine: Engine | None = None

    @property
    def configured_directory(self) -> Path:
        return self._ledger_directory

    def ledger_directory(self, root: Path) -> Path:
        """The one SEC ledger of this installation, wherever the run's files are, if its
        directory may hold it (``check_state_dir``)."""
        return check_state_dir(self._ledger_directory, exception=self._sync_exception)

    def boot(self, start: float) -> BootClock:
        return system_boot

    def ledger_exclusive(self) -> Exclusive | None:
        """The PostgreSQL lock every machine sharing the ledger takes around each change."""
        engine = self._lock_engine()
        return lambda: SecLock(engine, name=LEDGER_LOCK_NAME, wait_seconds=LOCK_WAIT)

    @contextmanager
    def run_exclusive(self, name: str) -> Generator[object]:
        """The run held for its whole session in PostgreSQL too, against the other side of a
        shared run root: never waited for, like the run's ``flock``."""
        lock = SecLock(self._lock_engine(), name=f"{RUN_LOCK_PREFIX}{name}", wait_seconds=0)
        try:
            lock.acquire()
        except SecLockBusyError:
            raise RunLockedError(f"{name} is in use, on this machine or another") from None
        except Exception as exc:  # the message may name the database: give the kind only
            raise RunLockUnavailableError(
                f"the run lock is unavailable: {type(exc).__name__}"
            ) from None
        try:
            yield lock
        finally:
            lock.release()

    def _lock_engine(self) -> Engine:
        if self._engine is None:
            self._engine = create_engine(
                self._database_url,
                pool_pre_ping=True,
                connect_args={"connect_timeout": CONNECT_TIMEOUT},
            )
        return self._engine

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def wall(self, start: float) -> Wall:
        return time.time

    def session(
        self, identity: str, guard: CampaignGuard
    ) -> AbstractContextManager[SecGateway[Any]]:
        return self._open_gateway(identity, guard)

    @contextmanager
    def _network(self, identity: str, guard: CampaignGuard) -> Generator[SecGateway[Any]]:
        engine = create_engine(
            self._database_url,
            pool_pre_ping=True,
            connect_args={"connect_timeout": CONNECT_TIMEOUT},
        )
        try:
            with open_sec_gateway(engine, SecIdentity.parse(identity), guard=guard) as gateway:
                yield gateway
        finally:
            engine.dispose()
