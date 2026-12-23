"""Observations O1 to O18: each reports what the documents hold, and decides nothing.

The synthetic corpus carries one known case of most things. The XBRL fixtures (with their
hand-written manifest) supply the cases the corpus does not.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.spike_a_helpers import CORPUS, host, sec
from tests.xbrl_fixtures import FIXTURES_DIR
from weekly_intel.spike_a.observe import (
    QUESTIONS,
    CompanyDocuments,
    Document,
    FilingDocuments,
    observe_company,
    standard_taxonomy,
)
from weekly_intel.spike_a.plan import Filing
from weekly_intel.spike_a.runner import start_run
from weekly_intel.spike_a.scope import SPIKE_A

pytestmark = pytest.mark.usefixtures("no_network")

Rows = dict[str, list[dict[str, Any]]]


@pytest.fixture(scope="module")
def rows(tmp_path_factory: pytest.TempPathFactory) -> Rows:
    view = start_run(tmp_path_factory.mktemp("spike"), sec(), run_id="r", host=host())
    found: Rows = defaultdict(list)
    for line in (view.run_dir / "outputs-001" / "observations.jsonl").read_text().splitlines():
        row = json.loads(line)
        found[row["id"]].append(row)
    return found


def of(rows: Rows, oid: str, ticker: str) -> list[dict[str, Any]]:
    return [r for r in rows[oid] if r["ticker"] == ticker]


def test_every_observation_is_present_and_traceable(rows: Rows) -> None:
    assert set(rows) == set(QUESTIONS) == {f"O{n}" for n in range(1, 19)}
    hashes = {hashlib.sha256(b).hexdigest() for b in CORPUS.values()}
    for row in (r for found in rows.values() for r in found):
        assert row["synthetic"] is True
        assert row["sources"], row["id"]
        assert set(row["sources"]) <= hashes
        assert {"observed", "calculated", "interpretation", "unresolved"} <= set(row)


def test_no_decision_is_ever_marked_resolved(rows: Rows) -> None:
    decisions = {
        (d, status)
        for found in rows.values()
        for row in found
        for d, status in row["decisions"].items()
    }
    assert {status for _, status in decisions} == {"unresolved"}
    assert {"D2", "D3", "D7", "D9", "D35", "C7"} <= {d for d, _ in decisions}
    assert {r["status"] for r in rows["O13"]} == {"unresolved"}
    assert all(r["unresolved"] for r in rows["O13"])


def test_each_filing_and_each_company_is_covered(rows: Rows) -> None:
    for oid in ("O1", "O2", "O3", "O4", "O5", "O6", "O7", "O8", "O9", "O11"):
        assert len(rows[oid]) == 97, oid
    for oid in ("O10", "O12", "O17"):
        assert [r["ticker"] for r in rows[oid]] == [c.ticker for c in SPIKE_A.companies], oid
    assert {r["ticker"] for r in rows["O15"]} == {"JPM"}
    assert {r["ticker"] for r in rows["O16"]} == {"CAT"}
    assert {r["ticker"] for r in rows["O18"]} == {"NVDA"}
    assert len(rows["O13"]) == len(rows["O14"]) == 12  # the latest 10-K and 10-Q of each


def test_o1_o2_o7_describe_the_documents(rows: Rows) -> None:
    assert all(r["calculated"]["matches_primary_document"] for r in rows["O1"])
    latest = of(rows, "O2", "CAT")[-1]
    assert latest["calculated"]["matches_pattern"] == [
        "http://fasb.org/srt/2026",
        "http://fasb.org/us-gaap/2026",
        "http://xbrl.sec.gov/dei/2026",
    ]
    assert latest["calculated"]["other"] == ["http://synthetic.example/cat/20260930"]
    assert {r["calculated"]["schema_ref_count"] for r in rows["O7"]} == {1}


def test_o3_finds_the_one_typed_member(rows: Rows) -> None:
    [found] = [r for r in rows["O3"] if r["status"] == "collected"]
    assert found["ticker"] == "MSFT"
    [axis] = found["observed"]["typed_axes"]
    assert axis.endswith("}SyntheticTypedAxis")


def test_o10_finds_the_changed_declaration(rows: Rows) -> None:
    changed = {r["ticker"]: r["calculated"]["changed_names"] for r in rows["O10"]}
    assert changed == {"NVDA": 0, "MSFT": 0, "AMZN": 0, "ORCL": 1, "CAT": 0, "JPM": 0}
    [orcl] = of(rows, "O10", "ORCL")
    versions = orcl["observed"]["changed_declarations"]["SyntheticMeasure"]
    assert {v["balance"] for v in versions} == {"credit", "debit"}


def test_o11_compares_values_exactly(rows: Rows) -> None:
    totals = defaultdict[str, int](int)
    for row in rows["O11"]:
        for key, value in row["calculated"].items():
            if isinstance(value, int):
                totals[key] += value
    assert totals["different_value"] == 1
    assert totals["extension_facts_in_instance"] == 97
    assert totals["matching_only_a_dimensional_fact"] == 0
    # The amendment repeats the annual report, but Company Facts has no entry for it.
    [amendment] = [r for r in rows["O11"] if r["accession"].endswith("000900")]
    assert amendment["calculated"]["same_value"] == 0
    assert amendment["calculated"]["absent_from_company_facts"] == 5


def test_o12_builds_calendars_from_evidence_and_says_what_is_missing(rows: Rows) -> None:
    for row in rows["O12"]:
        assert row["calculated"]["calendar_built"] is True, row["ticker"]
        assert row["calculated"]["mismatches_with_plan"] == []
    [msft] = of(rows, "O12", "MSFT")
    assert msft["calculated"]["years"][0] == [2023, "2022-07-01", "2023-06-30"]
    [nvda] = of(rows, "O12", "NVDA")
    # The window opens with a 10-K whose own 10-Qs are older than the window.
    assert nvda["status"] == "unresolved"
    assert len(nvda["unresolved"]) == 1


def test_o13_and_o14_read_the_linkbases(rows: Rows) -> None:
    calculated = [r["calculated"] for r in rows["O13"]]
    assert {c["arcs"] for c in calculated} == {1}
    assert not any(c["taxonomy_complete"] for c in calculated)  # SEC's taxonomies are not there
    assert {tuple(r["observed"]["arcroles"]) for r in rows["O14"]} == {
        ("http://www.xbrl.org/2003/arcrole/summation-item",)
    }


def test_o15_o16_o17_answer_for_their_companies(rows: Rows) -> None:
    concepts = {c.split("}")[1] for r in rows["O15"] for c in r["observed"]["concepts"]}
    assert concepts == {
        "InterestIncomeExpenseNet",
        "NoninterestIncome",
        "ProvisionForLoanLeaseAndOtherLosses",
        "Revenues",
    }
    assert all(r["calculated"]["core_concepts_without_dimensions"]["Assets"] for r in rows["O16"])
    assert all(r["calculated"]["members_matching_captive_finance_names"] for r in rows["O16"])
    late = {r["ticker"]: len(r["calculated"]["accepted_out_of_period_order"]) for r in rows["O17"]}
    assert late == {"NVDA": 0, "MSFT": 0, "AMZN": 1, "ORCL": 0, "CAT": 0, "JPM": 0}


# Cases from the hand-written XBRL fixtures ------------------------------------------------


def observe_fixture(name: str) -> dict[str, dict[str, Any]]:
    """The per-filing observations of one synthetic fixture, posing as a CAT filing."""
    data = (FIXTURES_DIR / "synthetic" / name).read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    accepted = datetime(2025, 4, 30, tzinfo=UTC)
    filing = Filing(
        "0009999005-26-000001", "10-Q", date(2025, 4, 30), date(2025, 3, 31), accepted, "x.htm"
    )
    docs = FilingDocuments(filing, None, (), Document(name, sha), (), (), False)
    company = replace(SPIKE_A.company("CAT"), cik="0000000001")
    found = observe_company(CompanyDocuments(company, (), None, (docs,)), {sha: data}.__getitem__)
    return {o.id: o.as_json() for o in found if o.accession}


@pytest.mark.parametrize(
    ("fixture", "oid", "key", "expected"),
    [
        ("precision.xml", "O4", "precision_attributes", 1),
        ("decimals_out_of_range.xml", "O4", "decimals_out_of_range", 1),
        ("excess_digits.xml", "O4", "excess_digits", 1),
        ("float_lexical.xml", "O5", "exponent", 1),
        ("fraction.xml", "O5", "fractions", 1),
        ("forever.xml", "O6", "forever", 1),
        ("scenario.xml", "O9", "contexts_with_scenario", 1),
        ("segment_content.xml", "O9", "contexts_with_other_segment_content", 1),
        ("repeated_dimension.xml", "O9", "contexts_with_repeated_axis", 1),
        ("typed_member.xml", "O3", "typed_members", 1),
        ("two_schema_refs.xml", "O7", "schema_ref_count", 2),
    ],
)
def test_the_fixtures_unusual_cases_are_counted(
    fixture: str, oid: str, key: str, expected: int
) -> None:
    row = observe_fixture(fixture)[oid]
    assert row["calculated"][key] >= expected
    assert row["status"] == "collected"
    basic = observe_fixture("basic.xml")[oid]["calculated"][key]
    assert basic == (1 if key == "schema_ref_count" else 0)


def test_the_fixtures_duplicates_dates_tuples_and_schemes_are_counted() -> None:
    groups = observe_fixture("duplicates_inconsistent.xml")["O8"]["calculated"]
    assert groups["groups"] == {"inconsistent": 1}
    assert groups["inconsistent_examples"]
    assert observe_fixture("datetime_period.xml")["O6"]["calculated"]["not_plain_dates"] >= 1
    assert observe_fixture("tuple.xml")["O9"]["calculated"]["facts_in_tuples"] >= 1
    assert observe_fixture("wrong_scheme.xml")["O6"]["calculated"]["not_sec_cik_scheme"] >= 1
    assert observe_fixture("unit_not_simplest.xml")["O9"]["calculated"]["units_not_simplest"] >= 1


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("http://fasb.org/us-gaap/2025", ("us-gaap", "2025")),
        ("https://xbrl.fasb.org/srt/2024q3", ("srt", "2024q3")),
        ("http://xbrl.sec.gov/dei/2024", ("dei", "2024")),
        ("http://fasb.org/us-gaap/2025/x", None),
        ("http://fasb.org.evil.test/us-gaap/2025", None),
        ("http://www.nvidia.com/20250126", None),
    ],
)
def test_the_provisional_namespace_patterns(uri: str, expected: tuple[str, str] | None) -> None:
    assert standard_taxonomy(uri) == expected


def test_a_report_holds_no_filing_text(tmp_path: Path) -> None:
    view = start_run(tmp_path, sec(), run_id="r", host=host())
    report = (view.run_dir / "outputs-001" / "report.md").read_text()
    assert report.count("SYNTHETIC") == 1
    assert "No ADR decision is resolved" in report
    assert all(f"## O{n}: " in report for n in range(1, 19))
    assert "<xbrli" not in report
