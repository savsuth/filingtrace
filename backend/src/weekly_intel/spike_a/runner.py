"""Execute, resume and report a Spike A run, against the mock or, if authorized, SEC.

A run has a backend: ``MockSec`` (offline, the default everywhere) or ``RealSec``. The two
never stand in for each other. A real run also needs an authorization file that a person
wrote for exactly its plan (``authorization``), a valid SEC identity, the SEC ledger the
authorization names, and the PostgreSQL lock. Each is checked before anything is sent, and
again on every resume. A run for a company that the owner of the installation added is the
one exception (``onboard``): the installation's permission stands in for the authorization
file, it covers one company, and no outputs are written, as its filings go to the product.

Every run belongs to a research campaign, recorded in the SEC ledger (``collect/campaign``):
one primary run opens it, supplemental runs join it, and all of them share its budget of
600 attempts and its pauses. The run's own journal never holds what must be shared.

Layout under a root directory, which must be apart from the real document store::

    <root>/mode                  "mock" or "real": a root never holds both
    <root>/documents/            content-addressed store (``DocumentStore``)
    <root>/ledger/               the SEC ledger of mock runs (a real run uses the
                                 installation's ledger, WI_SEC_STATE_DIR)
    <root>/runs/<run id>/
        journal.jsonl, head.json the manifest (``journal``)
        outputs-<n>/             summary.json, observations.jsonl, report.md

There are two kinds of run. A primary run (stage 1) covers the approved scope. A
supplemental run (stage 2) is linked to one completed primary run, asks only for what the
awaited NVIDIA annual report needs, and reads stage 1's documents without changing them.

A run is a series of sessions. Each session replays the journal, plans again from the
stored documents, and must arrive at the plan already recorded. Verified downloads are
reused. Any stop condition ends the session at once.
"""

from __future__ import annotations

import hashlib
import platform
import re
import shutil
from collections.abc import Callable, Generator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol

from weekly_intel.chained_log import ChainError
from weekly_intel.collect.boot_clock import BootClock, BootClockError
from weekly_intel.collect.campaign import (
    CampaignGuard,
    Exclusive,
    Grant,
    LedgerMissingError,
    LedgerRefusalError,
    SecLedger,
    ledger_identity,
)
from weekly_intel.collect.refusal import SecRefusalError
from weekly_intel.collect.sec import SecGateway, SecIdentity, require_real_identity
from weekly_intel.collect.sec_state import check_run_root
from weekly_intel.document_store import (
    CorruptDocumentError,
    DocumentNotFoundError,
    DocumentStore,
)
from weekly_intel.onboard.permission import Permission
from weekly_intel.onboard.scope import STANDING, check_company_scope
from weekly_intel.spike_a.authorization import execution_plan, load_authorization, plan_hash
from weekly_intel.spike_a.fetch import Fetcher, FreeBytes
from weekly_intel.spike_a.journal import (
    Journal,
    ManifestError,
    Now,
    Outcome,
    Owner,
    RunLockedError,
    RunLockUnavailableError,
    RunRecord,
    is_locked,
    read_events,
    replay,
    run_lock,
)
from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF, MOCK_IDENTITY
from weekly_intel.spike_a.plan import Gap, PlannedRequest, is_target
from weekly_intel.spike_a.report import (
    Basis,
    basis_of,
    dependency_report,
    primary_documents,
    write_primary_outputs,
    write_supplemental_outputs,
)
from weekly_intel.spike_a.scope import (
    O18_TARGET,
    SPIKE_A,
    Scope,
    ScopeError,
    SpikeCompany,
    check_scope,
)
from weekly_intel.spike_a.stops import RunState, StopExecution
from weekly_intel.spike_a.validate import validate_document
from weekly_intel.spike_a.walk import walk

RUNNER_VERSION = "spike-a-runner/6"
# This many failed downloads in a row mean something is wrong beyond one document.
MAX_CONSECUTIVE_FAILURES = 3
_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")


class RunRefusedError(RuntimeError):
    """The run may not start or continue. Nothing was sent and nothing was changed."""


def check_run_id(run_id: str) -> str:
    """A run id is one plain directory name."""
    if not _RUN_ID.fullmatch(run_id):
        raise RunRefusedError(f"not a usable run id: {run_id!r}")
    return run_id


def free_bytes(path: Path) -> int:
    """Free space on the volume that holds ``path``, which need not exist yet."""
    while not path.exists():
        path = path.parent
    return shutil.disk_usage(path).free


def utc_now() -> datetime:
    return datetime.now(UTC)


def code_fingerprint() -> str:
    """Hash of the package's own source, recorded with every session."""
    package = Path(__file__).resolve().parents[1]
    hasher = hashlib.sha256()
    for path in sorted(package.rglob("*.py")):
        hasher.update(path.relative_to(package).as_posix().encode() + b"\0" + path.read_bytes())
    return hasher.hexdigest()


@dataclass(frozen=True)
class Host:
    """What a run takes from the machine it runs on. Tests replace it."""

    now: Now = utc_now
    free_bytes: FreeBytes = free_bytes


HOST = Host()


@dataclass(frozen=True)
class RunView:
    """A run as recorded, with its state as it really is."""

    run_dir: Path
    record: RunRecord
    state: RunState | Literal["unknown"]  # unknown: a real run another machine may hold

    @property
    def scope(self) -> Scope:
        return _scope(self.record.header)


def temporary_prefix(run_id: str) -> str:
    """Marks a run's unfinished files. "~" cannot be in a run id, so no prefix fits two runs."""
    return f".spike-a-{run_id}~"


def _store(run_dir: Path) -> DocumentStore:
    root = run_dir.parent.parent / "documents"
    return DocumentStore(root, temporary_prefix=temporary_prefix(run_dir.name))


def _scope(header: dict[str, Any]) -> Scope:
    raw: dict[str, Any] = dict(header["scope"])
    companies = tuple(
        SpikeCompany(c["ticker"], c["cik"], tuple(c["year_end_window"]), c["week_based"])
        for c in raw.pop("companies")
    )
    scope = Scope(companies=companies, **raw)
    return check_company_scope(scope) if _standing(header) else check_scope(scope)


def _standing(header: dict[str, Any]) -> bool:
    """Whether the installation's permission allowed the run, and not its own authorization."""
    return header.get("approval") == STANDING


class Backend(Protocol):
    """Where requests go: ``MockSec`` or ``RealSec``."""

    @property
    def mode(self) -> str: ...

    @property
    def fingerprint(self) -> str: ...

    def ledger_directory(self, root: Path) -> Path: ...

    def sleep(self, seconds: float) -> None: ...

    def wall(self, start: float) -> Callable[[], float]: ...

    def boot(self, start: float) -> BootClock: ...

    def ledger_exclusive(self) -> Exclusive | None: ...

    def run_exclusive(self, name: str) -> AbstractContextManager[object]: ...

    def session(
        self, identity: str, guard: CampaignGuard
    ) -> AbstractContextManager[SecGateway[Any]]: ...


_CAMPAIGN = re.compile(r"^[a-z0-9][a-z0-9-]{7,63}$")
MOCK_LEDGER_ID = "mock-ledger"


def check_campaign(campaign: str) -> str:
    if not _CAMPAIGN.fullmatch(campaign):
        raise RunRefusedError(f"not a usable campaign id: {campaign!r}")
    return campaign


def _mock_campaign(run_id: str) -> str:
    return f"mock-{re.sub(r'[^a-z0-9-]', '-', run_id.lower())}"[:64].ljust(8, "-")


def _preflight(
    identity: str | None, scope: Scope, root: Path, as_of: date, host: Host, mode: str
) -> str:
    """Refuse before anything is created: a bad identity (``IdentityError``), no space, or
    a cutoff that has not come yet, since nobody can know what will be filed until then."""
    parsed = SecIdentity.parse(identity)
    if mode == "real":
        require_real_identity(parsed)
    if as_of > host.now().date():
        raise RunRefusedError(f"the evidence cutoff {as_of} is in the future")
    free = host.free_bytes(root)
    if free < scope.min_free_bytes:
        raise RunRefusedError(f"{free} bytes free, {scope.min_free_bytes} required")
    return parsed.value


def _check_root(sec: Backend, root: Path) -> None:
    """A real run's root holds evidence: it must exist and pass the ledger directory's checks
    (``check_run_root``). Nothing chooses or creates it for a real run."""
    if sec.mode == "mock":
        return
    try:
        check_run_root(root)
    except SecRefusalError as exc:
        raise RunRefusedError(str(exc)) from None


@contextmanager
def _held(sec: Backend, run_dir: Path) -> Generator[Owner | None]:
    """The run, held exclusively: ``flock`` here, and the backend's lock for other machines
    (``flock`` does not reach from the Mac into a Docker Desktop container). Yields the
    check that the backend's lock is still held (``_owner``)."""
    with sec.run_exclusive(run_dir.name) as held, run_lock(run_dir):
        yield _owner(held)


def _owner(held: object) -> Owner | None:
    """How a journal proves, before each write, that the run lock is still this session's.

    The real backend's lock is a PostgreSQL session lock, released by the server when its
    connection dies: ``assert_held`` asks the server. ``flock`` cannot be lost while the
    process lives, and the mock's lock is ``flock`` only (``None``), so it needs no check.
    A lock that cannot be asked is refused, never trusted."""
    if held is None:
        return None
    check = getattr(held, "assert_held", None)
    if not callable(check):
        raise RunRefusedError("the run lock cannot be verified with its server")

    def owner() -> None:
        check()

    return owner


def _ledger(root: Path, sec: Backend, host: Host) -> SecLedger:
    """The SEC ledger. A mock creates its own; a real run never creates one.

    A real run's ledger is held under the lock shared by every machine that can reach it,
    and its boot clock must be readable before anything else happens.
    """
    try:
        directory = sec.ledger_directory(root.resolve())
    except SecRefusalError as exc:
        raise RunRefusedError(f"the SEC state directory: {exc}") from None
    exclusive = sec.ledger_exclusive()
    if sec.mode != "mock" and exclusive is None:
        raise RunRefusedError("a real run needs the ledger lock shared with other machines")
    try:
        ledger = SecLedger(directory, exclusive=exclusive)
    except LedgerMissingError:
        if sec.mode != "mock":
            raise
        try:
            ledger = SecLedger.create(directory, ledger_id=MOCK_LEDGER_ID)
        except LedgerRefusalError:  # another process created it meanwhile
            ledger = SecLedger(directory)
    start = max(host.now().timestamp(), ledger.state.last_at)
    ledger.wall, ledger.boot = sec.wall(start), sec.boot(start)
    if sec.mode != "mock":
        try:
            ledger.boot()
        except BootClockError as exc:
            raise RunRefusedError(f"no trusted boot clock: {exc}") from None
    return ledger


def _allowance(permission: Permission, ledger: SecLedger, host: Host) -> int:
    """How many requests the permission still allows, over the 24 hours before now."""
    permission.check(ledger.state)
    used = ledger.attempts_since((host.now() - timedelta(days=1)).timestamp())
    if used >= permission.daily_requests:
        raise RunRefusedError(
            f"{used} requests were sent in the last 24 hours, the most this installation allows"
        )
    return permission.daily_requests - used


def _grant(
    sec: Backend,
    authorization: Path | None,
    plan: dict[str, Any],
    host: Host,
    permission: Permission | None,
    ledger: SecLedger,
    run_id: str,
) -> Grant | None:
    if permission is not None:
        if authorization is not None or not _standing(plan):
            raise RunRefusedError("the installation's permission covers added companies only")
        left = _allowance(permission, ledger, host)
        if sec.mode == "mock":
            return None
        found = ledger.state.campaigns.get(str(plan["campaign_id"]))
        limit = min(plan["limits"]["campaign_requests"], left + (found.attempts if found else 0))
        return permission.grant(run_id, now=host.now(), limit=limit)
    if _standing(plan):
        raise RunRefusedError("the run belongs to wi add, which continues it")
    if sec.mode == "mock":
        if authorization is not None:
            raise RunRefusedError("a mock run takes no authorization")
        return None
    if authorization is None:
        raise RunRefusedError("a real run needs an authorization file")
    return load_authorization(authorization, plan, now=host.now())


def _claim(root: Path, mode: str) -> None:
    """A root holds runs of one mode only, so mock documents never sit with real ones."""
    marker = root.resolve() / "mode"
    if marker.exists():
        if marker.read_text().strip() != mode:
            raise RunRefusedError(f"{root} holds runs of another mode")
        return
    root.resolve().mkdir(parents=True, exist_ok=True)
    marker.write_text(mode + "\n")


def _create(root: Path, run_id: str) -> Path:
    run_dir = root.resolve() / "runs" / run_id
    try:
        run_dir.mkdir(parents=True)
    except FileExistsError:
        raise RunRefusedError(f"run {run_id} already exists; resume or inspect it") from None
    return run_dir


def _header(
    run_dir: Path, scope: Scope, as_of: date, sec: Backend, plan: dict[str, Any]
) -> dict[str, Any]:
    approval = {"approval": plan["approval"]} if "approval" in plan else {}
    return {
        **approval,
        "run_id": run_dir.name,
        "role": plan["role"],
        "mode": sec.mode,
        "campaign": plan["campaign_id"],
        "runner_version": RUNNER_VERSION,
        "scope": asdict(scope),
        "scope_fingerprint": scope.fingerprint,
        "as_of": str(as_of),
        "source_fingerprint": sec.fingerprint,
        "plan": plan,
        "plan_hash": plan_hash(plan),
    }


def _plan(
    sec: Backend,
    campaign: str,
    role: str,
    scope: Scope,
    as_of: date,
    ledger: SecLedger,
    parent: dict[str, Any] | None = None,
    *,
    standing: bool = False,
) -> dict[str, Any]:
    plan = execution_plan(
        mode=sec.mode,
        campaign=campaign,
        role=role,
        scope=scope,
        as_of=as_of,
        ledger_id=ledger.state.ledger_id,
        ledger_genesis=ledger.state.genesis if sec.mode == "real" else None,
        runner_version=RUNNER_VERSION,
        parent=parent,
    )
    return {**plan, "approval": STANDING} if standing else plan


def start_run(
    root: Path,
    sec: Backend,
    *,
    scope: Scope = SPIKE_A,
    as_of: date = CORPUS_AS_OF,
    identity: str | None = MOCK_IDENTITY,
    run_id: str | None = None,
    campaign: str | None = None,
    authorization: Path | None = None,
    permission: Permission | None = None,
    host: Host = HOST,
) -> RunView:
    """Create a primary run, which opens its campaign, and execute it.

    With the installation's ``permission`` the scope is one company of any kind."""
    if permission is None:
        check_scope(scope)
    else:
        check_company_scope(scope)
    _check_root(sec, root)
    declared = _preflight(identity, scope, root, as_of, host, sec.mode)
    run_id = check_run_id(run_id or f"{host.now():%Y%m%dT%H%M%S%fZ}")
    if campaign is None and sec.mode == "mock":
        campaign = _mock_campaign(run_id)
    if campaign is None:
        raise RunRefusedError("a real run needs a campaign id")
    check_campaign(campaign)
    if (root.resolve() / "runs" / run_id).exists():
        raise RunRefusedError(f"run {run_id} already exists; resume or inspect it")
    _claim(root, sec.mode)
    ledger = _ledger(root, sec, host)
    plan = _plan(sec, campaign, "primary", scope, as_of, ledger, standing=permission is not None)
    grant = _grant(sec, authorization, plan, host, permission, ledger, run_id)
    if campaign in ledger.state.campaigns:
        raise RunRefusedError(f"campaign {campaign} exists; a campaign has one primary run")
    with sec.run_exclusive(run_id) as held:  # before the directory exists: none left if busy
        run_dir = _create(root, run_id)
        with run_lock(run_dir):
            journal = Journal(run_dir, host.now, owner=_owner(held))
            journal.append("run_created", **_header(run_dir, scope, as_of, sec, plan))
            return _session(run_dir, journal, sec, scope, as_of, declared, host, ledger, grant)


@dataclass(frozen=True)
class Parent:
    """The completed primary run that a supplemental run extends. It is only read."""

    run_dir: Path
    record: RunRecord
    scope: Scope
    link: dict[str, Any]
    anchor: str  # the hash of its first event, which the SEC ledger knows it by

    @property
    def campaign(self) -> str:
        return str(self.record.header["campaign"])

    @property
    def basis(self) -> Basis:
        """Stage 1's NVIDIA documents, each verified against its hash."""
        documents, unreadable = primary_documents(self.record, self.scope, _store(self.run_dir))
        own = [rid for rid in unreadable if self.record.planned[rid].ticker == O18_TARGET.ticker]
        if own:
            raise RunRefusedError(f"stage 1's documents no longer verify: {', '.join(own)}")
        basis = basis_of(documents, self.record)
        if basis is None:
            raise RunRefusedError(f"{O18_TARGET.ticker} is not in the scope of stage 1")
        return basis


def _load_parent(runs: Path, run_id: str, mode: str, link: dict[str, Any] | None = None) -> Parent:
    """Read stage 1, and check that it is still the run that ``link`` points to.

    The link names the event that completed stage 1, by number and hash. The hash covers
    everything before it, so stage 1's history cannot change unnoticed. Reports written
    later add events after it and are allowed.
    """
    run_dir = runs / check_run_id(run_id)
    events = read_events(run_dir)
    record = replay(events)
    if record.header.get("role") != "primary" or record.header.get("mode") != mode:
        raise RunRefusedError(f"run {run_id} is not a primary run of this mode")
    if record.state != "completed":
        raise RunRefusedError(f"stage 1 must be completed first; run {run_id} is {record.state}")
    end = [e for e in events if e.event == "state"][-1]
    current = {
        "run_id": run_id,
        "completed_by_event": end.seq,
        "event_hash": end.hash,
        "as_of": record.header["as_of"],
        "runner_version": record.header["runner_version"],
    }
    if link is not None and link != current:
        raise RunRefusedError(f"run {run_id} is not the stage 1 this run was linked to")
    return Parent(run_dir, record, _scope(record.header), current, events[0].hash)


def _refuse_duplicate(runs: Path, parent: Parent, as_of: date) -> None:
    """One supplemental run at a time, none once the awaited filing was collected, and none
    whose cutoff is earlier than an earlier one's: what was known only grows.

    A later supplemental run is a new run with its own authorization, journal and outputs.
    It never writes into stage 1 or an earlier supplemental run, and its combined assessment
    covers stage 1 and itself only.
    """
    for run_dir in sorted(runs.iterdir()):
        try:
            other = replay(read_events(run_dir)) if run_dir != parent.run_dir else None
        except ManifestError:
            continue  # it cannot be continued, so it does not stand in the way
        if other is None or not other.supplemental or other.header["parent"] != parent.link:
            continue
        if date.fromisoformat(other.header["as_of"]) > as_of:
            raise RunRefusedError(
                f"supplemental run {run_dir.name} has the later cutoff "
                f"{other.header['as_of']}; a new one may not go back before it"
            )
        if other.state != "completed":
            if other.resumable:
                raise RunRefusedError(f"resume the supplemental run {run_dir.name} first")
        elif _collected_everything(other):
            raise RunRefusedError(f"run {run_dir.name} already collected the awaited filing")


def _collected_everything(record: RunRecord) -> bool:
    """Whether a supplemental run found its filings and holds the instance of each."""
    listed = {r.accession for r in record.planned.values() if r.kind == "index"}
    held = {
        record.planned[rid].accession
        for rid, outcome in record.outcomes.items()
        if outcome.status == "downloaded" and record.planned[rid].kind == "instance"
    }
    return bool(listed) and listed == held


def _target() -> dict[str, Any]:
    t = O18_TARGET
    return {
        "observation": t.observation,
        "ticker": t.ticker,
        "form": t.form,
        "fiscal_year": t.fiscal_year,
    }


def start_supplement(
    root: Path,
    parent_id: str,
    sec: Backend,
    *,
    as_of: date,
    identity: str | None = MOCK_IDENTITY,
    run_id: str | None = None,
    authorization: Path | None = None,
    host: Host = HOST,
) -> RunView:
    """Create stage 2 for a completed primary run, in its campaign, and execute it.

    It asks EDGAR's list whether NVIDIA's awaited annual report is there. If not, that is
    the run's result, and the observation stays pending.
    """
    _check_root(sec, root)
    runs = root.resolve() / "runs"
    parent = _load_parent(runs, parent_id, sec.mode)
    cutoff = date.fromisoformat(parent.link["as_of"])
    if as_of <= cutoff:
        raise RunRefusedError(f"stage 2 needs a cutoff after stage 1's, which is {cutoff}")
    basis = parent.basis
    if any(is_target(f.filing, O18_TARGET) for f in basis.company.filings):
        raise RunRefusedError("stage 1 already has the awaited filing; there is nothing to add")
    scope = check_scope(replace(parent.scope, companies=(basis.company.company,)))
    declared = _preflight(identity, scope, root, as_of, host, sec.mode)
    run_id = check_run_id(run_id or f"{host.now():%Y%m%dT%H%M%S%fZ}")
    _claim(root, sec.mode)
    ledger = _ledger(root, sec, host)
    plan = _plan(sec, parent.campaign, "supplemental", scope, as_of, ledger, parent.link)
    grant = _grant(sec, authorization, plan, host, None, ledger, run_id)
    with sec.run_exclusive(run_id) as held:  # from before creation to the session's end
        with _held(sec, parent.run_dir):  # so that two starts cannot both find no other run
            _refuse_duplicate(runs, parent, as_of)
            run_dir = _create(root, run_id)
            journal = Journal(run_dir, host.now, owner=_owner(held))
            header = _header(run_dir, scope, as_of, sec, plan)
            journal.append("run_created", **header, parent=parent.link, target=_target())
        with run_lock(run_dir):
            return _session(
                run_dir, journal, sec, scope, as_of, declared, host, ledger, grant, basis, parent
            )


def resume_run(
    run_dir: Path,
    sec: Backend,
    *,
    identity: str | None = MOCK_IDENTITY,
    authorization: Path | None = None,
    permission: Permission | None = None,
    host: Host = HOST,
) -> RunView:
    """Continue an eligible run from its journal, or raise ``RunRefusedError``.

    Everything is checked again: the plan (recomputed now, it must hash as before), the
    authorization for a real run, the campaign, and stage 1's link and documents.
    """
    run_dir = run_dir.resolve()
    _check_root(sec, run_dir.parent.parent)
    replay(read_events(run_dir))  # verified before the directory is touched
    with _held(sec, run_dir) as owner:
        record = replay(read_events(run_dir))
        header = record.header
        if header.get("mode") != sec.mode or header.get("runner_version") != RUNNER_VERSION:
            raise RunRefusedError("the run was made by another runner version or mode")
        if header.get("role") not in ("primary", "supplemental"):
            raise RunRefusedError("the run has no known role")
        if not record.resumable:
            why = record.stop_reason or ("http_403" if 403 in record.statuses else record.state)
            raise RunRefusedError(f"a run that ended with {why} cannot be resumed")
        try:
            scope = _scope(header)
            as_of = date.fromisoformat(header["as_of"])
            campaign = check_campaign(str(header["campaign"]))
        except (ScopeError, KeyError, TypeError, ValueError) as exc:
            raise RunRefusedError(f"the recorded scope is not usable: {exc}") from None
        if scope.fingerprint != header.get("scope_fingerprint"):
            raise RunRefusedError("the recorded scope does not match its fingerprint")
        if sec.fingerprint != header.get("source_fingerprint"):
            raise RunRefusedError("the documents on offer are not the ones the run began with")
        parent = _recorded_parent(run_dir, record) if record.supplemental else None
        basis = parent.basis if parent is not None else None
        if basis is not None and record.stage_1_documents not in ({}, basis.documents):
            raise RunRefusedError("stage 1's documents are not the ones this run began with")
        declared = _preflight(identity, scope, run_dir, as_of, host, sec.mode)
        ledger = _ledger(run_dir.parent.parent, sec, host)
        role = str(header["role"])
        link = parent.link if parent else None
        plan = _plan(sec, campaign, role, scope, as_of, ledger, link, standing=_standing(header))
        if plan_hash(plan) != header.get("plan_hash") or plan != header.get("plan"):
            raise RunRefusedError("the plan is no longer the one the run began with")
        grant = _grant(sec, authorization, plan, host, permission, ledger, run_dir.name)
        journal = Journal.recover(run_dir, host.now, owner)
        if journal.record.state == "running":
            detail = "the last session ended without recording how"
            journal.append("state", state="interrupted", detail=detail)
        return _session(
            run_dir, journal, sec, scope, as_of, declared, host, ledger, grant, basis, parent
        )


def describe_primary(
    sec: Backend, ledger: SecLedger, campaign: str, as_of: date, scope: Scope = SPIKE_A
) -> dict[str, Any]:
    """The plan a primary run would follow. Reads the ledger only; sends nothing."""
    return _plan(sec, campaign, "primary", check_scope(scope), as_of, ledger)


def describe_supplement(
    root: Path, sec: Backend, ledger: SecLedger, parent_id: str, as_of: date
) -> dict[str, Any]:
    """The plan of stage 2 for ``parent_id``. Reads files only; sends nothing."""
    parent = _load_parent(root.resolve() / "runs", parent_id, sec.mode)
    scope = check_scope(replace(parent.scope, companies=(parent.basis.company.company,)))
    return _plan(sec, parent.campaign, "supplemental", scope, as_of, ledger, parent.link)


def _recorded_parent(run_dir: Path, record: RunRecord) -> Parent:
    link: dict[str, Any] = record.header.get("parent") or {}
    if record.header.get("target") != _target() or "run_id" not in link:
        raise RunRefusedError("the supplemental run does not name its stage 1 or its target")
    parent = _load_parent(run_dir.parent, str(link["run_id"]), record.header["mode"], link)
    if parent.campaign != record.header.get("campaign"):
        raise RunRefusedError("stage 1 belongs to another campaign")
    return parent


def inspect_run(run_dir: Path, *, sec: Backend | None = None) -> RunView:
    """Read a run without changing it. A dead ``running`` session shows as interrupted.

    ``flock`` does not reach from the Mac into a Docker Desktop container, so a real session
    on the other side of a shared root holds only the PostgreSQL run lock. A real run shows
    as interrupted only when ``sec`` can take that lock, in the database of the SEC ledger
    the run was planned against; held, it shows as running; when either cannot be
    established, as ``unknown``. Nothing is written: the ledger is only read.
    """
    run_dir = run_dir.resolve()
    record = replay(read_events(run_dir))
    state = record.state
    if state is None:
        raise ManifestError("the journal records no state")
    if state == "running":
        return RunView(run_dir, record, _live_state(run_dir, record.header, sec))
    return RunView(run_dir, record, state)


def inspect_dependencies(view: RunView) -> dict[str, Any]:
    """What each filing of a primary run needs, and what the run holds of it, whatever its
    state. It reads the journal and the stored documents, and writes nothing."""
    if view.record.supplemental:
        raise RunRefusedError("stage 2 collects no schemas; look at its stage 1")
    store = _store(view.run_dir)
    documents, _ = primary_documents(view.record, view.scope, store)
    return dependency_report(documents, view.record, store)


def _live_state(
    run_dir: Path, header: dict[str, Any], sec: Backend | None
) -> Literal["running", "interrupted", "unknown"]:
    """Whether a session the journal records as running still holds the run anywhere."""
    if is_locked(run_dir):
        return "running"
    mode = header.get("mode")
    if mode == "mock":
        return "interrupted"
    if sec is None or sec.mode != mode:
        return "unknown"
    try:
        with sec.run_exclusive(run_dir.name) as held:
            if not _lock_reaches_run_ledger(run_dir, sec, header, held):
                return "unknown"
    except RunLockUnavailableError:
        return "unknown"
    except RunLockedError:
        return "running"
    return "interrupted"


def _lock_reaches_run_ledger(
    run_dir: Path, sec: Backend, header: dict[str, Any], held: object
) -> bool:
    """Whether ``held`` is in the database of the SEC ledger the run was planned against."""
    plan: dict[str, Any] = header.get("plan") or {}
    try:
        directory = sec.ledger_directory(run_dir.parent.parent)
        ledger_id, genesis, scope = ledger_identity(directory)
    except (SecRefusalError, ChainError, OSError, KeyError):
        return False
    if (ledger_id, genesis) != (plan.get("ledger_id"), plan.get("ledger_genesis")):
        return False
    return scope == str(getattr(held, "scope", None) or "")


def report_run(run_dir: Path, *, host: Host = HOST, sec: Backend | None = None) -> Path:
    """Write a new set of outputs from the stored documents. Nothing is downloaded.

    A report recovers the journal, setting aside an unfinished last line. For a real run, on
    a root another machine may share, that line could be an append still in progress there:
    so a real run is reported only under the real backend's cross-machine run lock. That
    lock excludes the other side only in the same database of the same cluster, so before
    any recovery the run's own SEC ledger is opened, as a resume does: it refuses a lock
    from another database (``ledger_lock_scope``), and a ledger the run was not planned
    against is refused here.
    """
    run_dir = run_dir.resolve()
    mode = replay(read_events(run_dir)).header.get("mode")
    if mode != "mock" and (sec is None or sec.mode != mode):
        raise RunRefusedError(
            f"a {mode} run is reported only under the run lock shared with other machines"
        )
    with _held(sec, run_dir) if sec is not None else run_lock(run_dir) as owner:
        if sec is not None and mode != "mock":
            _check_run_ledger(run_dir, sec, host)
        journal = Journal.recover(run_dir, host.now, owner)
        if journal.record.state in ("planned", "running"):
            raise RunRefusedError("the run has not ended; resume it first")
        if _standing(journal.record.header):
            raise RunRefusedError("a run of wi add writes no report")
        return _outputs(run_dir, journal, _scope(journal.record.header))


def _check_run_ledger(run_dir: Path, sec: Backend, host: Host) -> None:
    """Refuse, writing nothing to the run, unless this machine reaches the SEC ledger the run
    was planned against, under that ledger's database (checked when it is opened)."""
    plan: dict[str, Any] = replay(read_events(run_dir)).header.get("plan") or {}
    state = _ledger(run_dir.parent.parent, sec, host).state
    if (state.ledger_id, state.genesis) != (plan.get("ledger_id"), plan.get("ledger_genesis")):
        raise RunRefusedError("the run was planned against another SEC ledger")


def _session(
    run_dir: Path,
    journal: Journal,
    sec: Backend,
    scope: Scope,
    as_of: date,
    identity: str,
    host: Host,
    ledger: SecLedger,
    grant: Grant | None,
    basis: Basis | None = None,
    parent: Parent | None = None,
) -> RunView:
    """One session. ``basis`` and ``parent`` are stage 1's part, for a supplemental run."""
    store = _store(run_dir)
    header = journal.record.header
    try:
        campaign = ledger.join(
            campaign=header["campaign"],
            run=run_dir.name,
            role=header["role"],
            mode=sec.mode,
            anchor=read_events(run_dir)[0].hash,
            plan_hash=header["plan_hash"],
            grant=grant,
            limit=scope.max_requests,
            parent=(parent.link["run_id"], parent.anchor) if parent else None,
        )
    except LedgerRefusalError as exc:
        raise RunRefusedError(f"the SEC ledger refuses this run: {exc}") from None
    entry = campaign.runs[run_dir.name]
    record = journal.record
    if not record.answered <= entry.attempts <= record.attempts:
        raise RunRefusedError(
            f"the journal ({record.attempts} attempts, {record.answered} answered) and the "
            f"SEC ledger ({entry.attempts} attempts) disagree"
        )
    if grant is not None:
        journal.append(
            "authorized",
            authorization_id=grant.id,
            digest=grant.digest,
            expires_at=grant.expires_at,
            limit=grant.limit,
        )
    if basis is not None and not journal.record.stage_1_documents:
        journal.append("stage_1_documents", documents=basis.documents)
    journal.append(
        "state",
        state="running",
        code_sha256=code_fingerprint(),
        python_version=platform.python_version(),
    )
    if removed := store.remove_own_temporary_files():
        journal.append("temporary_files_removed", files=removed)
    guard = CampaignGuard(ledger, header["campaign"], run_dir.name)
    try:
        with sec.session(identity, guard) as gateway:
            fetcher = Fetcher(
                gateway,
                journal,
                scope,
                store,
                lambda request, data: validate_document(scope, request, data),
                free_bytes=host.free_bytes,
                sleep=sec.sleep,
            )
            try:
                fetcher.transport.check_disk()
                source = _Execution(journal, scope, store, fetcher.fetch, guard.remaining)
                if basis is None:
                    walk(scope, as_of, source)
                else:
                    basis.walk(as_of, source)
            finally:
                fetcher.close()
    except StopExecution as stop:
        journal.append("state", state="stopped", reason=stop.reason, detail=stop.detail)
    except SecRefusalError as refusal:  # the gateway could not be opened: nothing was sent
        journal.append("state", state="stopped", reason="gateway_refused", detail=str(refusal))
    except KeyboardInterrupt:
        journal.append("state", state="interrupted", detail="interrupted by the operator")
        raise
    except ManifestError:
        raise  # the journal cannot be trusted to take another event
    except Exception as exc:
        journal.append("state", state="failed", detail=f"internal error: {type(exc).__name__}")
        raise
    else:
        failed = journal.record.count("failed")
        if failed:
            journal.append("state", state="failed", detail=f"{failed} downloads failed")
        else:
            journal.append("state", state="completed")
    if not _standing(header):
        _outputs(run_dir, journal, scope)
    return inspect_run(run_dir)


@contextmanager
def errand(
    root: Path,
    sec: Backend,
    *,
    name: str,
    urls: Sequence[str],
    limit: int,
    identity: str | None,
    permission: Permission,
    host: Host = HOST,
) -> Generator[SecGateway[Any]]:
    """A gateway for a few requests that belong to no company's run: SEC's list of tickers, or
    its standard definitions. The ledger records it as a campaign of its own, with ``urls`` as
    its plan, so the budget, the pauses and the daily number hold here too."""
    declared = SecIdentity.parse(identity)
    if sec.mode == "real":
        require_real_identity(declared)
    _check_root(sec, root)
    _claim(root, sec.mode)
    ledger = _ledger(root, sec, host)
    limit = min(limit, _allowance(permission, ledger, host))
    run = check_campaign(f"{name}-{host.now():%Y%m%d-%H%M%S-%f}")
    digest = plan_hash({"errand": name, "urls": list(urls)})
    grant = permission.grant(run, now=host.now(), limit=limit) if sec.mode == "real" else None
    try:
        ledger.join(
            campaign=run,
            run=run,
            role="primary",
            mode=sec.mode,
            anchor=digest,
            plan_hash=digest,
            grant=grant,
            limit=limit,
        )
    except LedgerRefusalError as exc:
        raise RunRefusedError(f"the SEC ledger refuses the request: {exc}") from None
    with sec.session(declared.value, CampaignGuard(ledger, run, run)) as gateway:
        yield gateway


def _outputs(run_dir: Path, journal: Journal, scope: Scope) -> Path:
    numbers = [int(p.name.removeprefix("outputs-")) for p in run_dir.glob("outputs-[0-9]*")]
    directory = run_dir / f"outputs-{max(numbers, default=0) + 1:03d}"
    journal.check_owner()  # before any output file is written
    record, store = journal.record, _store(run_dir)
    if record.supplemental:
        parent = _recorded_parent(run_dir, record)
        if parent.basis.documents != record.stage_1_documents:
            raise RunRefusedError("stage 1's documents are not the ones this run began with")
        stage_1 = (parent.run_dir.name, parent.record, parent.scope)
        files = write_supplemental_outputs(directory, run_dir.name, record, scope, store, stage_1)
    else:
        files = write_primary_outputs(directory, run_dir.name, record, scope, store)
    journal.append("outputs", directory=directory.name, files=files)
    return directory


class _Execution:
    """The ``Source`` that downloads (see ``walk``)."""

    def __init__(
        self,
        journal: Journal,
        scope: Scope,
        store: DocumentStore,
        fetch: Callable[[PlannedRequest], str],
        remaining: Callable[[], int],
    ) -> None:
        self._journal = journal
        self._scope = scope
        self._store = store
        self._fetch = fetch
        self._remaining = remaining
        self._failures = 0

    @property
    def _record(self) -> RunRecord:
        return self._journal.record

    def _outcome(self, request: PlannedRequest) -> Outcome | None:
        return self._record.outcomes.get(request.id)

    def plan(self, phase: str, requests: Sequence[PlannedRequest], gaps: Sequence[Gap]) -> None:
        planned = (tuple(requests), tuple(gaps))
        if phase in self._record.phases:
            if self._record.phases[phase] != planned:
                detail = f"phase {phase} no longer gives the recorded plan"
                raise StopExecution("plan_diverged", detail)
            return
        self._journal.append(
            "planned",
            phase=phase,
            requests=[r.as_json() for r in requests],
            gaps=[g.as_json() for g in gaps],
        )

    def _pending(self) -> int:
        done = ("downloaded", "missing")
        return sum(
            1
            for rid in self._record.planned
            if (o := self._record.outcomes.get(rid)) is None or o.status not in done
        )

    def _allowed(self) -> int:
        """Attempts this run may still make, by its own limit and by the campaign's."""
        return min(self._scope.max_requests - self._record.attempts, self._remaining())

    def weigh(self, unlisted: Sequence[str], unread: int, more: int | None) -> None:
        """Record what the whole plan costs. ``least`` counts the attempts made and one for
        each planned request without an answer; ``most`` adds all that unread schemas can ask
        for. Repeats come on top of both. Only ``least`` ever stops a run, in ``obtain``."""
        attempts = self._record.attempts
        least = attempts + self._pending()
        found = {
            "least": least,
            "most": None if more is None else least + more,
            "limit": max(attempts + self._allowed(), 0),
            "unlisted": list(unlisted),
            "unread": unread,
        }
        if found != self._record.bounds:
            self._journal.append("bounds", **found)

    def _require_budget(self) -> None:
        """Stop before spending requests on a plan that is certain not to fit the limit. Each
        pending request takes an attempt or more, and no unread schema is counted."""
        pending, allowed = self._pending(), self._allowed()
        if pending > allowed:
            detail = (
                f"{pending} more requests are certain to be needed, "
                f"{max(allowed, 0)} left in run and campaign"
            )
            raise StopExecution("request_budget", detail)

    def obtain(self, requests: Sequence[PlannedRequest]) -> None:
        self._require_budget()
        for request in requests:
            self._obtain(request)

    def _obtain(self, request: PlannedRequest) -> None:
        outcome = self._outcome(request)
        if outcome is not None and outcome.status == "missing":
            return
        if outcome is not None and outcome.status == "downloaded" and outcome.sha256 is not None:
            try:
                self._store.verify(outcome.sha256, byte_size=outcome.byte_size)
            except CorruptDocumentError as exc:
                raise StopExecution("store_corrupt", f"{request.id}: {exc}") from None
            except DocumentNotFoundError:
                self._journal.append("document_lost", request=request.id, sha256=outcome.sha256)
            else:
                self._journal.append("reused", request=request.id, sha256=outcome.sha256)
                return
        result = self._fetch(request)
        self._failures = self._failures + 1 if result == "failed" else 0
        if self._failures >= MAX_CONSECUTIVE_FAILURES:
            detail = f"{self._failures} downloads failed in a row, the last was {request.id}"
            raise StopExecution("repeated_failures", detail)
        new, lost = self._outcome(request), self._record.lost.get(request.id)
        if lost and request.accession and new and new.sha256 not in (None, lost):
            detail = f"{request.id} was {lost} and is now {new.sha256}: filings do not change"
            raise StopExecution("plan_diverged", detail)

    def document(self, request: PlannedRequest) -> bytes | None:
        outcome = self._outcome(request)
        if outcome is None or outcome.status != "downloaded" or outcome.sha256 is None:
            return None
        return self._store.read(outcome.sha256)

    def missing(self, request: PlannedRequest) -> bool:
        outcome = self._outcome(request)
        return outcome is not None and outcome.status == "missing"


def list_runs(root: Path) -> list[Path]:
    return sorted(p for p in (root / "runs").glob("*") if p.is_dir())
