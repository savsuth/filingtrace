"""``wi spike-a``: the Spike A runner. Mock by default; real only with an authorization.

``run`` (stage 1), ``supplement`` (stage 2) and ``resume`` need ``--mock`` or ``--real``.
``--real`` also needs ``--authorization FILE``, which a person writes for exactly one plan,
and the settings of a real run (database, SEC identity, SEC ledger). Nothing here writes an
authorization or sends a request without one. ``plan``, ``dry-run``, ``describe-plan``,
``inspect``, ``dependencies``, ``report``, ``ledger`` and ``revoke`` never send anything.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import sys
from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import NoReturn

from pydantic import ValidationError

from weekly_intel.collect.campaign import SecLedger
from weekly_intel.collect.refusal import SecRefusalError
from weekly_intel.collect.sec import IdentityError
from weekly_intel.collect.sec_state import check_new_state_dir
from weekly_intel.settings import load_settings
from weekly_intel.spike_a.authorization import AuthorizationError, plan_hash, template
from weekly_intel.spike_a.budget import budget, expected
from weekly_intel.spike_a.dependencies import bounds_line, lines, totals
from weekly_intel.spike_a.journal import ManifestError, RunLockedError, read_events, replay
from weekly_intel.spike_a.mock_sec import (
    CORPUS_AS_OF,
    STAGE_2_AS_OF,
    MockSec,
    synthetic_corpus,
)
from weekly_intel.spike_a.pilot import SCOPES, SIX_COMPANIES
from weekly_intel.spike_a.real_sec import RealSec
from weekly_intel.spike_a.report import BANNER, banner, latest_summary, result, summary, verdict
from weekly_intel.spike_a.runner import (
    Host,
    RunRefusedError,
    RunView,
    check_campaign,
    check_run_id,
    describe_primary,
    describe_supplement,
    inspect_dependencies,
    inspect_run,
    list_runs,
    report_run,
    resume_run,
    start_run,
    start_supplement,
    utc_now,
)
from weekly_intel.spike_a.scope import (
    FORMS,
    O18_TARGET,
    SPIKE_A,
    Scope,
    ScopeError,
    check_universe,
    companyfacts_url,
    submissions_url,
)
from weekly_intel.spike_a.walk import DryRun
from weekly_intel.universe import load_universe

DEFAULT_ROOT = "data/spike-a-mock"
REAL_EXECUTION_DISABLED = (
    "real SEC execution needs --real and --authorization FILE, written by a person for this "
    "exact plan, and never together with --mock (docs/spikes/real-execution.md)"
)
ROOT_ENV = "WI_SPIKE_A_ROOT"  # the root of real runs; there is no default (real-execution.md 6.2)
_REFUSALS = (
    AuthorizationError,
    IdentityError,
    ManifestError,
    RunLockedError,
    RunRefusedError,
    ScopeError,
    SecRefusalError,
    ValidationError,
)


def _evidence(view: RunView) -> None:
    """The evidence per observation. A run that completed has not thereby answered it."""
    recorded = latest_summary(view.run_dir, view.record)
    if recorded is None:
        print("evidence:   no readable report; use the report command")
        return
    groups: dict[str, list[str]] = {}
    for oid, row in recorded["observations"].items():
        groups.setdefault(row["completion"], []).append(oid)
    for completion in ("complete", "partial", "pending", "unresolved"):
        found = sorted(groups.get(completion, []), key=lambda oid: int(oid[1:]))
        print(f"evidence:   {completion}: {', '.join(found) or 'none'}")


def _limits(scope: Scope) -> None:
    print(
        f"request limit:    {scope.max_requests} for the run and for all runs of its campaign "
        "together (every redirect and retry counts)"
    )
    print(f"file limit:       {scope.max_file_bytes} bytes")
    most = scope.max_requests * scope.max_file_bytes / 1e9
    print(f"download limit:   {most:g} GB, if every request brought the largest file allowed")
    print(f"free disk needed: {scope.min_free_bytes} bytes, checked throughout")
    print("real execution:   only with --real and an authorization for the exact plan")


def _refuse(message: str) -> int:
    print(f"refused: {message}", file=sys.stderr)
    return 2


def _root(args: argparse.Namespace, *, real: bool | None = None) -> Path:
    """The run directory, which must stay clear of the real document store.

    A mock root defaults to ``data/spike-a-mock``. A real root is never chosen for the
    operator: it is ``--root`` or ``WI_SPIKE_A_ROOT``, absolute, and the runner checks it.
    """
    if getattr(args, "real", False) if real is None else real:
        given = args.root or os.environ.get(ROOT_ENV)
        if not given:
            raise RunRefusedError(
                f"a real run needs --root or {ROOT_ENV}: an existing, local, unsynced "
                "directory of mode 700"
            )
        if not Path(given).is_absolute():
            raise RunRefusedError(f"the root of real runs must be an absolute path, not {given}")
        root = Path(given).resolve()
    else:
        root = Path(args.root or DEFAULT_ROOT).resolve()
    documents = Path(os.environ.get("WI_DOCUMENTS_DIR", "data/documents")).resolve()
    if root == documents or documents in root.parents or root in documents.parents:
        raise RunRefusedError("the mock's directory must be apart from the document store")
    return root


def _run_dir(args: argparse.Namespace) -> Path:
    return _root(args) / "runs" / check_run_id(args.run)


def cmd_plan(args: argparse.Namespace) -> int:
    scope = SCOPES[args.scope]
    print(f"companies: {', '.join(c.ticker for c in scope.companies)}")
    print(f"filings:   {', '.join(FORMS)} of the last {scope.quarters} quarters per company")
    print("fixed requests:")
    for company in scope.companies:
        print(f"  R1 {submissions_url(company.cik)}")
        print(f"  R2 {companyfacts_url(company.cik)}")
    if scope == SPIKE_A:
        t = O18_TARGET
        year = f"fiscal {t.fiscal_year}"
        print(f"stage 2:   {t.observation} waits for {t.ticker}'s {t.form} for {year}")
        print(
            f"           (year end expected {t.expected_year_end}; only the filing can confirm it)"
        )
    print("derived from the documents (see dry-run): older submissions pages, then for each")
    print("filing its listing, instance, schemas and definition linkbase, any other linkbase its")
    print("schemas need for facts, and every linkbase of the latest reports")
    filings = scope.quarters * len(scope.companies)
    print(f"estimate for {filings} filings without amendments or older submissions pages:")
    print("\n".join(expected(filings, pages=0, scope=scope).lines()))
    worst = expected(filings, pages=0, unstated=True, scope=scope)
    print(f"if no schema said what its linkbases hold: {worst.planned} requests in stage 1. A run")
    print("reads every listing and schema first, about two requests a filing, and stops before the")
    print("large files only if what is certain by then no longer fits")
    _limits(scope)
    return 0


def cmd_dry_run(args: argparse.Namespace) -> int:
    if not args.mock:
        return _refuse("only the mock's documents are available; use --mock")
    scope = SCOPES[args.scope]
    plan = DryRun(scope, CORPUS_AS_OF, synthetic_corpus())
    print(BANNER)
    kinds = Counter((r.ticker, r.kind) for r in plan.requests)
    for company in scope.companies:
        window = plan.windows[company.ticker]
        own = ", ".join(f"{k} {n}" for (t, k), n in kinds.items() if t == company.ticker)
        print(f"{company.ticker}: {len(window.filings)} filings ({own})")
        if args.list:
            for filing in window.filings:
                print(f"  {filing.accession} {filing.form} for {filing.report_date}")
    if args.list:
        for request in plan.requests:
            print(f"  {request.id} {request.url}")
    print(f"planned requests: {len(plan.requests)}, gaps: {len(plan.gaps)}, sent: 0")
    print("exact for these documents, if nothing is repeated:")
    print("\n".join(budget(plan.requests, scope).lines()))
    _limits(scope)
    return 0


def _show(view: RunView) -> int:
    info = summary(view.run_dir.name, view.record, view.scope)
    requests, documents = info["requests"], info["documents"]
    print(banner(view.record.header["mode"]))
    print(f"run:        {view.run_dir}")
    print(f"campaign:   {view.record.header['campaign']}")
    parent = info["parent"]
    print(f"role:       {info['role']}" + (f" to run {parent['run_id']}" if parent else ""))
    print(f"cutoff:     filings made before {info['as_of']}")
    print(f"state:      {view.state} after {view.record.sessions} session(s)")
    if view.state == "unknown":
        print(
            "            its journal says running; whether a session on another machine "
            "holds it could not be checked (the run lock in the SEC ledger's database)"
        )
    if view.record.stop_reason:
        print(f"stopped by: {view.record.stop_reason}")
    if view.record.detail:
        print(f"detail:     {view.record.detail}")
    if view.state not in ("running", "unknown"):
        print(f"result:     {verdict(view.record)}")
    if view.record.bounds:
        print(f"plan cost:  {bounds_line(view.record.bounds)}")
    print(f"companies:  {', '.join(info['companies'])}")
    print(f"filings:    {info['filings']}")
    print(
        f"requests:   {requests['attempts']} attempted of {requests['limit']} allowed, "
        f"{requests['planned']} planned"
    )
    print(
        f"documents:  {documents['downloaded']} downloaded, {documents['missing']} missing, "
        f"{documents['failed']} failed, {documents['reused']} reused"
    )
    print(f"gaps:       {len(info['gaps'])}")
    for gap in info["gaps"][:20]:
        print(f"  {gap['ticker']} {gap['accession'] or ''} {gap['code']}: {gap['detail']}")
    _evidence(view)
    resumable = view.record.resumable and view.state not in ("running", "unknown")
    print(f"resumable:  {'yes' if resumable else 'no'}")
    _limits(view.scope)
    return 0 if view.state == "completed" else 1


def _terminated(*_: object) -> NoReturn:
    raise KeyboardInterrupt


def _execute(run: Callable[[], RunView]) -> int:
    signal.signal(signal.SIGTERM, _terminated)
    try:
        return _show(run())
    except KeyboardInterrupt:
        print("interrupted: use inspect to see whether the run can resume", file=sys.stderr)
        return 130


def _real(args: argparse.Namespace) -> tuple[RealSec, str | None]:
    """The real backend from the settings, for a command given ``--real`` explicitly."""
    if args.mock or args.authorization is None:
        raise RunRefusedError("--real needs --authorization FILE, and excludes --mock")
    settings = load_settings()
    return _real_backend(), settings.sec_user_agent


def _real_backend() -> RealSec:
    settings = load_settings()
    return RealSec(
        settings.database_url,
        settings.sec_state_dir,
        sync_exception=settings.sec_state_sync_exception,
    )


def _installation_ledger(*, create: bool = False) -> tuple[RealSec, SecLedger]:
    """The installation's ledger, after its directory passed every check, under the lock
    shared with other machines. ``create`` makes the directory (mode 700) and the ledger."""
    real = _real_backend()
    if create:
        exception = load_settings().sec_state_sync_exception
        check_new_state_dir(real.configured_directory, exception=exception)
        with contextlib.suppress(OSError):  # the check below says what is wrong
            real.configured_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = real.ledger_directory(Path())
    exclusive = real.ledger_exclusive()
    if create:
        SecLedger.create(directory, exclusive=exclusive)
    return real, SecLedger(directory, exclusive=exclusive)


def _mode(args: argparse.Namespace) -> str | None:
    """Mock unless ``--real`` is given. Anything mixed or ambiguous is refused."""
    if args.real:
        return None if args.mock else "real"
    return "mock" if args.authorization is None else None


def cmd_run(args: argparse.Namespace) -> int:
    mode = _mode(args)
    if mode is None:
        return _refuse(REAL_EXECUTION_DISABLED)
    root, scope = _root(args), SCOPES[args.scope]
    if mode == "mock":
        sec = MockSec(synthetic_corpus())
        return _execute(
            lambda: start_run(root, sec, scope=scope, run_id=args.run_id, campaign=args.campaign)
        )
    real, identity = _real(args)
    if args.campaign is None or args.as_of is None:
        return _refuse("--real needs --campaign and --as-of")
    return _execute(
        lambda: start_run(
            root,
            real,
            scope=scope,
            as_of=args.as_of,
            identity=identity,
            run_id=args.run_id,
            campaign=args.campaign,
            authorization=args.authorization,
        )
    )


def _mock_host(day: date) -> Host:
    """The machine's clock, or the day after ``day`` if that is later: the mock's future."""
    earliest = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
    return Host(now=lambda: max(utc_now(), earliest))


def cmd_supplement(args: argparse.Namespace) -> int:
    mode = _mode(args)
    if mode is None:
        return _refuse(REAL_EXECUTION_DISABLED)
    if mode == "real":
        real, identity = _real(args)
        if args.as_of is None:
            return _refuse("--real needs --as-of")
        root = _root(args)
        return _execute(
            lambda: start_supplement(
                root,
                args.parent,
                real,
                as_of=args.as_of,
                identity=identity,
                run_id=args.run_id,
                authorization=args.authorization,
            )
        )
    root, day = _root(args), args.mock_date
    run_id = args.run_id or f"stage-2-{utc_now():%Y%m%dT%H%M%S%fZ}"
    sec = MockSec(synthetic_corpus(as_of=day))
    print(f"the mock pretends that it is after {day}")
    return _execute(
        lambda: start_supplement(
            root, args.parent, sec, as_of=day, run_id=run_id, host=_mock_host(day)
        )
    )


def cmd_resume(args: argparse.Namespace) -> int:
    mode = _mode(args)
    if mode is None:
        return _refuse(REAL_EXECUTION_DISABLED)
    run_dir = _run_dir(args)
    if mode == "real":
        real, identity = _real(args)
        return _execute(
            lambda: resume_run(run_dir, real, identity=identity, authorization=args.authorization)
        )
    recorded = date.fromisoformat(inspect_run(run_dir).record.header["as_of"])
    sec = MockSec(synthetic_corpus(as_of=recorded))
    return _execute(lambda: resume_run(run_dir, sec, host=_mock_host(recorded)))


def cmd_describe_plan(args: argparse.Namespace) -> int:
    """The plan a real run would follow, its hash, and a non-authorizing template."""
    real, ledger = _installation_ledger()
    if args.parent is None:
        if args.campaign is None:
            return _refuse("a primary plan needs --campaign")
        plan = describe_primary(
            real, ledger, check_campaign(args.campaign), args.as_of, SCOPES[args.scope]
        )
    else:
        plan = describe_supplement(_root(args, real=True), real, ledger, args.parent, args.as_of)
    print(json.dumps({"plan": plan, "plan_hash": plan_hash(plan)}, indent=2, sort_keys=True))
    print("A template for the authorization. It authorizes nothing as it stands:")
    print(json.dumps(template(plan), indent=2, sort_keys=True))
    return 0


def cmd_ledger(args: argparse.Namespace) -> int:
    _, ledger = _installation_ledger(create=args.create)
    state = ledger.state
    print(f"ledger:     {state.ledger_id} in {ledger.directory}")
    print(f"genesis:    {state.genesis}")
    wait, unmeasured = ledger.pause()
    if unmeasured:
        shown = "recorded on another boot or with no boot clock: the next request waits 600 s"
    else:
        shown = f"{wait:.0f} s more" if wait > 0 else "no"
    print(f"paused:     {shown}")
    print(f"unanswered: {len(state.unanswered)}")
    for name, found in sorted(state.campaigns.items()):
        print(
            f"campaign {name} ({found.mode}): {found.attempts} of {found.limit} attempts, "
            f"runs {', '.join(found.runs)}"
        )
    print(f"revoked:    {', '.join(sorted(state.revoked)) or 'none'}")
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    _installation_ledger()[1].revoke(args.authorization_id)
    print(f"revoked: {args.authorization_id}")
    return 0


def _inspector() -> Callable[[Path], RealSec | None]:
    """For each run, the backend that can ask other machines whether a real run is live: the
    real one, made once from the settings; None for a mock run, or if it cannot be made, so
    a real run's state then shows as unknown, never as interrupted."""
    made: list[RealSec | None] = []

    def backend(run_dir: Path) -> RealSec | None:
        if replay(read_events(run_dir)).header.get("mode") != "real":
            return None
        if not made:
            try:
                made.append(_real_backend())
            except ValueError:  # no usable settings
                made.append(None)
        return made[0]

    return backend


def cmd_inspect(args: argparse.Namespace) -> int:
    root = _root(args)
    backend = _inspector()
    if args.run is not None:
        run_dir = _run_dir(args)
        _show(inspect_run(run_dir, sec=backend(run_dir)))
        return 0
    for run_dir in list_runs(root):
        try:
            view = inspect_run(run_dir, sec=backend(run_dir))
            parent = view.record.header.get("parent")
            link = f" (supplemental to {parent['run_id']})" if parent else ""
            closed = result(view.record) == "closed_incomplete"
            print(f"{run_dir.name}: {view.state}{', closed incomplete' if closed else ''}{link}")
        except ManifestError as exc:
            print(f"{run_dir.name}: unreadable ({exc})")
    return 0


def cmd_dependencies(args: argparse.Namespace) -> int:
    """Whether the filings' dependencies are held, from a run in any state. Sends nothing."""
    run_dir = _run_dir(args)
    view = inspect_run(run_dir, sec=_inspector()(run_dir))
    found = inspect_dependencies(view)
    if args.json:
        print(json.dumps(found, indent=2, sort_keys=True))
        return 0
    count, filings = totals(found["filings"]), found["filings"]
    print(banner(found["mode"]))
    print(f"run:        {view.run_dir}")
    print(f"state:      {view.state}" + (f" ({view.record.detail})" if view.record.detail else ""))
    if view.state not in ("running", "unknown"):
        print(f"result:     {verdict(view.record)}")
    if found["bounds"]:
        print(f"plan cost:  {bounds_line(found['bounds'])}")
    print(
        f"filings:    {len(filings)}: {count['complete']} complete, "
        f"{len(count['incomplete'])} incomplete, {len(count['unsupported'])} with constructs "
        "that are not supported"
    )
    for line in lines(filings):
        print(line)
    standard = sorted({d for f in filings for d in f["standard_documents"]})
    print(f"standard documents the schemas name, for a person to supply: {len(standard)}")
    for name in standard:
        print(f"  {name}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    run_dir = _run_dir(args)
    real = inspect_run(run_dir).record.header.get("mode") == "real"
    print(report_run(run_dir, sec=_real_backend() if real else None))
    return 0


def add_spike_a_actions(spike: argparse.ArgumentParser, config_dir: Callable[[], Path]) -> None:
    actions = spike.add_subparsers(dest="action", required=True)

    def add(
        name: str, func: Callable[[argparse.Namespace], int], help_text: str
    ) -> argparse.ArgumentParser:
        def guarded(args: argparse.Namespace) -> int:
            try:
                check_universe(SPIKE_A, load_universe(config_dir()))
                return func(args)
            except _REFUSALS as exc:
                return _refuse(str(exc))

        parser = actions.add_parser(name, help=help_text)
        parser.set_defaults(func=guarded)
        return parser

    def add_root(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--root", help="directory for runs and documents")

    def add_scope(parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--scope",
            choices=sorted(SCOPES),
            default=SIX_COMPANIES,
            help="what a primary run collects (default: %(default)s)",
        )

    def add_mode(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--mock", action="store_true", help="the synthetic SEC (default)")
        parser.add_argument(
            "--real", action="store_true", help="send to SEC: needs --authorization"
        )
        parser.add_argument(
            "--authorization", type=Path, help="the authorization file for this exact plan"
        )

    add_scope(add("plan", cmd_plan, "show a scope and its limits"))
    dry = add("dry-run", cmd_dry_run, "list the requests a run would make, sending none")
    dry.add_argument("--mock", action="store_true", help="plan from the synthetic documents")
    dry.add_argument("--list", action="store_true", help="list every filing and request")
    add_scope(dry)
    run = add("run", cmd_run, "stage 1: execute a primary run")
    add_scope(run)
    add_mode(run)
    run.add_argument("--run-id", help="name of the run (default: the time)")
    run.add_argument("--campaign", help="the campaign the run opens (required with --real)")
    run.add_argument("--as-of", type=date.fromisoformat, help="cutoff, YYYY-MM-DD (--real)")
    add_root(run)
    supplement = add("supplement", cmd_supplement, "stage 2: extend a completed run for O18")
    supplement.add_argument("parent", help="run id of stage 1")
    add_mode(supplement)
    supplement.add_argument("--as-of", type=date.fromisoformat, help="cutoff (--real)")
    supplement.add_argument(
        "--mock-date",
        type=date.fromisoformat,
        default=STAGE_2_AS_OF,
        help="the day to pretend it is, as YYYY-MM-DD (default: after the synthetic 10-K)",
    )
    supplement.add_argument("--run-id", help="name of the run (default: the time)")
    add_root(supplement)
    resume = add("resume", cmd_resume, "continue an interrupted, failed or resumable run")
    resume.add_argument("run", help="run id")
    add_mode(resume)
    add_root(resume)
    describe = add(
        "describe-plan", cmd_describe_plan, "show a real plan and its hash; sends nothing"
    )
    add_scope(describe)
    describe.add_argument("--campaign", help="the campaign a primary run would open")
    describe.add_argument("--parent", help="stage 1's run id, for a supplemental plan")
    describe.add_argument("--as-of", type=date.fromisoformat, required=True, help="cutoff")
    describe.add_argument("--root", help="directory of stage 1 (for --parent)")
    ledger = add("ledger", cmd_ledger, "show the SEC ledger: budgets, pauses, revocations")
    ledger.add_argument("--create", action="store_true", help="create it if there is none")
    revoke = add("revoke", cmd_revoke, "revoke an authorization; it only removes permission")
    revoke.add_argument("authorization_id")
    inspect = add("inspect", cmd_inspect, "show a run, or list them all")
    inspect.add_argument("run", nargs="?", help="run id")
    add_root(inspect)
    needs = add("dependencies", cmd_dependencies, "show what each filing needs and what is held")
    needs.add_argument("run", help="run id")
    needs.add_argument("--json", action="store_true", help="everything, as in dependencies.json")
    add_root(needs)
    report = add("report", cmd_report, "write new outputs from a run's stored documents")
    report.add_argument("run", help="run id")
    add_root(report)
