"""The six synthetic companies held against what their invented statements print."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.integration import two_people
from tests.integration.conftest import TODAY
from tests.integration.helpers import scalar
from weekly_intel import product_cli
from weekly_intel.api import queries
from weekly_intel.api.schemas import Check
from weekly_intel.cli import main
from weekly_intel.db.knowledge import open_change_set
from weekly_intel.pipeline import MixedDataError, Pipeline
from weekly_intel.validate.config import EvidenceFileError, load_expected, load_rules
from weekly_intel.validate.report import CompanyReport, ValidationReport, render
from weekly_intel.validate.template import render_template

pytestmark = pytest.mark.db

Edit = Callable[[dict[str, Any]], None]


def filings(pipeline: Pipeline) -> Path:
    return pipeline.config_dir.parent / "filings"


def company(report: ValidationReport, ticker: str) -> CompanyReport:
    return next(c for c in report.companies if c.ticker == ticker)


def statuses(report: CompanyReport) -> dict[str, str]:
    return {c.figure: c.status for c in report.conclusions}


def states(report: CompanyReport) -> dict[str, str]:
    return {c.figure: c.state for c in report.conclusions}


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
    text = render(report, rules)
    assert text.startswith("# Validation report\n\nSYNTHETIC DATA.")
    assert "No figure is validated." in text
    assert "NOT REVIEWED" in text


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


def latest_revenue(document: dict[str, Any]) -> dict[str, Any]:
    values = [v for v in document["filings"][-1]["values"] if v["figure"] == "revenue"]
    return max(values, key=lambda v: (v["end"], v["start"]))


def test_a_rejected_value_is_listed_and_proves_nothing(
    edited: Callable[[str, Edit], Pipeline], computed: Pipeline
) -> None:
    pipeline = edited("validation/ZALDR.yaml", lambda _: None)
    transcription = pipeline.config_dir / "validation" / "ZALDR.yaml"
    document = yaml.safe_load(transcription.read_text())
    review = two_people.approval(transcription, document["filings"][-1], at="2026-12-23 14:05")
    review["notes"] = "compared with page 4"
    for value in review["values"]:  # the quarter, and the year to date
        if (value["figure"], value["end"]) == ("revenue", latest_revenue(document)["end"]):
            value |= {"decision": "reject", "discrepancy": "period", "notes": "the wrong column"}
    (transcription.parent / "reviews").mkdir()
    (transcription.parent / "reviews" / "ZALDR.yaml").write_text(yaml.safe_dump(review))

    report, rules = pipeline.validate(filings(computed))
    alder = company(report, "ZALDR")
    assert statuses(alder)["revenue"] == "provisional"
    assert states(alder)["revenue"] == "rejected"
    assert statuses(alder)["gross_profit_calculated"] == "provisional"
    rejected = [c for c in alder.content["checks"] if c["outcome"] == "rejected_by_reviewer"]
    assert {(c["detail"], c["found"]) for c in rejected} == {("period: the wrong column", None)}
    # Nothing is left to hold the product's quarter against, nor what is calculated from it.
    quarters = {(c["figure"], c["end"]) for c in alder.content["checks"] if c["basis"] == "quarter"}
    [end] = {c["end"] for c in rejected}
    assert ("net_income", end) in quarters
    assert not {("revenue", end), ("gross_profit_calculated", end)} & quarters

    text = render(report, rules)
    assert "Rejected by the reviewer, and used for nothing:" in text
    assert "period: the wrong column" in text
    assert "compared with page 4" in text


def test_a_tolerance_accepts_a_difference_and_rules_out_any_proof(
    computed: Pipeline, edited: Callable[[str, Edit], Pipeline], tmp_path: Path
) -> None:
    pages = tmp_path / "pages"
    shutil.copytree(filings(computed), pages)

    def change(document: dict[str, Any]) -> None:
        value, filing = latest_revenue(document), document["filings"][-1]
        number = int(value["printed"].replace(",", ""))
        page = pages / filing["source"]["file"]
        data = page.read_bytes().replace(value["printed"].encode(), f"{number + 3:,}".encode())
        page.write_bytes(data)
        filing["source"]["sha256"] = hashlib.sha256(data).hexdigest()
        value["printed"] = f"{number + 3:,}"
        value["tolerance"] = {"plus_minus": "3", "reason": "a known misprint"}

    report, rules = edited("validation/ZALDR.yaml", change).validate(pages)
    alder = company(report, "ZALDR")
    assert report.contradictions == []
    assert statuses(alder)["revenue"] == "provisional"
    within = [c for c in alder.content["checks"] if c["outcome"] == "within_tolerance"]
    assert {(c["figure"], c["basis"]) for c in within} == {
        ("revenue", "filing"),
        ("revenue", "quarter"),
        ("gross_profit_calculated", "quarter"),
    }
    assert "plus or minus 3000000: a known misprint" in render(report, rules)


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
    def change(document: dict[str, Any]) -> None:
        document |= {"origin": "manual", "prepared_on": date(2026, 12, 22)}
        document["filings"] = [two_people.named(f, filings(computed)) for f in document["filings"]]

    pipeline = edited("validation/ZALDR.yaml", change)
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


@pytest.mark.parametrize(
    ("status", "origin", "compared", "matched", "check"),
    [
        ("provisional", "automated", 2, 2, "programmatically_matched"),
        ("validated", "manual", 2, 2, "human_reviewed"),
        ("provisional", "manual", 2, 2, "programmatically_matched"),
        ("provisional", "automated", 2, 1, "partially_matched"),
        ("provisional", "automated", 2, 0, "unresolved"),
        ("contradicted", "manual", 2, 1, "unresolved"),
        ("awaiting_evidence", None, 0, 0, "not_checked"),
    ],
)
def test_a_figure_is_human_reviewed_only_if_people_validated_it(
    computed: Pipeline, status: str, origin: str | None, compared: int, matched: int, check: Check
) -> None:
    computed.validate(filings(computed))
    with computed.engine.connect() as connection:  # rolled back at the end
        before = {r.ticker: r.checks.get(check, 0) for r in queries.coverage(connection)}
        run = scalar(computed.engine, "SELECT max(run_id) FROM metric_validation")
        change_set = open_change_set(connection, run, "validation")
        ticker = connection.execute(
            text(
                "WITH added AS (INSERT INTO metric_validation (company_id, figure, status, reason, "
                "evidence_origin, expected_count, matched_count, report_sha256, run_id, "
                "rules_version, created_change_set_id) SELECT company_id, 'x', :status, reason, "
                ":origin, :compared, :matched, report_sha256, run_id, rules_version, "
                ":change_set FROM metric_validation WHERE run_id = :run LIMIT 1 "
                "RETURNING company_id) "
                "SELECT c.ticker FROM added JOIN company c ON c.id = added.company_id"
            ),
            {
                "status": status,
                "origin": origin,
                "compared": compared,
                "matched": matched,
                "change_set": change_set,
                "run": run,
            },
        ).scalar_one()
        found = queries.validations(connection, ticker)["x"]
        after = {r.ticker: r.checks.get(check, 0) for r in queries.coverage(connection)}
    assert (found.compared, found.matched, found.check) == (compared, matched, check)
    assert after[ticker] - before[ticker] == 1


def command(pipeline: Pipeline, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = pipeline.engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("WI_DATABASE_URL", url)
    monkeypatch.setenv("WI_CONFIG_DIR", str(pipeline.config_dir))
    monkeypatch.setenv("WI_DOCUMENTS_DIR", str(tmp_path / "documents"))


def test_the_form_has_periods_and_figures_and_none_of_the_answers(
    computed: Pipeline,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    command(computed, tmp_path, monkeypatch)
    given = yaml.safe_load((computed.config_dir / "validation" / "ZBRCH.yaml").read_text())
    filing = given["filings"][1]  # the second quarter of a 52-week year
    accession = filing["accession_no"]
    arguments = [
        "transcription-template",
        "--accession",
        accession,
        "--evidence",
        str(filings(computed)),
        "--page",
        filing["source"]["file"],
        "--comparatives",
        "--out",
        str(tmp_path / "forms" / f"ZBRCH.{accession}.yaml"),
    ]
    assert main(arguments) == 0
    [path] = (tmp_path / "forms").iterdir()
    written = path.read_text()
    form = yaml.safe_load(written)

    assert (form["ticker"], form["origin"], form["prepared_by"]) == ("ZBRCH", "synthetic", None)
    [blank] = form["filings"]
    assert blank["source"] == filing["source"]
    asked = {(v["figure"], v["start"], v["end"]) for v in blank["values"]}
    # Every period the statement prints is asked for, and exactly.
    assert asked >= {(v["figure"], v["start"], v["end"]) for v in filing["values"]}
    for value in blank["values"]:
        assert {value[k] for k in ("label", "where", "printed", "scale", "outflow")} == {None}
    values = "\n".join(line for line in written.splitlines() if not line.startswith("#"))
    for answer in filing["values"]:
        assert answer["printed"] not in values
        assert "us-gaap" not in values

    path.write_text("somebody's work")
    assert main(arguments) == 1
    assert "exists and is left as it is" in capsys.readouterr().err
    assert path.read_text() == "somebody's work"
    assert main(["transcription-template", "--accession", "0000000000-26-000009"]) == 1
    assert "not stored" in capsys.readouterr().err


def test_an_unfinished_form_is_never_taken_for_a_transcription(
    computed: Pipeline, tmp_path: Path
) -> None:
    rules = load_rules(computed.config_dir)
    given = yaml.safe_load((computed.config_dir / "validation" / "ZFIRB.yaml").read_text())
    with computed.engine.connect() as connection:
        ticker, form = render_template(
            connection,
            given["filings"][0]["accession_no"],
            rules,
            computed.metrics,
            evidence=tmp_path,
        )
    # A bank is not asked for what does not apply to it.
    asked = {v["figure"] for v in yaml.safe_load(form)["filings"][0]["values"]}
    assert asked == {
        "revenue",
        "net_income",
        "eps_diluted",
        "diluted_shares",
        "total_assets",
        "stockholders_equity",
    }
    (tmp_path / "validation").mkdir()
    (tmp_path / "validation" / f"{ticker}.yaml").write_text(form)
    with pytest.raises(EvidenceFileError, match="prepared_by: empty"):
        load_expected(tmp_path, rules)


def test_the_command_writes_both_reports_and_fails_on_a_contradiction(
    computed: Pipeline,
    edited: Callable[[str, Edit], Pipeline],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run(pipeline: Pipeline) -> int:
        command(pipeline, tmp_path, monkeypatch)
        return product_cli.cmd_validate(
            argparse.Namespace(evidence=str(filings(computed)), out=str(tmp_path / "out"))
        )

    assert run(computed) == 0
    assert (tmp_path / "out" / "validation.md").read_text().startswith("# Validation report")
    assert len(json.loads((tmp_path / "out" / "validation.json").read_text())["companies"]) == 6

    def change(document: dict[str, Any]) -> None:
        document["companies"]["ZALDR"]["fiscal_year_end"]["week_based"] = True

    assert run(edited("validation.yaml", change)) == 1
