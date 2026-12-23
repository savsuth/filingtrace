"""The ``wi`` commands of the product pipeline. None of them contacts SEC.

Only ``--ai`` sends anything anywhere: the fact sheet, to the Anthropic API.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from weekly_intel.db.runs import runtime_provenance
from weekly_intel.db.session import create_db_engine
from weekly_intel.document_store import DocumentStore
from weekly_intel.ingest.filings import SYNTHETIC_CIK_PREFIX, read_packages
from weekly_intel.llm.gateway import ModelGateway, anthropic_transport
from weekly_intel.logging_setup import configure_logging
from weekly_intel.pipeline import MixedDataError, Pipeline, last_full_week
from weekly_intel.publish.briefing import Published
from weekly_intel.reports import coverage_report
from weekly_intel.settings import Settings, load_settings
from weekly_intel.synthetic.dataset import write_dataset

AddParser = Callable[..., argparse.ArgumentParser]


@contextmanager
def _pipeline() -> Generator[tuple[Pipeline, Settings]]:
    settings = load_settings()
    configure_logging(settings.log_level)
    engine = create_db_engine(settings.database_url)
    try:
        # The configuration directory sits in the repository, or in the image beside it.
        provenance = runtime_provenance(engine, Path(__file__).resolve().parents[3])
        store = DocumentStore(settings.documents_dir)
        yield (
            Pipeline(engine, store, settings.config_dir, provenance, settings.taxonomies_dir),
            settings,
        )
    finally:
        engine.dispose()


def _today() -> date:
    return datetime.now(UTC).date()


def _monday(value: str) -> date:
    day = date.fromisoformat(value)
    if day.isoweekday() != 1:
        raise argparse.ArgumentTypeError(f"{value} is not a Monday")
    return day


def _gateway(pipeline: Pipeline, args: argparse.Namespace) -> ModelGateway | None:
    return ModelGateway(pipeline.engine, anthropic_transport()) if args.ai else None


def _report(briefing: Published, out: str | None) -> None:
    state = "written" if briefing.created else "unchanged, already stored"
    print(f"ok: briefing for {briefing.week_start}, revision {briefing.revision}: {state}")
    if out:
        Path(out).write_text(briefing.markdown, encoding="utf-8")
        print(f"ok: Markdown written to {out}")


def cmd_ingest(args: argparse.Namespace) -> int:
    with _pipeline() as (pipeline, _):
        added = pipeline.ingest(Path(args.source), today=args.until or _today())
    print(f"ok: {added} new filings")
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    with _pipeline() as (pipeline, _):
        summary = pipeline.extract(retry_failed=args.retry_failed)
    print(
        f"ok: {summary.extracted} filings read ({summary.incomplete} with unread facts), "
        f"{summary.failed} failed"
    )
    return 0


def cmd_compute(_: argparse.Namespace) -> int:
    with _pipeline() as (pipeline, _settings):
        written = pipeline.compute()
    print(
        "ok: " + ", ".join(f"{count} {name.replace('_', ' ')}" for name, count in written.items())
    )
    return 0


def cmd_review(_: argparse.Namespace) -> int:
    with _pipeline() as (pipeline, _settings):
        print(f"ok: {pipeline.review_hypotheses()} hypothesis events added")
    return 0


def cmd_briefing(args: argparse.Namespace) -> int:
    with _pipeline() as (pipeline, _):
        week = args.week or last_full_week(_today())
        _report(pipeline.briefing(week, gateway=_gateway(pipeline, args)), args.out)
    return 0


def cmd_weekly(args: argparse.Namespace) -> int:
    with _pipeline() as (pipeline, _):
        week = args.week or last_full_week(_today())
        _report(pipeline.weekly(week, gateway=_gateway(pipeline, args)), args.out)
    return 0


def cmd_coverage(_: argparse.Namespace) -> int:
    with _pipeline() as (pipeline, _settings):
        print(coverage_report(pipeline.engine, pipeline.universe))
    return 0


def cmd_synthetic_write(args: argparse.Namespace) -> int:
    settings = load_settings()
    out = Path(args.out)
    count = write_dataset(out, settings.config_dir / "metrics.yaml")
    print(f"ok: {count} SYNTHETIC filings written to {out}")
    print(f"next: WI_CONFIG_DIR={out / 'config'} wi synthetic load --data {out}")
    return 0


def cmd_synthetic_load(args: argparse.Namespace) -> int:
    """Replay the dataset week by week, so each briefing knows only what had been filed."""
    filings = Path(args.data) / "filings"
    accepted = [d.package.accepted_at.date() for d in read_packages(filings)]
    with _pipeline() as (pipeline, _):
        if not all(c.cik.startswith(SYNTHETIC_CIK_PREFIX) for c in pipeline.universe.companies):
            raise MixedDataError("set WI_CONFIG_DIR to the synthetic dataset's config directory")
        for monday in sorted({day - timedelta(days=day.weekday()) for day in accepted}):
            pipeline.ingest(filings, today=monday + timedelta(days=6))
            _report(pipeline.weekly(monday), None)
    return 0


def _add_week_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--week", type=_monday, help="its Monday (default: the last full week)")
    parser.add_argument("--out", help="also write the Markdown to this file")
    parser.add_argument(
        "--ai",
        action="store_true",
        help="add interpretations: sends the fact sheet to the Anthropic API, which bills it",
    )


def add_product_commands(add_parser: AddParser) -> None:
    ingest = add_parser("ingest", help="record filing packages from a directory")
    ingest.add_argument("--from", dest="source", required=True, help="<cik>/<accession>/ packages")
    ingest.add_argument("--until", type=date.fromisoformat, help="ignore later acceptance dates")
    ingest.set_defaults(func=cmd_ingest)

    extract = add_parser("extract-facts", help="read stored filings into facts")
    extract.add_argument("--retry-failed", action="store_true", help="read failed filings again")
    extract.set_defaults(func=cmd_extract)

    add_parser(
        "compute", help="derived quarters, coverage and metrics from stored facts"
    ).set_defaults(func=cmd_compute)
    add_parser(
        "review-hypotheses", help="judge tracked hypotheses on new metric values"
    ).set_defaults(func=cmd_review)
    add_parser("coverage", help="what is known, and what is not, for every company").set_defaults(
        func=cmd_coverage
    )

    briefing = add_parser("briefing", help="publish one week's briefing")
    _add_week_options(briefing)
    briefing.set_defaults(func=cmd_briefing)
    weekly = add_parser(
        "weekly", help="extract, compute, review hypotheses and publish the last full week"
    )
    _add_week_options(weekly)
    weekly.set_defaults(func=cmd_weekly)

    synthetic = add_parser("synthetic", help="the invented dataset, for development")
    actions = synthetic.add_subparsers(dest="action", required=True)
    write = actions.add_parser("write", help="write its config and filings to a directory")
    write.add_argument("--out", required=True)
    write.set_defaults(func=cmd_synthetic_write)
    load = actions.add_parser("load", help="replay it into an empty database, week by week")
    load.add_argument("--data", required=True, help="the directory `synthetic write` made")
    load.set_defaults(func=cmd_synthetic_load)
