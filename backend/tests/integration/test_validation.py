"""The six synthetic companies held against what their invented statements print."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.integration.conftest import TODAY
from tests.integration.helpers import scalar
from weekly_intel import product_cli
from weekly_intel.pipeline import MixedDataError, Pipeline
from weekly_intel.validate.report import CompanyReport, ValidationReport, render

pytestmark = pytest.mark.db

Edit = Callable[[dict[str, Any]], None]


def filings(pipeline: Pipeline) -> Path:
    return pipeline.config_dir.parent / "filings"


def company(report: ValidationReport, ticker: str) -> CompanyReport:
    return next(c for c in report.companies if c.ticker == ticker)


def statuses(report: CompanyReport) -> dict[str, str]:
    return {c.figure: c.status for c in report.conclusions}


def outcomes(report: CompanyReport, figure: str) -> set[str]:
    return {c["outcome"] for c in report.content["checks"] if c["figure"] == figure}


@pytest.fixture
def edited(computed: Pipeline, tmp_path: Path) -> Iterator[Callable[[str, Edit], Pipeline]]:
    """The same database under a copy of the configuration with one file changed."""

    def edit(name: str, change: Edit) -> Pipeline:
        config = tmp_path / "config"
        shutil.copytree(computed.config_dir, config)
        document = yaml.safe_load((config / name).read_text())
        change(document)
        (config / name).write_text(yaml.safe_dump(document, sort_keys=False))
        return replace(computed, config_dir=config)

    yield edit
    computed.validate(filings(computed))  # leave the true conclusions current


def test_six_companies_reconcile_and_every_gap_is_named(computed: Pipeline) -> None:
    report, rules = computed.validate(filings(computed))

    assert report.contradictions == []
    assert set(statuses(company(report, "ZALDR")).values()) == {"reconciled_synthetic"}
    # Synthetic agreement is never called validated.
    assert "validated" not in {s for c in report.companies for s in statuses(c).values()}

    restated = company(report, "ZCEDR")
    assert statuses(restated)["revenue"] == "provisional"
    assert outcomes(restated, "revenue") == {"matched", "withheld"}
    assert {r["tag"] for r in restated.content["restatements"]} >= {"us-gaap:NetIncomeLoss"}

    assert statuses(company(report, "ZDOGW"))["gross_profit"] == "awaiting_evidence"

    unread = company(report, "ZELMS")
    assert unread.content["inventory"]["read"] == unread.content["inventory"]["expected"] - 1
    assert [p["state"] for p in unread.content["inventory"]["periods"]].count("not_read") == 1
    assert outcomes(unread, "revenue") == {"matched", "filing_not_read"}
    assert statuses(unread)["free_cash_flow"] == "provisional"  # its inputs are

    bank = statuses(company(report, "ZFIRB"))
    assert bank["gross_profit"] == bank["free_cash_flow"] == "unsupported"
    assert company(report, "ZBRCH").content["taxonomy"] == {"resolved": 6, "partial": 1}
    assert render(report, rules).startswith("# Validation report\n\nSYNTHETIC DATA.")


def test_a_second_validation_adds_nothing_and_its_report_can_be_opened(computed: Pipeline) -> None:
    first, _ = computed.validate(filings(computed))
    count = scalar(computed.engine, "SELECT count(*) FROM metric_validation")
    second, _ = computed.validate(filings(computed))

    assert second.as_json() == first.as_json()
    assert scalar(computed.engine, "SELECT count(*) FROM metric_validation") == count
    sha = str(scalar(computed.engine, "SELECT report_sha256 FROM metric_validation LIMIT 1"))
    assert "figures" in json.loads(computed.store.read(sha))


def test_a_page_that_prints_another_number_contradicts_the_product(
    computed: Pipeline, edited: Callable[[str, Edit], Pipeline], tmp_path: Path
) -> None:
    pages = tmp_path / "pages"
    shutil.copytree(filings(computed), pages)

    def change(document: dict[str, Any]) -> None:
        filing = document["filings"][-1]
        revenue = [v for v in filing["values"] if v["figure"] == "revenue"]
        value = max(revenue, key=lambda v: (v["end"], v["start"]))  # the latest quarter
        digits = value["printed"]
        other = digits[:-1] + ("1" if digits[-1] != "1" else "2")
        page = pages / filing["source"]["file"]
        data = page.read_bytes().replace(digits.encode(), other.encode())
        page.write_bytes(data)
        filing["source"]["sha256"] = hashlib.sha256(data).hexdigest()
        value["printed"] = other

    report, _ = edited("validation/ZALDR.yaml", change).validate(pages)

    alder = company(report, "ZALDR")
    assert "ZALDR: revenue" in report.contradictions
    wrong = [c for c in alder.content["checks"] if c["outcome"] == "value_mismatch"]
    assert {c["basis"] for c in wrong if c["figure"] == "revenue"} == {"filing", "quarter"}
    assert (
        scalar(
            computed.engine,
            "SELECT status FROM metric_validation v JOIN company c ON c.id = v.company_id "
            "WHERE c.ticker = 'ZALDR' AND v.figure = 'revenue' ORDER BY v.id DESC LIMIT 1",
        )
        == "contradicted"
    )


def test_values_without_their_page_prove_nothing(computed: Pipeline, tmp_path: Path) -> None:
    report, _ = computed.validate(tmp_path)
    assert statuses(company(report, "ZALDR"))["revenue"] == "provisional"
    assert "evidence_not_found" in outcomes(company(report, "ZALDR"), "revenue")


def test_a_report_that_was_never_filed_is_missing(
    edited: Callable[[str, Edit], Pipeline], computed: Pipeline
) -> None:
    def change(document: dict[str, Any]) -> None:
        document["companies"]["ZALDR"]["last_period_end"] = TODAY.replace(day=31)

    report, _ = edited("validation.yaml", change).validate(filings(computed))
    periods = company(report, "ZALDR").content["inventory"]["periods"]
    assert periods[-1]["state"] == "missing"
    assert [p["state"] for p in periods].count("read") == 7


def test_a_fiscal_year_that_ends_elsewhere_is_contradicted(
    edited: Callable[[str, Edit], Pipeline], computed: Pipeline
) -> None:
    def change(document: dict[str, Any]) -> None:
        document["companies"]["ZALDR"]["fiscal_year_end"] = {
            "from": "0331",
            "to": "0331",
            "week_based": False,
        }

    report, _ = edited("validation.yaml", change).validate(filings(computed))
    assert report.contradictions == ["ZALDR: fiscal year end"]


def test_invented_companies_cannot_have_manual_evidence(
    edited: Callable[[str, Edit], Pipeline], computed: Pipeline
) -> None:
    pipeline = edited("validation/ZALDR.yaml", lambda d: d.update(origin="manual"))
    with pytest.raises(MixedDataError, match="manual"):
        pipeline.validate(filings(computed))


@pytest.mark.parametrize("table", ["metric_validation", "taxonomy_resolution"])
def test_conclusions_and_resolutions_are_history(computed: Pipeline, table: str) -> None:
    computed.validate(filings(computed))
    for statement in (
        f"DELETE FROM {table}",
        f"TRUNCATE {table} CASCADE",
        f"UPDATE {table} SET run_id = run_id",
    ):
        with (
            pytest.raises(IntegrityError, match="immutable"),
            computed.engine.begin() as connection,
        ):
            connection.execute(text(statement))


def test_synthetic_evidence_cannot_be_recorded_as_validated(computed: Pipeline) -> None:
    computed.validate(filings(computed))
    with (
        pytest.raises(IntegrityError),
        computed.engine.begin() as connection,
    ):
        connection.execute(
            text(
                "INSERT INTO metric_validation (company_id, figure, status, reason, "
                "evidence_origin, expected_count, matched_count, report_sha256, run_id, "
                "rules_version, created_change_set_id) SELECT company_id, 'x', 'validated', "
                "reason, evidence_origin, 1, 1, report_sha256, run_id, rules_version, "
                "created_change_set_id FROM metric_validation WHERE evidence_origin = 'synthetic' "
                "LIMIT 1"
            )
        )


def test_the_command_writes_both_reports_and_fails_on_a_contradiction(
    computed: Pipeline,
    edited: Callable[[str, Edit], Pipeline],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run(pipeline: Pipeline) -> int:
        monkeypatch.setenv(
            "WI_DATABASE_URL", pipeline.engine.url.render_as_string(hide_password=False)
        )
        monkeypatch.setenv("WI_CONFIG_DIR", str(pipeline.config_dir))
        monkeypatch.setenv("WI_DOCUMENTS_DIR", str(tmp_path / "documents"))
        return product_cli.cmd_validate(
            argparse.Namespace(evidence=str(filings(computed)), out=str(tmp_path / "out"))
        )

    assert run(computed) == 0
    assert (tmp_path / "out" / "validation.md").read_text().startswith("# Validation report")
    assert len(json.loads((tmp_path / "out" / "validation.json").read_text())["companies"]) == 6

    def change(document: dict[str, Any]) -> None:
        document["companies"]["ZALDR"]["fiscal_year_end"]["week_based"] = True

    assert run(edited("validation.yaml", change)) == 1
