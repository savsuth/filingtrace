"""Hardening of the SEC ledger: real time for pauses, where the ledger lives, which ledger.

Offline. The wall clock and the boot clock are separate fakes, so a test can move one
without the other: a wall clock set forward, a reboot, a Mac asleep, a Docker VM asleep.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import textwrap
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import BACKEND_DIR
from tests.spike_a_helpers import (
    REAL_IDENTITY,
    OfflineReal,
    ProcessLock,
    authorization,
    host,
    sec,
    snapshot_of,
)
from weekly_intel.chained_log import APPEND, make_event, write_head, write_synced
from weekly_intel.collect import boot_clock
from weekly_intel.collect.boot_clock import (
    RATE_MARGIN,
    BootClockError,
    BootTime,
    check_boot_id,
    system_boot,
)
from weekly_intel.collect.campaign import (
    CROSS_CLOCK_MARGIN,
    MAX_PAUSE,
    MIN_INTERVAL,
    LedgerMissingError,
    LedgerRefusalError,
    Reservation,
    SecLedger,
)
from weekly_intel.collect.sec import SecLockNotHeldError
from weekly_intel.collect.sec_state import (
    StateDirError,
    check_state_dir,
    default_state_dir,
)
from weekly_intel.spike_a.authorization import AuthorizationError
from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF
from weekly_intel.spike_a.real_sec import LEDGER_LOCK_NAME, RealSec
from weekly_intel.spike_a.runner import RunRefusedError, describe_primary, start_run
from weekly_intel.spike_a.scope import SPIKE_A

pytestmark = pytest.mark.usefixtures("no_network")

START = 1_800_000_000.0
HELD = MAX_PAUSE * (1 + RATE_MARGIN)  # a 600 s pause, measured on a boot clock
CAMPAIGN = "test-campaign"
NVIDIA = replace(SPIKE_A, companies=(SPIKE_A.company("NVDA"),))


class Clocks:
    """A wall clock and a boot clock that the tests move apart."""

    def __init__(self, boot: str = "darwin:boot-a", seconds: float = 5000.0) -> None:
        self.now = START
        self.boot_id = boot
        self.seconds = seconds
        self.broken = False

    def wall(self) -> float:
        return self.now

    def boot(self) -> BootTime:
        if self.broken:
            raise BootClockError("test: no boot clock")
        return BootTime(self.boot_id, self.seconds)

    def elapse(self, seconds: float) -> None:
        """Real time passes, and both clocks see it."""
        self.now += seconds
        self.seconds += seconds

    def reboot(self, boot: str, after: float = 30.0) -> None:
        self.boot_id, self.seconds = boot, 20.0
        self.now += after


def open_ledger(directory: Path, clocks: Clocks) -> SecLedger:
    return SecLedger(directory, clocks.wall, clocks.boot)


def new_ledger(directory: Path, clocks: Clocks) -> SecLedger:
    found = SecLedger.create(directory, ledger_id="test-ledger", wall=clocks.wall, boot=clocks.boot)
    found.join(
        campaign=CAMPAIGN,
        run="primary",
        role="primary",
        mode="mock",
        anchor="a" * 64,
        plan_hash="b" * 64,
        grant=None,
        limit=600,
    )
    return found


def reserve(found: SecLedger, holder: str = "me") -> Reservation | float:
    return found.reserve(
        campaign=CAMPAIGN, run="primary", holder=holder, source="t", host="h", path="/"
    )


def take(found: SecLedger, clocks: Clocks) -> Reservation:
    """Reserve, waiting as long as the ledger says, but never forever: a ledger that keeps
    asking to wait fails the test instead of hanging it."""
    for _ in range(100):
        if isinstance(got := reserve(found), Reservation):
            return got
        clocks.elapse(got)
    raise AssertionError("the ledger never allowed an attempt")


def refused_403(found: SecLedger, clocks: Clocks) -> None:
    found.answered(take(found, clocks), status=403, pause=MAX_PAUSE)


def events(directory: Path) -> list[dict[str, Any]]:
    lines = (directory / "ledger.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines]


# The invariant: a 403 pause lasts 600 s of real time, whatever the wall clock does ---------


def test_a_wall_clock_set_forward_does_not_end_a_pause(tmp_path: Path) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    refused_403(found, clocks)
    clocks.now += 86_400  # set forward a day; no real time passed
    assert reserve(found) == pytest.approx(HELD)
    clocks.elapse(HELD - 1)
    assert reserve(found) == pytest.approx(1)
    clocks.elapse(1)
    assert isinstance(reserve(found), Reservation)


def test_a_wall_clock_set_back_refuses_and_never_shortens(tmp_path: Path) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    refused_403(found, clocks)
    clocks.now -= 0.5  # within the tolerance: the pause still holds, a little longer
    assert reserve(found) == pytest.approx(HELD)
    clocks.now -= 120
    with pytest.raises(LedgerRefusalError, match="clock_inconsistent"):
        reserve(found)


def test_a_process_restart_without_reboot_keeps_the_remaining_pause(tmp_path: Path) -> None:
    clocks = Clocks()
    refused_403(new_ledger(tmp_path, clocks), clocks)
    clocks.elapse(200)
    clocks.now += 5000  # and the wall clock jumped
    assert reserve(open_ledger(tmp_path, clocks)) == pytest.approx(HELD - 200)


def test_a_reboot_restarts_the_whole_pause(tmp_path: Path) -> None:
    clocks = Clocks()
    refused_403(new_ledger(tmp_path, clocks), clocks)
    clocks.reboot("darwin:boot-b", after=10_000)  # the wall says it is long over
    found = open_ledger(tmp_path, clocks)
    assert reserve(found) == pytest.approx(HELD)
    restarted = [e for e in events(tmp_path) if e["event"] == "pause_restarted"]
    assert [e["data"]["clock"]["boot"] for e in restarted] == ["darwin:boot-b"]
    assert reserve(found) == pytest.approx(HELD)  # recorded once, not restarted again
    clocks.elapse(HELD - 1)
    assert reserve(open_ledger(tmp_path, clocks)) == pytest.approx(1)
    clocks.elapse(1)
    assert isinstance(reserve(found), Reservation)


def test_a_pause_its_own_boot_saw_end_needs_no_restart(tmp_path: Path) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    refused_403(found, clocks)
    found.answered(take(found, clocks), status=200)  # sent after the pause, on that boot
    clocks.reboot("darwin:boot-b")
    reopened = open_ledger(tmp_path, clocks)
    got = reserve(reopened)
    assert isinstance(got, Reservation)
    assert "pause_restarted" not in [e["event"] for e in events(tmp_path)]


def test_sleep_counted_by_the_boot_clock_ends_a_pause(tmp_path: Path) -> None:
    """macOS counts sleep in CLOCK_MONOTONIC: a Mac asleep 700 s has waited 700 s."""
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    refused_403(found, clocks)
    clocks.elapse(HELD)
    assert isinstance(reserve(found), Reservation)


def test_a_vm_whose_boot_clock_stopped_in_sleep_waits_longer_never_less(tmp_path: Path) -> None:
    """The Docker Desktop VM's clock stopped while the Mac slept (measured): only longer."""
    clocks = Clocks(boot="linux:vm-boot")
    found = new_ledger(tmp_path, clocks)
    refused_403(found, clocks)
    clocks.now += 700  # the Mac slept; the VM's wall clock is reset on wake
    assert reserve(found) == pytest.approx(HELD)


def test_a_pause_crosses_a_container_restart_on_the_same_vm(tmp_path: Path) -> None:
    clocks = Clocks(boot="linux:vm-boot")
    refused_403(new_ledger(tmp_path, clocks), clocks)
    clocks.elapse(100)  # the container is recreated; the VM and its boot id stay
    assert reserve(open_ledger(tmp_path, clocks)) == pytest.approx(HELD - 100)
    clocks.reboot("linux:vm-boot-2")  # Docker Desktop restarted: a new VM boot
    assert reserve(open_ledger(tmp_path, clocks)) == pytest.approx(HELD)


def test_a_second_403_restarts_the_pause_on_the_boot_clock(tmp_path: Path) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    first, second = take(found, clocks), take(found, clocks)
    found.answered(first, status=403, pause=MAX_PAUSE)
    clocks.elapse(300)
    clocks.now += 1000  # a wall jump between them changes nothing
    found.answered(second, status=403, pause=MAX_PAUSE)
    assert reserve(found) == pytest.approx(HELD)


def test_an_unanswered_attempt_from_before_a_reboot_pauses_in_full(tmp_path: Path) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    assert isinstance(reserve(found, holder="died"), Reservation)
    clocks.reboot("darwin:boot-b", after=5000)
    assert reserve(open_ledger(tmp_path, clocks)) == pytest.approx(HELD)


def test_host_and_container_cannot_compare_clocks_so_each_waits_in_full(tmp_path: Path) -> None:
    mac, vm = Clocks(boot="darwin:host"), Clocks(boot="linux:vm", seconds=90.0)
    refused_403(new_ledger(tmp_path, mac), mac)
    vm.now = mac.now + 300  # whatever the wall clocks say
    assert reserve(open_ledger(tmp_path, vm)) == pytest.approx(HELD)
    vm.elapse(HELD)
    mac.now = vm.now
    assert isinstance(reserve(open_ledger(tmp_path, vm)), Reservation)


CHILD = textwrap.dedent(
    """
    import sys
    sys.path.insert(0, {src!r})
    from pathlib import Path
    from weekly_intel.collect.boot_clock import BootTime
    from weekly_intel.collect.campaign import SecLedger
    ledger = SecLedger(Path({path!r}), lambda: {wall!r}, lambda: BootTime({boot!r}, {seconds!r}))
    r = ledger.reserve(campaign="test-campaign", run="primary", holder="child", source="c",
                       host="h", path="/")
    ledger.answered(r, status=403, pause=600.0)
    """
)


def test_a_403_in_another_process_holds_this_one_on_the_boot_clock(tmp_path: Path) -> None:
    clocks = Clocks()
    new_ledger(tmp_path, clocks)
    clocks.elapse(10)
    script = CHILD.format(
        src=str(BACKEND_DIR / "src"),
        path=str(tmp_path),
        wall=clocks.now,
        boot=clocks.boot_id,
        seconds=clocks.seconds,
    )
    subprocess.run([sys.executable, "-I", "-c", script], check=True, timeout=60)  # noqa: S603
    clocks.elapse(100)
    clocks.now += 10_000
    assert reserve(open_ledger(tmp_path, clocks)) == pytest.approx(HELD - 100)


# Missing, unreadable or corrupt clock data --------------------------------------------------


def test_no_boot_clock_refuses_before_recording_anything(tmp_path: Path) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    before = (tmp_path / "ledger.jsonl").read_bytes()
    clocks.broken = True
    with pytest.raises(LedgerRefusalError, match="clock_untrusted"):
        reserve(found)
    assert (tmp_path / "ledger.jsonl").read_bytes() == before


def test_an_answer_without_a_boot_clock_is_kept_and_its_pause_restarted(tmp_path: Path) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    reservation = take(found, clocks)
    clocks.broken = True
    found.answered(reservation, status=403, pause=MAX_PAUSE)  # the answer is not lost
    assert events(tmp_path)[-1]["data"]["clock"] is None
    clocks.broken = False
    clocks.elapse(HELD)  # this boot cannot tell when the pause began
    assert reserve(found) == pytest.approx(HELD)
    assert events(tmp_path)[-1]["event"] == "pause_restarted"


def test_a_boot_clock_behind_this_boots_record_refuses(tmp_path: Path) -> None:
    """The same boot id with an earlier reading: a reused id, or a clock that went back."""
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    found.answered(take(found, clocks), status=200)
    clocks.seconds -= 60
    with pytest.raises(LedgerRefusalError, match="clock_untrusted"):
        reserve(found)


def forge(directory: Path, name: str, data: dict[str, Any]) -> None:
    """Append a well-chained event that the program would never write."""
    last = events(directory)[-1]
    event = make_event(last["seq"] + 1, last["at"], name, data, last["hash"])
    write_synced(directory / "ledger.jsonl", event.line(), APPEND)
    write_head(directory / "ledger.head.json", event)


@pytest.mark.parametrize(
    "clock",
    [
        {"boot": 5, "seconds": 1.0},
        {"boot": "", "seconds": 1.0},
        {"boot": "x", "seconds": "1"},
        {"boot": "x", "seconds": -1.0},
        {"boot": "x", "seconds": True},
        {"boot": "x", "seconds": float("nan")},
        {"boot": "x", "seconds": float("inf")},
        {"seconds": 1.0},
        "darwin:boot-a",
    ],
)
def test_corrupt_clock_data_refuses_and_never_starts_afresh(tmp_path: Path, clock: Any) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    attempt = take(found, clocks)
    forge(tmp_path, "answered", {"attempt": attempt.seq, "status": 200, "error": None,
                                 "pause_until": None, "clock": clock})  # fmt: skip
    with pytest.raises(LedgerRefusalError, match="ledger_corrupt"):
        open_ledger(tmp_path, clocks)
    with pytest.raises(LedgerRefusalError, match="ledger_exists"):
        SecLedger.create(tmp_path)


def test_a_recorded_boot_clock_going_back_is_corrupt(tmp_path: Path) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    attempt = take(found, clocks)
    back = {"boot": clocks.boot_id, "seconds": clocks.seconds - 30}
    forge(tmp_path, "answered", {"attempt": attempt.seq, "status": 200, "error": None,
                                 "pause_until": None, "clock": back})  # fmt: skip
    with pytest.raises(LedgerRefusalError, match="ledger_corrupt"):
        open_ledger(tmp_path, clocks)


def test_a_restart_needs_a_clock_and_the_full_pause(tmp_path: Path) -> None:
    clocks = Clocks()
    new_ledger(tmp_path, clocks)
    forge(tmp_path, "pause_restarted", {"clock": {"boot": "x", "seconds": 1.0},
                                        "pause_seconds": 1.0})  # fmt: skip
    with pytest.raises(LedgerRefusalError, match="ledger_corrupt"):
        open_ledger(tmp_path, clocks)


def test_a_legacy_answer_without_clock_data_is_restarted_in_full(tmp_path: Path) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    attempt = take(found, clocks)
    data = {"attempt": attempt.seq, "status": 403, "error": None,
            "pause_until": clocks.now + 10}  # fmt: skip
    forge(tmp_path, "answered", data)
    clocks.elapse(60)
    assert reserve(open_ledger(tmp_path, clocks)) == pytest.approx(HELD)


def test_spacing_holds_on_the_boot_clock_when_the_wall_jumps(tmp_path: Path) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    found.answered(take(found, clocks), status=200)
    clocks.now += 10  # the wall jumped; no real time passed
    assert reserve(found) == pytest.approx(MIN_INTERVAL)


# The system boot clock ----------------------------------------------------------------------


def test_the_system_boot_clock_is_shared_by_processes_of_one_boot() -> None:
    code = "from weekly_intel.collect.boot_clock import system_boot as s; t = s(); "
    code += "print(t.boot, t.seconds)"
    done = subprocess.run(  # noqa: S603 - this interpreter
        [
            sys.executable,
            "-I",
            "-c",
            f"import sys; sys.path.insert(0, {str(BACKEND_DIR / 'src')!r}); {code}",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    boot, seconds = done.stdout.split()
    here = system_boot()
    assert here.boot == boot
    assert here.boot.startswith(f"{sys.platform}:")
    assert 0 < float(seconds) <= here.seconds


def test_a_boot_id_must_be_a_uuid() -> None:
    assert check_boot_id("linux", "C4570D16-2C19-4AC5-B717-562E8983F3A3\n") == (
        "linux:c4570d16-2c19-4ac5-b717-562e8983f3a3"
    )
    for raw in ("", "unknown", "c4570d16-2c19-4ac5-b717", "../../etc"):
        with pytest.raises(BootClockError):
            check_boot_id("linux", raw)


def test_no_boot_clock_on_another_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    boot_clock.boot_id.cache_clear()
    monkeypatch.setattr(boot_clock.sys, "platform", "win32")
    try:
        with pytest.raises(BootClockError):
            system_boot()
        with pytest.raises(BootClockError):
            boot_clock.boot_id()
    finally:
        boot_clock.boot_id.cache_clear()


def test_an_unreadable_linux_boot_id_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    boot_clock.boot_id.cache_clear()
    monkeypatch.setattr(boot_clock.sys, "platform", "linux")
    monkeypatch.setattr(boot_clock, "LINUX_BOOT_ID", tmp_path / "missing")
    try:
        with pytest.raises(BootClockError, match="cannot read"):
            boot_clock.boot_id()
    finally:
        boot_clock.boot_id.cache_clear()


# Where the ledger lives ---------------------------------------------------------------------


def test_the_default_is_local_and_unsynced() -> None:
    mac = default_state_dir({"HOME": "/Users/someone"}, "darwin")
    assert mac == Path("/Users/someone/Library/Application Support/weekly-intel/sec")
    linux = default_state_dir({"HOME": "/home/someone"}, "linux")
    assert linux == Path("/home/someone/.local/state/weekly-intel/sec")
    xdg = default_state_dir({"HOME": "/home/s", "XDG_STATE_HOME": "/var/state"}, "linux")
    assert xdg == Path("/var/state/weekly-intel/sec")
    relative = default_state_dir({"HOME": "/home/s", "XDG_STATE_HOME": "state"}, "linux")
    assert relative == Path("/home/s/.local/state/weekly-intel/sec")  # ignored, as XDG says


def local(tmp_path: Path, name: str = "state") -> Path:
    directory = tmp_path / name
    directory.mkdir(mode=0o700)
    return directory


def check(directory: Path, home: Path, **options: Any) -> Path:
    return check_state_dir(directory, home=home, platform="darwin", **options)


def test_a_good_directory_passes(tmp_path: Path) -> None:
    directory = local(tmp_path)
    assert check(directory, tmp_path / "home") == directory.resolve()


@pytest.mark.parametrize(
    ("make", "why"),
    [("relative", "absolute"), ("missing", "does not exist"), ("file", "not a directory")],
)
def test_a_bad_path_is_refused(tmp_path: Path, make: str, why: str) -> None:
    directory = local(tmp_path)
    (directory / "file").write_text("x")
    path = Path("relative/sec") if make == "relative" else directory / make
    with pytest.raises(StateDirError, match=why):
        check(path, tmp_path / "home")


def test_permissions_are_checked(tmp_path: Path) -> None:
    directory = local(tmp_path)
    with pytest.raises(StateDirError, match="belongs to uid"):
        check(directory, tmp_path / "home", uid=os.getuid() + 1)
    directory.chmod(0o770)
    with pytest.raises(StateDirError, match="others can write"):
        check(directory, tmp_path / "home")
    directory.chmod(0o500)  # as a read-only mount looks
    try:
        with pytest.raises(StateDirError, match="readable and writable"):
            check(directory, tmp_path / "home")
    finally:
        directory.chmod(0o700)


def test_an_inaccessible_parent_is_refused(tmp_path: Path) -> None:
    parent = local(tmp_path, "locked")
    (parent / "sec").mkdir(mode=0o700)
    parent.chmod(0)
    try:
        with pytest.raises(StateDirError, match=r"cannot be reached|does not exist"):
            check(parent / "sec", tmp_path / "home")
    finally:
        parent.chmod(0o700)


@pytest.mark.parametrize(
    "folder", ["Documents", "Desktop", "Library/Mobile Documents", "Library/CloudStorage"]
)
def test_a_synced_folder_is_refused(tmp_path: Path, folder: str) -> None:
    home = tmp_path / "home"
    directory = home / folder / "weekly-intel" / "sec"
    directory.mkdir(parents=True, mode=0o700)
    with pytest.raises(StateDirError, match="may be synced"):
        check(directory, home)


def test_links_are_resolved_before_the_sync_check(tmp_path: Path) -> None:
    home = tmp_path / "home"
    synced = home / "Documents" / "sec"
    synced.mkdir(parents=True, mode=0o700)
    link = tmp_path / "looks-local"
    link.symlink_to(synced)
    with pytest.raises(StateDirError, match="may be synced"):
        check(link, home)
    real = local(tmp_path, "really-local")
    inside = home / "Documents" / "link-out"
    inside.symlink_to(real)
    assert check(inside, home) == real.resolve()  # the files are really outside


def test_a_reviewed_exception_names_exactly_one_directory(tmp_path: Path) -> None:
    home = tmp_path / "home"
    directory = home / "Documents" / "sec"
    directory.mkdir(parents=True, mode=0o700)
    assert check(directory, home, exception=str(directory.resolve())) == directory.resolve()
    for other in (str(directory.parent.resolve()), str(directory), "yes"):
        if other == str(directory.resolve()):
            continue
        with pytest.raises(StateDirError, match="may be synced"):
            check(directory, home, exception=other)


def test_mobile_documents_counts_on_linux_too(tmp_path: Path) -> None:
    home = tmp_path / "home"
    directory = home / "Library" / "Mobile Documents" / "sec"
    directory.mkdir(parents=True, mode=0o700)
    with pytest.raises(StateDirError, match="may be synced"):
        check_state_dir(directory, home=home, platform="linux")
    documents = home / "Documents" / "sec"
    documents.mkdir(parents=True, mode=0o700)
    assert check_state_dir(documents, home=home, platform="linux") == documents.resolve()


def test_ledger_files_must_be_plain_and_private(tmp_path: Path) -> None:
    directory = local(tmp_path)
    SecLedger.create(directory, ledger_id="test-ledger")
    assert check(directory, tmp_path / "home") == directory.resolve()
    (directory / "ledger.head.json").chmod(0o666)
    with pytest.raises(StateDirError, match="not writable by others"):
        check(directory, tmp_path / "home")
    (directory / "ledger.head.json").chmod(0o600)
    elsewhere = tmp_path / "elsewhere.jsonl"
    (directory / "ledger.jsonl").rename(elsewhere)
    (directory / "ledger.jsonl").symlink_to(elsewhere)
    with pytest.raises(StateDirError, match="not a plain file"):
        check(directory, tmp_path / "home")


def test_a_new_ledger_is_private(tmp_path: Path) -> None:
    directory = tmp_path / "new" / "sec"
    found = SecLedger.create(directory, ledger_id="test-ledger")
    found.revoke("some-authorization")  # appends; the files keep their modes
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    for name in ("ledger.jsonl", "ledger.head.json", "ledger.lock"):
        assert stat.S_IMODE((directory / name).stat().st_mode) == 0o600


def test_an_inaccessible_ledger_refuses_instead_of_failing(tmp_path: Path) -> None:
    directory = tmp_path / "sec"
    SecLedger.create(directory, ledger_id="test-ledger")
    directory.chmod(0)
    try:
        with pytest.raises(LedgerRefusalError, match="ledger_inaccessible"):
            SecLedger(directory)
    finally:
        directory.chmod(0o700)
    (directory / "ledger.jsonl").chmod(0)
    try:
        with pytest.raises(LedgerRefusalError, match="ledger_inaccessible"):
            SecLedger(directory)
    finally:
        (directory / "ledger.jsonl").chmod(0o600)


def test_a_real_run_refuses_a_synced_ledger_before_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    directory = home / "Library" / "Mobile Documents" / "sec"
    SecLedger.create(directory, ledger_id="test-real-ledger")
    mock = sec()
    real = OfflineReal(mock, directory)
    (tmp_path / "root").mkdir(mode=0o700)
    with pytest.raises(RunRefusedError, match="may be synced"):
        start_run(
            tmp_path / "root",
            real,
            scope=NVIDIA,
            identity=REAL_IDENTITY,
            run_id="one",
            campaign="test-campaign-01",
            authorization=tmp_path / "unused.json",
            host=host(),
        )
    assert mock.seen == []
    assert not (tmp_path / "root" / "runs" / "one").exists()


# Which ledger: identity and binding ----------------------------------------------------------


class Real:
    """A ledger directory, an offline real backend on it, and authorizations for it."""

    def __init__(self, base: Path, name: str = "sec") -> None:
        self.directory = base / name
        self.base = base
        SecLedger.create(self.directory, ledger_id="test-real-ledger")
        self.mock = sec()
        self.real = OfflineReal(self.mock, self.directory)
        self.files = base / f"authorizations-{name}"
        self.files.mkdir()

    def plan(self) -> dict[str, Any]:
        found = SecLedger(self.directory)
        return describe_primary(self.real, found, "test-campaign-01", CORPUS_AS_OF, NVIDIA)

    def start(self, path: Path, root: str = "root") -> Any:
        (self.base / root).mkdir(mode=0o700, exist_ok=True)
        return start_run(
            self.base / root,
            self.real,
            scope=NVIDIA,
            identity=REAL_IDENTITY,
            run_id="one",
            campaign="test-campaign-01",
            authorization=path,
            host=host(),
        )


def test_another_state_dir_cannot_reuse_a_campaign_for_a_fresh_budget(tmp_path: Path) -> None:
    first = Real(tmp_path, "sec")
    path = authorization(first.files, first.plan())
    assert first.start(path).state == "completed"
    second = Real(tmp_path, "sec-2")  # a new ledger, even with the same id
    with pytest.raises(AuthorizationError, match="ledger_genesis"):
        second.start(path, root="root-2")
    assert second.mock.seen == []
    assert SecLedger(second.directory).state.campaigns == {}


def test_a_ledger_copied_from_another_campaign_is_refused(tmp_path: Path) -> None:
    mine, theirs = Real(tmp_path, "sec"), Real(tmp_path, "theirs")
    path = authorization(mine.files, mine.plan())
    for name in ("ledger.jsonl", "ledger.head.json"):  # their ledger put in place of mine
        (mine.directory / name).write_bytes((theirs.directory / name).read_bytes())
    with pytest.raises(AuthorizationError, match="ledger_genesis"):
        mine.start(path)
    assert mine.mock.seen == []


def test_an_authorization_for_another_ledger_binding_is_refused(tmp_path: Path) -> None:
    setup = Real(tmp_path)
    plan = setup.plan()
    path = authorization(setup.files, plan, ledger_genesis="f" * 64)
    with pytest.raises(AuthorizationError, match="ledger_genesis"):
        setup.start(path)
    path = authorization(setup.files, plan, "b.json", ledger_id="another-ledger")
    with pytest.raises(AuthorizationError, match="ledger_id"):
        setup.start(path)
    assert setup.mock.seen == []


def test_a_corrupt_ledger_never_becomes_a_fresh_budget(tmp_path: Path) -> None:
    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())
    log = setup.directory / "ledger.jsonl"
    log.write_bytes(log.read_bytes().replace(b'"policy_limit":600', b'"policy_limit":601'))
    with pytest.raises(LedgerRefusalError, match="ledger_corrupt"):
        setup.start(path)
    for leftover in ("ledger.jsonl", "ledger.head.json"):
        with pytest.raises(LedgerRefusalError, match="ledger_exists"):
            SecLedger.create(setup.directory)
        (setup.directory / leftover).unlink()
    assert setup.mock.seen == []


def test_a_missing_ledger_blocks_a_real_run_and_is_not_created(tmp_path: Path) -> None:
    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())
    for name in os.listdir(setup.directory):
        (setup.directory / name).unlink()
    with pytest.raises(LedgerMissingError):
        setup.start(path)
    assert os.listdir(setup.directory) == []
    assert setup.mock.seen == []


def test_every_ledger_operation_of_a_real_run_takes_the_shared_lock(tmp_path: Path) -> None:
    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())
    setup.real.exclusive_taken = 0
    view = setup.start(path)
    attempts = view.record.attempts
    assert attempts > 0
    assert setup.real.exclusive_taken >= 2 * attempts  # each reservation and each answer


def test_a_real_run_without_the_shared_lock_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())

    def none(self: OfflineReal) -> None:
        return None

    monkeypatch.setattr(OfflineReal, "ledger_exclusive", none)
    with pytest.raises(RunRefusedError, match="shared with other machines"):
        setup.start(path)
    assert setup.mock.seen == []


def test_a_shared_lock_that_cannot_be_taken_refuses_and_records_nothing(tmp_path: Path) -> None:
    directory = tmp_path / "sec"
    SecLedger.create(directory, ledger_id="test-ledger")
    before = (directory / "ledger.jsonl").read_bytes()

    def unavailable() -> AbstractContextManager[object]:
        raise ConnectionError("postgresql://user:secret@db/x is down")

    with pytest.raises(LedgerRefusalError, match="ledger_lock_unavailable") as caught:
        SecLedger(directory, exclusive=unavailable)
    assert "secret" not in str(caught.value)
    with pytest.raises(LedgerRefusalError, match="ledger_lock_unavailable"):
        SecLedger.create(tmp_path / "other", exclusive=unavailable)
    assert (directory / "ledger.jsonl").read_bytes() == before
    found = SecLedger(directory, exclusive=ProcessLock)
    found.exclusive = unavailable
    with pytest.raises(LedgerRefusalError, match="ledger_lock_unavailable"):
        found.revoke("x-authorization")
    assert (directory / "ledger.jsonl").read_bytes() == before


def test_the_real_backend_uses_its_own_postgresql_lock_and_the_system_clock() -> None:
    real = RealSec("postgresql+psycopg://user:pw@127.0.0.1:1/never", Path("/nonexistent"))
    factory = real.ledger_exclusive()
    assert factory is not None
    lock = factory()
    assert type(lock).__name__ == "SecLock"
    assert LEDGER_LOCK_NAME == "sec_ledger"
    assert real.boot(0.0) is system_boot
    with pytest.raises(StateDirError, match="does not exist"):
        real.ledger_directory(Path())


# More of the clock ---------------------------------------------------------------------------


def test_both_clocks_must_say_a_pause_is_over(tmp_path: Path) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    refused_403(found, clocks)
    clocks.seconds += HELD  # the boot clock says over; the wall clock says 600 s more
    assert reserve(found) == pytest.approx(MAX_PAUSE)


def test_a_restart_never_hides_a_later_pause_from_another_boot(tmp_path: Path) -> None:
    mac, vm = Clocks(boot="darwin:host"), Clocks(boot="linux:vm", seconds=90.0)
    refused_403(new_ledger(tmp_path, mac), mac)
    container = open_ledger(tmp_path, vm)
    assert reserve(container) == pytest.approx(HELD)  # restarted on the VM's clock
    vm.elapse(HELD)
    refused_403(container, vm)  # a new 403 in the container, after the restart
    mac.now = vm.now + 1
    assert reserve(open_ledger(tmp_path, mac)) == pytest.approx(HELD)


def test_spacing_holds_on_the_wall_between_boots(tmp_path: Path) -> None:
    mac, vm = Clocks(boot="darwin:host"), Clocks(boot="linux:vm", seconds=90.0)
    found = new_ledger(tmp_path, mac)
    found.answered(take(found, mac), status=200)
    vm.now = mac.now  # at once, from the container
    assert reserve(open_ledger(tmp_path, vm)) == pytest.approx(MIN_INTERVAL + CROSS_CLOCK_MARGIN)


def test_a_real_run_without_a_boot_clock_is_refused_before_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())

    def broken() -> BootTime:
        raise BootClockError("test: unreadable")

    def unreadable(self: OfflineReal, start: float) -> Callable[[], BootTime]:
        return broken

    monkeypatch.setattr(OfflineReal, "boot", unreadable)
    with pytest.raises(RunRefusedError, match="no trusted boot clock"):
        setup.start(path)
    assert setup.mock.seen == []
    assert not (tmp_path / "root" / "runs" / "one").exists()


def test_ledgers_created_alike_still_have_different_geneses(tmp_path: Path) -> None:
    a = SecLedger.create(tmp_path / "a", ledger_id="same-id", wall=lambda: START)
    b = SecLedger.create(tmp_path / "b", ledger_id="same-id", wall=lambda: START)
    assert a.state.ledger_id == b.state.ledger_id
    assert a.state.genesis != b.state.genesis


# The command line -----------------------------------------------------------------------------


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    from tests.conftest import REPO_DIR

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("WI_CONFIG_DIR", str(REPO_DIR / "config"))
    monkeypatch.setenv("WI_DATABASE_URL", "postgresql+psycopg://unused@127.0.0.1:1/never")
    monkeypatch.delenv("WI_SEC_STATE_DIR", raising=False)
    monkeypatch.delenv("WI_SEC_STATE_SYNC_EXCEPTION", raising=False)

    def local_lock(self: RealSec) -> Callable[[], AbstractContextManager[object]]:
        return ProcessLock

    monkeypatch.setattr(RealSec, "ledger_exclusive", local_lock)
    return home


def spike(*arguments: str) -> int:
    from weekly_intel.cli import main

    return main(["spike-a", *arguments])


def test_the_ledger_command_creates_a_private_ledger_once(
    cli_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert spike("ledger", "--create") == 0
    directory = cli_env / "Library" / "Application Support" / "weekly-intel" / "sec"
    if sys.platform != "darwin":
        directory = cli_env / ".local" / "state" / "weekly-intel" / "sec"
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    shown = capsys.readouterr().out
    assert f"in {directory}" in shown
    assert "genesis:" in shown
    assert spike("ledger", "--create") == 2
    assert "ledger_exists" in capsys.readouterr().err


def test_the_ledger_command_refuses_a_synced_or_missing_directory(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    synced = cli_env / "Library" / "Mobile Documents" / "sec"
    monkeypatch.setenv("WI_SEC_STATE_DIR", str(synced))
    assert spike("ledger", "--create") == 2
    assert "may be synced" in capsys.readouterr().err
    assert not synced.exists()  # refused before anything was made
    for arguments in (["ledger", "--create"], ["ledger"], ["revoke", "some-auth-0001"]):
        synced.mkdir(parents=True, exist_ok=True, mode=0o700)
        assert spike(*arguments) == 2
        assert "may be synced" in capsys.readouterr().err
        assert list(synced.iterdir()) == []
    missing = cli_env / "nowhere" / "sec"
    monkeypatch.setenv("WI_SEC_STATE_DIR", str(missing))
    assert spike("ledger") == 2
    assert "does not exist" in capsys.readouterr().err
    assert not missing.exists()
    monkeypatch.chdir(cli_env)
    monkeypatch.setenv("WI_SEC_STATE_DIR", "relative/sec")
    for arguments in (["ledger"], ["ledger", "--create"]):
        assert spike(*arguments) == 2
        assert "absolute" in capsys.readouterr().err
    assert not (cli_env / "relative").exists()


class ScopedLock:
    """A stand-in for the PostgreSQL ledger lock that reports its database once held."""

    def __init__(self, scope: str) -> None:
        self._database = scope
        self.scope: str | None = None

    def __enter__(self) -> ScopedLock:
        self.scope = self._database
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def assert_held(self) -> None:  # held for as long as the test says (LosableLock: not)
        return None


def lock_in(scope: str) -> Callable[[], AbstractContextManager[object]]:
    return lambda: ScopedLock(scope)


def test_a_ledger_refuses_a_lock_from_another_database(tmp_path: Path) -> None:
    SecLedger.create(tmp_path, ledger_id="test-ledger", exclusive=lock_in("weekly_intel@1"))
    assert SecLedger(tmp_path, exclusive=lock_in("weekly_intel@1")).state.lock_scope == (
        "weekly_intel@1"
    )
    with (tmp_path / "ledger.jsonl").open("ab") as handle:
        handle.write(b'{"seq": 2, "event": "attem')  # a torn line, to be repaired
    before = (tmp_path / "ledger.jsonl").read_bytes()
    for other in ("postgres@1", "weekly_intel@2"):  # another database, another cluster
        with pytest.raises(LedgerRefusalError, match="ledger_lock_scope"):
            SecLedger(tmp_path, exclusive=lock_in(other))
    assert (tmp_path / "ledger.jsonl").read_bytes() == before  # nothing repaired or written
    assert list(tmp_path.glob("ledger.torn-*")) == []
    SecLedger(tmp_path, exclusive=lock_in("weekly_intel@1"))  # the right one repairs it
    assert len(list(tmp_path.glob("ledger.torn-*"))) == 1


def test_a_ledger_made_without_the_shared_lock_is_refused_under_it(tmp_path: Path) -> None:
    SecLedger.create(tmp_path, ledger_id="test-ledger")
    with pytest.raises(LedgerRefusalError, match="ledger_lock_scope"):
        SecLedger(tmp_path, exclusive=lock_in("weekly_intel@1"))


# The root of real runs ---------------------------------------------------------------------


def start_real(setup: Real, path: Path, root: Path) -> Any:
    return start_run(
        root,
        setup.real,
        scope=NVIDIA,
        identity=REAL_IDENTITY,
        run_id="one",
        campaign="test-campaign-01",
        authorization=path,
        host=host(),
    )


def test_a_real_root_is_never_created_or_chosen(tmp_path: Path) -> None:
    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())
    with pytest.raises(RunRefusedError, match="does not exist"):
        start_real(setup, path, tmp_path / "missing")
    assert not (tmp_path / "missing").exists()
    assert setup.mock.seen == []
    assert SecLedger(setup.directory).state.campaigns == {}  # refused before the ledger


@pytest.mark.parametrize(("mode", "why"), [(0o770, "others can write"), (0o500, "readable and")])
def test_a_shared_or_read_only_real_root_is_refused(tmp_path: Path, mode: int, why: str) -> None:
    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    root.chmod(mode)
    try:
        with pytest.raises(RunRefusedError, match=why):
            start_real(setup, path, root)
    finally:
        root.chmod(0o700)
    assert list(root.iterdir()) == []
    assert setup.mock.seen == []


def test_a_synced_real_root_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())
    root = home / "Library" / "Mobile Documents" / "runs"
    root.mkdir(parents=True, mode=0o700)
    with pytest.raises(RunRefusedError, match="may be synced"):
        start_real(setup, path, root)
    assert list(root.iterdir()) == []


def test_a_mock_root_is_still_made_for_the_operator(tmp_path: Path) -> None:
    view = start_run(tmp_path / "new" / "mock", sec(), scope=NVIDIA, run_id="m", host=host())
    assert view.state == "completed"


def test_a_resumed_real_run_checks_its_root_again(tmp_path: Path) -> None:
    from weekly_intel.spike_a.runner import resume_run

    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())
    assert setup.start(path).state == "completed"
    root = tmp_path / "root"
    root.chmod(0o770)
    try:
        with pytest.raises(RunRefusedError, match="others can write"):
            resume_run(root / "runs" / "one", setup.real, identity=REAL_IDENTITY,
                       authorization=path, host=host())  # fmt: skip
    finally:
        root.chmod(0o700)


# The run, held across machines -------------------------------------------------------------


def test_a_real_run_is_held_by_the_backends_lock_from_before_it_exists(tmp_path: Path) -> None:
    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())
    setup.real.runs_held = ()
    assert setup.start(path).state == "completed"
    assert setup.real.runs_held == ("one",)


def test_a_run_held_on_another_machine_is_refused_and_nothing_is_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from weekly_intel.spike_a.journal import RunLockedError

    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())

    def busy(self: OfflineReal, name: str) -> AbstractContextManager[object]:
        raise RunLockedError(f"{name} is in use, on this machine or another")

    monkeypatch.setattr(OfflineReal, "run_exclusive", busy)
    with pytest.raises(RunLockedError, match="in use"):
        setup.start(path)
    assert not (tmp_path / "root" / "runs" / "one").exists()
    assert setup.mock.seen == []


# Clock agreement with the database server ----------------------------------------------------


class TimedLock(ScopedLock):
    """A stand-in for the ledger lock that also reports this machine's clock offset."""

    def __init__(self, offset: float, uncertainty: float = 0.0) -> None:
        super().__init__("weekly_intel@1")
        self.clock_offset = offset
        self.clock_uncertainty = uncertainty


@pytest.mark.parametrize(
    ("offset", "uncertainty", "refused"),
    [(0.0, 0.0, False), (-0.4, 0.05, False), (0.6, 0.0, True), (-0.6, 0.0, True),
     (0.4, 0.2, True)],
)  # fmt: skip
def test_a_clock_too_far_from_the_servers_refuses_before_anything(
    tmp_path: Path, offset: float, uncertainty: float, refused: bool
) -> None:
    SecLedger.create(tmp_path, ledger_id="test-ledger", exclusive=lock_in("weekly_intel@1"))
    with (tmp_path / "ledger.jsonl").open("ab") as handle:
        handle.write(b'{"seq": 2, "event": "attem')  # a torn line: repairing it is a write
    before = (tmp_path / "ledger.jsonl").read_bytes()

    def exclusive() -> TimedLock:
        return TimedLock(offset, uncertainty)

    if not refused:
        SecLedger(tmp_path, exclusive=exclusive)
        return
    with pytest.raises(LedgerRefusalError, match="clock_disagrees"):
        SecLedger(tmp_path, exclusive=exclusive)
    assert (tmp_path / "ledger.jsonl").read_bytes() == before


# The authorization file ----------------------------------------------------------------------


def test_an_authorization_is_checked_on_the_descriptor_it_is_read_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from weekly_intel.spike_a import authorization as module
    from weekly_intel.spike_a.authorization import load_authorization

    setup = Real(tmp_path)
    plan = setup.plan()
    good = authorization(setup.files, plan)
    now = datetime(2026, 12, 20, 1, tzinfo=UTC)
    assert load_authorization(good, plan, now=now).id
    link = setup.files / "link.json"
    link.symlink_to(good)
    fifo = setup.files / "fifo.json"
    os.mkfifo(fifo)
    directory = setup.files / "directory.json"
    directory.mkdir()
    for path, why in ((link, "not a link"), (fifo, "plain file"), (directory, "plain file")):
        with pytest.raises(AuthorizationError, match=why):
            load_authorization(path, plan, now=now)
    real_uid = os.getuid()
    monkeypatch.setattr(module.os, "getuid", lambda: real_uid + 1)
    with pytest.raises(AuthorizationError, match="belong to the user"):
        load_authorization(good, plan, now=now)


def test_real_commands_need_an_explicit_absolute_root(
    cli_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = ["--real", "--authorization", str(cli_env / "a.json")]
    run = ["run", *real, "--campaign", "test-campaign-01", "--as-of", "2026-12-01"]
    monkeypatch.delenv("WI_SPIKE_A_ROOT", raising=False)
    monkeypatch.chdir(cli_env)
    for arguments in (run, ["resume", "one", *real]):
        assert spike(*arguments) == 2
        assert "needs --root or WI_SPIKE_A_ROOT" in capsys.readouterr().err
    assert spike(*run, "--root", "relative/runs") == 2
    assert "absolute" in capsys.readouterr().err
    monkeypatch.setenv("WI_SPIKE_A_ROOT", "relative/runs")
    assert spike(*run) == 2
    assert "absolute" in capsys.readouterr().err
    assert not (cli_env / "relative").exists()
    assert not (cli_env / "data").exists()  # the old default inside the repository is gone


# Gaps the corrected mutation harness found --------------------------------------------------


def test_a_later_pause_on_another_boot_is_never_hidden_by_an_earlier_restart(
    tmp_path: Path,
) -> None:
    mac, vm = Clocks(boot="darwin:host"), Clocks(boot="linux:vm", seconds=90.0)
    refused_403(new_ledger(tmp_path, vm), vm)
    host = open_ledger(tmp_path, mac)
    mac.now = vm.now
    assert reserve(host) == pytest.approx(HELD)  # the host restarts the VM's pause
    mac.elapse(HELD)
    host.answered(take(host, mac), status=200)
    vm.now = mac.now + 2
    refused_403(open_ledger(tmp_path, vm), vm)  # a new 403 on the VM, after the restart
    mac.now = vm.now + 1
    assert reserve(open_ledger(tmp_path, mac)) == pytest.approx(HELD)


def test_an_unopenable_lock_file_refuses_instead_of_failing(tmp_path: Path) -> None:
    SecLedger.create(tmp_path, ledger_id="test-ledger")
    (tmp_path / "ledger.lock").chmod(0)
    try:
        with pytest.raises(LedgerRefusalError, match="ledger_inaccessible"):
            SecLedger(tmp_path)
    finally:
        (tmp_path / "ledger.lock").chmod(0o600)


@pytest.mark.parametrize("n", [2, 0])  # out of order; and a repeat of an earlier number
def test_a_forged_attempt_out_of_order_is_corrupt(tmp_path: Path, n: int) -> None:
    clocks = Clocks()
    found = new_ledger(tmp_path, clocks)
    found.answered(take(found, clocks), status=200)
    data = {"campaign": CAMPAIGN, "run": "primary", "n": n + 1 if n else 1, "holder": "x",
            "source": "s", "host": "h", "path": "/"}  # fmt: skip
    forge(tmp_path, "attempt", data)
    with pytest.raises(LedgerRefusalError, match="ledger_corrupt"):
        open_ledger(tmp_path, clocks)


def test_a_forged_attempt_beyond_the_campaign_limit_is_corrupt(tmp_path: Path) -> None:
    clocks = Clocks()
    found = SecLedger.create(tmp_path, ledger_id="test-ledger", wall=clocks.wall, boot=clocks.boot)
    found.join(campaign=CAMPAIGN, run="primary", role="primary", mode="mock", anchor="a" * 64,
               plan_hash="b" * 64, grant=None, limit=1)  # fmt: skip
    found.answered(take(found, clocks), status=200)
    data = {"campaign": CAMPAIGN, "run": "primary", "n": 2, "holder": "x", "source": "s",
            "host": "h", "path": "/"}  # fmt: skip
    forge(tmp_path, "attempt", data)
    with pytest.raises(LedgerRefusalError, match="ledger_corrupt"):
        open_ledger(tmp_path, clocks)


def test_a_request_the_gate_refuses_is_journaled_as_refused(tmp_path: Path) -> None:
    setup = Real(tmp_path)
    path = authorization(setup.files, setup.plan())
    authorization_id = json.loads(path.read_text())["authorization_id"]

    def revoke_during_the_first(request: Any) -> None:
        if len(setup.mock.seen) == 1:
            SecLedger(setup.directory).revoke(authorization_id)

    setup.mock.intercept = revoke_during_the_first
    view = setup.start(path)
    assert len(setup.mock.seen) == 1  # the second request was never sent
    assert view.record.attempts == 2  # journaled before the gate refused it
    assert view.record.refused == 1  # and marked as refused, not as sent


# Reporting a real run holds it across machines ------------------------------------------------


def test_a_real_run_is_reported_only_under_the_cross_machine_run_lock(tmp_path: Path) -> None:
    """A report recovers the journal, which sets aside an unfinished last line: on the other
    side of a shared root that line may be another machine's append still in progress."""
    from weekly_intel.spike_a.runner import report_run

    setup = Real(tmp_path)
    assert setup.start(authorization(setup.files, setup.plan())).state == "completed"
    run_dir = tmp_path / "root" / "runs" / "one"
    before = sorted(p.name for p in run_dir.iterdir())
    with pytest.raises(RunRefusedError, match="lock shared with other machines"):
        report_run(run_dir)
    assert sorted(p.name for p in run_dir.iterdir()) == before  # nothing written
    setup.real.runs_held = ()
    assert report_run(run_dir, sec=setup.real).is_dir()
    assert setup.real.runs_held == ("one",)


def test_the_report_command_holds_a_real_run_across_machines(
    tmp_path: Path, cli_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    setup = Real(tmp_path)
    assert setup.start(authorization(setup.files, setup.plan())).state == "completed"
    held: list[str] = []

    @contextmanager
    def recording(self: RealSec, name: str) -> Generator[object]:
        held.append(name)
        yield None

    monkeypatch.setattr(RealSec, "run_exclusive", recording)
    assert spike("report", "one", "--root", str(tmp_path / "root")) == 2  # no ledger here
    assert held == ["one"]
    monkeypatch.setenv("WI_SEC_STATE_DIR", str(setup.directory))  # the run's own ledger
    assert spike("report", "one", "--root", str(tmp_path / "root")) == 0
    assert held == ["one", "one"]


# A real report: the database and the ledger it is serialised in -----------------------------

HOST_DATABASE = "weekly_intel@7719591096049467435"


class ScopedReal(OfflineReal):
    """An offline real backend whose locks report the database they were taken in. It
    records the order in which it takes the run lock and the ledger lock."""

    def __init__(
        self, mock: Any, ledger: Path, scope: str, run_lock: str = "free", keep: int = -1
    ) -> None:
        super().__init__(mock, ledger)
        self.scope = scope
        self.run_lock = run_lock  # "free", "busy" (held on another machine) or "unavailable"
        self.keep = keep  # checks the run lock passes before its connection dies (-1: never)
        self.taken: list[str] = []

    def ledger_exclusive(self) -> Callable[[], AbstractContextManager[object]]:
        def take() -> AbstractContextManager[object]:
            self.taken.append("ledger")
            return ScopedLock(self.scope)

        return take

    @contextmanager
    def run_exclusive(self, name: str) -> Generator[object]:
        from weekly_intel.spike_a.journal import RunLockedError, RunLockUnavailableError

        self.taken.append(f"run:{name}")
        if self.run_lock == "busy":
            raise RunLockedError(f"{name} is in use, on this machine or another")
        if self.run_lock == "unavailable":
            raise RunLockUnavailableError("the run lock is unavailable: OperationalError")
        yield LosableLock(self.scope, self.keep).__enter__()


class LosableLock(ScopedLock):
    """A PostgreSQL run lock whose connection dies after ``keep`` checks: the server then
    releases it, and another machine may take the run."""

    def __init__(self, scope: str, keep: int) -> None:
        super().__init__(scope)
        self.keep = keep
        self.checks = 0

    def assert_held(self) -> None:
        self.checks += 1
        if 0 <= self.keep < self.checks:
            raise SecLockNotHeldError("the SEC lock connection is gone")


def scoped_run(tmp_path: Path, scope: str, mock: Any = None) -> Path:
    """A completed real run whose ledger is serialised in ``scope``, with an unfinished last
    journal line: another machine's append, still in progress. Given a ``mock`` that
    interrupts it, the run is left as a dead session left it: ``running`` in its journal."""
    directory = tmp_path / "sec"
    SecLedger.create(directory, ledger_id="test-real-ledger", exclusive=lock_in(scope))
    real = ScopedReal(mock or sec(), directory, scope)
    files = tmp_path / "authorizations"
    files.mkdir()
    found = SecLedger(directory, exclusive=lock_in(scope))
    plan = describe_primary(real, found, "test-campaign-01", CORPUS_AS_OF, NVIDIA)
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    run_dir = root / "runs" / "one"

    def start() -> Any:
        return start_run(
            root,
            real,
            scope=NVIDIA,
            identity=REAL_IDENTITY,
            run_id="one",
            campaign="test-campaign-01",
            authorization=authorization(files, plan),
            host=host(),
        )

    if mock is not None:
        with pytest.raises(KeyboardInterrupt):
            start()
        return run_dir
    assert start().state == "completed"
    with (run_dir / "journal.jsonl").open("ab") as handle:
        handle.write(b'{"seq": 99, "event": "sta')
    return run_dir


def no_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    from weekly_intel.spike_a.journal import Journal

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("journal recovery began")

    monkeypatch.setattr(Journal, "recover", refuse)  # read through the class: a plain function


@pytest.mark.parametrize(
    "elsewhere",
    ["postgres@7719591096049467435", "weekly_intel@1234567890123456789"],
    ids=["another database", "another cluster"],
)
@pytest.mark.parametrize("ran_on", ["host", "container"])
def test_a_report_in_another_database_refuses_before_touching_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, elsewhere: str, ran_on: str
) -> None:
    """Run locks of two databases, or two clusters, do not exclude each other: a report there
    could set aside the other side's append. It must refuse before any recovery or write."""
    from weekly_intel.spike_a.runner import report_run

    made_in, reported_in = (
        (HOST_DATABASE, elsewhere) if ran_on == "host" else (elsewhere, HOST_DATABASE)
    )
    run_dir = scoped_run(tmp_path, made_in)
    before = snapshot_of(tmp_path)
    reporter = ScopedReal(sec(), tmp_path / "sec", reported_in)
    with monkeypatch.context() as patched:
        no_recovery(patched)
        with pytest.raises(LedgerRefusalError, match="ledger_lock_scope"):
            report_run(run_dir, sec=reporter)
    assert snapshot_of(tmp_path) == before  # no journal, ledger or output file changed
    assert reporter.taken == ["run:one", "ledger"]  # the run lock first, as in a resume

    same = ScopedReal(sec(), tmp_path / "sec", made_in)
    assert report_run(run_dir, sec=same).is_dir()
    assert [p.name for p in run_dir.glob("journal.torn-*")]  # recovered under the right lock
    assert same.taken[:2] == ["run:one", "ledger"]


def test_a_report_with_another_ledger_refuses_before_touching_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The right database, but a ledger the run never used: its database proves nothing
    about where the run's other side holds its lock."""
    from weekly_intel.spike_a.runner import report_run

    run_dir = scoped_run(tmp_path, HOST_DATABASE)
    other = tmp_path / "sec-2"
    SecLedger.create(other, ledger_id="test-real-ledger", exclusive=lock_in(HOST_DATABASE))
    before = snapshot_of(tmp_path)
    with monkeypatch.context() as patched:
        no_recovery(patched)
        with pytest.raises(RunRefusedError, match="another SEC ledger"):
            report_run(run_dir, sec=ScopedReal(sec(), other, HOST_DATABASE))
    assert snapshot_of(tmp_path) == before


# Inspecting a run another machine may be running ---------------------------------------------


def interrupted_real_run(tmp_path: Path) -> Path:
    """A real run whose last session died without a word: its journal says ``running``.

    The run is interrupted, then the ``state: running`` event that opens a session is
    appended (as ``_session`` does, less its code fields), and nothing after it: so a crash,
    or a session still alive on another machine, leaves the journal."""
    from weekly_intel.spike_a.journal import Journal, read_events, replay

    run_dir = scoped_run(tmp_path, HOST_DATABASE, mock=sec({"/Archives/": [KeyboardInterrupt()]}))
    journal = Journal.recover(run_dir, host().now)
    assert journal.record.state == "interrupted"
    journal.append("state", state="running")
    assert replay(read_events(run_dir)).state == "running"
    return run_dir


@pytest.mark.parametrize(
    ("run_lock", "seen_in", "state"),
    [
        ("busy", HOST_DATABASE, "running"),  # a session on another machine holds it
        ("unavailable", HOST_DATABASE, "unknown"),  # PostgreSQL cannot be asked
        ("free", "postgres@7719591096049467435", "unknown"),  # another database proves nothing
        ("free", "weekly_intel@1234567890123456789", "unknown"),  # nor does another cluster
        ("free", HOST_DATABASE, "interrupted"),  # no session anywhere
    ],
)
def test_inspect_calls_a_real_run_interrupted_only_when_no_machine_holds_it(
    tmp_path: Path, run_lock: str, seen_in: str, state: str
) -> None:
    """``flock`` does not reach from the Mac into a container: a session alive on the other
    side holds only the PostgreSQL run lock there. Inspecting changes nothing."""
    from weekly_intel.spike_a.runner import inspect_run

    run_dir = interrupted_real_run(tmp_path)
    before = snapshot_of(tmp_path)
    looker = ScopedReal(sec(), tmp_path / "sec", seen_in, run_lock=run_lock)
    assert inspect_run(run_dir, sec=looker).state == state
    assert snapshot_of(tmp_path) == before
    assert looker.taken == ["run:one"]  # never the ledger lock: nothing is opened for writing


def test_inspect_without_a_way_to_ask_other_machines_says_unknown(tmp_path: Path) -> None:
    from weekly_intel.spike_a.runner import inspect_run

    run_dir = interrupted_real_run(tmp_path)
    other = tmp_path / "sec-2"
    SecLedger.create(other, ledger_id="test-real-ledger", exclusive=lock_in(HOST_DATABASE))
    before = snapshot_of(tmp_path)
    assert inspect_run(run_dir).state == "unknown"  # no real backend at all
    assert inspect_run(run_dir, sec=ScopedReal(sec(), other, HOST_DATABASE)).state == "unknown"
    assert snapshot_of(tmp_path) == before


def test_the_inspect_command_shows_a_run_live_elsewhere_and_never_as_interrupted(
    tmp_path: Path,
    cli_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from weekly_intel.spike_a.journal import RunLockedError

    run_dir = interrupted_real_run(tmp_path)
    monkeypatch.setenv("WI_SEC_STATE_DIR", str(tmp_path / "sec"))
    root = str(tmp_path / "root")
    # cli_env's database cannot be reached: the run lock cannot be asked
    assert spike("inspect", "one", "--root", root) == 0
    shown = capsys.readouterr().out
    assert "state:      unknown" in shown
    assert "resumable:  no" in shown
    assert spike("inspect", "--root", root) == 0
    assert capsys.readouterr().out.strip() == "one: unknown"

    @contextmanager
    def busy(self: RealSec, name: str) -> Generator[object]:
        raise RunLockedError(f"{name} is in use, on this machine or another")
        yield None

    monkeypatch.setattr(RealSec, "run_exclusive", busy)
    assert spike("inspect", "one", "--root", root) == 0
    assert "state:      running" in capsys.readouterr().out
    assert spike("inspect", "--root", root) == 0
    assert capsys.readouterr().out.strip() == "one: running"
    assert run_dir.is_dir()


# A session that loses its run lock -----------------------------------------------------------


@pytest.mark.parametrize("keep", [1, 2, 4, 7, 12, 30])
def test_a_session_that_loses_its_run_lock_writes_nothing_more(tmp_path: Path, keep: int) -> None:
    """PostgreSQL releases a session lock when its connection dies, and another machine may
    then take the run. The session must notice before its next write and write nothing more:
    no further event, no last state, no outputs. Whatever it sent is in the ledger."""
    from weekly_intel.spike_a.journal import RunNotHeldError, read_events, replay

    directory = tmp_path / "sec"
    SecLedger.create(directory, ledger_id="test-real-ledger", exclusive=lock_in(HOST_DATABASE))
    mock = sec()
    real = ScopedReal(mock, directory, HOST_DATABASE, keep=keep)
    found = SecLedger(directory, exclusive=lock_in(HOST_DATABASE))
    plan = describe_primary(real, found, "test-campaign-01", CORPUS_AS_OF, NVIDIA)
    (tmp_path / "files").mkdir()
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    with pytest.raises(RunNotHeldError, match="no longer holds the run"):
        start_run(
            root,
            real,
            scope=NVIDIA,
            identity=REAL_IDENTITY,
            run_id="one",
            campaign="test-campaign-01",
            authorization=authorization(tmp_path / "files", plan),
            host=host(),
        )
    run_dir = root / "runs" / "one"
    events = read_events(run_dir)
    # Each append is checked before its head and before its log. With an odd ``keep`` the
    # last event reached the head only, written while the lock was still verified.
    assert len(events) == (keep + 1) // 2  # every write after the loss was refused
    record = replay(events)
    assert record.state in ("planned", "running")  # no last state was claimed
    assert not list(run_dir.glob("outputs-*"))
    ledger = SecLedger(directory, exclusive=lock_in(HOST_DATABASE)).state
    joined = ledger.campaigns.get("test-campaign-01")  # not yet, if lost that early
    sent = joined.attempts if joined else 0
    assert len(mock.seen) == sent  # nothing reached SEC unrecorded in the ledger
    assert record.answered <= sent <= record.attempts  # a resume reconciles the two


@pytest.mark.parametrize("command", ["report", "resume"])
def test_a_run_lock_lost_before_recovery_changes_nothing(tmp_path: Path, command: str) -> None:
    from weekly_intel.spike_a.journal import RunNotHeldError
    from weekly_intel.spike_a.runner import report_run, resume_run

    if command == "report":
        run_dir = scoped_run(tmp_path, HOST_DATABASE)  # completed, with a torn last line
    else:
        run_dir = interrupted_real_run(tmp_path)
        with (run_dir / "journal.jsonl").open("ab") as handle:
            handle.write(b'{"seq": 99, "event": "sta')
    before = snapshot_of(tmp_path)
    lost = ScopedReal(sec(), tmp_path / "sec", HOST_DATABASE, keep=0)

    def act() -> object:
        if command == "report":
            return report_run(run_dir, sec=lost)
        return resume_run(
            run_dir,
            lost,
            identity=REAL_IDENTITY,
            authorization=tmp_path / "authorizations" / "authorization.json",
            host=host(),
        )

    with pytest.raises(RunNotHeldError):
        act()
    assert snapshot_of(tmp_path) == before


def test_a_run_lock_lost_just_before_the_outputs_writes_no_output(tmp_path: Path) -> None:
    """The outputs are files, not journal events: the lock is checked before writing them."""
    from weekly_intel.spike_a.journal import RunNotHeldError, read_events

    def attempt(base: Path, keep: int) -> Path:
        directory = base / "sec"
        SecLedger.create(directory, ledger_id="test-real-ledger", exclusive=lock_in(HOST_DATABASE))
        real = ScopedReal(sec(), directory, HOST_DATABASE, keep=keep)
        found = SecLedger(directory, exclusive=lock_in(HOST_DATABASE))
        plan = describe_primary(real, found, "test-campaign-01", CORPUS_AS_OF, NVIDIA)
        (base / "files").mkdir()
        (base / "root").mkdir(mode=0o700)
        start_run(
            base / "root",
            real,
            scope=NVIDIA,
            identity=REAL_IDENTITY,
            run_id="one",
            campaign="test-campaign-01",
            authorization=authorization(base / "files", plan),
            host=host(),
        )
        return base / "root" / "runs" / "one"

    (tmp_path / "whole").mkdir()
    events = read_events(attempt(tmp_path / "whole", -1))
    assert events[-1].event == "outputs"  # the outputs are recorded last
    (tmp_path / "lost").mkdir()
    with pytest.raises(RunNotHeldError):
        # Two checks for each event before the outputs (head, then log); the next is the
        # outputs' own check, made before any output file is written.
        attempt(tmp_path / "lost", 2 * (len(events) - 1))
    run_dir = tmp_path / "lost" / "root" / "runs" / "one"
    assert not list(run_dir.glob("outputs-*"))
    assert read_events(run_dir)[-1].event == "state"  # the run ended; its outputs were not made


@pytest.mark.parametrize("keep", [0, 1, 2, 3, 4, 5, 6])
def test_a_ledger_writer_that_loses_its_lock_writes_nothing_more_and_is_refused(
    tmp_path: Path, keep: int
) -> None:
    """The ledger's lock is checked with the server before every write and once more before
    the operation returns. With an unfinished last line to repair, a reservation makes six
    checks: before the cut; before the repair's event and between its head and its log; the
    same for the attempt; and after it. The lock dies after ``keep`` of them: the writer then
    writes nothing more and is refused, and whatever it left is whole and finished by the
    next process. An event that reached the head only is rolled forward and counts."""
    scope = "weekly_intel@1"
    SecLedger.create(tmp_path, ledger_id="test-ledger", exclusive=lock_in(scope)).join(
        campaign="test-campaign", run="primary", role="primary", mode="mock",
        anchor="a" * 64, plan_hash="b" * 64, grant=None, limit=16,
    )  # fmt: skip
    dies_after = {"checks": -1}
    here = SecLedger(tmp_path, exclusive=lambda: LosableLock(scope, dies_after["checks"]))
    with (tmp_path / "ledger.jsonl").open("ab") as handle:
        handle.write(b'{"seq": 3, "event": "atte')  # a crash during another's append
    before = snapshot_of(tmp_path)
    dies_after["checks"] = keep

    def reserve() -> object:
        return here.reserve(
            campaign="test-campaign", run="primary", holder="h", source="s", host="h", path="/"
        )

    if keep == 6:
        assert isinstance(reserve(), Reservation)
    else:
        with pytest.raises(LedgerRefusalError, match="ledger_lock_lost"):
            reserve()
    if keep == 0:
        assert snapshot_of(tmp_path) == before  # not even the unfinished line was touched
    state = SecLedger(tmp_path, exclusive=lock_in(scope)).state  # whole, and finished
    assert len(state.torn_files) == 1  # set aside once, by whichever process got there
    assert state.campaigns["test-campaign"].attempts == (keep >= 4)  # its head was written


@pytest.mark.parametrize("keep", [0, 1, 2, 3])
def test_a_ledger_is_created_only_under_a_lock_still_held(tmp_path: Path, keep: int) -> None:
    """Checked before the first event is written and after: a ledger made by a process that
    lost the lock is refused, so nobody plans against it in that session."""
    directory = tmp_path / "sec"

    def create() -> object:
        return SecLedger.create(
            directory, ledger_id="test-ledger", exclusive=lambda: LosableLock("db@1", keep)
        )

    if keep == 3:
        assert create()
        return
    with pytest.raises(LedgerRefusalError, match="ledger_lock_lost"):
        create()
    assert (
        sorted(p.name for p in directory.iterdir() if p.name != "ledger.lock")
        == ([[], ["ledger.head.json"], ["ledger.head.json", "ledger.jsonl"]][keep])
    )


def test_a_lock_that_cannot_be_asked_is_refused_never_trusted(tmp_path: Path) -> None:
    """Every ownership check asks the lock (``assert_held``). A lock object without that
    method, such as a wrapper that hid it, would turn the checks off silently: it is refused.
    ``None`` means no shared lock at all (a mock run or ledger, held by ``flock``)."""
    from contextlib import nullcontext

    from weekly_intel.spike_a import runner as runner_module

    SecLedger.create(tmp_path, ledger_id="test-ledger")
    with pytest.raises(LedgerRefusalError, match="cannot be verified"):
        SecLedger(tmp_path, exclusive=nullcontext)
    owner = runner_module._owner  # pyright: ignore[reportPrivateUsage]
    assert owner(None) is None  # the mock's run lock is flock alone
    with pytest.raises(RunRefusedError, match="cannot be verified"):
        owner(object())
