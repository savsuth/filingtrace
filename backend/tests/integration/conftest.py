"""The synthetic dataset, run once through the whole pipeline, for read-only tests."""

from __future__ import annotations

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import create_engine, make_url, text

from tests.conftest import REPO_DIR, alembic_config, database_name
from tests.integration.added import bench as bench
from tests.integration.added import sec_documents as sec_documents
from tests.integration.helpers import PROVENANCE
from weekly_intel.document_store import DocumentStore
from weekly_intel.pipeline import Pipeline
from weekly_intel.synthetic.dataset import write_dataset

TODAY = date(2026, 12, 21)


@contextmanager
def synthetic_pipeline(admin_url: str, root: Path) -> Generator[Pipeline]:
    """A migrated database of its own and an empty document store, beside the dataset."""
    write_dataset(root / "synthetic", REPO_DIR / "config" / "metrics.yaml")
    name = database_name()
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    engine = create_engine(url)
    try:
        command.upgrade(alembic_config(url), "head")
        store = DocumentStore(root / "documents")
        yield Pipeline(
            engine,
            store,
            root / "synthetic" / "config",
            PROVENANCE,
            root / "synthetic" / "taxonomies",
        )
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def fresh(admin_url: str, tmp_path: Path) -> Iterator[Pipeline]:
    with synthetic_pipeline(admin_url, tmp_path) as pipeline:
        yield pipeline


@pytest.fixture(scope="module")
def computed(admin_url: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Pipeline]:
    """Ingested, extracted, computed and reviewed. Tests may add briefings, nothing else."""
    root = tmp_path_factory.mktemp("computed")
    with synthetic_pipeline(admin_url, root) as pipeline:
        pipeline.ingest(root / "synthetic" / "filings", today=TODAY)
        pipeline.extract()
        pipeline.compute()
        pipeline.review_hypotheses()
        yield pipeline
