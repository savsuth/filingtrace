"""Vintages of restated amounts, and whether a move is shared by a peer group."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from tests.conftest import REPO_DIR
from weekly_intel.analyze.config import SignalRule, load_metrics
from weekly_intel.db.vintage import Basis, Filed, basis, divided, mixed, vintage
from weekly_intel.publish.claims import _contradictions  # pyright: ignore[reportPrivateUsage]
from weekly_intel.publish.trends import breadth, group_trends, movement

METRICS = {m.key: m for m in load_metrics(REPO_DIR / "config").metrics}
MARGIN = SignalRule(
    metric="operating_margin",
    against="year_ago",
    threshold=Decimal("0.02"),
    up="margins are wider",
    down="margins are narrower",
)
INVENTORY = SignalRule(
    metric="inventory_growth_gap_yoy",
    against="zero",
    threshold=Decimal("0.10"),
    up="inventory is growing faster than revenue",
    down="inventory is growing more slowly than revenue",
)
NOW, BEFORE = (2026, 3), (2025, 3)


def day(month: int, year: int = 2026) -> datetime:
    return datetime(year, month, 1, tzinfo=UTC)


def filed(value: int, at: datetime, filing: int) -> Filed:
    half = Decimal("0.5")
    return Filed(Decimal(value), value - half, value + half, at, filing, filing * 10)


# --- Vintages ---------------------------------------------------------------------------------


def test_a_repeated_amount_is_not_a_restatement() -> None:
    found = vintage([filed(100, day(5), 1), filed(100, day(5, 2027), 2)])

    assert found.restated is None
    assert (found.first.filing_id, found.latest.filing_id) == (1, 2)


def test_the_version_in_force_starts_with_the_last_change() -> None:
    history = [
        filed(90, day(11), 3),
        filed(100, day(5), 1),
        filed(95, day(8), 2),
        filed(90, day(12), 4),
    ]
    found = vintage(history)

    assert found.restated is not None
    assert (found.first.value, found.restated.filing_id) == (100, 3)


def test_a_rounder_statement_of_the_same_amount_is_not_a_restatement() -> None:
    rounder = Filed(Decimal(1000), Decimal(950), Decimal(1050), day(8), 2, 20)
    assert vintage([filed(1004, day(5), 1), rounder]).restated is None
    assert vintage([filed(100, day(5), 1), filed(101, day(8), 2)]).restated is not None


def test_inputs_of_two_versions_are_found() -> None:
    restated = Basis(day(8), day(8), day(8))
    old, repeated = Basis(None, day(5), day(5)), Basis(None, day(5), day(9))

    assert mixed({"revenue": restated, "revenue[-4]": old}) == ("revenue", "revenue[-4]")
    assert mixed({"revenue": restated, "revenue[-4]": repeated}) is None
    assert mixed({"revenue": old, "revenue[-4]": repeated}) is None
    assert basis([]) is None


def test_a_derived_quarter_is_as_old_as_its_older_half() -> None:
    year = vintage([filed(400, day(2), 1)])
    nine_months = vintage([filed(300, day(1), 0), filed(290, day(11), 5)])
    assert basis([year, nine_months]) == Basis(day(11), day(11), day(2))


def test_a_restatement_of_any_period_divides_the_quarters_of_a_concept() -> None:
    older, newer = Basis(None, day(5), day(5)), Basis(None, day(8), day(8))
    unchanged = Basis(None, day(5), day(9))  # repeated after the restatement as it was

    assert divided({"revenue": newer, "revenue[-1]": older}, {day(8)}) == ("revenue[-1]", day(8))
    assert divided({"revenue": newer, "revenue[-1]": older}, {day(4), day(9)}) is None
    assert divided({"revenue": newer, "revenue[-1]": unchanged}, {day(8)}) is None
    assert divided({"revenue": unchanged, "revenue[-1]": older}, {day(8)}) is None


# --- Trends -----------------------------------------------------------------------------------


def row(key: str, quarter: tuple[int, int], value: str | None, identity: int) -> dict[str, Any]:
    return {
        "id": identity,
        "metric_key": key,
        "state": "present" if value is not None else "missing_input",
        "value": None if value is None else Decimal(value),
        "fiscal_year": quarter[0],
        "fiscal_quarter": quarter[1],
        "calendar_quarter": f"{quarter[0]}Q{quarter[1]}",
        "end_date": date(quarter[0], quarter[1] * 3, 28),
    }


def margins(**moves: tuple[str | None, str | None]) -> dict[str, Any]:
    """Per ticker: the margin a year ago and now."""
    return {
        ticker: {
            BEFORE: {"operating_margin": row("operating_margin", BEFORE, before, 2 * i + 1)},
            NOW: {"operating_margin": row("operating_margin", NOW, now, 2 * i + 2)},
        }
        for i, (ticker, (before, now)) in enumerate(moves.items())
    }


def trends(values: dict[str, Any], *extra: str, rule: SignalRule = MARGIN) -> Any:
    group = {"slug": "g", "name": "Group", "tickers": sorted({*values, *extra})}
    first = next(iter(values))
    return group_trends([group], values, {first: NOW}, [rule], METRICS)


def test_a_trend_names_who_agrees_who_does_not_and_who_is_missing() -> None:
    [trend], waiting = trends(
        margins(A=("0.30", "0.35"), B=("0.20", "0.23"), C=("0.40", "0.30"), D=(None, "0.3")), "E"
    )

    assert waiting == []
    assert trend["statement"] == "margins are wider"
    assert [m["ticker"] for m in trend["agreeing"]] == ["A", "B"]  # the largest move first
    assert [m["ticker"] for m in trend["counterexamples"]] == ["C"]
    assert trend["without_value"] == ["D", "E"]


def test_two_companies_are_not_an_industry() -> None:
    found, [waiting] = trends(margins(A=("0.30", "0.35"), B=("0.20", "0.25"), C=("0.2", None)))

    assert found == []
    assert (waiting["observed"], waiting["members"], waiting["needed"]) == (2, 3, 3)


def test_a_divided_group_has_no_trend() -> None:
    found, waiting = trends(
        margins(A=("0.3", "0.4"), B=("0.3", "0.4"), C=("0.3", "0.2"), D=("0.3", "0.3"))
    )
    assert (found, waiting) == ([], [])


def test_a_move_below_the_threshold_speaks_against_a_trend() -> None:
    [trend], _ = trends(margins(A=("0.3", "0.4"), B=("0.3", "0.4"), C=("0.30", "0.31")))
    assert [(m["ticker"], m["moved"]) for m in trend["counterexamples"]] == [("C", "flat")]


@pytest.mark.parametrize(
    ("others", "verdict"),
    [
        ({"B": ("0.3", "0.4"), "C": ("0.3", "0.4")}, "shared"),
        ({"B": ("0.3", "0.4"), "C": ("0.3", "0.3")}, "mixed"),
        ({"B": ("0.3", "0.2"), "C": ("0.3", "0.3")}, "specific"),
        ({"B": ("0.3", "0.4")}, "unknown"),
        ({"B": ("0.3", "0.4"), "C": (None, "0.4")}, "unknown"),
    ],
)
def test_whether_a_move_is_the_companys_own(
    others: dict[str, tuple[str | None, str | None]], verdict: str
) -> None:
    values = margins(A=("0.30", "0.35"), **others)
    group = {"slug": "g", "name": "Group", "tickers": sorted(values)}
    signal = movement("A", values["A"], NOW, MARGIN, METRICS["operating_margin"])
    assert signal is not None
    found = breadth(signal, group, values, NOW, MARGIN, METRICS["operating_margin"])
    assert found is not None
    assert found["verdict"] == verdict


def test_a_difference_is_held_to_zero() -> None:
    key = "inventory_growth_gap_yoy"
    series = {NOW: {key: row(key, NOW, "0.25", 1)}}
    found = movement("A", series, NOW, INVENTORY, METRICS[key])

    assert found is not None
    assert (found["moved"], found["tone"], found["before"]) == ("up", "negative", None)
    assert movement("A", {NOW: {key: row(key, NOW, None, 1)}}, NOW, INVENTORY, METRICS[key]) is None


def test_contradicting_evidence_cites_every_figure_it_states() -> None:
    def signal(name: str, tone: str, now: str, before: str) -> dict[str, Any]:
        return {
            "ticker": "A",
            "name": name,
            "tone": tone,
            "against": "year_ago",
            "direction": "fell" if tone == "negative" else "rose",
            "shown_change": "4.1 percentage points",
            "now": {"evidence": f"{now}-id", "shown": now, "quarter": "Q3 FY2026"},
            "before": {"evidence": f"{before}-id", "shown": before},
        }

    signals = [
        signal("Free cash flow margin", "negative", "-5.5%", "2.1%"),
        signal("Operating margin", "positive", "33.6%", "29.5%"),
    ]
    found = _contradictions({"signals": signals, "trends": [], "hypotheses": []}, {"A": "Alder"})

    assert [s.text for s in found] == [
        "Alder's free cash flow margin fell 4.1 percentage points to -5.5% in Q3 FY2026, from 2.1% "
        "a year earlier. By contrast, this measure improved: operating margin (33.6%, from 29.5% "
        "a year earlier)."
    ]
    assert {"-5.5%-id", "33.6%-id", "29.5%-id"} <= set(found[0].evidence)
