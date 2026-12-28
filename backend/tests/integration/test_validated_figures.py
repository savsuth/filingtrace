"""What ends a validated figure: every mistake, every undecided value and every later change.

It starts from invented reports that carry a real CIK, because only a transcription of a real
filing can be ``validated``. All of them are transcribed and approved, and so is every mapping.
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.conftest import REPO_DIR
from tests.integration import two_people
from tests.integration.conftest import synthetic_pipeline
from tests.integration.own_tags import standard_documents
from tests.integration.test_universe_growth import run, stand, write
from weekly_intel.pipeline import Pipeline
from weekly_intel.spike_a.scope import SPIKE_A
from weekly_intel.synthetic.taxonomy import write_library
from weekly_intel.validate.config import EvidenceFileError
from weekly_intel.validate.report import CompanyReport

pytestmark = pytest.mark.db


@dataclass
class Validated:
    """Caterpillar's CIK over invented reports: transcribed, approved, mappings approved."""

    pipeline: Pipeline
    pages: Path

    @property
    def directory(self) -> Path:
        return self.pipeline.config_dir / "validation"

    @property
    def transcription(self) -> Path:
        return self.directory / "CAT.yaml"

    def report(self) -> CompanyReport:
        found, _ = self.pipeline.validate(self.pages)
        return next(c for c in found.companies if c.ticker == "CAT")

    def of(self, figure: str) -> tuple[str, str, str]:
        found = next(c for c in self.report().conclusions if c.figure == figure)
        return found.status, found.state, found.reason


@pytest.fixture(scope="module")
def stored(admin_url: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Validated]:
    root = tmp_path_factory.mktemp("stored")
    with synthetic_pipeline(admin_url, root) as fresh:
        write_library(root / "standard", standard_documents([2024, 2025, 2026]))
        manifest = root / "standard" / "manifest.json"
        manifest.write_text(manifest.read_text().replace('"synthetic"', '"official"'))
        shutil.copytree(REPO_DIR / "config", root / "product")
        rules = root / "product" / "validation.yaml"
        rules.write_text(rules.read_text().replace("mapping: proposed", "mapping: approved"))
        product = replace(fresh, config_dir=root / "product", taxonomies=root / "standard")
        cat = next(c.cik for c in SPIKE_A.companies if c.ticker == "CAT")
        printed = write(stand(cat, 0), range(4, 9), root / "packages")
        run(product, root / "packages")
        two_people.transcribe(
            product.config_dir, "CAT", [*printed.values()], root / "packages", on=date(2027, 7, 1)
        )
        yield Validated(product, root / "packages")


@pytest.fixture
def cat(stored: Validated, tmp_path: Path) -> Validated:
    """The same database, with configuration and pages of its own."""
    shutil.copytree(stored.pipeline.config_dir, tmp_path / "product")
    shutil.copytree(stored.pages, tmp_path / "pages")
    return Validated(replace(stored.pipeline, config_dir=tmp_path / "product"), tmp_path / "pages")


Document = dict[str, Any]


def edit(path: Path, change: Callable[[Document], None]) -> None:
    document = yaml.safe_load(path.read_text())
    change(document)
    path.write_text(yaml.safe_dump(document, sort_keys=False))


def latest(document: Document) -> Document:
    """The last transcribed report's own quarter of revenue."""
    values = [v for v in document["filings"][-1]["values"] if v["figure"] == "revenue"]
    return max(values, key=lambda v: (v["end"], v["start"]))


def review_of_the_latest(cat: Validated) -> Path:
    accession = yaml.safe_load(cat.transcription.read_text())["filings"][-1]["accession_no"]
    return cat.directory / "reviews" / f"CAT.{accession}.yaml"


def approve_again(cat: Validated) -> None:
    """The reviewer missed it: every review fits the changed transcription and approves it."""
    for filing in yaml.safe_load(cat.transcription.read_text())["filings"]:
        review = two_people.approval(cat.transcription, filing, at="2027-07-02 09:00")
        path = cat.directory / "reviews" / f"CAT.{filing['accession_no']}.yaml"
        path.write_text(yaml.safe_dump(review, sort_keys=False))


def test_the_starting_point_is_validated(cat: Validated) -> None:
    assert cat.of("revenue")[:2] == ("validated", "validated")
    assert cat.of("free_cash_flow")[:2] == ("validated", "validated")


def change_the_transcription(cat: Validated) -> None:
    cat.transcription.write_text(cat.transcription.read_text() + "\n")


def change_the_page(cat: Validated) -> None:
    filing = yaml.safe_load(cat.transcription.read_text())["filings"][-1]
    page = cat.pages / filing["source"]["file"]
    page.write_bytes(page.read_bytes() + b"\n")


def change_page_and_hash(cat: Validated) -> None:
    """Somebody makes the transcription fit the changed page; its own hash gives it away."""
    change_the_page(cat)

    def fit(document: Document) -> None:
        source = document["filings"][-1]["source"]
        source["sha256"] = hashlib.sha256((cat.pages / source["file"]).read_bytes()).hexdigest()

    edit(cat.transcription, fit)


def another_page(cat: Validated) -> None:
    edit(review_of_the_latest(cat), lambda r: r.update(page_sha256="0" * 64))


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (change_the_transcription, "the transcription changed"),
        (change_the_page, "the page changed"),
        (change_page_and_hash, "the transcription changed"),
        (another_page, "it was made against another page"),
    ],
)
def test_a_review_counts_only_for_what_was_reviewed(
    cat: Validated, change: Callable[[Validated], None], why: str
) -> None:
    change(cat)
    report, _ = cat.pipeline.validate(cat.pages)
    company = next(c for c in report.companies if c.ticker == "CAT")
    revenue = next(c for c in company.conclusions if c.figure == "revenue")
    assert (revenue.status, revenue.state) == ("provisional", "review_out_of_date")
    assert "review out of date: " in revenue.reason
    assert any(why in item for item in report.void_reviews)


def leave_pending(review: Document) -> None:
    review["decision"] = "pending"


def leave_one_pending(review: Document) -> None:
    latest({"filings": [review]})["decision"] = "pending"


def leave_one_blank(review: Document) -> None:
    latest({"filings": [review]})["decision"] = None


def leave_one_out(review: Document) -> None:
    review["values"].remove(latest({"filings": [review]}))


def forget_the_whole(review: Document) -> None:
    del review["decision"]


@pytest.mark.parametrize(
    ("change", "net_income"),
    [
        (leave_pending, "provisional"),
        (forget_the_whole, "provisional"),
        (leave_one_pending, "validated"),
        (leave_one_blank, "validated"),
        (leave_one_out, "validated"),
    ],
)
def test_what_was_not_decided_is_pending_and_only_that(
    cat: Validated, change: Callable[[Document], None], net_income: str
) -> None:
    edit(review_of_the_latest(cat), change)
    status, state, reason = cat.of("revenue")
    assert (status, state) == ("provisional", "review_pending")
    assert "review pending: " in reason
    assert cat.of("net_income")[0] == net_income
    assert cat.of("gross_profit_calculated")[0] == "provisional"  # made of revenue


def test_a_rejected_transcription_and_a_dispute_prove_nothing(cat: Validated) -> None:
    review = review_of_the_latest(cat)
    edit(
        review,
        lambda r: latest({"filings": [r]}).update(
            discrepancy="program_differs", notes="the tag is of segment sales"
        ),
    )
    assert cat.of("revenue")[:2] == ("provisional", "unresolved")
    edit(review, lambda r: r.update(decision="reject", notes="another company's report"))
    assert cat.of("net_income")[:2] == ("provisional", "rejected")


def scale(document: Document) -> None:
    latest(document)["scale"] = 1_000


def sign(document: Document) -> None:
    latest(document)["outflow"] = True


def unit(document: Document) -> None:
    latest(document)["unit"] = "shares"


def one_column_off(document: Document) -> None:
    """The right row, dates and label, and the number of the column beside it."""
    mine = latest(document)
    other = min(
        (v for v in document["filings"][-1]["values"] if v["figure"] == "revenue"),
        key=lambda v: v["end"],
    )
    assert other["printed"] != mine["printed"]
    mine["printed"] = other["printed"]


def period(document: Document) -> None:
    """The number of this quarter written down for the quarter a year before."""
    values = [v for v in document["filings"][-1]["values"] if v["figure"] == "revenue"]
    mine = latest(document)
    other = min(values, key=lambda v: v["end"])
    document["filings"][-1]["values"].remove(other)
    mine |= {"start": other["start"], "end": other["end"], "vintage": "comparative"}


def another_report(document: Document) -> None:
    document["filings"][-1]["form"] = "10-K/A"


@pytest.mark.parametrize(
    ("mistake", "outcome", "status"),
    [
        (scale, "scale_mismatch", "contradicted"),
        (sign, "sign_mismatch", "contradicted"),
        (unit, "unit_mismatch", "provisional"),
        (one_column_off, "value_mismatch", "contradicted"),
        (period, "value_mismatch", "contradicted"),
        (another_report, "filing_mismatch", "provisional"),
    ],
)
def test_a_mistake_that_both_people_missed_is_still_found(
    cat: Validated, mistake: Callable[[Document], None], outcome: str, status: str
) -> None:
    edit(cat.transcription, mistake)
    approve_again(cat)
    report = cat.report()
    revenue = next(c for c in report.conclusions if c.figure == "revenue")
    assert revenue.status == status, revenue
    assert outcome in {c["outcome"] for c in report.content["checks"] if c["figure"] == "revenue"}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"reviewed_by": "FIRST  person"}, "cannot review their own work"),
        ({"reviewed_at": "2027-06-30 09:00"}, "before the transcription"),
        ({"reviewed_by": None}, "needs a name and a time"),
        ({"accession_no": "0000000000-27-000001"}, "which is not there"),
        ({"transcription": "MSFT.yaml"}, "which is not there"),
        ({"reviewed_at": date(2027, 7, 2)}, "the date and the time"),
    ],
)
def test_a_review_that_cannot_be_one_stops_the_validation(
    cat: Validated, change: Document, message: str
) -> None:
    edit(review_of_the_latest(cat), lambda r: r.update(change))
    with pytest.raises(EvidenceFileError, match=message):
        cat.report()
