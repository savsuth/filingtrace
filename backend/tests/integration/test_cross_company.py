"""Six invented companies side by side, one of them a bank, through the whole pipeline.

This proves how the comparison works. It says nothing about any real company.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from weekly_intel.pipeline import Pipeline
from weekly_intel.publish.crosscompany import CrossCompany, TableRow, cross_company
from weekly_intel.publish.factsheet import metric_values
from weekly_intel.publish.trends import quarter_label

pytestmark = pytest.mark.db


def compared(
    pipeline: Pipeline, end: datetime = datetime(2026, 12, 22, tzinfo=UTC)
) -> CrossCompany:
    assert pipeline.comparison is not None
    with pipeline.engine.connect() as connection:
        return cross_company(
            connection, pipeline.comparison, pipeline.metrics, metric_values(connection, end)
        )


def row(found: CrossCompany, key: str) -> TableRow:
    return next(r for s in found.sections for r in s.rows if r.key == key)


def test_every_shown_figure_leads_to_stored_evidence(computed: Pipeline) -> None:
    found = compared(computed)
    cells = [c for s in found.sections for r in s.rows for c in r.cells if c.shown]

    assert len(found.members) == 6
    assert len(cells) > 60
    tables = {"M": "metric_value", "X": "fact", "C": "calculation"}
    with computed.engine.connect() as connection:
        for cell in cells:
            assert cell.evidence is not None
            stored = connection.execute(
                text(f"SELECT value FROM {tables[cell.evidence[0]]} WHERE id = :i"),
                {"i": int(cell.evidence[1:])},
            ).scalar_one()
            assert format(stored, "f") == cell.value


def test_a_bank_is_not_put_through_the_formulas_of_a_manufacturer(computed: Pipeline) -> None:
    found = compared(computed)
    bank = {
        k: next(c for c in row(found, k).cells if c.ticker == "ZFIRB")
        for k in ("gross_margin", "free_cash_flow", "net_margin", "efficiency_ratio")
    }

    assert bank["gross_margin"].use == "not_applicable"
    assert bank["free_cash_flow"].use == "not_applicable"
    assert bank["net_margin"].use == "excluded"
    assert bank["net_margin"].shown is not None  # shown with its reason, and never ranked
    assert row(found, "net_margin").highest != "ZFIRB"
    assert bank["efficiency_ratio"].use == "comparable"
    others = [c.use for c in row(found, "efficiency_ratio").cells if c.ticker != "ZFIRB"]
    assert set(others) == {"not_applicable"}


def test_a_missing_value_is_said_and_never_zero(computed: Pipeline) -> None:
    found = compared(computed)
    cells = [c for s in found.sections for r in s.rows for c in r.cells]

    missing = [c for c in cells if c.use == "missing"]
    assert missing
    assert all(c.shown is None and c.why for c in missing)


def test_the_comparison_can_be_made_again_for_an_earlier_day(computed: Pipeline) -> None:
    then = datetime(2026, 6, 1, tzinfo=UTC)
    earlier, now = compared(computed, then), compared(computed)

    assert earlier == compared(computed, then)
    assert earlier.calendar_quarter is not None
    assert now.calendar_quarter is not None
    assert earlier.calendar_quarter < now.calendar_quarter


def test_the_companies_part_ways_and_every_side_is_named(computed: Pipeline) -> None:
    found = compared(computed)

    assert found.divergences
    for item in found.divergences:
        assert item.up
        assert item.down
        assert all(m.ticker in item.text for m in (*item.up, *item.down))


def test_segments_carry_growth_but_no_profit_that_is_not_filed(computed: Pipeline) -> None:
    found = compared(computed)
    alder = next(s for s in found.specific if s.ticker == "ZALDR")

    assert {line.name for line in alder.lines} >= {"Compute", "Devices"}
    assert all(line.shown_margin is None for line in alder.lines)


def test_what_concerns_one_company_uses_its_newest_quarter(computed: Pipeline) -> None:
    """The comparison waits for the last company to report. A risk of one company does not."""
    ahead = 0
    for day in (4, 11, 18, 25):
        end = datetime(2026, 11, day, tzinfo=UTC)
        with computed.engine.connect() as connection:
            values = metric_values(connection, end)
        found = compared(computed, end)
        compared_at = {m.ticker: m.quarter for m in found.members}
        for tension in found.tensions:
            newest = quarter_label(max(values[tension.ticker]))
            assert {m.now.quarter for m in tension.moves} == {newest}
            assert newest in tension.text
            ahead += compared_at[tension.ticker] != newest
    assert ahead
