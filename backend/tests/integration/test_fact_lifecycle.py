"""Facts over time: restatement, retraction, rejection, and the rows that rest on them.

ADR 0001, sections 5.6 and 7.6 (T-STALE, T-REJECT). The filings are built by hand here, so
each test states exactly what a company filed and when.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from tests.conftest import REPO_DIR
from tests.integration.helpers import Worker, insert_company, insert_run, scalar
from weekly_intel.analyze.compute import FORMULA_VERSION, derive_quarters, store_concept_map
from weekly_intel.analyze.config import load_metrics
from weekly_intel.db.config_snapshots import capture_snapshot, read_config_files
from weekly_intel.db.facts import (
    ExtractionVersions,
    FilingDocumentRef,
    claims_as_of,
    store_extraction,
)
from weekly_intel.db.knowledge import ChangeSet, knowledge_point, knowledge_transaction
from weekly_intel.extract.calendar import Cover
from weekly_intel.extract.facts import (
    EXTRACTOR_VERSION,
    ClaimKey,
    ConceptRef,
    ExtractedInstance,
    ReadFact,
    RejectedFact,
)
from weekly_intel.extract.filing_taxonomy import FilingTaxonomy, ResolvedDocument
from weekly_intel.extract.taxonomies import TAXONOMY_REGISTRY_VERSION, Taxonomy
from weekly_intel.ingest.extract_facts import COMPONENTS

pytestmark = pytest.mark.db

Span = tuple[date, date]
CASH = ConceptRef("us-gaap", "NetCashProvidedByUsedInOperatingActivities", extension=False)
Q1: Span = (date(2025, 1, 1), date(2025, 3, 31))
HALF: Span = (date(2025, 1, 1), date(2025, 6, 30))
Q2: Span = (date(2025, 4, 1), date(2025, 6, 30))

RESOLVED = FilingTaxonomy(
    status="resolved",
    entry_point="x.xsd",
    fingerprint="f" * 64,
    documents=(ResolvedDocument("x.xsd", "schema", "filing", "e" * 64),),
    findings=(),
    relationships={},
    defaults={},
)

DISPLACED = """
SELECT count(*) FROM current_fact_dependent d JOIN fact f ON f.id = d.fact_id
JOIN fact_extraction e ON e.id = f.extraction_id
WHERE e.ended_change_set_id IS NOT NULL OR fact_displaced_by(f.id) IS NOT NULL
"""


class Book:
    """One company's filings, written through the real writer."""

    def __init__(self, engine: Engine, writer: Engine | None = None) -> None:
        self.engine = engine
        self.writer = writer or engine
        config = REPO_DIR / "config"
        with engine.begin() as connection:
            setup = insert_run(connection, stage="setup")
        with knowledge_transaction(engine, run_id=setup, stage="config") as change_set:
            snapshot = capture_snapshot(change_set, read_config_files(config), "config-loader/1")
        with engine.begin() as connection:
            self.company = insert_company(connection, cik="9999999999", ticker="TEST")
            self.run = insert_run(connection, config_snapshot_id=snapshot)
            connection.execute(
                text("INSERT INTO run_component VALUES (:r, :n, :v)"),
                [
                    {"r": self.run, "n": name, "v": version}
                    for name, version in {**COMPONENTS, "formulas": FORMULA_VERSION}.items()
                ],
            )
        with knowledge_transaction(engine, run_id=self.run, stage="derive") as change_set:
            # The overrides are for companies this test database does not have.
            metrics = load_metrics(config).model_copy(update={"concept_overrides": {}})
            store_concept_map(change_set, metrics, self.run)
        self.clock_skew = timedelta(0)
        self.count = 0
        self.extractions: list[int] = []

    def discover(self, days: int | None = None) -> FilingDocumentRef:
        """Record a filing accepted ``days`` after 1 August 2025 (default: after the last)."""
        self.count += 1
        accepted = datetime(2025, 8, 1, tzinfo=UTC) + timedelta(
            days=self.count if days is None else days
        )
        with knowledge_transaction(self.writer, run_id=self.run, stage="ingest") as change_set:
            connection = change_set.connection
            filing = connection.execute(
                text(
                    "INSERT INTO filing (company_id, accession_no, form, filed_at, accepted_at, "
                    "is_xbrl, is_inline_xbrl, discovered_change_set_id) VALUES (:c, :a, '10-Q', "
                    ":d, :t, true, false, :cs) RETURNING id"
                ),
                {
                    "c": self.company,
                    "a": f"9999999999-25-{self.count:06d}",
                    "d": accepted.date(),
                    "t": accepted,
                    "cs": change_set.id,
                },
            ).scalar_one()
            document = connection.execute(
                text("INSERT INTO document (sha256, byte_size) VALUES (:s, 1) RETURNING id"),
                {"s": f"{self.count:064x}"},
            ).scalar_one()
            connection.execute(
                text(
                    "INSERT INTO filing_document (filing_id, filename, document_id, sec_type, "
                    "created_change_set_id) VALUES (:f, 'x.xml', :d, 'EX-101.INS', :cs)"
                ),
                {"f": filing, "d": document, "cs": change_set.id},
            )
        return FilingDocumentRef(filing, self.company, accepted, "x.xml", document)

    def store(
        self,
        change_set: ChangeSet,
        source: FilingDocumentRef,
        values: Mapping[tuple[ConceptRef, Span], str | None],
        decimals: str = "0",
    ) -> int:
        def key(concept: ConceptRef, span: Span) -> ClaimKey:
            return ClaimKey(concept, span[0], span[1], (), "iso4217:USD")

        instance = ExtractedInstance(
            cover=Cover(2025, 2, *HALF, durations=(Q1, HALF, Q2)),
            facts=tuple(
                ReadFact(key(c, s), v, Decimal(v), decimals, int(decimals), "ctx")
                for (c, s), v in values.items()
                if v is not None
            ),
            rejections=tuple(
                RejectedFact(key(c, s), "ctx", "fraction_unsupported")
                for (c, s), v in values.items()
                if v is None
            ),
            namespaces={"http://fasb.org/us-gaap/2025": Taxonomy("us-gaap", "2025", False)},
            nil_count=0,
            duplicate_count=0,
            non_numeric_count=0,
            pending_checks=(),
            unread_count=0,
            taxonomy=RESOLVED,
        )
        versions = ExtractionVersions(self.run, EXTRACTOR_VERSION, TAXONOMY_REGISTRY_VERSION)
        started = datetime.now(UTC) + self.clock_skew
        return store_extraction(change_set, source, versions, started, instance)

    def file(
        self,
        values: Mapping[tuple[ConceptRef, Span], str | None],
        *,
        days: int | None = None,
        decimals: str = "0",
    ) -> int:
        """File and extract; ``None`` stands for a value the extractor had to reject."""
        source = self.discover(days)
        with knowledge_transaction(self.writer, run_id=self.run, stage="extract") as change_set:
            extraction = self.store(change_set, source, values, decimals)
        self.extractions.append(extraction)
        return extraction

    def current(self, concept: ConceptRef, span: Span, seq: int | None = None) -> dict[str, Any]:
        with self.engine.connect() as connection:
            known = knowledge_point(connection) if seq is None else seq
            period, name = connection.execute(
                text(
                    "SELECT p.id, k.id FROM fiscal_period p, xbrl_concept k "
                    "WHERE p.company_id = :c AND k.local_name = :n "
                    "AND (p.start_date, p.end_date) = (:start, :end)"
                ),
                {"c": self.company, "start": span[0], "end": span[1], "n": concept.local_name},
            ).one()
            found = [
                dict(c)
                for c in claims_as_of(connection, self.company, known_seq=known)
                if (c["period_id"], c["concept_id"]) == (period, name)
            ]
        assert len(found) == 1
        return found[0]

    def derive(self) -> int:
        return derive_quarters(self.writer, run_id=self.run)

    def calculation(self) -> tuple[Any, ...] | None:
        with self.engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT id, value, value_low, value_high FROM calculation "
                    "WHERE ended_change_set_id IS NULL"
                )
            ).one_or_none()
        return None if row is None else tuple(row)

    def ending(self) -> str:
        return scalar(
            self.engine,
            "SELECT ended_reason FROM calculation WHERE ended_change_set_id IS NOT NULL",
        )

    def seq(self) -> int:
        with self.engine.connect() as connection:
            return knowledge_point(connection)


@pytest.fixture
def book(engine: Engine) -> Book:
    book = Book(engine)
    book.file({(CASH, Q1): "1000", (CASH, HALF): "2500"})
    assert book.derive() == 1
    return book


def test_a_quarter_is_the_difference_with_the_rounding_of_both(book: Book) -> None:
    found = book.calculation()

    assert found is not None
    assert found[1:] == (Decimal(1500), Decimal(1499), Decimal(1501))
    assert book.derive() == 0  # nothing new the second time


def test_a_restatement_ends_what_rested_on_the_old_value(book: Book) -> None:
    before = book.seq()

    book.file({(CASH, HALF): "2600"})

    assert book.calculation() is None
    assert book.ending() == "inputs_restated"
    assert book.current(CASH, HALF)["value"] == 2600
    assert book.current(CASH, HALF, seq=before)["value"] == 2500  # history is still readable
    assert book.derive() == 1
    found = book.calculation()
    assert found is not None
    assert found[1] == 1600


def test_a_finer_rounding_counts_as_new_information(engine: Engine) -> None:
    book = Book(engine)
    book.file({(CASH, Q1): "1000", (CASH, HALF): "3000"}, decimals="-3")
    book.derive()

    book.file({(CASH, HALF): "3000"}, decimals="0")

    assert book.calculation() is None


def test_a_confirmation_changes_nothing(book: Book) -> None:
    before = book.calculation()

    book.file({(CASH, HALF): "2500"})

    assert book.calculation() == before


def test_an_older_filing_read_later_does_not_displace(book: Book) -> None:
    before = book.calculation()

    book.file({(CASH, HALF): "2400"}, days=-30)

    assert book.calculation() == before
    assert book.current(CASH, HALF)["value"] == 2500


def test_an_old_value_never_shows_through_a_later_rejection(book: Book) -> None:
    book.file({(CASH, HALF): None})

    claim = book.current(CASH, HALF)
    assert (claim["claim_kind"], claim["value"]) == ("rejection", None)
    assert book.calculation() is None
    assert book.derive() == 0  # the missing half year is not replaced by the older one

    book.file({(CASH, HALF): "2700"})

    assert book.current(CASH, HALF)["value"] == 2700


def test_a_host_clock_ahead_of_the_database_does_not_matter(engine: Engine) -> None:
    book = Book(engine)
    book.clock_skew = timedelta(seconds=2)

    book.file({(CASH, Q1): "1000"})

    assert book.current(CASH, Q1)["value"] == 1000


# --- What the database refuses, whatever the writer does -----------------------------------


def _refused(book: Book, statement: str, match: str, **params: object) -> None:
    with (
        pytest.raises(IntegrityError, match=match),
        knowledge_transaction(book.engine, run_id=book.run, stage="careless") as change_set,
    ):
        change_set.connection.execute(text(statement), {"cs": change_set.id, **params})


RETRACT = (
    "UPDATE fact_extraction SET ended_change_set_id = :cs, ended_reason = 'retracted' "
    "WHERE id = :id"
)


def test_an_extraction_cannot_end_under_a_current_calculation(book: Book) -> None:
    _refused(book, RETRACT, "still rests on", id=book.extractions[0])


def test_even_the_owner_cannot_rewrite_a_fact(book: Book) -> None:
    for statement in ("UPDATE fact SET value = 1", "DELETE FROM fact", "TRUNCATE fact CASCADE"):
        with pytest.raises(IntegrityError, match="immutable"), book.engine.begin() as connection:
            connection.execute(text(statement))


def test_a_calculation_must_follow_from_its_inputs(book: Book) -> None:
    """The same rows again, with another value."""
    book.file({(CASH, HALF): "2600"})
    copy = (
        "WITH c AS (INSERT INTO calculation (subject_id, company_id, period_id, run_id, formula, "
        "formula_version, input_hash, value, value_low, value_high, created_change_set_id) "
        "SELECT subject_id, company_id, period_id, run_id, formula, formula_version, "
        "repeat('b', 64), 7, 6, 8, :cs FROM calculation RETURNING id) "
        "INSERT INTO calculation_input (calculation_id, role, subject_id, "
        "company_id, concept_id, dimension_set_id, unit, fy_start, period_start, period_end, "
        "fact_id, input_period_id, input_start, input_end, value, decimals_lexical, value_low, "
        "value_high) SELECT c.id, role, subject_id, company_id, concept_id, "
        "dimension_set_id, unit, fy_start, period_start, period_end, fact_id, input_period_id, "
        "input_start, input_end, value, decimals_lexical, value_low, value_high "
        "FROM calculation_input, c"
    )

    _refused(book, copy, "does not follow from")


# --- Two sessions (T-STALE-9 to 12) ----------------------------------------------------------


def _race(
    book: Book,
    first: Callable[[ChangeSet], object],
    second: Callable[[ChangeSet], object],
) -> Worker:
    """``first`` holds its stamped transaction open until ``second`` has done its work."""
    second_ready, first_stamped = [False], [False]

    def hold(_: Connection) -> None:
        first_stamped[0] = True
        deadline = time.monotonic() + 10
        while not second_ready[0] and time.monotonic() < deadline:
            time.sleep(0.01)

    def run_second() -> None:
        while not first_stamped[0]:
            time.sleep(0.01)
        try:
            with knowledge_transaction(book.engine, run_id=book.run, stage="second") as cs:
                second(cs)
                second_ready[0] = True  # before the commit, which waits for the first session
        finally:
            second_ready[0] = True  # a failure must not leave the first session waiting

    worker = Worker(run_second).start()
    with knowledge_transaction(
        book.engine, run_id=book.run, stage="first", on_stamped=hold
    ) as change_set:
        first(change_set)
    worker.join()
    return worker


def _insert_same_calculation(change_set: ChangeSet) -> None:
    """A second calculation on the inputs of the ended one, as a stale derive would write."""
    connection = change_set.connection
    new = connection.execute(
        text(
            "INSERT INTO calculation (subject_id, company_id, period_id, run_id, formula, "
            "formula_version, input_hash, value, value_low, value_high, created_change_set_id) "
            "SELECT subject_id, company_id, period_id, run_id, formula, formula_version, "
            "input_hash, value, value_low, value_high, :cs FROM calculation LIMIT 1 RETURNING id"
        ),
        {"cs": change_set.id},
    ).scalar_one()
    connection.execute(
        text(
            "INSERT INTO calculation_input (calculation_id, role, subject_id, "
            "company_id, concept_id, dimension_set_id, unit, fy_start, period_start, period_end, "
            "fact_id, input_period_id, input_start, input_end, value, decimals_lexical, "
            "value_low, value_high) SELECT :new, role, subject_id, company_id, "
            "concept_id, dimension_set_id, unit, fy_start, period_start, period_end, fact_id, "
            "input_period_id, input_start, input_end, value, decimals_lexical, value_low, "
            "value_high FROM calculation_input WHERE calculation_id <> :new"
        ),
        {"new": new},
    )


def _end_calculation(change_set: ChangeSet) -> None:
    change_set.connection.execute(
        text(
            "UPDATE calculation SET ended_change_set_id = :cs, ended_reason = 'inputs_ended' "
            "WHERE ended_change_set_id IS NULL"
        ),
        {"cs": change_set.id},
    )


@pytest.fixture
def underived(book: Book) -> Book:
    """The same facts with no current calculation, but its rows to copy."""
    with knowledge_transaction(book.engine, run_id=book.run, stage="reset") as change_set:
        _end_calculation(change_set)
    return book


def test_race_derive_first_then_restatement(underived: Book) -> None:
    source = underived.discover()
    worker = _race(
        underived,
        _insert_same_calculation,
        lambda cs: underived.store(cs, source, {(CASH, HALF): "2600"}),
    )

    assert isinstance(worker.error, IntegrityError)
    assert "displaces fact" in str(worker.error)
    assert scalar(underived.engine, DISPLACED) == 0


def test_race_restatement_first_then_derive(underived: Book) -> None:
    source = underived.discover()
    worker = _race(
        underived,
        lambda cs: underived.store(cs, source, {(CASH, HALF): "2600"}),
        _insert_same_calculation,
    )

    assert isinstance(worker.error, IntegrityError)
    assert "is not current" in str(worker.error)
    assert scalar(underived.engine, DISPLACED) == 0


def _retract(book: Book) -> Callable[[ChangeSet], object]:
    return lambda cs: cs.connection.execute(text(RETRACT), {"cs": cs.id, "id": book.extractions[0]})


def test_race_retraction_first_then_derive(underived: Book) -> None:
    worker = _race(underived, _retract(underived), _insert_same_calculation)

    assert isinstance(worker.error, IntegrityError)
    assert "is not current" in str(worker.error)
    assert scalar(underived.engine, DISPLACED) == 0


def test_race_derive_first_then_retraction(underived: Book) -> None:
    worker = _race(underived, _insert_same_calculation, _retract(underived))

    assert isinstance(worker.error, IntegrityError)
    assert "still rests on" in str(worker.error)
    assert scalar(underived.engine, DISPLACED) == 0
