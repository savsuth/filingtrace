"""The ``wi`` command line. Pipeline stages are added from M1 onward."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import text

from weekly_intel.api.app import openapi_document
from weekly_intel.db.config_snapshots import export_snapshot
from weekly_intel.db.session import create_db_engine
from weekly_intel.onboard.cli import add_onboard_commands
from weekly_intel.onboard.site import create_site
from weekly_intel.pipeline import MixedDataError, UniverseNotLoadedError
from weekly_intel.product_cli import add_product_commands, watch_storage
from weekly_intel.settings import load_settings
from weekly_intel.spike_a.cli import add_spike_a_actions
from weekly_intel.universe import load_universe


def _config_dir() -> Path:
    return Path(os.environ.get("WI_CONFIG_DIR", "config"))


def cmd_config_check(_: argparse.Namespace) -> int:
    universe = load_universe(_config_dir())
    groups = len(universe.peer_groups)
    print(f"ok: {len(universe.enabled)} enabled companies, {groups} peer groups")
    return 0


def cmd_config_export(args: argparse.Namespace) -> int:
    engine = create_db_engine(load_settings().database_url)
    out = Path(args.out)
    with engine.connect() as connection:
        export_snapshot(connection, int(args.snapshot), out)
    engine.dispose()
    print(f"ok: config snapshot {args.snapshot} written to {out}")
    return 0


def cmd_db_check(_: argparse.Namespace) -> int:
    engine = create_db_engine(load_settings().database_url)
    with engine.connect() as connection:
        version = connection.execute(text("SHOW server_version")).scalar_one()
        revision = connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one_or_none()
    print(f"ok: PostgreSQL {version}, schema revision {revision}")
    return 0


def cmd_openapi(args: argparse.Namespace) -> int:
    described = create_site(None).openapi() if args.manage else openapi_document()
    document = json.dumps(described, indent=2, sort_keys=True) + "\n"
    if args.out:
        Path(args.out).write_text(document, encoding="utf-8")
    else:
        sys.stdout.write(document)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wi", description="weekly-intel command line")
    commands = parser.add_subparsers(dest="command", required=True)

    config = commands.add_parser("config", help="configuration commands")
    config_sub = config.add_subparsers(dest="action", required=True)
    config_sub.add_parser("check", help="validate config/*.yaml").set_defaults(
        func=cmd_config_check
    )
    export = config_sub.add_parser("export", help="write a stored config snapshot to a directory")
    export.add_argument("--snapshot", required=True, type=int, help="config_snapshot id")
    export.add_argument("--out", required=True, help="directory to write the files into")
    export.set_defaults(func=cmd_config_export)

    db = commands.add_parser("db", help="database commands")
    db_sub = db.add_subparsers(dest="action", required=True)
    db_sub.add_parser("check", help="connect and report the schema revision").set_defaults(
        func=cmd_db_check
    )

    spike = commands.add_parser(
        "spike-a",
        help="the Spike A runner: the offline mock by default; SEC only with --real",
        description=(
            "Spike A runs against the offline mock by default. --real sends to SEC, and is "
            "refused without --authorization FILE, written by a person for the exact plan, "
            "and the installation's SEC ledger (docs/spikes/real-execution.md)."
        ),
    )
    add_spike_a_actions(spike, _config_dir)

    openapi = commands.add_parser("openapi", help="write the OpenAPI document")
    openapi.add_argument("--out", help="file to write (default: stdout)")
    openapi.add_argument("--manage", action="store_true", help="of the management service")
    openapi.set_defaults(func=cmd_openapi)

    add_product_commands(commands.add_parser)
    add_onboard_commands(commands.add_parser)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        code = int(args.func(args))
    except (MixedDataError, UniverseNotLoadedError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    if getattr(args, "stores", False):
        watch_storage()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
