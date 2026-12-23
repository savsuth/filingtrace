"""Spike A planning: the approved scope, the filing window, and what is never guessed."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from tests.conftest import REPO_DIR
from tests.fiscal_expectations import load_expected
from tests.spike_a_helpers import CORPUS, SMALL, SMALL_REQUESTS
from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF, synthetic_corpus
from weekly_intel.spike_a.plan import (
    Filing,
    ResponseInvalidError,
    choose_instance,
    filing_requests,
    parse_index,
    parse_submissions,
    parse_submissions_page,
    select_window,
)
from weekly_intel.spike_a.scope import (
    SPIKE_A,
    Scope,
    ScopeError,
    SpikeCompany,
    archive_url,
    check_scope,
    check_universe,
    submissions_page_url,
    submissions_url,
)
from weekly_intel.spike_a.walk import DryRun
from weekly_intel.universe import load_universe

pytestmark = pytest.mark.usefixtures("no_network")

NVDA = SPIKE_A.company("NVDA")
AMZN = SPIKE_A.company("AMZN")


# Scope ------------------------------------------------------------------------------------


def test_the_scope_is_the_approved_one() -> None:
    assert [(c.ticker, c.cik) for c in SPIKE_A.companies] == [
        ("NVDA", "0001045810"),
        ("MSFT", "0000789019"),
        ("AMZN", "0001018724"),
        ("ORCL", "0001341439"),
        ("CAT", "0000018230"),
        ("JPM", "0000019617"),
    ]
    assert SPIKE_A.quarters == 16
    assert SPIKE_A.max_requests == 600
    assert SPIKE_A.max_file_bytes == 200_000_000
    assert SPIKE_A.min_free_bytes == 20 * 1024**3
    check_scope(SPIKE_A)
    check_universe(SPIKE_A, load_universe(REPO_DIR / "config"))


def test_the_expected_calendars_match_the_plan_fixture() -> None:
    expected = load_expected()
    for company in SPIKE_A.companies:
        assert company.year_end_window == expected[company.ticker].window
        assert company.week_based == expected[company.ticker].week_based


@pytest.mark.parametrize(
    "wider",
    [
        replace(SPIKE_A, max_requests=601),
        replace(SPIKE_A, max_file_bytes=200_000_001),
        replace(SPIKE_A, min_free_bytes=20 * 1024**3 - 1),
        replace(SPIKE_A, quarters=17),
        replace(SPIKE_A, quarters=0),
        replace(SPIKE_A, companies=()),
        replace(SPIKE_A, companies=(NVDA, NVDA)),
        replace(SPIKE_A, companies=(SpikeCompany("AAPL", "0000320193", ("0922", "0930"), True),)),
        replace(SPIKE_A, companies=(replace(NVDA, cik="0000320193"),)),
    ],
)
def test_a_scope_can_never_be_wider_than_approved(wider: Scope) -> None:
    with pytest.raises(ScopeError):
        check_scope(wider)


def test_a_company_that_the_universe_does_not_have_is_refused() -> None:
    universe = load_universe(REPO_DIR / "config")
    renamed = universe.model_copy(
        update={
            "companies": tuple(
                c.model_copy(update={"cik": "0000000001"}) if c.ticker == "NVDA" else c
                for c in universe.companies
            )
        }
    )
    with pytest.raises(ScopeError, match="NVDA"):
        check_universe(SPIKE_A, renamed)


@pytest.mark.parametrize(
    "name", ["../../x.xml", "a/b.xml", "", ".hidden", "x.xml?y=1", "x y.xml", "%2e%2e", "x.xml\n"]
)
def test_only_plain_file_names_become_urls(name: str) -> None:
    with pytest.raises(ScopeError):
        archive_url(NVDA.cik, "0009999001-26-000001", name)


@pytest.mark.parametrize("accession", ["1", "0009999001-26-000001/..", "0009999001-26-00000a"])
def test_only_accession_numbers_become_directories(accession: str) -> None:
    with pytest.raises(ScopeError):
        archive_url(NVDA.cik, accession, "index.json")


def test_a_submissions_page_of_another_company_is_refused() -> None:
    with pytest.raises(ScopeError):
        submissions_page_url(NVDA.cik, f"CIK{AMZN.cik}-submissions-001.json")


# The window -------------------------------------------------------------------------------


def filing(serial: int, form: str, filed: date, report: date) -> Filing:
    from datetime import UTC, datetime, time

    accepted = datetime.combine(filed, time(21), tzinfo=UTC)
    return Filing(f"0009999001-26-{serial:06d}", form, filed, report, accepted, "x.htm")


QUARTERS = [
    filing(1, "10-K", date(2025, 2, 20), date(2024, 12, 31)),
    filing(2, "10-Q", date(2025, 4, 30), date(2025, 3, 31)),
    filing(3, "10-Q", date(2025, 7, 30), date(2025, 6, 30)),
]
TWO = replace(SPIKE_A, quarters=2)
AS_OF = date(2025, 12, 1)


def test_the_window_is_the_last_quarters_and_later_amendments() -> None:
    early = filing(8, "10-K/A", date(2025, 3, 1), date(2024, 12, 31))
    late = filing(9, "10-K/A", date(2025, 5, 15), date(2024, 12, 31))  # of an older period
    window = select_window([*QUARTERS, early, late], NVDA, TWO, AS_OF)
    assert [f.accession[-1] for f in window.filings] == ["2", "9", "3"]
    assert window.quarters_found == 2
    assert window.gaps == ()


def test_a_filing_made_on_or_after_the_spike_date_is_out() -> None:
    window = select_window(QUARTERS, NVDA, TWO, date(2025, 7, 30))
    assert [f.accession[-1] for f in window.filings] == ["1", "2"]


def test_a_missing_quarter_is_a_gap_and_nothing_replaces_it() -> None:
    three = replace(SPIKE_A, quarters=3)
    window = select_window([QUARTERS[0], QUARTERS[2]], NVDA, three, AS_OF)
    assert [f.accession[-1] for f in window.filings] == ["1", "3"]
    assert [g.code for g in window.gaps] == ["quarters_missing", "quarter_gap"]


def test_no_filing_at_all_is_an_empty_window_with_a_gap() -> None:
    window = select_window([], NVDA, TWO, AS_OF)
    assert (window.filings, [g.code for g in window.gaps]) == ((), ["quarters_missing"])


# Parsing ----------------------------------------------------------------------------------


def submissions(**changes: Any) -> bytes:
    document = json.loads(CORPUS[submissions_url(NVDA.cik)])
    document.update(changes)
    return json.dumps(document).encode()


def test_submissions_of_another_company_are_refused() -> None:
    with pytest.raises(ResponseInvalidError, match="wrong_company"):
        parse_submissions(submissions(cik=AMZN.cik), NVDA)
    assert parse_submissions(submissions(cik=int(NVDA.cik)), NVDA).filings  # a number is fine


def test_malformed_submissions_are_refused() -> None:
    recent = json.loads(submissions())["filings"]["recent"]
    short = {**recent, "form": recent["form"][:-1]}
    bad_date = {**recent, "reportDate": ["soon", *recent["reportDate"][1:]]}
    bad_accession = {**recent, "accessionNumber": ["../x", *recent["accessionNumber"][1:]]}
    bad_page: dict[str, Any] = {
        "recent": recent,
        "files": [{"name": "../evil.json", "filingTo": "2020-01-01"}],
    }
    cases: list[dict[str, Any]] = [
        {"recent": short, "files": []},
        {"recent": bad_date, "files": []},
        {"recent": bad_accession, "files": []},
        bad_page,
        {},
    ]
    for filings in cases:
        with pytest.raises(ResponseInvalidError):
            parse_submissions(submissions(filings=filings), NVDA)
    for data in (b"<html>", b"", b"[]", b"\xff"):
        with pytest.raises(ResponseInvalidError):
            parse_submissions(data, NVDA)
        with pytest.raises(ResponseInvalidError):
            parse_submissions_page(data)


def test_a_listing_of_another_filing_is_refused() -> None:
    accession = "0009999001-26-000018"
    data = CORPUS[archive_url(NVDA.cik, accession, "index.json")]
    assert "index.json" not in parse_index(data, NVDA, accession)
    with pytest.raises(ResponseInvalidError, match="wrong_filing"):
        parse_index(data, NVDA, "0009999001-26-000017")
    with pytest.raises(ResponseInvalidError, match="wrong_filing"):
        parse_index(data, AMZN, accession)


@pytest.mark.parametrize(
    ("names", "chosen", "candidates"),
    [
        (["a.htm", "a_htm.xml", "a_cal.xml", "FilingSummary.xml", "R2.xml"], "a_htm.xml", 1),
        (["a.xml", "a_cal.xml", "a_def.xml", "FilingSummary.xml", "R2.xml"], "a.xml", 1),
        (["a_htm.xml", "b_htm.xml"], None, 2),
        (["a.xml", "b.xml"], None, 2),
        (["a_cal.xml", "FilingSummary.xml"], None, 0),
    ],
)
def test_the_instance_is_chosen_only_when_there_is_one(
    names: list[str], chosen: str | None, candidates: int
) -> None:
    choice = choose_instance(names)
    assert (choice.chosen, len(choice.candidates)) == (chosen, candidates)


def test_files_that_are_not_listed_are_gaps_not_requests() -> None:
    requests, gaps = filing_requests(
        NVDA, "0009999001-26-000001", ["a_htm.xml", "b_htm.xml", "../x.xsd"], linkbases=True
    )
    assert requests == ()
    assert [g.code for g in gaps] == [
        "instance_ambiguous",
        "unusable_file_name",
        *["linkbase_not_listed"] * 4,
        "filing_summary_not_listed",
    ]


# The whole plan ---------------------------------------------------------------------------


def test_the_plan_is_deterministic_and_within_the_limit() -> None:
    first = DryRun(SPIKE_A, CORPUS_AS_OF, CORPUS)
    second = DryRun(SPIKE_A, CORPUS_AS_OF, dict(reversed(synthetic_corpus().items())))
    assert first.requests == second.requests
    assert first.gaps == second.gaps == []
    urls = [r.url for r in first.requests]
    assert len(urls) == len(set(urls)) == 364 < SPIKE_A.max_requests
    assert len({r.id for r in first.requests}) == 364
    ciks = {str(int(c.cik)) for c in SPIKE_A.companies}
    assert all(
        u.startswith("https://data.sec.gov/") or u.split("/data/")[1].split("/")[0] in ciks
        for u in urls
    )


def test_the_small_scope_used_by_the_runner_tests() -> None:
    plan = DryRun(SMALL, CORPUS_AS_OF, CORPUS)
    assert len(plan.requests) == SMALL_REQUESTS


def test_only_a_company_whose_window_reaches_back_gets_an_older_page() -> None:
    plan = DryRun(SPIKE_A, CORPUS_AS_OF, CORPUS)
    assert [r.ticker for r in plan.requests if r.kind == "submissions_page"] == ["JPM"]
