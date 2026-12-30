"""The NVIDIA pilot on invented filings, from the collection to the metrics.

The company has NVIDIA's CIK and its calendar, 53-week fiscal 2021 and ten-for-one split
included; every amount is made up. Each cutoff is a campaign of its own with the same scope.
The expected figures are worked out from the XML of the collected filings by the reader of
``test_financial_challenge``, not by the program.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from tests.integration import test_bridge
from tests.integration.conftest import TODAY
from tests.integration.test_bridge import Collector, Posing, published
from tests.integration.test_financial_challenge import BY_HAND, Awkward, Reader, filing_facts
from weekly_intel.ingest.bridge import read_collection, write_packages
from weekly_intel.ingest.extract_facts import ExtractSummary
from weekly_intel.pipeline import Pipeline
from weekly_intel.publish.basis import describe, evidence_basis
from weekly_intel.publish.segments import segment_growth
from weekly_intel.spike_a.pilot import NVDA_PILOT
from weekly_intel.spike_a.scope import Scope
from weekly_intel.synthetic import dataset
from weekly_intel.synthetic.dataset import COMPANIES
from weekly_intel.synthetic.taxonomy import standard_documents, write_library

pytestmark = pytest.mark.db
collector = test_bridge.collector  # fixtures
real = test_bridge.real


@dataclass(frozen=True)
class Company(Awkward, Posing):
    pass


def company(**changes: Any) -> Company:
    given: dict[str, Any] = {
        **vars(COMPANIES[1]),
        "stands_for": NVDA_PILOT.companies[0],
        "first_year": 2019,
        "first_start": date(2018, 1, 29),
        "filing_lag": 25,
        "revenue": tuple(5000 + 250 * i for i in range(35)),
        "unlabelled": frozenset(),
        "segments": {"ComputeMember": (60, 80), "GraphicsMember": (40, 20)},
        "long_quarter": 11,  # the fourth of fiscal 2021, which ended on 31 January 2021
        "split": (25, 10),  # first in the report for the quarter ended 28 July 2024
    }
    return Company(**{**given, **changes})


LATEST, SPLIT, LONG = date(2026, 12, 1), date(2024, 9, 15), date(2021, 3, 20)
LAST = {LATEST: 34, SPLIT: 25, LONG: 11}  # the last quarter each cutoff can see


@dataclass
class Bench:
    collector: Collector
    pipeline: Pipeline
    directory: Path
    company: Company = field(default_factory=company)
    read: ExtractSummary = field(default_factory=ExtractSummary)

    def collect(self, *cutoffs: date, scope: Scope = NVDA_PILOT) -> None:
        documents = published(self.company, self.directory / "pages")
        for cutoff in cutoffs:
            view = self.collector.collect(documents, f"to-{cutoff}", scope, as_of=cutoff)
            assert view.state == "completed"
            if scope == NVDA_PILOT:
                assert view.record.attempts == 30
            write_packages(read_collection(view.run_dir), self.directory / "packages")
        filings = scope.quarters * len(cutoffs)
        assert self.pipeline.ingest(self.directory / "packages", today=TODAY) == filings
        self.read = self.pipeline.extract()
        assert (self.read.extracted, self.read.failed) == (filings, 0)
        self.pipeline.compute()

    def outcomes(self) -> dict[tuple[str, int], Any]:
        index = {self.company.bounds(i)[1]: i for i in range(len(self.company.revenue))}
        with self.pipeline.engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT m.metric_key, p.end_date, m.state, m.reason, m.value "
                    "FROM metric_value m JOIN fiscal_period p ON p.id = m.period_id "
                    "WHERE m.ended_change_set_id IS NULL"
                )
            ).all()
        return {(r.metric_key, index[r.end_date]): r for r in rows}

    def check_by_hand(self) -> set[tuple[str, int]]:
        """Every published metric, repeated from the packages. Returns what was published."""
        read = Reader(self.company, self.directory / "packages")
        shown = {k: r for k, r in self.outcomes().items() if r.state == "present"}
        for (key, index), row in shown.items():
            if key in BY_HAND:
                expected = BY_HAND[key](lambda figure, back, at=index: read(figure, at - back))
                assert abs(Fraction(row.value) - expected) < Fraction(1, 10**15), (key, index)
        return set(shown)

    def segments(self, index: int) -> dict[str, Any]:
        with self.pipeline.engine.connect() as connection:
            filing = connection.execute(
                text("SELECT id FROM filing WHERE period_of_report = :end"),
                {"end": self.company.bounds(index)[1]},
            ).scalar_one()
            found = segment_growth(connection, filing)
        assert found is not None
        return dict(found)


@pytest.fixture
def bench(
    collector: Collector, real: Pipeline, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Bench:
    generate: Callable[..., list[Any]] = dataset._filing_facts  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(dataset, "_filing_facts", filing_facts(generate))
    library = tmp_path / "every-year"
    write_library(library, standard_documents(list(range(2019, 2027))))
    manifest = library / "manifest.json"
    manifest.write_text(manifest.read_text().replace('"synthetic"', '"official"'))
    return Bench(collector, replace(real, taxonomies=library), tmp_path)


CORE = (
    "revenue_growth_yoy",
    "gross_margin",
    "operating_margin",
    "free_cash_flow",
    "free_cash_flow_margin_ttm",
    "capex_intensity",
    "capex_growth_yoy",
    "inventory_growth_gap_yoy",
    "diluted_share_change_yoy",
)


@pytest.mark.parametrize("cutoffs", [(LATEST,), (SPLIT,), (LONG,), (LONG, SPLIT, LATEST)], ids=str)
def test_every_figure_of_the_pilot_can_be_repeated_from_its_filings(
    bench: Bench, cutoffs: Sequence[date]
) -> None:
    bench.collect(*cutoffs)
    shown = bench.check_by_hand()
    for cutoff in cutoffs:
        if cutoff != LONG:
            assert {(key, LAST[cutoff]) for key in CORE} <= shown
    report, _ = bench.pipeline.validate(bench.directory / "pages")
    [found] = [c for c in report.companies if c.content["inventory"]["filings"]]
    assert found.content["calendar"]["state"] == "agrees"
    assert report.contradictions == []


def test_segments_are_set_beside_the_consolidated_figure(bench: Bench) -> None:
    bench.collect(LATEST)
    found = bench.segments(LAST[LATEST])
    assert (len(found["segments"]), found["withheld"]) == (2, None), found


def test_amounts_on_typed_axes_do_not_cost_the_rest_of_the_report(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every report of the real collection has some. They break an amount down by the line it
    is part of, so read without that they would pass for the company's own total."""
    generate: Callable[..., bytes] = dataset._instance  # pyright: ignore[reportPrivateUsage]

    def instance(company: Company, index: int, facts: Sequence[Any]) -> bytes:
        start, end = company.bounds(index)
        added = (
            '<xbrli:context id="typed"><xbrli:entity><xbrli:identifier '
            f'scheme="http://www.sec.gov/CIK">{company.cik}</xbrli:identifier><xbrli:segment>'
            '<xbrldi:typedMember dimension="us-gaap:StatementOfIncomeLocationBalanceAxis">'
            "<us-gaap:QName.domain>us-gaap:CostOfRevenue</us-gaap:QName.domain>"
            "</xbrldi:typedMember></xbrli:segment></xbrli:entity><xbrli:period>"
            f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>"
            '</xbrli:period></xbrli:context><us-gaap:Revenues contextRef="typed" unitRef="usd" '
            'decimals="-6">71000000</us-gaap:Revenues></xbrli:xbrl>'
        )
        return generate(company, index, facts).replace(b"</xbrli:xbrl>", added.encode())

    monkeypatch.setattr(dataset, "_instance", instance)
    bench.collect(LATEST)
    assert bench.read.incomplete == 5
    assert {(key, LAST[LATEST]) for key in CORE} <= bench.check_by_hand()
    with bench.pipeline.engine.connect() as connection:
        stored = connection.execute(
            text("SELECT count(*) FROM fact WHERE value = 71000000")
        ).scalar_one()
        checks = connection.execute(text("SELECT pending_checks FROM fact_extraction")).scalars()
        said = " ".join(describe(evidence_basis(connection, datetime.now(UTC))))
        assert stored == 0
        assert [sum("1 fact was not read" in c for c in row) for row in checks] == [1] * 5
    assert (
        "Detailed breakdowns of a kind that is not supported yet were left unread in 5 reports"
        in said
    )
    assert "us-gaap:" not in said


def test_a_split_between_two_reports_is_not_an_increase_in_shares(bench: Bench) -> None:
    bench.collect(SPLIT)
    outcomes = bench.outcomes()
    for index in (24, 25):  # the last report before the split, and the first after it
        row = outcomes["diluted_share_change_yoy", index]
        assert (row.state, abs(row.value) < Fraction(1, 10)) == ("present", True), index


def test_a_quarter_of_fourteen_weeks_is_not_growth(bench: Bench) -> None:
    bench.collect(LONG)
    outcomes, long = bench.outcomes(), LAST[LONG]
    start, end = bench.company.bounds(long)
    assert ((end - start).days + 1, end) == (14 * 7, date(2021, 1, 31))
    for key in ("revenue_growth_yoy", "revenue_growth_qoq", "capex_growth_yoy"):
        row = outcomes[key, long]
        assert (row.state, "14 weeks" in row.reason) == ("not_meaningful", True), key
    for key in ("gross_margin", "operating_margin", "free_cash_flow", "capex_intensity"):
        assert outcomes[key, long].state == "present", key
    assert "a week longer" in bench.segments(long)["withheld"]


def test_a_restated_comparative_withholds_the_fourth_quarter(bench: Bench) -> None:
    """The newest report restates a quarter of the year before. The annual report still rests on
    the old accounts, so the year less nine months is no quarter. The 10-Q before the annual
    report, the fifth quarter of the window, is what lets the program see it for certain."""
    bench.company = company(restated={30: (34, 400)})
    bench.collect(LATEST)
    outcomes = bench.outcomes()
    for key in ("operating_margin", "gross_margin", "revenue_growth_qoq"):
        assert outcomes[key, 31].state == "needs_review", key
    assert outcomes["revenue_growth_yoy", 34].state == "present"
    bench.check_by_hand()


def test_a_larger_campaign_can_follow_in_the_same_database(bench: Bench) -> None:
    """It has a ledger entry, run and authorization of its own, and collects the pilot's filings
    again. They are the same documents, so they are not stored or counted twice."""
    bench.collect(LATEST)
    before = bench.outcomes()
    larger = replace(NVDA_PILOT, quarters=16, max_requests=600)
    documents = published(bench.company, bench.directory / "again")
    view = bench.collector.collect(documents, "larger", larger)
    assert view.state == "completed"
    write_packages(read_collection(view.run_dir), bench.directory / "packages")
    assert bench.pipeline.ingest(bench.directory / "packages", today=TODAY) == 11
    bench.pipeline.extract()
    bench.pipeline.compute()
    bench.check_by_hand()
    after = bench.outcomes()
    for key in CORE:
        assert after[key, 34].value == before[key, 34].value, key


@pytest.mark.parametrize("change", [0, 400])
def test_nine_months_known_only_from_a_later_report_give_no_fourth_quarter(
    bench: Bench, change: int
) -> None:
    """Without the 10-Q before the annual report, the nine months come from the 10-Q a year
    later. Nothing collected says whether they were restated in between, so the answer has to be
    the same whether they were or not."""
    bench.company = company(restated={30: (34, change)})
    bench.collect(LATEST, scope=replace(NVDA_PILOT, quarters=4))
    outcomes = bench.outcomes()
    for key in ("operating_margin", "gross_margin", "free_cash_flow", "revenue_growth_qoq"):
        assert outcomes[key, 31].state == "needs_review", key
    for key in ("operating_margin", "gross_margin", "free_cash_flow", "revenue_growth_yoy"):
        assert outcomes[key, 34].state == "present", key  # what does not need that quarter
    bench.check_by_hand()


@pytest.mark.parametrize(
    ("change", "state"), [(0, "present"), (400, "needs_review")], ids=["clean", "restated"]
)
def test_the_next_annual_report_settles_the_fourth_quarter(
    bench: Bench, change: int, state: str
) -> None:
    """A window that opens with an annual report, as those of the six companies can. The next
    one repeats the year: unchanged, the quarter stands; restated, it does not."""
    bench.company = company(restated={26: (30, change)})
    bench.collect(LATEST, scope=replace(NVDA_PILOT, quarters=8, max_requests=60))
    assert bench.outcomes()["operating_margin", 27].state == state
    bench.check_by_hand()
