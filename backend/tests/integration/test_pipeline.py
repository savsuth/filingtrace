"""The synthetic dataset from filing packages to metrics. Expected values are worked out here
from the generator's input, never read back from the pipeline."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from tests.conftest import REPO_DIR
from tests.integration.conftest import TODAY
from tests.integration.helpers import scalar
from weekly_intel.api import queries
from weekly_intel.db.facts import claims_as_of
from weekly_intel.db.knowledge import knowledge_point
from weekly_intel.ingest.filings import FilingPackageError
from weekly_intel.pipeline import MixedDataError, Pipeline
from weekly_intel.reports import coverage_report
from weekly_intel.synthetic.dataset import COMPANIES

pytestmark = pytest.mark.db

ALDER, BIRCH, CEDAR = COMPANIES[:3]
ELM = COMPANIES[4]


def filings(pipeline: Pipeline) -> Path:
    return pipeline.config_dir.parent / "filings"


def metric(pipeline: Pipeline, ticker: str, key: str, year: int, quarter: int) -> Any:
    with pipeline.engine.connect() as connection:
        return connection.execute(
            text(
                "SELECT m.id, m.state, m.reason, m.value, m.value_low, m.value_high "
                "FROM metric_value m JOIN company c ON c.id = m.company_id "
                "JOIN fiscal_period p ON p.id = m.period_id WHERE c.ticker = :t "
                "AND m.metric_key = :k AND p.fiscal_year = :y AND p.fiscal_quarter = :q "
                "AND m.ended_change_set_id IS NULL"
            ),
            {"t": ticker, "k": key, "y": year, "q": quarter},
        ).one_or_none()


def states(pipeline: Pipeline, ticker: str, concept: str) -> dict[tuple[int, int], str]:
    with pipeline.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT p.fiscal_year, p.fiscal_quarter, v.state FROM coverage_current v "
                "JOIN company c ON c.id = v.company_id JOIN fiscal_period p ON p.id = v.period_id "
                "JOIN canonical_concept k ON k.id = v.canonical_concept_id "
                "WHERE c.ticker = :t AND k.key = :k"
            ),
            {"t": ticker, "k": concept},
        ).all()
    return {(year, quarter): state for year, quarter, state in rows}


def test_growth_equals_the_generators_own_numbers(computed: Pipeline) -> None:
    """Alder's Q3 FY2026 is quarter 10; a year before is quarter 6."""
    found = metric(computed, "ZALDR", "revenue_growth_yoy", 2026, 3)

    assert found.state == "present"
    assert found.value == Decimal(ALDER.revenue[10]) / ALDER.revenue[6] - 1
    assert found.value_low < found.value < found.value_high


def test_a_fourth_quarter_comes_from_the_annual_report_minus_nine_months(
    computed: Pipeline,
) -> None:
    """No filing states a fourth quarter; the lineage must end in the two facts it came from."""
    found = metric(computed, "ZALDR", "revenue_growth_yoy", 2025, 4)
    with computed.engine.connect() as connection:
        lineage = connection.execute(
            text(
                "SELECT ci.role, f.value, g.form FROM metric_input i "
                "JOIN calculation_input ci ON ci.calculation_id = i.calculation_id "
                "JOIN fact f ON f.id = ci.fact_id JOIN filing g ON g.id = f.filing_id "
                "WHERE i.metric_value_id = :m AND i.alias = 'revenue' ORDER BY ci.role"
            ),
            {"m": found.id},
        ).all()

    year, nine_months = sum(ALDER.revenue[4:8]), sum(ALDER.revenue[4:7])
    assert [tuple(row) for row in lineage] == [
        ("minuend", year * 1_000_000, "10-K"),
        ("subtrahend", nine_months * 1_000_000, "10-Q"),
    ]
    assert round(found.value, 20) == round(Decimal(ALDER.revenue[7]) / ALDER.revenue[3] - 1, 20)


def test_every_present_metric_has_inputs_that_are_current(computed: Pipeline) -> None:
    assert scalar(computed.engine, "SELECT count(*) FROM metric_value WHERE state='present'") > 500
    orphans = (
        "SELECT count(*) FROM metric_value m WHERE m.state = 'present' "
        "AND m.ended_change_set_id IS NULL AND NOT EXISTS "
        "(SELECT 1 FROM metric_input i WHERE i.metric_value_id = m.id)"
    )
    assert scalar(computed.engine, orphans) == 0


def test_missing_is_never_zero_and_says_which_kind(computed: Pipeline) -> None:
    assert set(states(computed, "ZELMS", "research_and_development").values()) == {
        "not_reported",
        "failed",
    }
    assert states(computed, "ZELMS", "revenue")[(2027, 2)] == "failed"
    assert set(states(computed, "ZFIRB", "cost_of_revenue").values()) <= {"not_applicable"}
    growth = metric(computed, "ZELMS", "revenue_growth_yoy", 2027, 2)
    assert growth is None or (growth.state != "present" and growth.value is None)


def test_unknown_namespaces_stop_the_filing_and_are_recorded(computed: Pipeline) -> None:
    with computed.engine.connect() as connection:
        failed = connection.execute(
            text(
                "SELECT c.ticker, e.error, e.fact_count FROM fact_extraction e "
                "JOIN filing f ON f.id = e.filing_id JOIN company c ON c.id = f.company_id "
                "WHERE e.status = 'failed'"
            )
        ).all()

    assert len(failed) == 1
    assert failed[0].ticker == "ZELMS"
    assert "unknown_namespace" in failed[0].error
    assert failed[0].fact_count == 0


def test_every_extraction_says_how_far_its_taxonomy_resolved(computed: Pipeline) -> None:
    with computed.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT e.status, t.status, count(*) FROM fact_extraction e "
                "LEFT JOIN taxonomy_resolution t ON t.extraction_id = e.id GROUP BY 1, 2"
            )
        ).all()
        [partial] = connection.execute(
            text("SELECT findings FROM taxonomy_resolution WHERE status = 'partial'")
        ).scalars()

    found = {(read, resolved): n for read, resolved, n in rows}
    total = scalar(computed.engine, "SELECT count(*) FROM filing")
    assert found == {
        ("succeeded", "resolved"): total - 2,
        ("succeeded", "partial"): 1,  # Birch's filing without a label linkbase
        ("failed", "unresolved"): 1,  # Elm's filing with an undeclared namespace
    }
    assert [f["code"] for f in partial if f["severity"] == "partial"] == ["missing_linkbase"]


def test_a_filing_is_read_once_its_missing_taxonomy_arrives(fresh: Pipeline) -> None:
    """The standard taxonomy was not at hand: nothing is stored, and a retry succeeds."""
    bare = replace(fresh, taxonomies=fresh.taxonomies / "none")
    bare.ingest(filings(fresh), today=date(2025, 5, 31))
    refused = bare.extract()

    assert refused.extracted == 0
    assert refused.failed > 0
    assert scalar(fresh.engine, "SELECT count(*) FROM fact") == 0
    assert (
        scalar(fresh.engine, "SELECT count(*) FROM taxonomy_resolution WHERE status = 'unresolved'")
        == refused.failed
    )
    assert fresh.extract().extracted == 0  # a failure is not retried unasked
    assert fresh.extract(retry_failed=True).extracted == refused.failed


def mislabel(pipeline: Pipeline) -> tuple[str, int]:
    """Alder's second-quarter report states the year before its own, as Oracle's of August 2026."""
    package = next(
        d
        for d in sorted((filings(pipeline) / ALDER.cik).iterdir())
        if ">Q2</dei:DocumentFiscalPeriodFocus>" in next(d.glob("*_htm.xml")).read_text("utf-8")
    )
    [instance] = package.glob("*_htm.xml")
    data = instance.read_text("utf-8")
    [year] = re.findall(r">(\d+)</dei:DocumentFiscalYearFocus>", data)
    wrong = data.replace(f">{year}</dei:DocumentF", f">{int(year) - 1}</dei:DocumentF").encode()
    before = hashlib.sha256(instance.read_bytes()).hexdigest()
    instance.write_bytes(wrong)
    listing = package / "filing.json"
    listing.write_text(
        listing.read_text("utf-8").replace(before, hashlib.sha256(wrong).hexdigest()), "utf-8"
    )
    return package.name, int(year)


def correct(pipeline: Pipeline, accession: str, stated: int, fiscal_year: int) -> None:
    (pipeline.config_dir / "fiscal_labels.yaml").write_text(
        f"corrections:\n  - {{accession: {accession}, stated: {stated}, "
        f"fiscal_year: {fiscal_year}, why: The reports around it say so.}}\n",
        "utf-8",
    )


def test_a_wrong_fiscal_year_on_the_cover_is_refused_until_a_correction_is_written(
    fresh: Pipeline,
) -> None:
    accession, year = mislabel(fresh)
    fresh.ingest(filings(fresh), today=TODAY)
    first = fresh.extract()
    error = scalar(fresh.engine, "SELECT error FROM fact_extraction WHERE error LIKE '%calendar%'")

    correct(fresh, accession, year - 1, year)
    second = fresh.extract(retry_failed=True)
    cover = scalar(
        fresh.engine, "SELECT cover FROM fact_extraction WHERE cover ? 'stated_fiscal_year'"
    )

    assert "is labelled both" in error
    assert first.failed == second.failed + 1
    assert second.extracted == 1
    assert (cover["fiscal_year"], cover["stated_fiscal_year"]) == (year, year - 1)


def test_a_correction_for_a_label_the_filing_does_not_state_is_refused(fresh: Pipeline) -> None:
    accession = sorted(p.name for p in (filings(fresh) / ALDER.cik).iterdir())[0]
    correct(fresh, accession, ALDER.first_year + 5, ALDER.first_year)
    fresh.ingest(filings(fresh), today=date(2025, 5, 31))

    assert fresh.extract().failed == 1
    assert "label_correction" in scalar(
        fresh.engine, "SELECT error FROM fact_extraction WHERE status = 'failed'"
    )


def test_stand_in_taxonomies_never_read_a_real_filing(fresh: Pipeline) -> None:
    manifest = fresh.taxonomies / "manifest.json"
    manifest.write_text(manifest.read_text().replace('"synthetic"', '"official"'))
    fresh.ingest(filings(fresh), today=date(2025, 5, 31))

    assert fresh.extract().extracted == 0
    errors = "SELECT DISTINCT split_part(error, ':', 2) FROM fact_extraction"
    assert scalar(fresh.engine, errors).strip() == "taxonomy_library_origin"


def test_a_per_share_quarter_is_never_calculated(computed: Pipeline) -> None:
    """Nine months subtracted from a year is not a quarter's earnings per share."""
    eps = states(computed, "ZALDR", "eps_diluted")

    assert (eps[(2025, 3)], eps[(2025, 4)]) == ("present", "not_reported")
    assert states(computed, "ZALDR", "net_income")[(2025, 4)] == "present"


def test_a_restated_quarter_can_be_read_as_it_was_and_as_it_is(computed: Pipeline) -> None:
    index, (_, change) = next(iter(CEDAR.restated.items()))
    start, end = CEDAR.bounds(index)

    def revenue(filed_by: datetime) -> Decimal:
        with computed.engine.connect() as connection:
            company, period, concept = connection.execute(
                text(
                    "SELECT c.id, p.id, x.id FROM company c JOIN fiscal_period p "
                    "ON p.company_id = c.id AND (p.start_date, p.end_date) = (:s, :e) "
                    "JOIN xbrl_concept x ON x.local_name = 'Revenues' WHERE c.ticker = 'ZCEDR'"
                ),
                {"s": start, "e": end},
            ).one()
            claims = claims_as_of(
                connection, company, known_seq=knowledge_point(connection), filed_by=filed_by
            )
        return next(
            c["value"] for c in claims if (c["period_id"], c["concept_id"]) == (period, concept)
        )

    before = CEDAR.revenue[index] * 1_000_000
    assert revenue(datetime(2026, 1, 1, tzinfo=UTC)) == before
    assert revenue(datetime(2026, 12, 31, tzinfo=UTC)) == before + change * 1_000_000


def test_a_quarter_mixing_restated_and_original_figures_is_withheld(computed: Pipeline) -> None:
    """The annual report of FY2025 predates the restatement of its second quarter."""
    assert states(computed, "ZCEDR", "revenue")[(2025, 4)] == "needs_review"
    growth = metric(computed, "ZCEDR", "revenue_growth_yoy", 2025, 4)
    assert (growth.state, growth.value) == ("needs_review", None)
    assert growth.reason


def test_running_a_stage_again_writes_nothing(computed: Pipeline) -> None:
    assert computed.ingest(filings(computed), today=TODAY) == 0
    assert computed.extract().extracted == 0
    assert set(computed.compute().values()) == {0}
    assert computed.review_hypotheses() == 0


_VALUES = (
    "SELECT c.ticker, p.end_date, m.metric_key, m.state, m.value, m.value_low, m.value_high "
    "FROM metric_value m JOIN company c ON c.id = m.company_id "
    "JOIN fiscal_period p ON p.id = m.period_id WHERE m.ended_change_set_id IS NULL "
    "ORDER BY 1, 2, 3"
)


def test_the_order_of_arrival_does_not_change_the_result(
    computed: Pipeline, fresh: Pipeline
) -> None:
    """Two instalments, computed after each, end where one pass over everything ends."""
    for until in (date(2026, 6, 30), TODAY):
        fresh.ingest(filings(fresh), today=until)
        fresh.extract()
        fresh.compute()

    with computed.engine.connect() as one, fresh.engine.connect() as two:
        assert two.execute(text(_VALUES)).all() == one.execute(text(_VALUES)).all()


# --- What ingestion refuses ------------------------------------------------------------------


def one_package(pipeline: Pipeline, target: Path) -> Path:
    """A copy of Alder's first filing, to damage."""
    source = sorted((filings(pipeline) / ALDER.cik).iterdir())[0]
    copy = target / ALDER.cik / source.name
    shutil.copytree(source, copy)
    return copy


def test_a_changed_file_is_refused(fresh: Pipeline, tmp_path: Path) -> None:
    package = one_package(fresh, tmp_path / "damaged")
    name = json.loads((package / "filing.json").read_text())["files"][0]["filename"]
    (package / name).write_bytes(b"changed")

    with pytest.raises(FilingPackageError, match="sha256"):
        fresh.ingest(tmp_path / "damaged", today=TODAY)
    assert scalar(fresh.engine, "SELECT count(*) FROM filing") == 0


def test_a_filing_that_was_never_collected_marks_its_quarter(fresh: Pipeline) -> None:
    manifest = next((filings(fresh) / ALDER.cik).glob("*-000006")) / "filing.json"
    content = json.loads(manifest.read_text())
    files = content.pop("files")
    manifest.write_text(json.dumps({**content, "files": [], "unavailable": "HTTP 404"}))

    def run() -> dict[tuple[int, int], str]:
        fresh.ingest(filings(fresh), today=date(2025, 12, 31))
        fresh.extract()
        fresh.compute()
        return states(fresh, "ZALDR", "total_assets")

    assert run()[(2025, 2)] == "failed"
    with fresh.engine.connect() as connection:
        row = next(r for r in queries.coverage(connection) if r.ticker == "ZALDR")
    assert row.unreadable_filings == 1
    [line] = [x for x in coverage_report(fresh.engine, fresh.universe).splitlines() if "ZALDR" in x]
    assert line.split()[1:4] == ["3", "2", "1"]
    manifest.write_text(json.dumps({**content, "files": files}))
    assert run()[(2025, 2)] == "present"


def test_a_synthetic_filing_cannot_pose_as_collected(fresh: Pipeline, tmp_path: Path) -> None:
    package = one_package(fresh, tmp_path / "posing") / "filing.json"
    content = json.loads(package.read_text())
    content["origin"] = "sec_edgar"
    package.write_text(json.dumps(content))

    with pytest.raises(ValidationError):
        fresh.ingest(tmp_path / "posing", today=TODAY)


def test_synthetic_and_real_companies_never_share_a_database(fresh: Pipeline) -> None:
    fresh.ingest(filings(fresh), today=date(2024, 1, 1))  # companies only; no filing is so old
    real = replace(fresh, config_dir=REPO_DIR / "config")

    with pytest.raises(MixedDataError):
        real.ingest(filings(fresh), today=TODAY)
