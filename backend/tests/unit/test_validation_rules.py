"""Expected values, evidence pages and the comparison of one value (no database)."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from tests.conftest import REPO_DIR
from tests.fiscal_expectations import load_expected as load_fiscal_table
from weekly_intel.analyze.config import load_metrics
from weekly_intel.extract.intervals import Derived
from weekly_intel.spike_a.scope import SPIKE_A
from weekly_intel.universe import load_universe
from weekly_intel.validate.config import (
    ExpectedValue,
    ExpectedValues,
    Figure,
    FiscalYearEnd,
    Source,
    ValidationRules,
    load_expected,
    load_rules,
)
from weekly_intel.validate.evidence import EvidenceError, Page
from weekly_intel.validate.reconcile import (
    Amount,
    Check,
    Conclusion,
    OtherFiling,
    Outcome,
    State,
    Status,
    compare_fact,
    compare_quarter,
    conclude,
    no_better_than_inputs,
)

CONFIG = REPO_DIR / "config"
Q1 = (date(2026, 1, 1), date(2026, 3, 31))


def expected(printed: str = "1,234", **changes: Any) -> ExpectedValue:
    given = {
        "figure": "revenue",
        "label": "Total revenue",
        "printed": printed,
        "scale": 1_000_000,
        "unit": "USD",
        "start": Q1[0],
        "end": Q1[1],
    }
    return ExpectedValue.model_validate({**given, **changes})


# --- The product's own configuration -------------------------------------------------------


def test_the_rules_cover_the_whole_universe_and_every_named_figure() -> None:
    rules, universe = load_rules(CONFIG), load_universe(CONFIG)
    rules.check(load_metrics(CONFIG), universe)

    assert set(rules.companies) == {c.ticker for c in universe.companies}
    assert tuple(rules.companies)[:6] == tuple(c.ticker for c in SPIKE_A.companies)
    assert {f.key for f in rules.figures} >= {
        "revenue",
        "cost_of_revenue",
        "gross_profit",
        "operating_income",
        "operating_expenses",
        "net_income",
        "eps_diluted",
        "operating_cash_flow",
        "capital_expenditure",
        "free_cash_flow",
        "cash_and_equivalents",
        "total_debt",
        "research_and_development",
    }


def test_no_mapping_is_approved_and_no_value_is_given_before_a_real_filing_was_read() -> None:
    rules = load_rules(CONFIG)
    assert {f.mapping for f in rules.figures} == {"proposed"}
    assert load_expected(CONFIG, rules) == {}


def test_the_fiscal_year_ends_agree_with_the_independent_table() -> None:
    table = load_fiscal_table()
    for ticker, company in load_rules(CONFIG).companies.items():
        window, other = company.fiscal_year_end, table[ticker]
        assert ((window.from_, window.to), window.week_based) == (
            other.window,
            other.week_based,
        ), ticker


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"concept": "revenue", "metric": "operating_margin"}, "a concept or a metric"),
        ({"metric": "free_cash_flow"}, "needs its expected inputs"),
        ({"metric": "free_cash_flow", "plus": ["nothing"]}, "no such reported figure"),
    ],
)
def test_a_rule_that_cannot_be_checked_is_refused(change: Mapping[str, Any], message: str) -> None:
    base = {"key": "x", "name": "X", "mapping": "proposed", "sign": "s", "limits": "l"}
    with pytest.raises(ValidationError, match=message):
        ValidationRules.model_validate({"figures": [{**base, **change}], "companies": {}})


def test_a_year_end_window_can_cross_the_new_year() -> None:
    window = FiscalYearEnd.model_validate({"from": "1228", "to": "0103", "week_based": True})
    assert window.includes(date(2026, 1, 3))
    assert window.includes(date(2025, 12, 28))
    assert not window.includes(date(2026, 1, 4))


# --- Expected values ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("printed", "scale", "value", "decimals"),
    [
        ("1,234", 1_000_000, "1234000000", -6),
        ("$1,234.5", 1_000_000, "1234500000", -5),
        ("(1,234)", 1_000, "-1234000", -3),
        ("-7", 1, "-7", 0),
        ("3.45", 1, "3.45", 2),
    ],
)
def test_a_printed_number_carries_its_scale_sign_and_precision(
    printed: str, scale: int, value: str, decimals: int
) -> None:
    reported = expected(printed, scale=scale).reported
    assert (reported.value, reported.decimals) == (Decimal(value), decimals)


def test_an_outflow_is_printed_negative_and_tagged_positive() -> None:
    assert expected("(500)", outflow=True).reported.value == 500_000_000


@pytest.mark.parametrize("printed", ["about 5", "1.2.3", "", "5e6", "12 million"])
def test_only_plain_printed_numbers_are_accepted(printed: str) -> None:
    with pytest.raises(ValidationError):
        expected(printed)


# --- Evidence -------------------------------------------------------------------------------

STATEMENT = b"""<html><body><p>Total revenue rose to 9,999</p><table>
<tr><th></th><th>2026</th><th>2025</th></tr>
<tr><td>Total&nbsp;revenue</td><td>$</td><td>1,234</td><td></td><td>1,100</td></tr>
<tr><td>Net loss</td><td>$</td><td>(56</td><td>)</td></tr>
<tr><td>Other</td><td>11,234</td></tr>
</table></body></html>"""


def page(root: Path, data: bytes = STATEMENT) -> Page:
    (root / "statement.htm").write_bytes(data)
    digest = hashlib.sha256(STATEMENT).hexdigest()
    return Page(root, Source(file="statement.htm", sha256=digest))


def test_a_value_counts_only_beside_its_own_label(tmp_path: Path) -> None:
    statement = page(tmp_path)
    assert statement.prints("Total revenue", "1,234")
    assert statement.prints("total  revenue", "$1,100")
    assert statement.prints("Net loss", "(56)")
    assert not statement.prints("Other", "1,234")  # part of a longer number
    assert not statement.prints("Net loss", "1,234")  # another row's value
    assert not statement.prints("Total revenue", "9,999")  # prose is no statement


def test_a_missing_or_altered_page_is_no_evidence(tmp_path: Path) -> None:
    with pytest.raises(EvidenceError, match="does not match"):
        page(tmp_path, STATEMENT.replace(b"1,234", b"1,235"))
    with pytest.raises(EvidenceError, match="not at hand"):
        Page(tmp_path, Source(file="other.htm", sha256="0" * 64))


@pytest.mark.parametrize("name", ["../out.htm", "/etc/x.htm", "a/../../b.htm", "facts.xml"])
def test_evidence_is_a_page_inside_its_directory(name: str) -> None:
    with pytest.raises(ValidationError):
        Source(file=name, sha256="0" * 64)


# --- One value against the facts of its filing ----------------------------------------------

TAG = "us-gaap:Revenues"


def fact(value: str | None = "1234000000", **changes: Any) -> dict[str, Any]:
    number = None if value is None else Decimal(value)
    half = Decimal(500_000)
    return {
        "claim_kind": "fact" if number is not None else "rejection",
        "value": number,
        "value_low": None if number is None else number - half,
        "value_high": None if number is None else number + half,
        "unit": "iso4217:USD",
        "dimension_set_id": 0,
        "rejection_reason": None if number is not None else "conflicting values",
        "tag": TAG,
        "start_date": Q1[0],
        "end_date": Q1[1],
        **changes,
    }


@pytest.mark.parametrize(
    ("facts", "outcome"),
    [
        ([fact()], "matched"),
        ([fact("1234400000")], "matched"),  # printed in millions, tagged more exactly
        ([fact("1235000000")], "value_mismatch"),
        ([fact("-1234000000")], "sign_mismatch"),
        ([fact("1234000")], "scale_mismatch"),
        ([fact(unit="iso4217:EUR")], "unit_mismatch"),
        ([fact(None)], "rejected_fact"),
        ([fact(dimension_set_id=3)], "dimension_only"),
        ([fact(start_date=date(2025, 10, 1))], "period_mismatch"),
        ([fact(tag="us-gaap:SalesRevenueNet")], "concept_mismatch"),
        ([fact("5", tag="us-gaap:Assets")], "concept_missing"),
        ([], "concept_missing"),
    ],
)
def test_a_difference_is_named_for_what_it_looks_like(
    facts: list[dict[str, Any]], outcome: str
) -> None:
    assert compare_fact(expected(), [TAG], facts)[0] == outcome


def test_a_value_under_another_tag_is_a_lead_and_not_an_answer() -> None:
    outcome, found, detail = compare_fact(expected(), [TAG], [fact(tag="ext-1:OwnRevenue")])
    assert (outcome, found) == ("concept_mismatch", None)
    assert "ext-1:OwnRevenue" in detail
    assert "not applied" in detail


def test_the_first_mapped_tag_that_is_used_decides() -> None:
    facts = [fact("1"), fact(tag="us-gaap:Second")]
    assert compare_fact(expected(), [TAG, "us-gaap:Second"], facts)[0] == "value_mismatch"
    assert compare_fact(expected(), ["us-gaap:None", "us-gaap:Second"], facts)[0] == "matched"


def test_expected_values_for_an_unknown_figure_are_refused(tmp_path: Path) -> None:
    rules = load_rules(CONFIG)
    (tmp_path / "validation").mkdir()
    value = expected(figure="ebitda").model_dump(mode="json")
    document = {
        "ticker": "MSFT",
        "origin": "manual",
        "prepared_by": "a person",
        "prepared_on": "2026-12-22",
        "filings": [
            {
                "accession_no": "0000000000-26-000001",
                "source": {"file": "a.htm", "sha256": "0" * 64},
                "values": [value],
            }
        ],
    }
    (tmp_path / "validation" / "MSFT.yaml").write_text(yaml.safe_dump(document))
    with pytest.raises(ValueError, match="ebitda"):
        load_expected(tmp_path, rules)


# --- Who transcribed, who reviewed ---------------------------------------------------------------

FILING = {
    "accession_no": "0000000000-26-000001",
    "source": {"file": "a.htm", "sha256": "0" * 64},
}
REVIEW = {"reviewed_by": "R. Second", "reviewed_on": date(2026, 12, 23)}


def transcription(filing: Mapping[str, Any] | None = None, **changes: Any) -> ExpectedValues:
    given = {
        "ticker": "MSFT",
        "origin": "manual",
        "prepared_by": "A. First",
        "prepared_on": date(2026, 12, 22),
        "filings": [{**FILING, "values": [expected().model_dump()], **(filing or {})}],
    }
    return ExpectedValues.model_validate({**given, **changes})


@pytest.mark.parametrize("name", ["A. First", "a first", " A.FIRST "])
def test_nobody_reviews_their_own_transcription(name: str) -> None:
    with pytest.raises(ValidationError, match="cannot review their own"):
        transcription({"review": {**REVIEW, "reviewed_by": name}})


@pytest.mark.parametrize("name", ["AF, 2026-12-22", "AF 2", "", " "])
def test_a_name_cannot_hide_a_date_that_would_make_it_look_like_another(name: str) -> None:
    with pytest.raises(ValidationError):
        transcription(prepared_by=name)


def test_a_transcription_says_when_it_was_made_and_a_review_comes_later() -> None:
    with pytest.raises(ValidationError, match="prepared_on"):
        transcription(prepared_on=None)
    with pytest.raises(ValidationError, match="before it was transcribed"):
        transcription({"review": {**REVIEW, "reviewed_on": date(2026, 12, 21)}})
    [filing] = transcription({"review": REVIEW}).attributed
    assert (filing.prepared_by, filing.prepared_on) == ("A. First", date(2026, 12, 22))


def test_a_rejection_needs_a_reviewer_and_a_reason() -> None:
    value = expected(rejected="another column was read").model_dump()
    with pytest.raises(ValidationError, match="only a review"):
        transcription({"values": [value]})
    with pytest.raises(ValidationError):
        expected(rejected=" ")
    [filing] = transcription({"values": [value], "review": REVIEW}).filings
    assert filing.rejection(filing.values[0]) == "another column was read"
    [filing] = transcription({"review": {**REVIEW, "rejected": "wrong report"}}).filings
    assert filing.rejection(filing.values[0]) == "wrong report"


def test_a_tolerance_is_an_amount_with_a_reason() -> None:
    value = expected(tolerance={"plus_minus": "2", "reason": "typeset by hand"})
    assert (value.allowance, expected().allowance) == (2_000_000, None)
    for wrong in ({"plus_minus": "2"}, {"plus_minus": "0", "reason": "x"}, {"reason": "x"}):
        with pytest.raises(ValidationError):
            expected(tolerance=wrong)


def test_one_company_can_have_a_file_per_transcription(tmp_path: Path) -> None:
    (tmp_path / "validation").mkdir()
    for serial, person in ((1, "A. First"), (2, "B. Third")):
        accession = f"0000000000-26-00000{serial}"
        document = transcription({"accession_no": accession}, prepared_by=person)
        path = tmp_path / "validation" / f"MSFT.{accession}.yaml"
        path.write_text(yaml.safe_dump(document.model_dump(mode="json")))
    found = load_expected(tmp_path, load_rules(CONFIG))["MSFT"]
    assert [f.prepared_by for f in found.filings] == ["A. First", "B. Third"]

    path.rename(path.with_name("MSFTX.yaml"))
    with pytest.raises(ValueError, match="MSFTX"):
        load_expected(tmp_path, load_rules(CONFIG))


# --- Two versions of one amount ------------------------------------------------------------------


def amount(value: int, half: int = 500_000, accession: str = "a") -> Amount:
    number = Decimal(value)
    filed = datetime(2026, 5, 1, tzinfo=UTC)
    return Amount(accession, filed, TAG, Q1, "USD", number, number - half, number + half)


def test_a_filing_repeats_another_only_if_rounding_alone_tells_them_apart() -> None:
    million = amount(1_235_000_000)
    assert million.same_as(amount(1_235_000_000))
    assert million.same_as(amount(1_234_567_000, 500))  # the same, printed in thousands
    assert not million.same_as(amount(1_236_000_000))  # one unit away is another amount
    assert not amount(1_234_567_000, 500).same_as(amount(1_234_568_000, 500))
    assert not million.same_as(amount(1_234_100_000, 500))


def product(value: int, spread: int = 1_000_000) -> dict[str, Any]:
    number = Decimal(value)
    return {
        "state": "present",
        "reason": None,
        "value": number,
        "low": number - spread,
        "high": number + spread,
    }


RESTATED = OtherFiling("b gives 101 and a gives 100", False, True)
SUPERSEDED = OtherFiling("a gives 100 and b gives 101", True, True)
REPEATED = ()  # another filing that gives the same amount is not reported at all


@pytest.mark.parametrize(
    ("value", "others", "outcome"),
    [
        (100_000_000, REPEATED, "matched"),
        (101_000_000, REPEATED, "matched"),  # rounding explains it, and nothing else is there
        (101_000_000, [RESTATED], "other_vintage"),  # rounding would explain it: not accepted
        (100_000_000, [RESTATED], "other_vintage"),  # not even if the totals are equal
        (101_000_000, [SUPERSEDED], "other_vintage"),  # the product on the first version
        (150_000_000, [RESTATED], "other_vintage"),
        (150_000_000, [SUPERSEDED], "value_mismatch"),  # the later page is known and disagrees
        (150_000_000, REPEATED, "value_mismatch"),
        (101_000_000, [OtherFiling("rests on c", False, False)], "other_vintage"),
        (100_000_000, [OtherFiling("rests on c", False, False)], "matched"),
    ],
)
def test_a_restated_amount_never_passes_as_the_first_one(
    value: int, others: list[OtherFiling], outcome: str
) -> None:
    spread = Decimal(1_000_000)
    printed = Derived(Decimal(100_000_000), 100_000_000 - spread, 100_000_000 + spread)
    found, _, detail = compare_quarter(printed, product(value), others)
    assert found == outcome
    if found == "other_vintage":
        assert detail == others[0].detail


# --- What the checks add up to ----------------------------------------------------------------


def figure(mapping: str = "approved", **changes: Any) -> Figure:
    base = {"key": "revenue", "name": "R", "concept": "revenue", "sign": "s", "limits": "l"}
    return Figure.model_validate({**base, "mapping": mapping, **changes})


REJECTED: list[Outcome] = ["matched", "rejected_by_reviewer"]


def check(outcome: Outcome) -> Check:
    return Check("revenue", "filing", "a", *Q1, Decimal(1), None, outcome)


@pytest.mark.parametrize(
    ("mapping", "origin", "reviewed", "both_kinds", "outcomes", "status", "state"),
    [
        ("approved", "manual", True, True, ["matched"], "validated", "validated"),
        ("approved", "manual", False, True, ["matched"], "provisional", "unreviewed"),
        ("proposed", "manual", True, True, ["matched"], "provisional", "reconciled"),
        ("approved", "manual", True, False, ["matched"], "provisional", "reconciled"),
        ("approved", "synthetic", False, True, ["matched"], *["reconciled_synthetic"] * 2),
        ("approved", "synthetic", True, True, ["matched"], *["reconciled_synthetic"] * 2),
        ("approved", "manual", True, True, ["matched", "withheld"], "provisional", "unresolved"),
        ("approved", "manual", False, True, ["matched", "withheld"], "provisional", "unreviewed"),
        (
            "approved",
            "manual",
            True,
            True,
            ["matched", "evidence_not_found"],
            "provisional",
            "unresolved",
        ),
        ("approved", "manual", True, True, ["other_vintage"], "provisional", "unresolved"),
        ("approved", "manual", True, True, ["within_tolerance"], "provisional", "unresolved"),
        ("approved", "manual", True, True, REJECTED, "provisional", "rejected"),
        ("approved", "synthetic", True, True, REJECTED, "provisional", "rejected"),
        ("approved", "manual", True, True, REJECTED[1:], "awaiting_evidence", "rejected"),
        ("approved", "manual", True, True, ["matched", "value_mismatch"], *["contradicted"] * 2),
        ("approved", "manual", False, True, ["value_mismatch"], *["contradicted"] * 2),
        ("approved", "synthetic", True, True, ["sign_mismatch"], *["contradicted"] * 2),
        ("approved", "manual", True, True, [], *["awaiting_evidence"] * 2),
    ],
)
def test_validated_needs_approval_two_people_and_full_agreement(
    mapping: str,
    origin: str,
    reviewed: bool,
    both_kinds: bool,
    outcomes: list[Outcome],
    status: Status,
    state: State,
) -> None:
    found = conclude(
        figure(mapping),
        [check(o) for o in outcomes],
        None,
        origin,
        unreviewed=() if reviewed else ("0000000000-26-000001",),
        both_kinds=both_kinds,
    )
    assert (found.status, found.state) == (status, state)
    if state == "unreviewed":
        assert "not reviewed: 0000000000-26-000001" in found.reason
    assert (found.expected_count, found.matched_count) == (len(outcomes), outcomes.count("matched"))


def test_a_figure_that_does_not_apply_is_unsupported() -> None:
    found = conclude(figure(), [], "not used for banks", None, unreviewed=(), both_kinds=True)
    assert (found.status, found.state) == ("unsupported", "not_applicable")


def test_a_calculated_figure_is_no_better_than_its_inputs() -> None:
    total = figure(key="total", concept=None, metric="total_debt", plus=["a", "b"])

    def found(status: Status) -> dict[str, Conclusion]:
        statuses: dict[str, Status] = {"total": "validated", "a": "validated", "b": status}
        return {
            k: Conclusion(
                k,
                s,
                "all 4 agree",
                "manual",
                4,
                4,
                "validated" if s == "validated" else "unreviewed",
            )
            for k, s in statuses.items()
        }

    assert no_better_than_inputs(total, found("validated")).status == "validated"
    weak = no_better_than_inputs(total, found("provisional"))
    assert (weak.status, weak.reason) == ("provisional", "all 4 agree; but b is provisional")
    assert weak.state == "unresolved"
