"""T-PROV: documents, filings, filing documents and retrievals (ADR 0001 rev 6, 6.2, 13.2).

Orphan-file adoption belongs to the document store code, which is a later M1 step; this
module covers the schema that 0002 creates.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from tests.integration.helpers import insert_company, insert_run, scalar
from weekly_intel.db.knowledge import ChangeSet, knowledge_transaction

pytestmark = pytest.mark.db

ACCESSION_A = "0001045810-25-000001"
ACCESSION_B = "0001045810-25-000002"


@dataclass
class Context:
    engine: Engine
    run: int
    company: int
    other_company: int


@pytest.fixture
def ctx(engine: Engine) -> Context:
    with engine.begin() as connection:
        return Context(
            engine,
            insert_run(connection),
            insert_company(connection),
            insert_company(connection, "0000789019", "MSFT"),
        )


def add_filing(cs: ChangeSet, company: int, accession: str, **extra: object) -> int:
    values: dict[str, object] = {
        "company_id": company,
        "accession_no": accession,
        "form": "10-Q",
        "filed_at": "2025-08-27",
        "accepted_at": "2025-08-27T20:05:00Z",
        "is_xbrl": True,
        "is_inline_xbrl": True,
        "discovered_change_set_id": cs.id,
    }
    values.update(extra)
    columns = ", ".join(values)
    params = ", ".join(f":{name}" for name in values)
    return cs.connection.execute(
        text(f"INSERT INTO filing ({columns}) VALUES ({params}) RETURNING id"), values
    ).scalar_one()


def add_document(connection: Connection, sha: str, size: int = 10) -> int:
    return connection.execute(
        text("INSERT INTO document (sha256, byte_size) VALUES (:sha, :size) RETURNING id"),
        {"sha": sha, "size": size},
    ).scalar_one()


def add_retrieval(cs: ChangeSet, run: int, **values: object) -> int:
    row: dict[str, object] = {
        "source": "sec_edgar",
        "resource_kind": "filing_file",
        "url": "https://www.sec.gov/Archives/edgar/data/1045810/x.htm",
        "fetched_at": "2025-08-28T00:00:00Z",
        "http_status": 200,
        "run_id": run,
        "created_change_set_id": cs.id,
    }
    row.update(values)
    columns = ", ".join(row)
    params = ", ".join(f":{name}" for name in row)
    return cs.connection.execute(
        text(f"INSERT INTO retrieval ({columns}) VALUES ({params}) RETURNING id"), row
    ).scalar_one()


@pytest.fixture
def open_change_set(ctx: Context) -> Iterator[ChangeSet]:
    """A change set whose transaction is rolled back after the test body."""
    with ctx.engine.connect() as connection:
        connection.begin()
        change_set = connection.execute(
            text("INSERT INTO change_set (run_id, stage) VALUES (:run, 'test') RETURNING id"),
            {"run": ctx.run},
        ).scalar_one()
        yield ChangeSet(connection=connection, id=change_set)
        connection.rollback()


def test_one_document_two_filings_three_retrievals(ctx: Context) -> None:
    with knowledge_transaction(ctx.engine, run_id=ctx.run, stage="fetch") as cs:
        filing_a = add_filing(cs, ctx.company, ACCESSION_A)
        filing_b = add_filing(cs, ctx.company, ACCESSION_B, form="10-Q/A")
        document = add_document(cs.connection, "d" * 64)
        for filing in (filing_a, filing_b):
            cs.connection.execute(
                text(
                    "INSERT INTO filing_document (filing_id, filename, document_id, sec_type, "
                    "created_change_set_id) VALUES (:f, 'ex99.htm', :d, 'EX-99.1', :cs)"
                ),
                {"f": filing, "d": document, "cs": cs.id},
            )
        for url, filing in (("u1", filing_a), ("u1", filing_a), ("u2", filing_b)):
            add_retrieval(
                cs,
                ctx.run,
                url=url,
                filing_id=filing,
                subject_company_id=ctx.company,
                document_id=document,
            )
    with ctx.engine.connect() as connection:
        counts = connection.execute(
            text(
                "SELECT (SELECT count(*) FROM document), (SELECT count(*) FROM filing_document), "
                "(SELECT count(*) FROM retrieval), "
                "(SELECT count(DISTINCT url) FROM retrieval)"
            )
        ).one()
    assert tuple(counts) == (1, 2, 3, 2)


def test_new_bytes_at_the_same_url_are_a_new_document(ctx: Context) -> None:
    with knowledge_transaction(ctx.engine, run_id=ctx.run, stage="fetch") as cs:
        for sha in ("e" * 64, "f" * 64):
            document = add_document(cs.connection, sha)
            add_retrieval(
                cs,
                ctx.run,
                resource_kind="companyfacts_json",
                url="https://data.sec.gov/api/xbrl/companyfacts/CIK0001045810.json",
                subject_company_id=ctx.company,
                document_id=document,
            )
    with ctx.engine.connect() as connection:
        documents = connection.execute(
            text("SELECT count(DISTINCT document_id), count(DISTINCT url) FROM retrieval")
        ).one()
    assert tuple(documents) == (2, 1)


@pytest.mark.parametrize(
    ("sha", "size", "constraint"),
    [
        ("not-a-hash", 1, "ck_document_sha256_format"),
        ("a" * 64, -1, "ck_document_byte_size_non_negative"),
    ],
)
def test_document_checks(engine: Engine, sha: str, size: int, constraint: str) -> None:
    with pytest.raises(IntegrityError, match=constraint), engine.begin() as connection:
        add_document(connection, sha, size)


def test_document_sha256_is_unique(engine: Engine) -> None:
    with engine.begin() as connection:
        add_document(connection, "a" * 64)
    with pytest.raises(IntegrityError, match="uq_document_sha256"), engine.begin() as c:
        add_document(c, "a" * 64)


FILING_REJECTIONS = [
    ({"accession_no": "0001045810-25-1"}, "ck_filing_accession_no_format"),
    ({"collection_status": "lost"}, "ck_filing_collection_status"),
    ({"collection_status": "failed"}, "ck_filing_failed_has_error"),
    ({"collection_error": "boom"}, "ck_filing_failed_has_error"),
    ({"collection_status": "collected", "collection_attempts": 1}, "ck_filing_collected_at"),
    ({"collected_at": "2025-08-28T00:00:00Z"}, "ck_filing_collected_at"),
    ({"collection_attempts": -1}, "ck_filing_attempts_non_negative"),
    (
        {"collection_status": "collected", "collected_at": "2025-08-28T00:00:00Z"},
        "ck_filing_collected_after_attempt",
    ),
]


@pytest.mark.parametrize(("values", "constraint"), FILING_REJECTIONS)
def test_filing_checks(
    ctx: Context, open_change_set: ChangeSet, values: dict[str, object], constraint: str
) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        add_filing(open_change_set, ctx.company, ACCESSION_A, **values)


def test_filing_accession_is_unique(ctx: Context, open_change_set: ChangeSet) -> None:
    add_filing(open_change_set, ctx.company, ACCESSION_A)
    with pytest.raises(IntegrityError, match="uq_filing_accession_no"):
        add_filing(open_change_set, ctx.other_company, ACCESSION_A)


# Each case starts from a valid failed FRED request and changes exactly one thing, so
# exactly one CHECK fails (PostgreSQL tests CHECKs in name order).
VALID_FAILED_FRED: dict[str, object] = {
    "source": "fred",
    "resource_kind": "fred_series",
    "http_status": 503,
    "error": "unavailable",
}

RETRIEVAL_REJECTIONS = [
    ({"source": "bloomberg"}, "ck_retrieval_source"),
    ({"resource_kind": "rss"}, "ck_retrieval_resource_kind"),
    ({"resource_kind": "filing_file"}, "ck_retrieval_filing_resources_have_filing"),
    ({"resource_kind": "submissions_json"}, "ck_retrieval_company_resources_have_company"),
    ({"subject_company_id": "COMPANY"}, "ck_retrieval_fred_has_no_company"),
    ({"http_status": 200, "error": None}, "ck_retrieval_document_iff_ok"),
    ({"error": None}, "ck_retrieval_error_iff_not_ok"),
    ({"http_status": 304}, "ck_retrieval_error_iff_not_ok"),
]


@pytest.mark.parametrize(("values", "constraint"), RETRIEVAL_REJECTIONS)
def test_retrieval_checks(
    ctx: Context, open_change_set: ChangeSet, values: dict[str, object], constraint: str
) -> None:
    row = {**VALID_FAILED_FRED, **values}
    row = {k: (ctx.company if v == "COMPANY" else v) for k, v in row.items()}
    add_retrieval(open_change_set, ctx.run, **VALID_FAILED_FRED)  # the base row is valid
    with pytest.raises(IntegrityError, match=constraint):
        add_retrieval(open_change_set, ctx.run, **row)


def test_retrieval_filing_needs_its_company(ctx: Context, open_change_set: ChangeSet) -> None:
    """E9: under MATCH SIMPLE a NULL company would skip the foreign key; the CHECK stops it."""
    filing = add_filing(open_change_set, ctx.company, ACCESSION_A)
    document = add_document(open_change_set.connection, "a" * 64)
    with pytest.raises(IntegrityError, match="ck_retrieval_filing_has_company"):
        add_retrieval(open_change_set, ctx.run, filing_id=filing, document_id=document)


def test_retrieval_filing_and_company_must_agree(ctx: Context, open_change_set: ChangeSet) -> None:
    filing = add_filing(open_change_set, ctx.company, ACCESSION_A)
    document = add_document(open_change_set.connection, "a" * 64)
    with pytest.raises(IntegrityError, match="fk_retrieval_filing_id_filing"):
        add_retrieval(
            open_change_set,
            ctx.run,
            filing_id=filing,
            subject_company_id=ctx.other_company,
            document_id=document,
        )


def test_filing_document_superkey_and_primary_key(ctx: Context, open_change_set: ChangeSet) -> None:
    filing = add_filing(open_change_set, ctx.company, ACCESSION_A)
    document = add_document(open_change_set.connection, "a" * 64)
    insert = text(
        "INSERT INTO filing_document (filing_id, filename, document_id, sec_type, "
        "created_change_set_id) VALUES (:f, 'a.htm', :d, '10-Q', :cs)"
    )
    params = {"f": filing, "d": document, "cs": open_change_set.id}
    open_change_set.connection.execute(insert, params)
    with pytest.raises(IntegrityError, match="pk_filing_document"):
        open_change_set.connection.execute(insert, params)


def test_fiscal_period_has_the_superkeys_later_migrations_reference(engine: Engine) -> None:
    with engine.connect() as connection:
        keys = set(
            connection.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid = 'fiscal_period'::regclass AND contype = 'u'"
                )
            ).scalars()
        )
    assert "UNIQUE (id, company_id)" in keys
    assert "UNIQUE (id, company_id, start_date, end_date)" in keys


def test_filing_superkeys_exist(engine: Engine) -> None:
    with engine.connect() as connection:
        keys = set(
            connection.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid = 'filing'::regclass AND contype = 'u'"
                )
            ).scalars()
        )
    assert {"UNIQUE (id, company_id)", "UNIQUE (id, company_id, accepted_at)"} <= keys


# Revision 8 follow-up: a retrieval's run must be the run of the change set it was written in.
def test_retrieval_with_its_change_sets_run_is_accepted(ctx: Context) -> None:
    with knowledge_transaction(ctx.engine, run_id=ctx.run, stage="fetch") as cs:
        retrieval = add_retrieval(cs, ctx.run, **VALID_FAILED_FRED)
    with ctx.engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT r.run_id, c.run_id FROM retrieval r "
                "JOIN change_set c ON c.id = r.created_change_set_id WHERE r.id = :i"
            ),
            {"i": retrieval},
        ).one()
    assert row[0] == row[1] == ctx.run


def test_retrieval_with_another_runs_id_is_refused(ctx: Context) -> None:
    with ctx.engine.begin() as connection:
        other = insert_run(connection, stage="other")
    with (
        pytest.raises(IntegrityError, match="fk_retrieval_created_change_set_id_change_set"),
        knowledge_transaction(ctx.engine, run_id=ctx.run, stage="fetch") as cs,
    ):
        add_retrieval(cs, other, **VALID_FAILED_FRED)


def test_retrieval_cannot_be_attributed_to_an_abandoned_run(ctx: Context) -> None:
    """The audit's case: a running run's change set, an abandoned run's id."""
    with ctx.engine.begin() as connection:
        abandoned = insert_run(connection, stage="collect")
        connection.execute(
            text(
                "UPDATE run SET status = 'abandoned', finished_at = clock_timestamp(), "
                "error = 'abandoned', recovered_by_run_id = :by WHERE id = :id"
            ),
            {"by": ctx.run, "id": abandoned},
        )
    with (
        pytest.raises(IntegrityError, match="fk_retrieval_created_change_set_id_change_set"),
        knowledge_transaction(ctx.engine, run_id=ctx.run, stage="fetch") as cs,
    ):
        add_retrieval(cs, abandoned, **VALID_FAILED_FRED)
    assert scalar(ctx.engine, "SELECT count(*) FROM retrieval") == 0


def test_change_set_has_the_id_run_superkey(engine: Engine) -> None:
    with engine.connect() as connection:
        keys = set(
            connection.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid = 'change_set'::regclass AND contype = 'u'"
                )
            ).scalars()
        )
    assert "UNIQUE (id, run_id)" in keys
