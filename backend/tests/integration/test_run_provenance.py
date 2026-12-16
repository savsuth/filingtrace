"""T-BUILD and T-REPRO, database part (ADR 0001 revision 6, sections 3.2 and 3.3)."""

from __future__ import annotations

import itertools

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from tests.integration.helpers import insert_failed_retrieval, insert_run
from weekly_intel.db.knowledge import knowledge_transaction, production_change_sets

pytestmark = pytest.mark.db


@pytest.mark.parametrize(
    ("build_source", "git_dirty", "environment_verified"),
    list(itertools.product(["ci", "local"], [False, True], [True, False])),
)
def test_production_eligible_follows_the_generated_rule(
    engine: Engine, build_source: str, git_dirty: bool, environment_verified: bool
) -> None:
    with engine.begin() as connection:
        run = insert_run(
            connection,
            build_source=build_source,
            git_dirty=git_dirty,
            environment_verified=environment_verified,
        )
        eligible = connection.execute(
            text("SELECT production_eligible FROM run WHERE id = :id"), {"id": run}
        ).scalar_one()
    assert eligible == (build_source == "ci" and not git_dirty and environment_verified)


@pytest.mark.parametrize(
    ("column", "value", "constraint"),
    [
        ("git_sha", "abc", "ck_run_git_sha_format"),
        ("git_sha", "A" * 40, "ck_run_git_sha_format"),
        ("build_source", "laptop", "ck_run_build_source"),
        ("lockfile_sha256", "xyz", "ck_run_lockfile_sha256_format"),
    ],
)
def test_run_provenance_checks(engine: Engine, column: str, value: str, constraint: str) -> None:
    with pytest.raises(IntegrityError, match=constraint), engine.begin() as connection:
        insert_run(connection, **{column: value})


def test_generated_eligibility_cannot_be_written(engine: Engine) -> None:
    with pytest.raises(Exception, match="production_eligible"), engine.begin() as connection:
        insert_run(connection, production_eligible=True)


def test_run_components(engine: Engine) -> None:
    with engine.begin() as connection:
        run = insert_run(connection)
        for component, version in (("config_loader", "config-loader/1"), ("edgartools", "6.6.0")):
            connection.execute(
                text("INSERT INTO run_component VALUES (:r, :c, :v)"),
                {"r": run, "c": component, "v": version},
            )
    with pytest.raises(IntegrityError, match="ck_run_component_component"), engine.begin() as c:
        c.execute(text("INSERT INTO run_component VALUES (:r, 'linter', '1')"), {"r": run})
    with pytest.raises(IntegrityError, match="pk_run_component"), engine.begin() as c:
        c.execute(text("INSERT INTO run_component VALUES (:r, 'edgartools', '7')"), {"r": run})


def test_briefing_stub_excludes_knowledge_from_ineligible_runs(engine: Engine) -> None:
    with engine.begin() as connection:
        clean = insert_run(connection, stage="clean")
        dirty = insert_run(connection, stage="dirty", git_dirty=True)
    stamped: dict[str, int] = {}
    for name, run in (("clean", clean), ("dirty", dirty), ("clean-late", clean)):
        with knowledge_transaction(engine, run_id=run, stage=name) as cs:
            insert_failed_retrieval(cs.connection, run, cs.id)
        stamped[name] = cs.id
    with engine.connect() as connection:
        assert production_change_sets(connection, known_seq=2) == [stamped["clean"]]
        assert production_change_sets(connection, known_seq=3) == [
            stamped["clean"],
            stamped["clean-late"],
        ]
