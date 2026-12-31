"""The ``wi`` commands of the product pipeline. None of them contacts SEC.

Only ``--ai`` sends anything anywhere: the fact sheet or the report, to the Anthropic API.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from weekly_intel import storage
from weekly_intel.analyze.compute import enabled_companies
from weekly_intel.analyze.config import load_metrics
from weekly_intel.db.runs import runtime_provenance
from weekly_intel.db.session import create_db_engine
from weekly_intel.document_store import DocumentStore
from weekly_intel.extract.taxonomy_library import (
    TaxonomyLibrary,
    TaxonomyLibraryError,
    add_documents,
)
from weekly_intel.ingest.bridge import BridgeError, assess, read_collection, write_packages
from weekly_intel.ingest.filings import SYNTHETIC_CIK_PREFIX, FilingPackageError, read_packages
from weekly_intel.llm.gateway import (
    ModelGateway,
    ModelOutputError,
    ModelUnavailableError,
    anthropic_transport,
    has_credentials,
)
from weekly_intel.logging_setup import configure_logging
from weekly_intel.pipeline import MixedDataError, Pipeline, last_full_week
from weekly_intel.publish.briefing import Published
from weekly_intel.publish.company import NotesError, company_report, load_notes
from weekly_intel.publish.factsheet import build_fact_sheet
from weekly_intel.publish.format import count_of
from weekly_intel.reason.synthesis import BRIEFING, REPORT, question
from weekly_intel.reports import coverage_report
from weekly_intel.settings import Settings, load_settings
from weekly_intel.spike_a.scope import SPIKE_A
from weekly_intel.synthetic.dataset import write_dataset
from weekly_intel.universe import load_universe
from weekly_intel.universe_report import render_universe
from weekly_intel.validate.config import EvidenceFileError, load_expected, load_rules
from weekly_intel.validate.crosscheck import render_cross_checks
from weekly_intel.validate.evidence import EvidenceError
from weekly_intel.validate.people import begin_reviews, check_file, submit
from weekly_intel.validate.printed import PrintedError, transcribe, write_transcription
from weekly_intel.validate.report import render, render_reconciliation
from weekly_intel.validate.template import TemplateError, render_template, write_template

AddParser = Callable[..., argparse.ArgumentParser]


@contextmanager
def open_pipeline() -> Generator[tuple[Pipeline, Settings]]:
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


def _measured(settings: Settings) -> storage.Report:
    """What is on disk; without the database's part if it does not answer."""
    engine = create_db_engine(settings.database_url)
    try:
        return storage.measure(settings, engine, _today())
    except OperationalError:
        return storage.measure(settings, None, _today())
    finally:
        engine.dispose()


def cmd_storage(_: argparse.Namespace) -> int:
    settings = load_settings()
    report, history = _measured(settings), list[storage.Sample]()
    try:
        if settings.data_dir.is_dir():
            history = storage.record(settings.data_dir / storage.HISTORY, report)
        else:
            print(f"growth is not recorded: {settings.data_dir} does not exist (WI_DATA)")
    except (OSError, storage.HistoryError) as exc:
        print(f"growth is not recorded: {exc}")
    print(storage.render(report, history), end="")
    return 0


def watch_storage() -> None:
    """After a command that stores something: today's sample, and what nears a limit.

    The command has done its work by now, so a failure here is reported and changes nothing.
    """
    try:
        settings = load_settings()
        report = _measured(settings)
        for item in storage.warnings(report):
            print(f"storage: {item}", file=sys.stderr)
        if settings.data_dir.is_dir():
            storage.record(settings.data_dir / storage.HISTORY, report)
    except ValidationError:  # its text can hold the database's password
        print("storage was not measured: a WI_ setting is missing or not valid", file=sys.stderr)
    except (OSError, SQLAlchemyError, storage.HistoryError) as exc:
        print(f"storage was not measured: {type(exc).__name__}: {exc}", file=sys.stderr)


def _today() -> date:
    return datetime.now(UTC).date()


def _monday(value: str) -> date:
    day = date.fromisoformat(value)
    if day.isoweekday() != 1:
        raise argparse.ArgumentTypeError(f"{value} is not a Monday")
    return day


def _publish(
    pipeline: Pipeline,
    args: argparse.Namespace,
    publish: Callable[[date, ModelGateway | None], Published],
) -> int:
    """With ``--ai`` and no usable model, the week is published without it: 1, and why."""
    week = args.week or last_full_week(_today())
    code = 0
    try:
        gateway = ModelGateway(pipeline.engine, anthropic_transport()) if args.ai else None
        briefing = publish(week, gateway)
    except (ModelUnavailableError, ModelOutputError) as exc:
        print(f"no interpretation was added: {exc}", file=sys.stderr)
        briefing, code = pipeline.briefing(week), 1
    _report(briefing, args.out)
    return code


def _report(briefing: Published, out: str | None) -> None:
    state = "written" if briefing.created else "unchanged, already stored"
    print(f"ok: briefing for {briefing.week_start}, revision {briefing.revision}: {state}")
    if out:
        Path(out).write_text(briefing.markdown, encoding="utf-8")
        print(f"ok: Markdown written to {out}")


def cmd_ingest(args: argparse.Namespace) -> int:
    with open_pipeline() as (pipeline, _):
        added = pipeline.ingest(Path(args.source), today=args.until or _today())
    print(f"ok: {added} new filings")
    return 0


def cmd_bridge_inspect(args: argparse.Namespace) -> int:
    """What a run holds for ingestion, and whether each filing could be read. No database."""
    collection = read_collection(Path(args.run))
    library = TaxonomyLibrary.open(load_settings().taxonomies_dir)
    print(f"run {collection.run_id}: {collection.mode}, {collection.state}")
    print(f"standard taxonomies: {len(library)} documents, {library.origin or 'none supplied'}")
    not_supplied: set[str] = set()
    for filing in collection.filings:
        package = filing.package
        found = assess(collection, filing, library)
        not_supplied.update(found.not_supplied)
        print(
            f"{filing.ticker:>6}  {package.form:<6} {package.period_of_report}  "
            f"{package.accession_no}  {found.text}"
        )
        if filing.not_collected:
            print(f"{'':>8}listed but not collected: {', '.join(filing.not_collected)}")
    if not_supplied:
        print("standard documents to supply with wi taxonomy add (they may name more):")
        for location in sorted(not_supplied):
            print(f"  {location}")
    if collection.refusal is not None:
        print(f"cannot be packaged: {collection.refusal}")
    return 0


def cmd_bridge_package(args: argparse.Namespace) -> int:
    collection = read_collection(Path(args.run))
    try:
        written = write_packages(collection, Path(args.out))
    except (BridgeError, FilingPackageError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    for state in ("written", "extended", "unchanged"):
        print(f"ok: {sum(1 for s in written.values() if s == state)} packages {state}")
    for filing in collection.filings:
        if filing.package.unavailable is not None:
            print(
                f"unavailable: {filing.ticker} {filing.package.accession_no}: "
                f"{filing.package.unavailable}"
            )
    print(f"next: wi ingest --from {args.out}")
    return 0


def cmd_taxonomy_add(args: argparse.Namespace) -> int:
    root = load_settings().taxonomies_dir
    try:
        added = add_documents(root, Path(args.source), args.base_url)
    except TaxonomyLibraryError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print(f"ok: {added} new documents, {len(TaxonomyLibrary.open(root))} in {root}")
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    with open_pipeline() as (pipeline, _):
        summary = pipeline.extract(retry_failed=args.retry_failed)
    print(
        f"ok: {summary.extracted} filings read ({summary.incomplete} with unread facts), "
        f"{summary.failed} failed"
    )
    return 0


def cmd_compute(_: argparse.Namespace) -> int:
    with open_pipeline() as (pipeline, _settings):
        written = pipeline.compute()
    print(
        "ok: " + ", ".join(f"{count} {name.replace('_', ' ')}" for name, count in written.items())
    )
    return 0


def cmd_review(_: argparse.Namespace) -> int:
    with open_pipeline() as (pipeline, _settings):
        print(f"ok: {pipeline.review_hypotheses()} hypothesis events added")
    return 0


def cmd_briefing(args: argparse.Namespace) -> int:
    with open_pipeline() as (pipeline, _):
        return _publish(
            pipeline, args, lambda week, gateway: pipeline.briefing(week, gateway=gateway)
        )


def cmd_weekly(args: argparse.Namespace) -> int:
    with open_pipeline() as (pipeline, _):
        return _publish(
            pipeline, args, lambda week, gateway: pipeline.weekly(week, gateway=gateway)
        )


def cmd_ai_check(args: argparse.Namespace) -> int:
    """What ``--ai`` would send for a week. Sends nothing; 1 if nobody is signed in."""
    with open_pipeline() as (pipeline, _), pipeline.engine.connect() as connection:
        week = args.week or last_full_week(_today())
        sheet = build_fact_sheet(connection, pipeline.metrics, week, pipeline.comparison)
    request = BRIEFING.request(question(sheet))
    size = len(json.dumps(request.body()))
    found = has_credentials()
    print(f"model            {request.model}, effort {request.effort}")
    print(f"prompt           {BRIEFING.version} (briefing), {REPORT.version} (company report)")
    print(f"week             {week}: {count_of(len(sheet['filings']), 'filing')}")
    print(f"request          about {size // 4000 + 1} thousand tokens, one more if claims fail")
    print(f"answer           at most {request.max_tokens} tokens")
    print(f"credentials      {'found' if found else 'none found'}")
    print("Nothing was sent.")
    return 0 if found else 1


def cmd_coverage(_: argparse.Namespace) -> int:
    with open_pipeline() as (pipeline, _settings):
        print(coverage_report(pipeline.engine, pipeline.universe))
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    """0 if nothing is contradicted. Missing evidence is reported, and is not an error."""
    try:
        with open_pipeline() as (pipeline, _settings):
            report, rules = pipeline.validate(Path(args.evidence))
    except EvidenceFileError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    markdown = render(report, rules)
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "validation.json").write_text(report.as_json(), encoding="utf-8")
        (out / "validation.md").write_text(markdown, encoding="utf-8")
        beside = render_reconciliation(report, rules)
        (out / "reconciliation.md").write_text(beside, encoding="utf-8")
        print(f"ok: validation.md, reconciliation.md and validation.json written to {out}")
    else:
        print(markdown, end="")
    for item in report.void_reviews:
        print(f"review out of date: {item}", file=sys.stderr)
    for item in report.contradictions:
        print(f"contradicted: {item}", file=sys.stderr)
    return 1 if report.contradictions else 0


def cmd_transcription_template(args: argparse.Namespace) -> int:
    evidence = Path(args.evidence)
    try:
        with open_pipeline() as (pipeline, _), pipeline.engine.connect() as connection:
            given = Path(args.out) if args.out else None
            ticker, form = render_template(
                connection,
                args.accession,
                load_rules(pipeline.config_dir),
                pipeline.metrics,
                evidence=evidence,
                page=args.page,
                comparatives=args.comparatives,
                path=given,
            )
        out = given or evidence / f"{ticker}.{args.accession}.yaml"
        write_template(out, form)
    except (TemplateError, OSError) as exc:
        print(f"no template: {exc}", file=sys.stderr)
        return 1
    print(f"ok: empty form written to {out}; what to do with it is at its top")
    return 0


def cmd_company_report(args: argparse.Namespace) -> int:
    out, evidence, unread = Path(args.out), Path(args.evidence), False
    try:
        with open_pipeline() as (pipeline, _), pipeline.engine.connect() as connection:
            rules = load_rules(pipeline.config_dir)
            expected = load_expected(pipeline.config_dir, rules).get(args.ticker)
            write = partial(
                company_report,
                connection,
                args.ticker,
                config=pipeline.metrics,
                rules=rules,
                expected=expected,
                notes=load_notes(pipeline.config_dir, args.ticker),
                root=evidence,
                comparison=pipeline.comparison,
            )
            try:
                report = write(interpret=pipeline.interpret_report() if args.ai else None)
            except (ModelUnavailableError, ModelOutputError) as exc:
                print(f"no interpretation was added: {exc}", file=sys.stderr)
                report, unread = write(), True
    except (NotesError, EvidenceFileError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(report.markdown, encoding="utf-8")
    data = report.written.model_dump_json(indent=1) + "\n"
    (out / "report.json").write_text(data, encoding="utf-8")  # for the page that shows it
    (out / "evidence.md").write_text(report.evidence, encoding="utf-8")
    (out / "cross-checks.md").write_text(render_cross_checks(report.checks), encoding="utf-8")
    print(f"ok: report.md, report.json, evidence.md and cross-checks.md written to {out}")
    wrong = [c for c in report.checks if c.status == "DIFFERS"]
    for c in wrong:
        print(f"differs: {c.accession_no} {c.name} {c.span[1]}, page {c.page}", file=sys.stderr)
    return 1 if wrong or unread else 0


def cmd_read_printed(args: argparse.Namespace) -> int:
    try:
        with open_pipeline() as (pipeline, _), pipeline.engine.connect() as connection:
            expected, absent = transcribe(
                connection,
                args.accession,
                load_rules(pipeline.config_dir),
                pipeline.metrics,
                evidence=Path(args.evidence),
                pdf=args.pdf,
                url=args.url,
            )
            path, new = write_transcription(expected, pipeline.config_dir)
    except (PrintedError, TemplateError, OSError) as exc:
        print(f"not read: {exc}", file=sys.stderr)
        return 1
    count = len(expected.filings[0].values)
    print(f"ok: {count} printed values, {'written to' if new else 'already in'} {path}")
    if absent:
        print(f"no printed row found for: {', '.join(absent)}")
    return 0


def cmd_validation_check(args: argparse.Namespace) -> int:
    """It opens no database, so nothing it says can come from what the program extracted."""
    config_dir, path = Path(os.environ.get("WI_CONFIG_DIR", "config")), Path(args.file)
    try:
        checked = check_file(path, config_dir, Path(args.evidence))
        for problem in checked.problems:
            print(f"- {problem}")
        if checked.problems:
            print(f"not complete: {len(checked.problems)} to look at in this {checked.kind}")
            return 1
        print(f"complete: {checked.summary}")
        if args.submit:
            if checked.kind == "review":
                print("ok: a review counts where it is; there is nothing to hand in")
                return 0
            print(f"ok: handed in as {submit(path, config_dir)}")
    except (EvidenceFileError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_review_sheet(args: argparse.Namespace) -> int:
    try:
        with open_pipeline() as (pipeline, _), pipeline.engine.connect() as connection:
            sheets = begin_reviews(
                connection,
                Path(args.transcription).name,
                enabled_companies(pipeline.engine),
                pipeline.metrics,
                pipeline.config_dir,
                Path(args.evidence),
            )
    except (EvidenceFileError, EvidenceError, OSError) as exc:
        print(f"no sheet: {exc}", file=sys.stderr)
        return 1
    for sheet in sheets:
        print(f"ok: review sheet written to {sheet}; what to do with it is at its top")
    return 0


def cmd_universe(args: argparse.Namespace) -> int:
    """Only configuration is read, so it works without a database."""
    config_dir = Path(os.environ.get("WI_CONFIG_DIR", "config"))
    universe, metrics = load_universe(config_dir), load_metrics(config_dir)
    rules = load_rules(config_dir)
    metrics.check_universe(universe)
    rules.check(metrics, universe)
    scope = {c.cik for c in SPIKE_A.companies}
    stage_1 = [c.ticker for c in universe.companies if c.cik in scope]
    print(render_universe(universe, metrics, rules, stage_1), end="")
    return 0


def cmd_synthetic_write(args: argparse.Namespace) -> int:
    settings = load_settings()
    out = Path(args.out)
    count = write_dataset(out, settings.config_dir / "metrics.yaml")
    print(f"ok: {count} SYNTHETIC filings written to {out}")
    print(f"next: export WI_CONFIG_DIR={out / 'config'} WI_TAXONOMIES_DIR={out / 'taxonomies'}")
    print(f"      wi synthetic load --data {out}")
    print(f"      wi validate --evidence {out / 'filings'}")
    return 0


def cmd_synthetic_load(args: argparse.Namespace) -> int:
    """Replay the dataset week by week, so each briefing knows only what had been filed."""
    filings = Path(args.data) / "filings"
    accepted = [d.package.accepted_at.date() for d in read_packages(filings)]
    with open_pipeline() as (configured, _):
        # The dataset brings the taxonomies its filings were written against.
        pipeline = replace(configured, taxonomies=Path(args.data) / "taxonomies")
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
    ingest.set_defaults(func=cmd_ingest, stores=True)

    bridge = add_parser("bridge", help="from a completed collection run to filing packages")
    steps = bridge.add_subparsers(dest="action", required=True)
    inspect = steps.add_parser("inspect", help="what a run holds and whether it can be read")
    inspect.add_argument("--run", required=True, help="the run's directory, <root>/runs/<id>")
    inspect.set_defaults(func=cmd_bridge_inspect)
    package = steps.add_parser("package", help="write a real run's packages for wi ingest")
    package.add_argument("--run", required=True, help="the run's directory, <root>/runs/<id>")
    package.add_argument("--out", required=True, help="the package directory; kept between runs")
    package.set_defaults(func=cmd_bridge_package, stores=True)

    taxonomy = add_parser("taxonomy", help="standard taxonomies that filings import")
    library = taxonomy.add_subparsers(dest="action", required=True)
    add = library.add_parser("add", help="add a directory you downloaded; fetches nothing")
    add.add_argument("--from", dest="source", required=True, help="the unpacked directory")
    add.add_argument("--base-url", required=True, help="the address its content is published at")
    add.set_defaults(func=cmd_taxonomy_add, stores=True)

    extract = add_parser("extract-facts", help="read stored filings into facts")
    extract.add_argument("--retry-failed", action="store_true", help="read failed filings again")
    extract.set_defaults(func=cmd_extract, stores=True)

    add_parser(
        "compute", help="derived quarters, coverage and metrics from stored facts"
    ).set_defaults(func=cmd_compute, stores=True)
    add_parser(
        "review-hypotheses", help="judge tracked hypotheses on new metric values"
    ).set_defaults(func=cmd_review)
    add_parser("coverage", help="what is known, and what is not, for every company").set_defaults(
        func=cmd_coverage
    )

    validate = add_parser(
        "validate", help="hold stored figures, calendars and coverage against expectations"
    )
    validate.add_argument(
        "--evidence",
        default="data/evidence",
        help="the printed statements that config/validation/*.yaml names (default: %(default)s)",
    )
    validate.add_argument(
        "--out", help="write validation.md, reconciliation.md and validation.json here"
    )
    validate.set_defaults(func=cmd_validate)

    template = add_parser(
        "transcription-template", help="an empty form for reading one filing's printed statements"
    )
    template.add_argument("--accession", required=True, help="a stored filing")
    template.add_argument(
        "--evidence", default="data/evidence", help="where the pages are (default: %(default)s)"
    )
    template.add_argument("--page", help="the saved page in it, to fill in its hash")
    template.add_argument(
        "--comparatives", action="store_true", help="also the same periods of the year before"
    )
    template.add_argument("--out", help="the form (default: beside the pages); never replaced")
    template.set_defaults(func=cmd_transcription_template)

    company = add_parser(
        "company-report", help="write what a company's stored filings show, with its evidence"
    )
    company.add_argument("ticker")
    company.add_argument("--out", required=True, help="directory for the report's files")
    company.add_argument(
        "--evidence", default="data/evidence", help="where the pages are (default: %(default)s)"
    )
    company.add_argument(
        "--ai",
        action="store_true",
        help="add interpretations: sends the report to the Anthropic API, which bills it",
    )
    company.set_defaults(func=cmd_company_report)

    printed = add_parser(
        "read-printed", help="read a filing's printed statements from its PDF, as evidence"
    )
    printed.add_argument("--accession", required=True, help="a stored filing")
    printed.add_argument("--pdf", required=True, help="the filing's PDF in the evidence directory")
    printed.add_argument("--url", help="where the PDF was published, to record it")
    printed.add_argument(
        "--evidence", default="data/evidence", help="where the PDF is (default: %(default)s)"
    )
    printed.set_defaults(func=cmd_read_printed)

    check = add_parser(
        "validation-check", help="what is still wrong with a transcription form or a review"
    )
    check.add_argument("file", help="the form, or the review")
    check.add_argument(
        "--evidence", default="data/evidence", help="where the pages are (default: %(default)s)"
    )
    check.add_argument(
        "--submit",
        action="store_true",
        help="hand a complete form in: a read-only copy in config/validation; replaces nothing",
    )
    check.set_defaults(func=cmd_validation_check)

    sheet = add_parser(
        "review-sheet", help="begin a second person's review of a transcription handed in"
    )
    sheet.add_argument("transcription", help="its file in config/validation")
    sheet.add_argument(
        "--evidence", default="data/evidence", help="where the pages are (default: %(default)s)"
    )
    sheet.set_defaults(func=cmd_review_sheet)

    add_parser(
        "storage", help="what the stored data takes on disk, against its limits, and its growth"
    ).set_defaults(func=cmd_storage)
    add_parser(
        "universe", help="the configured companies, what applies to each and what does not"
    ).set_defaults(func=cmd_universe)

    briefing = add_parser("briefing", help="publish one week's briefing")
    _add_week_options(briefing)
    briefing.set_defaults(func=cmd_briefing, stores=True)
    ai_check = add_parser(
        "ai-check", help="what --ai would send for a week, and whether it could; sends nothing"
    )
    ai_check.add_argument("--week", type=_monday, help="its Monday (default: the last full week)")
    ai_check.set_defaults(func=cmd_ai_check)
    weekly = add_parser(
        "weekly", help="extract, compute, review hypotheses and publish the last full week"
    )
    _add_week_options(weekly)
    weekly.set_defaults(func=cmd_weekly, stores=True)

    synthetic = add_parser("synthetic", help="the invented dataset, for development")
    actions = synthetic.add_subparsers(dest="action", required=True)
    write = actions.add_parser("write", help="write its config and filings to a directory")
    write.add_argument("--out", required=True)
    write.set_defaults(func=cmd_synthetic_write)
    load = actions.add_parser("load", help="replay it into an empty database, week by week")
    load.add_argument("--data", required=True, help="the directory `synthetic write` made")
    load.set_defaults(func=cmd_synthetic_load, stores=True)
