"""Helpers for the Spike A runner tests: small scopes, a fixed host and injected faults.

Plain Python (no pytest), so the hard-kill test's subprocess can import it too.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2

from weekly_intel.collect.boot_clock import BootClock
from weekly_intel.collect.campaign import CampaignGuard, Exclusive
from weekly_intel.collect.sec import SecBudget, SecGateway, SecIdentity
from weekly_intel.spike_a.authorization import template
from weekly_intel.spike_a.mock_sec import MockSec, answer, synthetic_corpus
from weekly_intel.spike_a.real_sec import RealSec
from weekly_intel.spike_a.runner import Host
from weekly_intel.spike_a.scope import SPIKE_A, Scope

PLENTY = 10**12
CORPUS = synthetic_corpus()
# One company, one 10-K and one 10-Q: every document kind but an older page.
SMALL = replace(SPIKE_A, companies=(SPIKE_A.company("MSFT"),), quarters=2)
SMALL_REQUESTS = 18

Fault = httpx2.Response | BaseException | Callable[[httpx2.Request], httpx2.Response]


def host(
    free: Callable[[], int] = lambda: PLENTY, start: datetime = datetime(2026, 12, 21, tzinfo=UTC)
) -> Host:
    """A host whose clock ticks one second per reading, so journals are reproducible."""
    ticks = iter(range(10**9))
    return Host(now=lambda: start + timedelta(seconds=next(ticks)), free_bytes=lambda _: free())


def sec(
    faults: Mapping[str, list[Fault]] | None = None, documents: Mapping[str, bytes] | None = None
) -> MockSec:
    """A mock SEC. Each fault list answers, in order, the requests whose URL contains its key."""
    queues = {key: list(items) for key, items in (faults or {}).items()}

    def intercept(request: httpx2.Request) -> httpx2.Response | None:
        for key, queue in queues.items():
            if key in str(request.url) and queue:
                fault = queue.pop(0)
                if isinstance(fault, BaseException):
                    raise fault
                return fault if isinstance(fault, httpx2.Response) else fault(request)
        return None

    return MockSec(CORPUS if documents is None else documents, intercept)


def redirect(location: str, body: bytes = b"") -> httpx2.Response:
    return answer(302, body, {"Location": location})


def breaking_off(chunks: list[bytes], error: BaseException, status: int = 200) -> httpx2.Response:
    """A response whose body raises after ``chunks``."""

    class Body(httpx2.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield from chunks
            raise error

    return httpx2.Response(status, stream=Body())


def events(run_dir: Path, *names: str) -> list[dict[str, Any]]:
    lines = (run_dir / "journal.jsonl").read_text().splitlines()
    return [e for e in map(json.loads, lines) if not names or e["event"] in names]


def stored(root: Path) -> list[Path]:
    """Every file in the document store, finished or not."""
    return sorted(p for p in (root / "documents").rglob("*") if p.is_file())


def run_dir(root: Path, run_id: str = "r") -> Path:
    return root.resolve() / "runs" / run_id


def small(**changes: Any) -> Scope:
    return replace(SMALL, **changes)


# Real mode, offline: a ``RealSec`` whose only way out is a mock ------------------------------

REAL_IDENTITY = "Offline Tester offline@weekly-intel-offline.org"  # never sent anywhere


class ProcessLock:
    """A process-local stand-in for a PostgreSQL lock. It cannot be lost while the process
    lives, so it says so explicitly: the ledger refuses a lock it cannot ask."""

    def __init__(self) -> None:
        self._lock = threading.RLock()

    def __enter__(self) -> ProcessLock:
        self._lock.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self._lock.release()

    def assert_held(self) -> None:
        return None


class OfflineReal(RealSec):
    """``RealSec`` with the mock in place of the network and the database lock.

    Everything in real mode is checked as it would be: the authorization, the ledger, the
    campaign and the identity. Only ``open_sec_gateway`` is replaced, by a gateway whose
    transport is ``mock`` and whose lock is always held.
    """

    def __init__(self, mock: MockSec, ledger: Path) -> None:
        self.mock = mock

        @contextmanager
        def gateway(identity: str, guard: CampaignGuard) -> Generator[SecGateway[Any]]:
            yield SecGateway(
                SecIdentity.parse(identity),
                Held(),
                budget=SecBudget(clock=mock.clock, sleep=mock.clock.sleep),
                inner_factory=lambda **_: mock,
                guard=guard,
            )

        super().__init__("postgresql+psycopg://unused/never", ledger, gateway)

    def sleep(self, seconds: float) -> None:
        self.mock.clock.sleep(seconds)

    def wall(self, start: float) -> Callable[[], float]:
        return self.mock.wall(start)

    def boot(self, start: float) -> BootClock:
        return self.mock.boot(start)

    def ledger_exclusive(self) -> Exclusive | None:
        """A process-local stand-in for the PostgreSQL ledger lock; it counts its uses."""
        return self.exclusive

    def exclusive(self) -> AbstractContextManager[object]:
        self.exclusive_taken += 1
        return self._local

    exclusive_taken = 0
    _local = ProcessLock()
    runs_held: tuple[str, ...] = ()  # each run held, for the tests to read

    @contextmanager
    def run_exclusive(self, name: str) -> Generator[object]:
        """A stand-in for the PostgreSQL run lock: it records each run it held."""
        self.runs_held = (*self.runs_held, name)
        yield None


class Held:
    def assert_held(self) -> None: ...


AUTHORIZED_AT = datetime(2026, 12, 20, tzinfo=UTC)


def authorization(
    directory: Path, plan: dict[str, Any], name: str = "authorization.json", **changes: Any
) -> Path:
    """An authorization for ``plan``, as a person would write it, with ``changes``."""
    document = {
        **template(plan),
        "authorization_id": f"test-{name.split('.')[0]}-0001",
        "permit_real_execution": True,
        "max_requests": 600,
        "created_at": AUTHORIZED_AT.isoformat(),
        "expires_at": (AUTHORIZED_AT + timedelta(days=5)).isoformat(),
        **changes,
    }
    path = directory / name
    path.write_text(json.dumps(document, indent=2))
    path.chmod(0o600)
    return path


def snapshot_of(directory: Path) -> dict[str, bytes]:
    """Every file under ``directory``, by relative path."""
    files = (p for p in directory.rglob("*") if p.is_file())
    return {str(p.relative_to(directory)): p.read_bytes() for p in files}
