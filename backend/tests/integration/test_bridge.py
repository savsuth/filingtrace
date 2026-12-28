"""A completed collection run becomes packages, and the packages reach the metrics.

The run is made by the real runner in real mode with ``OfflineReal``: every check is the real
one and nothing leaves the process. The documents are invented (``synthetic.dataset``) but
carry a real company's CIK, because a real-mode run accepts no other; they live in a
temporary directory and a throwaway database only.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import shutil
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any

import httpx2
import pytest
from sqlalchemy import text

from tests.conftest import REPO_DIR
from tests.integration import two_people
from tests.integration.conftest import TODAY
from tests.integration.helpers import scalar
from tests.spike_a_helpers import (
    CORPUS,
    REAL_IDENTITY,
    OfflineReal,
    authorization,
    host,
    sec,
    small,
    snapshot_of,
)
from weekly_intel import durable
from weekly_intel.collect.campaign import SecLedger
from weekly_intel.extract.taxonomy_library import TaxonomyLibrary, add_documents
from weekly_intel.ingest.bridge import (
    Assessment,
    BridgeError,
    assess,
    read_collection,
    write_packages,
)
from weekly_intel.ingest.filings import FilingPackageError
from weekly_intel.pipeline import Pipeline, last_full_week
from weekly_intel.product_cli import cmd_bridge_inspect
from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF, Handler, MockSec
from weekly_intel.spike_a.runner import RunView, describe_primary, resume_run, start_run
from weekly_intel.spike_a.scope import (
    SPIKE_A,
    Scope,
    SpikeCompany,
    archive_directory,
    archive_url,
    companyfacts_url,
    submissions_url,
)
from weekly_intel.synthetic import dataset
from weekly_intel.synthetic.dataset import COMPANIES, SyntheticCompany
from weekly_intel.synthetic.taxonomy import standard_documents, write_library

pytestmark = pytest.mark.db

MSFT = SPIKE_A.company("MSFT")
SCOPE = small(quarters=5)


@dataclass(frozen=True)
class Posing(SyntheticCompany):
    """Invented accounts under the CIK of a real company with the same kind of fiscal year."""

    stands_for: SpikeCompany = MSFT

    @property
    def cik(self) -> str:
        return self.stands_for.cik


def posing(ticker: str, synthetic: int, **changes: Any) -> Posing:
    given: dict[str, Any] = {
        **vars(COMPANIES[synthetic]),
        "stands_for": SPIKE_A.company(ticker),
        **changes,
    }
    return Posing(**given)


DOGWOOD = posing("MSFT", 3)
CAST = (
    posing("NVDA", 1, first_start=date(2024, 1, 28)),  # so that its years end late in January
    DOGWOOD,
    posing("AMZN", 2),
    posing("ORCL", 4, first_start=date(2024, 6, 1), revenue=COMPANIES[4].revenue[:9]),
    posing("CAT", 0),
    posing("JPM", 5),
)
WRITTEN: Callable[..., Any] = dataset._write_filing  # pyright: ignore[reportPrivateUsage]


def published(company: Posing, root: Path) -> dict[str, bytes]:
    """The mock SEC's answers for one company: its filings, their listings, the filing index."""
    cik = company.cik
    rows: list[Mapping[str, Any]] = []
    documents: dict[str, bytes] = {companyfacts_url(cik): CORPUS[companyfacts_url(cik)]}
    for index in range(4, len(company.revenue)):
        WRITTEN(company, index, root)
    for manifest in sorted((root / cik).glob("*/filing.json")):
        package = json.loads(manifest.read_text())
        accession = package["accession_no"]
        names = [f["filename"] for f in package["files"]]
        for name in names:
            documents[archive_url(cik, accession, name)] = (manifest.parent / name).read_bytes()
        documents[archive_url(cik, accession, "FilingSummary.xml")] = b"<FilingSummary/>"
        listing = {
            "directory": {
                "name": archive_directory(cik, accession),
                "item": [{"name": n} for n in (*names, "FilingSummary.xml")],
            }
        }
        documents[archive_url(cik, accession, "index.json")] = json.dumps(listing).encode()
        rows.append(package)
    rows.reverse()
    columns = {
        "accessionNumber": [r["accession_no"] for r in rows],
        "filingDate": [r["filed_at"] for r in rows],
        "reportDate": [r["period_of_report"] for r in rows],
        "acceptanceDateTime": [r["accepted_at"].replace("+00:00", ".000Z") for r in rows],
        "form": [r["form"] for r in rows],
        "primaryDocument": [r["primary_document"] for r in rows],
    }
    documents[submissions_url(cik)] = json.dumps(
        {"cik": cik, "filings": {"recent": columns, "files": []}}
    ).encode()
    return documents


@pytest.fixture(scope="module")
def corpus(tmp_path_factory: pytest.TempPathFactory) -> dict[str, bytes]:
    return published(DOGWOOD, tmp_path_factory.mktemp("dogwood"))


@dataclass(frozen=True)
class Collector:
    root: Path
    ledger: Path
    files: Path

    def collect(
        self,
        documents: Mapping[str, bytes],
        run_id: str = "one",
        scope: Scope = SCOPE,
        intercept: Handler | None = None,
        as_of: date = CORPUS_AS_OF,
    ) -> RunView:
        real = OfflineReal(MockSec(documents, intercept), self.ledger)
        campaign = f"bridge-test-{run_id}"  # a campaign has one primary run
        plan = describe_primary(real, SecLedger(self.ledger), campaign, as_of, scope)
        return start_run(
            self.root,
            real,
            scope=scope,
            as_of=as_of,
            identity=REAL_IDENTITY,
            run_id=run_id,
            host=host(),
            campaign=campaign,
            authorization=authorization(self.files, plan, f"{run_id}.json"),
        )

    def resume(self, documents: Mapping[str, bytes], intercept: Handler | None = None) -> RunView:
        return resume_run(
            self.root / "runs" / "one",
            OfflineReal(MockSec(documents, intercept), self.ledger),
            identity=REAL_IDENTITY,
            authorization=self.files / "one.json",
            host=host(),
        )


@pytest.fixture
def collector(tmp_path: Path) -> Collector:
    files, ledger = tmp_path / "files", tmp_path / "ledger"
    files.mkdir()
    ledger.mkdir()
    SecLedger.create(ledger, ledger_id="test-real-ledger")
    root = tmp_path / "root"
    root.mkdir(mode=0o700)
    return Collector(root, ledger, files)


@pytest.fixture
def real(fresh: Pipeline, tmp_path: Path) -> Pipeline:
    """The product's own universe, with stand-in taxonomies labelled as the real ones."""
    write_library(tmp_path / "standard", standard_documents([2025, 2026]))
    manifest = tmp_path / "standard" / "manifest.json"
    manifest.write_text(manifest.read_text().replace('"synthetic"', '"official"'))
    # Without what real reports print: the documents here are invented.
    config = tmp_path / "product"
    shutil.copytree(REPO_DIR / "config", config, ignore=shutil.ignore_patterns("validation"))
    return replace(fresh, config_dir=config, taxonomies=tmp_path / "standard")


def filing_states(pipeline: Pipeline) -> dict[date, tuple[str, str | None]]:
    with pipeline.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT f.period_of_report, f.collection_status, (SELECT t.status "
                "FROM fact_extraction e JOIN taxonomy_resolution t ON t.extraction_id = e.id "
                "WHERE e.filing_id = f.id ORDER BY e.id DESC LIMIT 1) FROM filing f"
            )
        ).all()
    return {period: (status, resolved) for period, status, resolved in rows}


QUARTERS = [DOGWOOD.bounds(i)[1] for i in range(4, 9)]


def test_a_collected_filing_reaches_a_metric_with_its_provenance(
    corpus: dict[str, bytes], collector: Collector, real: Pipeline, tmp_path: Path
) -> None:
    view = collector.collect(corpus)
    assert view.state == "completed"
    originals = snapshot_of(collector.root)
    collection = read_collection(view.run_dir)

    assert set(write_packages(collection, tmp_path / "packages").values()) == {"written"}
    assert real.ingest(tmp_path / "packages", today=TODAY) == 5
    read = real.extract()
    real.compute()

    # Every filing brings its definitions; labels and the like only the latest two.
    assert filing_states(real) == {
        **dict.fromkeys(QUARTERS[:3], ("collected", "partial")),
        **dict.fromkeys(QUARTERS[3:], ("collected", "resolved")),
    }
    assert (read.extracted, read.failed) == (5, 0)
    with real.engine.connect() as connection:
        value, url, at, sha = connection.execute(
            text(
                "SELECT f.value, r.url, r.fetched_at, o.sha256 FROM metric_value m "
                "JOIN metric_input i ON i.metric_value_id = m.id JOIN fact f ON f.id = i.fact_id "
                "JOIN fact_extraction e ON e.id = f.extraction_id "
                "JOIN document o ON o.id = e.document_id JOIN retrieval r "
                "  ON r.document_id = o.id AND r.filing_id = e.filing_id "
                "JOIN fiscal_period p ON p.id = m.period_id "
                "WHERE m.metric_key = 'operating_margin' AND i.alias = 'revenue' "
                "AND m.state = 'present' AND p.end_date = :end"
            ),
            {"end": QUARTERS[4]},
        ).one()
    assert value == DOGWOOD.revenue[8] * 1_000_000
    assert hashlib.sha256(corpus[url]).hexdigest() == sha
    assert at.date() == date(2026, 12, 21)  # the runner's clock, from the journal
    assert snapshot_of(collector.root) == originals  # the collection was only read


def test_packaging_and_ingesting_again_changes_nothing(
    corpus: dict[str, bytes], collector: Collector, real: Pipeline, tmp_path: Path
) -> None:
    collection = read_collection(collector.collect(corpus).run_dir)
    out = tmp_path / "packages"
    write_packages(collection, out)
    first = snapshot_of(out)
    real.ingest(out, today=TODAY)

    assert set(write_packages(collection, out).values()) == {"unchanged"}
    assert write_packages(collection, tmp_path / "other").keys() == {
        p.parent.name for p in out.glob("*/*/filing.json")
    }
    assert snapshot_of(out) == snapshot_of(tmp_path / "other") == first
    assert real.ingest(out, today=TODAY) == 0
    assert scalar(real.engine, "SELECT count(*) FROM filing") == 5


def inodes(directory: Path) -> set[int]:
    return {p.stat().st_ino for p in directory.rglob("*") if p.is_file()}


def test_a_filing_is_on_disk_once_from_collection_to_database(
    corpus: dict[str, bytes], collector: Collector, real: Pipeline, tmp_path: Path
) -> None:
    """The run, its packages and the document store name the same bytes; repeating adds none."""
    collection = read_collection(collector.collect(corpus).run_dir)
    originals = snapshot_of(collector.root)
    collected = inodes(collector.root / "documents")
    out = tmp_path / "packages"

    write_packages(collection, out)
    real.ingest(out, today=TODAY)
    packaged = {p.stat().st_ino for p in out.glob("*/*/*") if p.name != "filing.json"}
    stored = inodes(real.store.root)
    assert packaged == stored
    assert stored <= collected
    assert snapshot_of(collector.root) == originals

    real.extract()
    real.compute()
    facts = scalar(real.engine, "SELECT count(*) FROM fact")
    on_disk = snapshot_of(tmp_path)
    write_packages(collection, out)
    assert real.ingest(out, today=TODAY) == 0
    assert real.extract().extracted == 0
    real.compute()
    assert scalar(real.engine, "SELECT count(*) FROM fact") == facts > 0
    assert snapshot_of(tmp_path) == on_disk
    assert inodes(real.store.root) == stored

    shutil.rmtree(out)  # the packages can go: the store and the run keep the bytes
    assert snapshot_of(collector.root) == originals
    for path in real.store.root.glob("sha256/*/*/*"):
        real.store.verify(path.name)


def test_a_package_that_cannot_be_written_leaves_nothing_half_done(
    corpus: dict[str, bytes],
    collector: Collector,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collection = read_collection(collector.collect(corpus).run_dir)
    originals = snapshot_of(collector.root)
    out = tmp_path / "packages"

    def full_disk(descriptor: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(durable, "sync", full_disk)
        with pytest.raises(OSError, match="No space"):
            write_packages(collection, out)
    assert not list(out.rglob("*.partial"))
    assert not list(out.rglob("filing.json"))
    assert snapshot_of(collector.root) == originals
    assert set(write_packages(collection, out).values()) == {"written"}


def test_ingestion_clears_what_a_killed_ingestion_left(
    corpus: dict[str, bytes], collector: Collector, real: Pipeline, tmp_path: Path
) -> None:
    out = tmp_path / "packages"
    write_packages(read_collection(collector.collect(corpus).run_dir), out)
    leftover = real.store.root / "tmp" / ".abcd1234.tmp"
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(b"half a document")
    os.utime(leftover, (0, 0))

    assert real.ingest(out, today=TODAY) == 5
    assert real.store.temporary_files() == []


def test_an_interrupted_package_is_finished_by_the_next_call(
    corpus: dict[str, bytes], collector: Collector, tmp_path: Path
) -> None:
    collection = read_collection(collector.collect(corpus).run_dir)
    out = tmp_path / "packages"
    write_packages(collection, out)
    whole = snapshot_of(out)
    victim = sorted(out.glob("*/*/filing.json"))[0]
    victim.unlink()  # as if the process died before the last write
    next(victim.parent.glob("*.xsd")).unlink()

    assert sorted(write_packages(collection, out).values()) == ["unchanged"] * 4 + ["written"]
    assert snapshot_of(out) == whole


def test_a_filing_the_run_could_not_collect_is_recorded_and_retried(
    corpus: dict[str, bytes], collector: Collector, real: Pipeline, tmp_path: Path
) -> None:
    """The latest report's instance is missing in one run and present in a later one."""
    last = next(u for u in corpus if u.endswith(f"{QUARTERS[4]:%Y%m%d}_htm.xml"))
    broken = {url: data for url, data in corpus.items() if url != last}
    out = tmp_path / "packages"
    write_packages(read_collection(collector.collect(broken).run_dir), out)
    real.ingest(out, today=TODAY)
    real.extract()
    real.compute()

    assert filing_states(real)[QUARTERS[4]] == ("failed", None)
    error = "SELECT collection_error FROM filing WHERE collection_status = 'failed'"
    assert "no instance was collected" in str(scalar(real.engine, error))
    cells = (
        "SELECT string_agg(DISTINCT v.state, ',') FROM coverage_current v JOIN fiscal_period p "
        "ON p.id = v.period_id JOIN canonical_concept k ON k.id = v.canonical_concept_id "
        f"WHERE k.key = 'revenue' AND p.end_date = '{QUARTERS[4]}'"
    )
    assert scalar(real.engine, cells) is None  # nothing read yet covers that fiscal year

    collection = read_collection(collector.collect(corpus, "two").run_dir)
    assert sorted(write_packages(collection, out).values()) == ["extended", *["unchanged"] * 4]
    assert real.ingest(out, today=TODAY) == 1
    assert real.extract().extracted == 1
    real.compute()
    assert filing_states(real)[QUARTERS[4]] == ("collected", "resolved")
    assert scalar(real.engine, cells) == "present"
    assert scalar(real.engine, "SELECT count(*) FROM filing") == 5


def without_definitions(corpus: Mapping[str, bytes], *ends: date) -> dict[str, bytes]:
    """The mock SEC when it does not have the definition linkbase of these quarters."""
    gone = tuple(f"{end:%Y%m%d}_def.xml" for end in ends)
    kept = {url: data for url, data in corpus.items() if not url.endswith(gone)}
    assert len(kept) == len(corpus) - len(ends)
    return kept


def test_a_linkbase_that_arrives_later_makes_the_filing_readable(
    corpus: dict[str, bytes], collector: Collector, real: Pipeline, tmp_path: Path
) -> None:
    out = tmp_path / "packages"
    view = collector.collect(without_definitions(corpus, *QUARTERS[:3]))
    assert (view.state, view.record.count("missing")) == ("completed", 3)
    write_packages(read_collection(view.run_dir), out)
    real.ingest(out, today=TODAY)
    read = real.extract()
    assert (read.extracted, read.failed) == (2, 3)
    assert {filing_states(real)[end] for end in QUARTERS[:3]} == {("collected", "unresolved")}

    write_packages(read_collection(collector.collect(corpus, "two").run_dir), out)
    assert real.ingest(out, today=TODAY) == 3
    assert real.extract().extracted == 3  # no --retry-failed: a new file is reason enough
    assert {resolved for _, resolved in filing_states(real).values()} == {"partial", "resolved"}


def test_definitions_under_another_name_are_collected_and_recognized(
    corpus: dict[str, bytes], collector: Collector, real: Pipeline, tmp_path: Path
) -> None:
    """Only the schema says what the file holds: its name and the listing do not."""
    usual = next(u for u in corpus if u.endswith(f"{QUARTERS[0]:%Y%m%d}_def.xml"))
    directory, _, name = usual.rpartition("/")
    renamed = {
        url.replace(name, "dims.xml"): data.replace(name.encode(), b"dims.xml")
        if url.startswith(directory)
        else data
        for url, data in corpus.items()
    }
    out = tmp_path / "packages"
    write_packages(read_collection(collector.collect(renamed).run_dir), out)
    [manifest] = [p for p in out.glob("*/*/filing.json") if (p.parent / "dims.xml").exists()]
    types = {f["filename"]: f["sec_type"] for f in json.loads(manifest.read_text())["files"]}
    assert types["dims.xml"] == "EX-101.DEF"
    real.ingest(out, today=TODAY)
    assert real.extract().extracted == 5
    assert filing_states(real)[QUARTERS[0]] == ("collected", "partial")


def test_a_troubled_collection_ingests_like_a_quiet_one(
    corpus: dict[str, bytes], collector: Collector, real: Pipeline, tmp_path: Path
) -> None:
    """A busy server, a damaged document and a stopped process, in one run."""
    busy, damaged, stopped = (f"{end:%Y%m%d}" for end in QUARTERS[:3])
    seen: Counter[str] = Counter()

    def trouble(request: httpx2.Request) -> httpx2.Response | None:
        name = request.url.path.rpartition("/")[2]
        seen[name] += 1
        if name.endswith(f"{busy}_def.xml") and seen[name] <= 2:
            return httpx2.Response(503)
        if name.endswith(f"{damaged}_def.xml") and seen[name] == 1:
            return httpx2.Response(200, content=b"<link:linkbase")
        if name.endswith(f"{stopped}_htm.xml") and seen[name] == 1:
            raise KeyboardInterrupt
        return None

    with pytest.raises(KeyboardInterrupt):
        collector.collect(corpus, intercept=trouble)
    out = tmp_path / "packages"
    with pytest.raises(BridgeError, match="not completed"):
        write_packages(read_collection(collector.root / "runs" / "one"), out)
    view = collector.resume(corpus, trouble)
    while view.state == "failed":  # the damaged document is asked for again
        assert view.record.sessions < 4
        view = collector.resume(corpus, trouble)
    assert view.state == "completed"
    assert view.record.attempts == sum(seen.values())
    assert SecLedger(collector.ledger).state.campaigns["bridge-test-one"].attempts == sum(
        seen.values()
    )
    write_packages(read_collection(view.run_dir), out)
    quiet = read_collection(collector.collect(corpus, "two").run_dir)
    write_packages(quiet, tmp_path / "quiet")

    def contents(directory: Path) -> dict[str, bytes]:
        return {k: v for k, v in snapshot_of(directory).items() if "filing.json" not in k}

    assert contents(out) == contents(tmp_path / "quiet")
    assert real.ingest(out, today=TODAY) == 5
    assert real.extract().extracted == 5


def test_a_document_that_stays_damaged_keeps_the_run_from_being_used(
    corpus: dict[str, bytes], collector: Collector, tmp_path: Path
) -> None:
    url = next(u for u in corpus if u.endswith(f"{QUARTERS[1]:%Y%m%d}_def.xml"))
    broken = {**corpus, url: b"<link:linkbase"}
    collector.collect(broken)
    view = collector.resume(broken)
    assert view.state == "failed"
    [outcome] = [o for o in view.record.outcomes.values() if o.status != "downloaded"]
    assert outcome.reason == "invalid:malformed_xml"
    with pytest.raises(BridgeError, match="failed, not completed"):
        write_packages(read_collection(view.run_dir), tmp_path / "packages")
    assert not (tmp_path / "packages").exists()


def test_altered_bytes_are_never_packaged(
    corpus: dict[str, bytes], collector: Collector, tmp_path: Path
) -> None:
    view = collector.collect(corpus)
    last = next(u for u in corpus if u.endswith(f"{QUARTERS[4]:%Y%m%d}_htm.xml"))
    sha = hashlib.sha256(corpus[last]).hexdigest()
    stored = next((collector.root / "documents").rglob(sha))
    stored.chmod(0o644)
    stored.write_bytes(corpus[last].replace(b"7900", b"9900"))

    collection = read_collection(view.run_dir)
    [altered] = [f for f in collection.filings if f.package.unavailable]
    assert altered.package.period_of_report == QUARTERS[4]
    assert "no longer match" in str(altered.package.unavailable)

    out = tmp_path / "packages"
    write_packages(collection, out)
    damaged = next(out.glob("*/*/*.xsd"))
    with pytest.raises(PermissionError):  # it is the collected original, and read-only
        damaged.write_bytes(b"changed")
    damaged.unlink()
    damaged.write_bytes(b"changed")
    with pytest.raises(FilingPackageError, match="sha256"):
        write_packages(collection, out)


def test_a_mock_run_can_be_inspected_and_never_packaged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    view = start_run(tmp_path, sec(), scope=small(), as_of=CORPUS_AS_OF, run_id="r", host=host())
    monkeypatch.setenv("WI_DATABASE_URL", "postgresql+psycopg://unused/never")
    monkeypatch.setenv("WI_TAXONOMIES_DIR", str(tmp_path / "none"))

    assert cmd_bridge_inspect(argparse.Namespace(run=str(view.run_dir))) == 0
    shown = capsys.readouterr().out
    assert "mock" in shown
    assert "cannot be packaged" in shown
    with pytest.raises(BridgeError, match="mock run"):
        write_packages(read_collection(view.run_dir), tmp_path / "packages")
    assert not (tmp_path / "packages").exists()


def test_the_inspection_says_whether_each_filing_could_be_read(
    corpus: dict[str, bytes], collector: Collector, real: Pipeline
) -> None:
    served = without_definitions(corpus, QUARTERS[0])
    collection = read_collection(collector.collect(served).run_dir)
    library = TaxonomyLibrary.open(real.taxonomies)

    answers = {
        f.package.period_of_report: assess(collection, f, library).text for f in collection.filings
    }
    assert answers[QUARTERS[4]].startswith("readable: taxonomy resolved")
    assert answers[QUARTERS[1]].startswith("readable: taxonomy partial")
    assert "missing_linkbase" in answers[QUARTERS[0]]
    bare = assess(collection, collection.filings[-1], TaxonomyLibrary.open(real.taxonomies / "x"))
    assert "missing_schema" in bare.text
    assert "http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd" in bare.not_supplied
    assert len(bare.not_supplied) > 3  # all of them, where the text names three


def test_a_person_supplies_the_named_documents_and_the_filing_can_be_read(
    corpus: dict[str, bytes], collector: Collector, tmp_path: Path
) -> None:
    collection = read_collection(collector.collect(corpus).run_dir)
    published = standard_documents([2025, 2026])
    library = tmp_path / "library"

    def look() -> Assessment:
        return assess(collection, collection.filings[-1], TaxonomyLibrary.open(library))

    while missing := look().not_supplied:  # a supplied schema can import further ones
        for location in missing:
            base, _, name = location.rpartition("/")
            download = tmp_path / "downloads" / hashlib.sha256(location.encode()).hexdigest()
            download.mkdir(parents=True)  # fails if a document is asked for twice
            (download / name).write_bytes(published[location])
            assert add_documents(library, download, base) == 1
    assert look().text.startswith("readable: taxonomy resolved")


# --- The six companies of the mission, with the product's own configuration --------------------


def test_six_companies_from_one_collection_to_validated_figures(
    collector: Collector, real: Pipeline, tmp_path: Path
) -> None:
    """The whole chain at once: collect, package, ingest, extract, compute, validate.

    The numbers are invented and are called manual evidence here only because the database
    cannot tell; that is the point of keeping them in this test.
    """
    pages = tmp_path / "pages"
    documents: dict[str, bytes] = {}
    for company in CAST:
        documents |= published(company, pages)
    view = collector.collect(documents, scope=replace(SCOPE, companies=SPIKE_A.companies))
    assert view.state == "completed"
    write_packages(read_collection(view.run_dir), tmp_path / "packages")
    assert real.ingest(tmp_path / "packages", today=TODAY) == 30
    read = real.extract()
    real.compute()

    assert (read.extracted, read.failed) == (30, 0)

    report, rules = real.validate(pages)
    collected = [c for c in report.companies if c.content["inventory"]["filings"]]
    assert {c.ticker for c in collected} == {c.stands_for.ticker for c in CAST}
    assert report.contradictions == []
    for found in collected:
        assert found.content["calendar"]["state"] == "agrees", found.ticker
        assert found.content["taxonomy"] == {"partial": 3, "resolved": 2}, found.ticker
        assert {c.status for c in found.conclusions} <= {"awaiting_evidence", "unsupported"}

    # A person transcribes every report, another reviews it, and the mappings are approved.
    figures = {f.key for f in rules.figures if f.concept is not None}
    config = tmp_path / "config"
    shutil.copytree(real.config_dir, config)
    readable = {period for period, (_, status) in filing_periods(real).items() if status}
    for company in CAST:
        ticker = company.stands_for.ticker
        filings = [
            WRITTEN(company, index, tmp_path / "again", figures)
            for index in range(4, len(company.revenue))
            if (ticker, company.bounds(index)[1]) in readable
        ]
        assert len(filings) == 5, ticker
        two_people.transcribe(config, ticker, filings, tmp_path / "again", on=date(2026, 12, 22))

    def conclusions(pipeline: Pipeline) -> dict[str, set[str]]:
        report, _ = pipeline.validate(pages)
        assert report.contradictions == []
        return {
            c.ticker: {x.status for x in c.conclusions if x.figure in ("revenue", "net_income")}
            for c in report.companies
            if c.ticker in everyone
        }

    everyone = [c.stands_for.ticker for c in CAST]
    transcribed = replace(real, config_dir=config)
    assert conclusions(transcribed) == {t: {"provisional"} for t in everyone}
    rules_file = config / "validation.yaml"
    rules_file.write_text(rules_file.read_text().replace("mapping: proposed", "mapping: approved"))
    # One company restated its third quarter in its next annual report. The full year and the
    # nine months then rest on different accounts, so the fourth quarter is withheld.
    assert conclusions(transcribed) == {
        t: {"provisional" if t == "AMZN" else "validated"} for t in everyone
    }
    final, _ = transcribed.validate(pages)
    [restated] = [c for c in final.companies if c.content["restatements"]]
    assert restated.ticker == "AMZN"
    open_checks = [c for c in restated.content["checks"] if c["outcome"] != "matched"]
    assert {(c["outcome"], c["basis"], c["end"]) for c in open_checks} == {
        ("withheld", "quarter", "2025-12-31")
    }

    briefing = transcribed.briefing(last_full_week(TODAY))
    basis = briefing.markdown.partition("## What this briefing rests on")[2]
    assert basis.count("3 reports for periods ended") == len(CAST)
    assert "not read" not in basis
    assert "contradicted" not in basis

    # Everything again: the same packages, facts, figures, conclusions and briefing.
    before = row_counts(real)
    out = tmp_path / "packages"
    assert set(write_packages(read_collection(view.run_dir), out).values()) == {"unchanged"}
    assert real.ingest(out, today=TODAY) == 0
    assert real.extract().extracted == 0
    real.compute()
    assert transcribed.validate(pages)[0].as_json() == final.as_json()
    again = transcribed.briefing(last_full_week(TODAY))
    assert (again.id, again.created) == (briefing.id, False)
    assert row_counts(real) == before


def row_counts(pipeline: Pipeline) -> dict[str, int]:
    """Every table but the logs of runs and transactions: these record each attempt."""
    with pipeline.engine.connect() as connection:
        tables = connection.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).scalars()
        skip = {"run", "run_component", "change_set"}
        return {
            t: connection.execute(text(f'SELECT count(*) FROM "{t}"')).scalar_one()
            for t in sorted(set(tables) - skip)
        }


def filing_periods(pipeline: Pipeline) -> dict[tuple[str, date], tuple[str, bool]]:
    """Per company and report period: the form, and whether the filing was read."""
    with pipeline.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT c.ticker, f.period_of_report, f.form, EXISTS (SELECT 1 FROM "
                "fact_extraction e WHERE e.filing_id = f.id AND e.status = 'succeeded') "
                "FROM filing f JOIN company c ON c.id = f.company_id"
            )
        ).all()
    return {(ticker, period): (form, read) for ticker, period, form, read in rows}
