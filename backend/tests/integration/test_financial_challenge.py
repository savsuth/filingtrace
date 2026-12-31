"""Attempts to make the program publish a figure that looks right and is wrong.

Each company below is invented to be awkward in one way that real accounts are. The expected
figures are worked out here from the XML of the filings themselves, with this file's own reading
of dates and versions: nothing is taken from the program under test or from the generator.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest
from sqlalchemy import text

from tests.integration.conftest import TODAY, synthetic_pipeline
from weekly_intel.pipeline import Pipeline
from weekly_intel.publish.segments import segment_growth
from weekly_intel.synthetic import dataset
from weekly_intel.synthetic.dataset import COMPANIES, SyntheticCompany

pytestmark = pytest.mark.db

_DAY = timedelta(days=1)
_FLOWS = {"revenue", "cost_of_revenue", "gross_profit", "research_and_development",
          "operating_expenses", "operating_income", "net_income", "operating_cash_flow",
          "capital_expenditure"}  # fmt: skip


@dataclass(frozen=True)
class Awkward(SyntheticCompany):
    long_quarter: int | None = None  # index of a quarter with 14 weeks
    ends: Mapping[int, date] = field(default_factory=lambda: {})  # quarters not ending a month
    new_basis: tuple[int, int] | None = None  # (filing index, percent of revenue that stays)
    split: tuple[int, int] | None = None  # (filing index, new shares for one old)
    silent: bool = False  # its reports give no share count for the year before
    fixed: Mapping[tuple[str, int], int] = field(default_factory=lambda: {})  # figure, quarter

    def bounds(self, index: int) -> tuple[date, date]:
        start, end = super().bounds(index)
        start = self.ends[index - 1] + _DAY if index - 1 in self.ends else start
        end = self.ends.get(index, end)
        if self.long_quarter is None or index < self.long_quarter:
            return start, end
        extra = timedelta(weeks=1)
        return (start if index == self.long_quarter else start + extra), end + extra

    def values(self, index: int, filing: int) -> dict[str, int]:
        found = super().values(index, filing)
        if self.new_basis and filing >= self.new_basis[0]:
            found = {k: v * self.new_basis[1] // 100 if k in _FLOWS else v
                     for k, v in found.items()}  # fmt: skip
        return {k: self.fixed.get((k, index), v) for k, v in found.items()}


def awkward(serial: int, ticker: str, like: int = 0, **changes: Any) -> Awkward:
    given: dict[str, Any] = {**vars(COMPANIES[like]), "restated": {}, "segments": {},
                             "unlabelled": frozenset(), "unreadable": frozenset(),
                             "serial": serial, "ticker": ticker,
                             "name": f"{ticker} (synthetic)"}  # fmt: skip
    return Awkward(**{**given, **changes})


_ALDER = COMPANIES[0].revenue
CHALLENGES = (
    # A 53-week year, with 14 weeks in its fourth quarter.
    awkward(11, "ZWEEK", 1, long_quarter=7,
            segments={"OneMember": (60, 60), "TwoMember": (40, 40)}),
    # Years of whole months, with quarters that end on the Friday nearest the month end.
    awkward(20, "ZFRID", ends={
        0: date(2024, 3, 29), 1: date(2024, 6, 28), 2: date(2024, 9, 27),
        4: date(2025, 3, 28), 5: date(2025, 6, 27), 6: date(2025, 9, 26),
        8: date(2026, 4, 3), 9: date(2026, 7, 3), 10: date(2026, 10, 2)}),
    # A business leaves the accounts in the last report filed: a 10-Q, and a 10-K.
    awkward(12, "ZQBAS", revenue=_ALDER[:9], new_basis=(8, 80)),
    awkward(13, "ZKBAS", revenue=(*_ALDER, 11000), new_basis=(11, 80),
            first_year=2023, first_start=date(2023, 1, 1)),
    awkward(14, "ZSPLT", split=(5, 10)),  # ten shares for one
    awkward(19, "ZMUTE", split=(5, 10), silent=True),  # and no report says so
    awkward(15, "ZSIGN", fixed={("capital_expenditure", 8): -500}),  # an outflow filed as negative
    awkward(16, "ZCOST", fixed={("cost_of_revenue", 8): 1000}),  # not the cost the profit is after
    awkward(17, "ZLOSS", fixed={("net_income", 4): -900, ("operating_income", 4): 0}),
    awkward(18, "ZHOLE", group="synthetic_software"),  # a report is missing from the collection
)  # fmt: skip
BANK = replace(COMPANIES[5])
HOLE = 8


def filing_facts(original: Callable[..., list[Any]]) -> Callable[..., list[Any]]:
    """The generator's facts, with the split applied as filings do: to every period shown."""

    def facts(company: SyntheticCompany, index: int) -> list[Any]:
        found = original(company, index)
        if isinstance(company, Awkward) and company.split and index >= company.split[0]:
            many = company.split[1]
            found = [
                replace(f, value=f.value * many) if f.key == "diluted_shares" else f for f in found
            ]
        if isinstance(company, Awkward) and company.silent:
            end = company.bounds(index)[1]
            found = [f for f in found if f.key != "diluted_shares" or f.end == end]
        return found

    return facts


@pytest.fixture(scope="module")
def challenged(admin_url: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Pipeline]:
    root = tmp_path_factory.mktemp("challenged")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dataset, "COMPANIES", (*CHALLENGES, BANK))
        patch.setattr(dataset, "HYPOTHESES", [])
        patch.setattr(dataset, "_filing_facts", filing_facts(dataset._filing_facts))  # pyright: ignore[reportPrivateUsage]
        with synthetic_pipeline(admin_url, root) as pipeline:
            hole = next(c for c in CHALLENGES if c.ticker == "ZHOLE")
            for package in (root / "synthetic" / "filings" / hole.cik).glob("*/filing.json"):
                if json.loads(package.read_text())["period_of_report"] == str(hole.bounds(HOLE)[1]):
                    for path in package.parent.iterdir():
                        path.unlink()
                    package.parent.rmdir()
            pipeline.ingest(root / "synthetic" / "filings", today=TODAY)
            pipeline.extract()
            pipeline.compute()
            yield pipeline


# --- What the filings say, read here ---

XBRLI = "{http://www.xbrl.org/2003/instance}"
Span = tuple[date | None, date]


@dataclass(frozen=True)
class Statement:
    accepted: str
    amount: Fraction


def read_filings(directory: Path) -> dict[tuple[str, Span], list[Statement]]:
    """Every consolidated amount by tag and dates, in the order it was filed."""
    found: dict[tuple[str, Span], list[Statement]] = {}
    packages = sorted(directory.glob("*/filing.json"),
                      key=lambda p: json.loads(p.read_text())["accepted_at"])  # fmt: skip
    for package in packages:
        accepted = json.loads(package.read_text())["accepted_at"]
        tree = ElementTree.parse(next(package.parent.glob("*_htm.xml"))).getroot()  # noqa: S314 (written by this test)
        spans: dict[str, Span] = {}
        for context in tree.iter(f"{XBRLI}context"):
            if next(context.iter(f"{XBRLI}segment"), None) is not None:
                continue
            when = {e.tag.removeprefix(XBRLI): date.fromisoformat(e.text or "")
                    for e in context.iter() if e.tag.endswith(("Date", "instant"))}  # fmt: skip
            spans[context.attrib["id"]] = (
                when.get("startDate"),
                when.get("endDate") or when["instant"],
            )
        for element in tree:
            span = spans.get(element.attrib.get("contextRef", ""))
            if span is None or "unitRef" not in element.attrib:
                continue
            tag = element.tag.split("}")[1]
            said = found.setdefault((tag, span), [])
            if not said or said[-1].accepted != accepted:
                said.append(Statement(accepted, Fraction(element.text or "")))
    return found


class Reader:
    """A person's way to a quarter: read it if it is printed, else subtract."""

    def __init__(self, company: SyntheticCompany, directory: Path) -> None:
        self.company = company
        self.said = read_filings(directory / company.cik)
        self.tags = {**dataset.STANDARD_TAGS, **dataset.STANDARD_BALANCES}

    def __call__(self, figure: str, index: int) -> Fraction:
        tag = self.tags[figure]
        start, end = self.company.bounds(index)
        if figure in dataset.STANDARD_BALANCES:
            return self.said[tag, (None, end)][-1].amount
        printed = self.said.get((tag, (start, end)))
        if printed:
            return printed[-1].amount
        year = self.company.bounds(index - index % 4)[0]
        return (
            self.said[tag, (year, end)][-1].amount - self.said[tag, (year, start - _DAY)][-1].amount
        )


Get = Callable[[str, int], Fraction]


def four(get: Get, figure: str) -> Fraction:
    return sum((get(figure, back) for back in range(4)), Fraction())


def by_year(get: Get, figure: str) -> Fraction:
    return get(figure, 0) / get(figure, 4)


BY_HAND: dict[str, Callable[[Get], Fraction]] = {
    "revenue_growth_yoy": lambda g: by_year(g, "revenue") - 1,
    "revenue_growth_qoq": lambda g: g("revenue", 0) / g("revenue", 1) - 1,
    "operating_income_growth_yoy": lambda g: by_year(g, "operating_income") - 1,
    "net_income_growth_yoy": lambda g: by_year(g, "net_income") - 1,
    "gross_margin": lambda g: 1 - g("cost_of_revenue", 0) / g("revenue", 0),
    "operating_margin": lambda g: g("operating_income", 0) / g("revenue", 0),
    "operating_margin_change_yoy": lambda g: (
        g("operating_income", 0) / g("revenue", 0) - g("operating_income", 4) / g("revenue", 4)
    ),
    "free_cash_flow": lambda g: g("operating_cash_flow", 0) - g("capital_expenditure", 0),
    "free_cash_flow_margin_ttm": lambda g: (
        (four(g, "operating_cash_flow") - four(g, "capital_expenditure")) / four(g, "revenue")
    ),
    "cash_conversion_ttm": lambda g: four(g, "operating_cash_flow") / four(g, "net_income"),
    "total_debt": lambda g: g("long_term_debt", 0) + g("debt_current", 0),
    "net_debt": lambda g: (
        g("long_term_debt", 0) + g("debt_current", 0) - g("cash_and_equivalents", 0)
    ),
    "capex_intensity": lambda g: g("capital_expenditure", 0) / g("revenue", 0),
    "capex_growth_yoy": lambda g: by_year(g, "capital_expenditure") - 1,
    "capex_growth_gap_yoy": lambda g: by_year(g, "capital_expenditure") - by_year(g, "revenue"),
    "receivables_growth_gap_yoy": lambda g: by_year(g, "receivables") - by_year(g, "revenue"),
    "inventory_growth_gap_yoy": lambda g: by_year(g, "inventory") - by_year(g, "revenue"),
    "diluted_share_change_yoy": lambda g: by_year(g, "diluted_shares") - 1,
}


def outcomes(pipeline: Pipeline, ticker: str) -> dict[tuple[str, int], Any]:
    """Metric rows by key and quarter index of the company."""
    company = next(c for c in (*CHALLENGES, BANK) if c.ticker == ticker)
    index = {company.bounds(i)[1]: i for i in range(len(company.revenue))}
    with pipeline.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT m.metric_key, p.end_date, m.state, m.reason, m.value FROM metric_value m "
                "JOIN company c ON c.id = m.company_id AND c.ticker = :t "
                "JOIN fiscal_period p ON p.id = m.period_id WHERE m.ended_change_set_id IS NULL"
            ),
            {"t": ticker},
        ).all()
    return {(r.metric_key, index[r.end_date]): r for r in rows}


def state(pipeline: Pipeline, ticker: str, key: str, index: int) -> tuple[str, str]:
    row = outcomes(pipeline, ticker)[key, index]
    return row.state, row.reason or ""


@pytest.mark.parametrize("company", CHALLENGES, ids=lambda c: c.ticker)
def test_every_published_metric_can_be_repeated_from_the_filings(
    challenged: Pipeline, company: Awkward
) -> None:
    read = Reader(company, challenged.config_dir.parent / "filings")
    checked: set[str] = set()
    for (key, index), row in outcomes(challenged, company.ticker).items():
        if row.state != "present" or key not in BY_HAND:
            continue
        expected = BY_HAND[key](lambda figure, back, at=index: read(figure, at - back))
        assert abs(Fraction(row.value) - expected) < Fraction(1, 10**15), (key, index)
        checked.add(key)
    assert len(checked) >= len(BY_HAND) - 1  # ZMUTE has no comparable share count


# --- 53 weeks ---


def test_growth_over_quarters_of_different_length_is_not_published(challenged: Pipeline) -> None:
    """One more week of sales is worth some 8%, and is no growth."""
    for key, index in (
        ("revenue_growth_yoy", 7),
        ("revenue_growth_qoq", 7),
        ("revenue_growth_qoq", 8),
        ("capex_growth_gap_yoy", 7),
        ("receivables_growth_gap_yoy", 7),
    ):
        found, reason = state(challenged, "ZWEEK", key, index)
        assert found == "not_meaningful", (key, index)
        assert "14 weeks" in reason
        assert "13 weeks" in reason


def test_growth_is_not_published_when_a_friday_adds_days_to_a_quarter(
    challenged: Pipeline,
) -> None:
    """The first quarter of 2026 has 93 days, that of 2025 has 87."""
    found, reason = state(challenged, "ZFRID", "revenue_growth_yoy", 8)
    assert found == "not_meaningful"
    assert "93 days" in reason
    assert "87 days" in reason
    for key, index in (
        ("revenue_growth_yoy", 9),
        ("operating_margin", 8),
        ("free_cash_flow_margin_ttm", 8),
        ("free_cash_flow_margin_ttm", 10),
    ):
        assert state(challenged, "ZFRID", key, index)[0] == "present", (key, index)


def test_a_quarter_known_better_from_a_later_report_is_not_shown_twice(
    admin_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An annual report alone suggests that its last quarter began on 1 October. The quarterly
    reports, read later, say 27 September."""
    company = next(c for c in CHALLENGES if c.ticker == "ZFRID")
    monkeypatch.setattr(dataset, "COMPANIES", (company, CHALLENGES[-1], BANK))
    monkeypatch.setattr(dataset, "HYPOTHESES", [])
    with synthetic_pipeline(admin_url, tmp_path) as pipeline:
        filings = tmp_path / "synthetic" / "filings"
        for package in (filings / company.cik).glob("*/filing.json"):
            if json.loads(package.read_text())["period_of_report"] == "2025-12-31":
                alone = tmp_path / "alone" / company.cik / package.parent.name
                shutil.copytree(package.parent, alone)
        for source in (tmp_path / "alone", filings):
            pipeline.ingest(source, today=TODAY)
            pipeline.extract()
            pipeline.compute()
            with pipeline.engine.connect() as connection:
                starts = {
                    table: connection.execute(
                        text(
                            f"SELECT DISTINCT p.start_date FROM {table} v "
                            "JOIN fiscal_period p ON p.id = v.period_id "
                            "JOIN company c ON c.id = p.company_id AND c.ticker = 'ZFRID' "
                            "WHERE p.kind = 'quarter' "
                            "AND p.fiscal_year = 2025 AND p.fiscal_quarter = 4 "
                            "AND v.ended_change_set_id IS NULL"
                        )
                    )
                    .scalars()
                    .all()
                    for table in ("coverage", "metric_value")
                }
            began = date(2025, 10, 1) if source != filings else date(2025, 9, 27)
            assert starts == {"coverage": [began], "metric_value": [began]}
        assert state(pipeline, "ZFRID", "operating_margin", 7)[0] == "present"


def test_a_long_quarter_spoils_nothing_else(challenged: Pipeline) -> None:
    for key in ("operating_margin", "operating_margin_change_yoy", "free_cash_flow_margin_ttm",
                "cash_conversion_ttm", "gross_margin", "free_cash_flow"):  # fmt: skip
        assert state(challenged, "ZWEEK", key, 7)[0] == "present", key
    assert state(challenged, "ZWEEK", "revenue_growth_yoy", 8)[0] == "present"


def test_segment_growth_is_withheld_in_a_longer_year(challenged: Pipeline) -> None:
    end = next(c for c in CHALLENGES if c.ticker == "ZWEEK").bounds(7)[1]
    with challenged.engine.connect() as connection:
        filing = connection.execute(
            text(
                "SELECT f.id FROM filing f JOIN company c ON c.id = f.company_id "
                "WHERE c.ticker = 'ZWEEK' AND f.period_of_report = :end"
            ),
            {"end": end},
        ).scalar_one()
        found = segment_growth(connection, filing)
    assert found is not None
    assert (found["segments"], "a week longer" in found["withheld"]) == ([], True)


# --- Two versions of the accounts ---


def test_four_quarters_never_span_two_versions_of_the_accounts(challenged: Pipeline) -> None:
    """The first quarter's report restates the same quarter a year before, and no other. The
    three quarters between them stay on the old basis until the next reports repeat them."""
    for key in ("free_cash_flow_margin_ttm", "cash_conversion_ttm", "revenue_growth_qoq"):
        found, reason = state(challenged, "ZQBAS", key, 8)
        assert found == "needs_review", key
    assert "restated" in reason
    assert state(challenged, "ZQBAS", "revenue_growth_yoy", 8)[0] == "present"
    # Each earlier quarter stands as it was filed, on the old basis throughout.
    assert state(challenged, "ZQBAS", "operating_margin", 5)[0] == "present"


def test_an_annual_report_on_a_new_basis_gives_no_fourth_quarter(challenged: Pipeline) -> None:
    """The year has left a business out; the nine months still contain it."""
    for key in ("operating_margin", "revenue_growth_yoy", "free_cash_flow"):
        assert state(challenged, "ZKBAS", key, 11)[0] == "needs_review", key


# --- Shares ---


def test_a_split_is_not_an_increase_in_shares(challenged: Pipeline) -> None:
    changes = {
        index: row.value
        for (key, index), row in outcomes(challenged, "ZSPLT").items()
        if key == "diluted_share_change_yoy" and row.state == "present"
    }
    assert {5, 6, 8} <= set(changes)
    assert all(abs(value) < Fraction(1, 10) for value in changes.values())
    for index in (5, 6):
        found, reason = state(challenged, "ZMUTE", "diluted_share_change_yoy", index)
        assert found != "present"
    found, reason = state(challenged, "ZMUTE", "diluted_share_change_yoy", 9)
    assert (found, "split" in reason) == ("needs_review", True)


# --- Signs, identities, losses and holes ---


def test_a_negative_payment_never_adds_to_free_cash_flow(challenged: Pipeline) -> None:
    for key in ("free_cash_flow", "capex_intensity", "free_cash_flow_margin_ttm"):
        found, reason = state(challenged, "ZSIGN", key, 8)
        assert found == "needs_review", key
        assert "capital_expenditure" in reason
    assert state(challenged, "ZSIGN", "operating_margin", 8)[0] == "present"


def test_a_gross_margin_must_agree_with_the_reported_gross_profit(challenged: Pipeline) -> None:
    assert state(challenged, "ZCOST", "gross_margin", 7)[0] == "present"
    assert state(challenged, "ZCOST", "gross_margin", 8)[0] == "needs_review"
    assert state(challenged, "ZCOST", "operating_margin", 8)[0] == "present"


def test_growth_from_a_loss_or_from_nothing_has_no_meaning(challenged: Pipeline) -> None:
    assert state(challenged, "ZLOSS", "net_income_growth_yoy", 8)[0] == "not_meaningful"
    assert state(challenged, "ZLOSS", "operating_income_growth_yoy", 8)[0] == "not_meaningful"


def test_a_missing_report_is_never_bridged(challenged: Pipeline) -> None:
    """No later report repeats the missing first quarter, so nothing that needs it is published.
    The quarters around it are still right, which the repetition above checks."""
    found = outcomes(challenged, "ZHOLE")
    for key in ("free_cash_flow_margin_ttm", "cash_conversion_ttm"):
        for index in (9, 10):
            assert found[key, index].state != "present", (key, index)
    assert found["revenue_growth_qoq", 9].state != "present"
    assert found["revenue_growth_yoy", 9].state == "present"


def test_a_bank_gets_no_metric_of_an_ordinary_company(challenged: Pipeline) -> None:
    states: dict[str, set[str]] = {}
    for (key, _), row in outcomes(challenged, BANK.ticker).items():
        states.setdefault(key, set()).add(row.state)
    for metric in challenged.metrics.metrics:
        assert (states[metric.key] == {"not_applicable"}) == ("bank" not in metric.applies_to)
