"""``wi setup``, ``wi add``, ``wi remove``, ``wi check``, ``wi watch`` and ``wi manage``: a person's
own copy, kept up to date.

``wi setup`` asks for the contact that SEC requires and for the owner's agreement, once.
``wi add`` then needs a ticker and nothing else. ``wi check`` looks for new filings now;
``wi watch`` stays running and looks once a day. ``wi manage`` does the same, and serves what the
site needs to do all of this from the browser.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from sqlalchemy.exc import SQLAlchemyError

from weekly_intel.chained_log import ChainError
from weekly_intel.collect.campaign import SecLedger
from weekly_intel.collect.refusal import SecRefusalError
from weekly_intel.collect.sec import IdentityError, SecIdentity, require_real_identity
from weekly_intel.collect.sec_state import synced_folders
from weekly_intel.onboard.add import (
    YEARS,
    Added,
    AddError,
    BusyError,
    Installation,
    add_company,
    remove_company,
)
from weekly_intel.onboard.definitions import DownloadError
from weekly_intel.onboard.directory import CompanyNotFoundError
from weekly_intel.onboard.door import Door
from weekly_intel.onboard.permission import (
    DAILY_REQUESTS,
    MAX_DAILY_REQUESTS,
    STATEMENT,
    PermissionMissingError,
    read_permission,
    write_permission,
    write_private,
)
from weekly_intel.onboard.scope import MAX_YEARS
from weekly_intel.onboard.site import Copy, create_site
from weekly_intel.onboard.update import Checked, check_for_filings
from weekly_intel.onboard.watch import record_check, summary, watch
from weekly_intel.onboard.worker import Worker, notes
from weekly_intel.onboard.workspace import WorkspaceError, create_workspace, require_own
from weekly_intel.product_cli import AddParser, open_pipeline
from weekly_intel.settings import Settings, load_settings
from weekly_intel.spike_a.cli import installation_ledger
from weekly_intel.spike_a.runner import RunRefusedError
from weekly_intel.universe import load_universe

CONTACT = "sec-contact"
# The product's own configuration: in the repository, or where the Dockerfile puts it.
_CHECKOUT = Path(__file__).resolve().parents[4] / "config"
PRODUCT = _CHECKOUT if _CHECKOUT.is_dir() else Path("/app/config")
Ask = Callable[[str], str]


def contact(settings: Settings) -> str | None:
    """The declared contact: WI_SEC_USER_AGENT, or what ``wi setup`` recorded."""
    if settings.sec_user_agent:
        return settings.sec_user_agent
    try:
        return (settings.data_dir / CONTACT).read_text("utf-8").strip()
    except FileNotFoundError:
        return None


def set_up(settings: Settings, ask: Ask, *, daily_requests: int = DAILY_REQUESTS) -> bool:
    """Contact, agreement, ledger, configuration. False if the person did not agree."""
    _check_places(settings)
    print(STATEMENT)
    print(f"At most {daily_requests} requests are sent in any 24 hours.\n")
    known = contact(settings)
    declared = known or f"{ask('Your name: ').strip()} {ask('Your email address: ').strip()}"
    identity = require_real_identity(SecIdentity.parse(declared))
    if ask('Type "yes" to agree: ').strip().lower() != "yes":
        return False
    _agreed(settings, identity, daily_requests)
    return True


def _agreed(settings: Settings, identity: SecIdentity, daily_requests: int) -> None:
    """What setup writes, after the person agreed."""
    for directory in (settings.data_dir, settings.data_dir / "collection"):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if contact(settings) is None:
        write_private(settings.data_dir / CONTACT, identity.value + "\n")
    ledger = _ledger()
    write_permission(
        settings.data_dir, ledger.state, now=datetime.now(UTC), daily_requests=daily_requests
    )
    create_workspace(settings.config_dir, PRODUCT)


def set_up_from_site(settings: Settings, name: str, email: str) -> None:
    """As ``set_up``. The page showed the statement, and the person agreed there."""
    _check_places(settings)
    declared = contact(settings) or f"{name.strip()} {email.strip()}"
    try:
        identity = require_real_identity(SecIdentity.parse(declared))
    except IdentityError:
        raise WorkspaceError(
            "Enter a name and an email address that SEC can reach, in unaccented letters"
        ) from None
    _agreed(settings, identity, DAILY_REQUESTS)


def _check_places(settings: Settings) -> None:
    """Refuse now what ``wi add`` would refuse later."""
    data = settings.data_dir.resolve()
    for folder in synced_folders(Path.home()):
        if data.is_relative_to(folder.resolve()):
            raise WorkspaceError(
                f"{data} is inside {folder}, which may be copied to a cloud service. "
                "Set WI_DATA to a folder outside it"
            )
    if (settings.config_dir / "universe.yaml").exists():
        require_own(settings.config_dir)


def _ledger() -> SecLedger:
    try:
        return installation_ledger()[1]
    except SecRefusalError as found:  # none yet, or one that is not usable
        try:
            return installation_ledger(create=True)[1]
        except SecRefusalError as exc:
            raise (found if exc.reason == "ledger_exists" else exc) from None


def cmd_setup(args: argparse.Namespace) -> int:
    settings = load_settings()
    try:
        agreed = set_up(settings, input, daily_requests=args.daily_requests)
    except (SecRefusalError, ChainError, WorkspaceError, OSError) as exc:
        return _refuse(str(exc))
    except (EOFError, KeyboardInterrupt):
        return _refuse("setup was not finished")
    if not agreed:
        return _refuse("nothing was permitted, and nothing was changed")
    print("ok: ready. Add a company with: wi add TICKER")
    return 0


PROBLEMS = (
    AddError,
    BusyError,
    ChainError,
    CompanyNotFoundError,
    DownloadError,
    PermissionMissingError,
    RunRefusedError,
    SecRefusalError,
    WorkspaceError,
)
TRY_AGAIN = (*PROBLEMS, SQLAlchemyError, OSError)  # after these, another attempt can succeed


@contextmanager
def installation(settings: Settings) -> Generator[Installation]:
    require_own(settings.config_dir)  # before the database is needed
    read_permission(settings.data_dir)
    real, _ = installation_ledger()
    with open_pipeline() as (pipeline, _):
        if "WI_LOG_LEVEL" not in os.environ:  # a person reads this, line by line
            logging.getLogger().setLevel(logging.WARNING)
        yield Installation(
            pipeline=pipeline,
            sec=real,
            data=settings.data_dir.resolve(),
            product=PRODUCT,
            identity=contact(settings),
        )


def cmd_add(args: argparse.Namespace) -> int:
    try:
        with installation(load_settings()) as at:
            added = add_company(at, args.company, years=args.years)
    except PROBLEMS as exc:
        return _refuse(str(exc))
    print(render(added))
    return 0 if added.filings > added.unread else 1


def cmd_remove(args: argparse.Namespace) -> int:
    try:
        with installation(load_settings()) as at:
            remove_company(at, args.ticker)
    except PROBLEMS as exc:
        return _refuse(str(exc))
    print(f"ok: {args.ticker.upper()} is no longer shown or checked. Its filings are kept")
    return 0


def cmd_check(_: argparse.Namespace) -> int:
    settings = load_settings()
    try:
        with installation(settings) as at:
            checked = check_for_filings(at)
    except PROBLEMS as exc:
        return _refuse(str(exc))
    record_check(settings.data_dir, datetime.now(UTC), complete=not checked.failed)
    print(summary(checked))
    return 1 if checked.failed else 0


def _say(line: str) -> None:
    print(line, flush=True)


def _set_up(settings: Settings) -> str | None:
    """What setup still lacks, if anything."""
    try:
        require_own(settings.config_dir)
        read_permission(settings.data_dir)
    except (WorkspaceError, PermissionMissingError) as exc:
        return str(exc)
    return None


def _watch(
    settings: Settings, check: Callable[[], Checked], sleep: Callable[[float], None]
) -> None:
    def ready() -> str | None:
        if missing := _set_up(settings):
            return missing
        return None if load_universe(settings.config_dir).companies else "no company was added yet"

    watch(
        settings.data_dir,
        check,
        ready,
        now=lambda: datetime.now(UTC),
        sleep=sleep,
        say=_say,
        problems=TRY_AGAIN,
    )


def cmd_watch(_: argparse.Namespace) -> int:
    settings = load_settings()

    def check() -> Checked:
        with installation(settings) as at:  # opened anew each day, so nothing goes stale
            return check_for_filings(at, say=_say)

    with contextlib.suppress(KeyboardInterrupt):
        _watch(settings, check, time.sleep)
    return 0


def own_copy(settings: Settings, worker: Worker) -> Copy:
    def listed() -> list[tuple[str, str]]:
        return [(c.ticker, c.name) for c in load_universe(settings.config_dir).companies]

    return Copy(
        data=settings.data_dir,
        worker=worker,
        door=Door(
            bound_to=settings.http_bind,
            password=settings.owner_password,
            now=lambda: datetime.now(UTC),
        ),
        missing=lambda: _set_up(settings) is not None,
        contact_known=lambda: contact(settings) is not None,
        listed=listed,
        set_up=lambda name, email: set_up_from_site(settings, name, email),
        refusals=(*PROBLEMS, OSError),
        daily_requests=DAILY_REQUESTS,
    )


def cmd_manage(args: argparse.Namespace) -> int:
    settings = load_settings()
    worker = Worker(lambda: installation(settings), TRY_AGAIN, _say)
    try:
        site = create_site(own_copy(settings, worker))
    except ValueError as exc:
        return _refuse(str(exc))
    server = uvicorn.Server(
        uvicorn.Config(site, host=args.host, port=args.port, log_level="warning")
    )
    broken: list[Exception] = []

    def work() -> None:
        try:
            _watch(settings, worker.check, worker.wait)
        except Exception as exc:  # without this thread nothing is done: stop, and say so
            logging.getLogger(__name__).exception("the background work stopped")
            broken.append(exc)
        server.should_exit = True

    # As when the computer is switched off: what this thread was doing continues next time.
    threading.Thread(target=work, daemon=True).start()
    server.run()
    return 1 if broken else 0


def render(added: Added) -> str:
    state = "added" if added.new else "up to date with what was downloaded"
    lines = [
        f"ok: {added.name} ({added.ticker}) is {state}",
        f"  {added.facts} figures read and {added.values} measures calculated, over all quarters",
        *(f"  {line}" for line in notes(added)),
    ]
    if added.unread:
        lines.append("  wi coverage says why")
    return "\n".join(lines)


def _refuse(message: str) -> int:
    print(f"refused: {message}", file=sys.stderr)
    return 1


def _years(value: str) -> int:
    if not (value.isascii() and value.isdigit() and 1 <= int(value) <= MAX_YEARS):
        raise argparse.ArgumentTypeError(f"give 1 to {MAX_YEARS} years")
    return int(value)


def _daily(value: str) -> int:
    if not (value.isascii() and value.isdigit() and 1 <= int(value) <= MAX_DAILY_REQUESTS):
        raise argparse.ArgumentTypeError(f"give 1 to {MAX_DAILY_REQUESTS} requests")
    return int(value)


def add_onboard_commands(add_parser: AddParser) -> None:
    setup = add_parser("setup", help="once: your contact for SEC, and your agreement to download")
    setup.add_argument(
        "--daily-requests",
        type=_daily,
        default=DAILY_REQUESTS,
        help="most requests to SEC in 24 hours; a company takes about 60 (default: %(default)s)",
    )
    setup.set_defaults(func=cmd_setup)
    add = add_parser("add", help="add a company: its filings, figures and measures")
    add.add_argument("company", help="its ticker, or its SEC number (CIK)")
    add.add_argument(
        "--years", type=_years, default=YEARS, help="years of history (default: %(default)s)"
    )
    add.set_defaults(func=cmd_add, stores=True)
    remove = add_parser("remove", help="take a company off the list; its filings are kept")
    remove.add_argument("ticker")
    remove.set_defaults(func=cmd_remove, stores=True)
    check = add_parser("check", help="look for new filings of the added companies now")
    check.set_defaults(func=cmd_check, stores=True)
    watching = add_parser("watch", help="stay running, and look for new filings once a day")
    watching.set_defaults(func=cmd_watch)
    manage = add_parser("manage", help="as watch, and serve what the site's own pages need")
    manage.add_argument("--host", default="127.0.0.1", help="default: %(default)s")
    manage.add_argument("--port", type=int, default=8100, help="default: %(default)s")
    manage.set_defaults(func=cmd_manage)
