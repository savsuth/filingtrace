"""Metrics against an independent calculation, segments, hypotheses and weeks, on synthetic
filings. Expected values are worked out here from the generator's input."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import text

from tests.integration.conftest import TODAY
from tests.integration.helpers import scalar
from weekly_intel.pipeline import Pipeline
from weekly_intel.publish.factsheet import build_fact_sheet
from weekly_intel.publish.segments import segment_growth
from weekly_intel.reason.hypotheses import HypothesisChangedError
from weekly_intel.synthetic.dataset import COMPANIES, SyntheticCompany

pytestmark = pytest.mark.db

ALDER, _, CEDAR = COMPANIES[:3]
Get = Callable[[str, int], Fraction]


def filings(pipeline: Pipeline) -> Path:
    return pipeline.config_dir.parent / "filings"


def sheet(pipeline: Pipeline, week: date) -> dict[str, Any]:
    with pipeline.engine.connect() as connection:
        return build_fact_sheet(connection, pipeline.metrics, week)


# --- An independent calculation -----------------------------------------------------------------


def _ttm(get: Get, key: str) -> Fraction:
    return sum((get(key, back) for back in range(4)), Fraction())


def _growth(get: Get, key: str) -> Fraction:
    return get(key, 0) / get(key, 4)


ORACLE: dict[str, Callable[[Get], Fraction]] = {
    "revenue_growth_yoy": lambda g: _growth(g, "revenue") - 1,
    "revenue_growth_qoq": lambda g: g("revenue", 0) / g("revenue", 1) - 1,
    "operating_income_growth_yoy": lambda g: _growth(g, "operating_income") - 1,
    "net_income_growth_yoy": lambda g: _growth(g, "net_income") - 1,
    "operating_margin": lambda g: g("operating_income", 0) / g("revenue", 0),
    "net_margin": lambda g: g("net_income", 0) / g("revenue", 0),
    "free_cash_flow": lambda g: (
        1_000_000 * (g("operating_cash_flow", 0) - g("capital_expenditure", 0))
    ),
    "free_cash_flow_margin_ttm": lambda g: (
        (_ttm(g, "operating_cash_flow") - _ttm(g, "capital_expenditure")) / _ttm(g, "revenue")
    ),
    "cash_conversion_ttm": lambda g: _ttm(g, "operating_cash_flow") / _ttm(g, "net_income"),
    "capex_intensity": lambda g: g("capital_expenditure", 0) / g("revenue", 0),
    "capex_growth_gap_yoy": lambda g: _growth(g, "capital_expenditure") - _growth(g, "revenue"),
    "rnd_intensity": lambda g: g("research_and_development", 0) / g("revenue", 0),
    "current_ratio": lambda g: g("current_assets", 0) / g("current_liabilities", 0),
    "receivables_growth_gap_yoy": lambda g: _growth(g, "receivables") - _growth(g, "revenue"),
    "inventory_growth_gap_yoy": lambda g: _growth(g, "inventory") - _growth(g, "revenue"),
    "diluted_share_change_yoy": lambda g: _growth(g, "diluted_shares") - 1,
}


def _figure(company: SyntheticCompany, key: str, index: int) -> Fraction:
    """In millions, as the last filing that shows the quarter states it."""
    if key == "diluted_shares":
        return Fraction(company.shares_at(index))
    values = company.balance(index)
    if key not in values:
        values = company.values(index, min(index + 4, len(company.revenue) - 1))
    return Fraction(values[key])


def test_every_metric_equals_an_independent_calculation(computed: Pipeline) -> None:
    with computed.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT c.ticker, m.metric_key, p.end_date, m.value, m.value_low, m.value_high "
                "FROM metric_value m JOIN company c ON c.id = m.company_id "
                "JOIN fiscal_period p ON p.id = m.period_id WHERE m.state = 'present' "
                "AND m.ended_change_set_id IS NULL AND m.metric_key = ANY(:keys)"
            ),
            {"keys": list(ORACLE)},
        ).all()
    companies = {c.ticker: c for c in COMPANIES}
    seen: dict[str, int] = {}
    for ticker, key, end, value, low, high in rows:
        company = companies[ticker]
        index = next(i for i in range(len(company.revenue)) if company.bounds(i)[1] == end)

        def get(figure: str, back: int, c: SyntheticCompany = company, i: int = index) -> Fraction:
            return _figure(c, figure, i - back)

        expected = ORACLE[key](get)
        assert abs(Fraction(value) - expected) < Fraction(1, 10**18), (ticker, key, end)
        assert low <= value <= high
        seen[key] = seen.get(key, 0) + 1
    assert set(seen) == set(ORACLE)
    assert min(seen.values()) >= 4


def test_a_metric_never_mixes_two_versions_of_the_accounts(computed: Pipeline) -> None:
    """Cedar's second quarter was restated a year later. The quarter it grew from was last
    filed before that, so nobody has said what it would be on the new basis."""
    index, _ = next(iter(CEDAR.restated.items()))
    end = CEDAR.bounds(index)[1]
    with computed.engine.connect() as connection:
        found = {
            key: (state, reason)
            for key, state, reason in connection.execute(
                text(
                    "SELECT m.metric_key, m.state, m.reason FROM metric_value m "
                    "JOIN company c ON c.id = m.company_id AND c.ticker = 'ZCEDR' "
                    "JOIN fiscal_period p ON p.id = m.period_id AND p.end_date = :e "
                    "WHERE m.ended_change_set_id IS NULL"
                ),
                {"e": end},
            )
        }

    state, reason = found["revenue_growth_yoy"]
    assert state == "needs_review"
    assert "revenue was restated on 2026-08-10" in reason
    assert found["operating_margin"][0] == "present"  # both sides restated together
    assert found["diluted_share_change_yoy"][0] == "present"  # not restated at all


# --- Segments -----------------------------------------------------------------------------------


def _latest_filing(pipeline: Pipeline, ticker: str) -> int:
    return scalar(
        pipeline.engine,
        "SELECT f.id FROM filing f JOIN company c ON c.id = f.company_id "
        f"WHERE c.ticker = '{ticker}' ORDER BY f.accepted_at DESC LIMIT 1",
    )


def test_segment_growth_compares_two_years_of_one_filing(computed: Pipeline) -> None:
    with computed.engine.connect() as connection:
        found = segment_growth(connection, _latest_filing(computed, "ZALDR"))
        none = segment_growth(connection, _latest_filing(computed, "ZBRCH"))

    assert none is None
    assert found is not None
    assert found["withheld"] is None
    now, before = ALDER.segment_revenue(10, 10), ALDER.segment_revenue(6, 10)
    assert {s["segment"]: Decimal(s["growth"]) for s in found["segments"]} == {
        name.removesuffix("Member"): Decimal(now[name]) / before[name] - 1 for name in now
    }


@pytest.mark.parametrize(
    ("compute", "reason"),
    [("6722000000", "this year's segments, as tagged, add up to"), ("7722000000", None)],
)
def test_segments_that_do_not_add_up_are_withheld(
    fresh: Pipeline, compute: str, reason: str | None
) -> None:
    for company in filings(fresh).iterdir():
        for package in company.iterdir():
            if company.name != ALDER.cik or not package.name.endswith("-000011"):
                for file in package.iterdir():
                    file.unlink()
                package.rmdir()
    [package] = (filings(fresh) / ALDER.cik).iterdir()
    [instance] = package.glob("*_htm.xml")
    before = instance.read_text()
    after = before.replace(">7722000000<", f">{compute}<")
    assert (after != before) == (reason is not None)
    instance.write_text(after)
    manifest = json.loads((package / "filing.json").read_text())
    for file in manifest["files"]:
        if file["filename"] == instance.name:
            file["sha256"] = hashlib.sha256(after.encode()).hexdigest()
    (package / "filing.json").write_text(json.dumps(manifest))
    fresh.ingest(filings(fresh), today=TODAY)
    fresh.extract()
    fresh.compute()

    with fresh.engine.connect() as connection:
        found = segment_growth(connection, _latest_filing(fresh, "ZALDR"))
    assert found is not None
    if reason is None:
        assert (found["withheld"], len(found["segments"])) == (None, 2)
    else:
        assert found["segments"] == []
        assert reason in found["withheld"]


# --- Weeks --------------------------------------------------------------------------------------


def test_a_week_separates_its_events_from_the_quarters_they_report(computed: Pipeline) -> None:
    markdown = computed.briefing(date(2026, 11, 9)).markdown

    assert "The filings are this week's events. Their figures are quarterly" in markdown
    assert "ended on 30 September 2026 and were first reported this week" in markdown
    assert "Compute $7.7 billion, growth" in markdown


def test_a_quiet_week_repeats_no_old_figure_as_news(computed: Pipeline) -> None:
    quiet = sheet(computed, date(2026, 7, 6))

    assert quiet["filings"] == quiet["signals"] == quiet["trends"] == quiet["peers"] == []
    assert quiet["restatements"] == []
    assert quiet["hypotheses"]  # where they stand is still said
    assert all(h["this_week"] == [] for h in quiet["hypotheses"])


def test_an_amendment_of_an_old_quarter_is_an_event_and_no_new_figure(fresh: Pipeline) -> None:
    """Alder amends its second quarter in the week after it reported the third."""
    [source] = (filings(fresh) / ALDER.cik).glob("*-000010")
    amended = source.with_name(source.name.replace("-000010", "-000099"))
    shutil.copytree(source, amended)
    manifest = json.loads((amended / "filing.json").read_text())
    manifest |= {
        "accession_no": amended.name,
        "form": "10-Q/A",
        "filed_at": "2026-11-17",
        "accepted_at": "2026-11-17T21:05:00+00:00",
    }
    (amended / "filing.json").write_text(json.dumps(manifest))
    fresh.ingest(filings(fresh), today=TODAY)
    fresh.extract()
    fresh.compute()

    week = sheet(fresh, date(2026, 11, 16))
    assert [(f["ticker"], f["form"]) for f in week["filings"]] == [("ZALDR", "10-Q/A")]
    assert week["signals"] == week["trends"] == week["peers"] == week["restatements"] == []


def test_a_trend_waits_for_its_third_company(computed: Pipeline) -> None:
    two, three = sheet(computed, date(2026, 11, 9)), sheet(computed, date(2026, 12, 14))

    assert two["trends"] == []
    assert {w["group"] for w in two["trends_waiting"]} == {"synthetic_chips"}
    [trend] = [t for t in three["trends"] if t["group"] == "synthetic_chips"]
    assert trend["metric_key"] == "capex_growth_gap_yoy"
    assert [m["ticker"] for m in trend["agreeing"]] == ["ZALDR", "ZBRCH"]
    assert [m["ticker"] for m in trend["counterexamples"]] == ["ZCEDR"]
    assert trend["reported_this_week"] == ["ZBRCH"]


def test_a_restatement_is_reported_in_the_week_it_is_filed(computed: Pipeline) -> None:
    index, (shown_from, change) = next(iter(CEDAR.restated.items()))
    assert shown_from == 9
    week = sheet(computed, date(2026, 8, 10))

    before = CEDAR.revenue[index]
    quarter = next(r for r in week["restatements"] if r["concept"] == "revenue")
    assert quarter["ticker"] == "ZCEDR"
    assert (quarter["before"], quarter["after"]) in {
        (f"${before:,} million", f"${before + change:,} million"),
        (
            f"${before + CEDAR.revenue[4]:,} million",
            f"${before + CEDAR.revenue[4] + change:,} million",
        ),
    }
    assert sheet(computed, date(2026, 8, 3))["restatements"] == []


# --- Hypotheses ---------------------------------------------------------------------------------


def _events(pipeline: Pipeline, slug: str) -> list[Any]:
    with pipeline.engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT e.* FROM hypothesis_event e JOIN hypothesis h "
                    "ON h.id = e.hypothesis_id WHERE h.slug = :s ORDER BY e.id"
                ),
                {"s": slug},
            )
        )


def test_the_synthetic_hypotheses_cover_the_life_cycle(computed: Pipeline) -> None:
    last = {
        slug: _events(computed, slug)[-1].to_status
        for slug in (
            "alder-growth-persists",
            "birch-margin-holds",
            "dogwood-margin-widens",
            "elm-margin-doubles",
            "fir-costs-fall",
        )
    }
    assert list(last.values()) == [
        "supported",
        "unsupported",
        "confirmed",
        "rejected",
        "inconclusive",
    ]


def test_figures_known_when_it_was_written_are_background(computed: Pipeline) -> None:
    events = _events(computed, "alder-growth-persists")

    first = next(e for e in events if e.judgment and e.kind != "indicator")
    assert (first.kind, first.judgment) == ("background", "contradicts")
    assert first.to_status == "emerging"
    assert events[-1].contradicting == 0
    assert all(e.reason and e.observed_at and e.confidence for e in events)


def test_a_past_week_sees_only_what_was_public_then(computed: Pipeline) -> None:
    def status(week: date) -> dict[str, tuple[str, int]]:
        return {
            h["slug"]: (h["status"], h["supporting"]) for h in sheet(computed, week)["hypotheses"]
        }

    assert status(date(2025, 8, 4))["alder-growth-persists"] == ("strengthening", 1)
    assert status(date(2026, 5, 4))["alder-growth-persists"] == ("supported", 4)
    assert "dogwood-margin-widens" not in status(date(2025, 8, 4))  # not written yet


def test_a_status_change_is_news_in_its_week(computed: Pipeline) -> None:
    markdown = computed.briefing(date(2026, 5, 4)).markdown
    summary = markdown.partition("## 1.")[2].partition("## 2.")[0]

    assert "Tracked hypothesis on ZALDR went from strengthening to supported" in summary
    assert "Tracked hypothesis on ZDOGW went from strengthening to confirmed" in summary


def test_a_restatement_changes_the_evaluation_it_should(fresh: Pipeline) -> None:
    """Read before and after Cedar's restatement, which withdraws a quarter's growth."""
    rules = yaml.safe_load((fresh.config_dir / "hypotheses.yaml").read_text())
    chosen = [h for h in rules["hypotheses"] if h["slug"] == "cedar-growth-returns"]
    (fresh.config_dir / "hypotheses.yaml").write_text(yaml.safe_dump({"hypotheses": chosen}))
    for until in (date(2026, 6, 30), TODAY):
        fresh.ingest(filings(fresh), today=until)
        fresh.extract()
        fresh.compute()
        fresh.review_hypotheses()

    events = _events(fresh, "cedar-growth-returns")
    withdrawn = [e for e in events if e.kind == "withdrawn"]
    assert len(withdrawn) == 1
    judged = [e for e in events if "Q2 FY2025" in e.explanation]
    assert [e.judgment for e in judged] == ["supports"]  # the old judgment stays on record
    assert events[-1].supporting < sum(e.judgment == "supports" for e in events)
    assert fresh.review_hypotheses() == 0


def test_an_edited_hypothesis_is_refused(fresh: Pipeline) -> None:
    fresh.ingest(filings(fresh), today=date(2025, 5, 31))
    fresh.extract()
    fresh.compute()
    fresh.review_hypotheses()
    path = fresh.config_dir / "hypotheses.yaml"
    path.write_text(path.read_text().replace("confirm_after: 8", "confirm_after: 2", 1))

    with pytest.raises(HypothesisChangedError):
        fresh.review_hypotheses()
