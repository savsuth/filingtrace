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
from weekly_intel.spike_a.budget import STAGE_2, budget, expected
from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF, synthetic_corpus
from weekly_intel.spike_a.plan import (
    Filing,
    ResponseInvalidError,
    choose_instance,
    dependency_requests,
    filing_requests,
    may_be_needed,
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
    assert len(urls) == len(set(urls)) == 451 < SPIKE_A.max_requests
    assert len({r.id for r in first.requests}) == 451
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


# What the facts of a filing depend on -------------------------------------------------------

ACCESSION = "0009999001-26-000001"


def schema_with(*references: str) -> bytes:
    """A schema with ``linkbaseRef`` elements, each given as its attributes."""
    refs = "".join(f'<link:linkbaseRef xlink:type="simple" {r}/>' for r in references)
    return (
        '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema" '
        'xmlns:link="http://www.xbrl.org/2003/linkbase" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" targetNamespace="http://x.example">'
        f"<xs:annotation><xs:appinfo>{refs}</xs:appinfo></xs:annotation></xs:schema>"
    ).encode()


def reference(href: str, kind: str | None = None) -> str:
    role = f' xlink:role="http://www.xbrl.org/2003/role/{kind}LinkbaseRef"' if kind else ""
    return f'xlink:href="{href}"{role}'


def test_every_filing_gets_its_definitions_and_only_the_latest_get_the_rest() -> None:
    plan = DryRun(SPIKE_A, CORPUS_AS_OF, CORPUS)
    kinds: dict[str, list[str]] = {
        f.accession: [] for w in plan.windows.values() for f in w.filings
    }
    assert len(kinds) == 97
    for request in plan.requests:
        if request.kind == "linkbase":
            kinds[str(request.accession)].append(str(request.filename)[-7:-4])
    everything = ["cal", "def", "lab", "pre"]
    counted = {tuple(sorted(k)): 0 for k in kinds.values()}
    for found in kinds.values():
        counted[tuple(sorted(found))] += 1
    assert counted == {
        ("def",): 83,
        tuple(everything): 13,  # two per company, and one whose schema gives no roles
        (): 1,  # its definitions are inside its schema
    }


def test_the_names_and_the_schema_together_say_what_is_needed() -> None:
    names = ["a_htm.xml", "a.xsd", "a_def.xml", "a_lab.xml", "a_cal.xml", "odd.xml", "a_pre.xml"]
    requests, gaps = filing_requests(NVDA, ACCESSION, names, linkbases=False)
    assert [(r.kind, r.filename) for r in requests] == [
        ("instance", "a_htm.xml"),
        ("schema", "a.xsd"),
        ("linkbase", "a_def.xml"),
    ]
    assert gaps == ()
    planned = frozenset(str(r.filename) for r in requests)
    schema = schema_with(
        reference("a_def.xml", "definition"),
        reference("odd.xml", "definition"),  # named against the convention
        reference("a_cal.xml"),  # may hold anything
        reference("a_lab.xml", "label"),
        reference("a_pre.xml", "presentation"),
        reference("https://standard.example/s_def.xml", "definition"),  # supplied by a person
        reference("gone.xml", "definition"),
    )
    more, gaps = dependency_requests(NVDA, ACCESSION, names, {"a.xsd": schema}, planned)
    assert [r.filename for r in more] == ["a_cal.xml", "odd.xml"]
    assert all(r.url.startswith("https://www.sec.gov/Archives/edgar/data/1045810/") for r in more)
    assert [g.code for g in gaps] == ["needed_linkbase_not_listed"]
    assert "gone.xml" in gaps[0].detail


def test_a_schema_that_refers_to_nothing_needs_nothing_more() -> None:
    names = ["a_htm.xml", "a.xsd"]
    found = dependency_requests(NVDA, ACCESSION, names, {"a.xsd": schema_with()}, frozenset(names))
    assert found == ((), ())


@pytest.mark.parametrize(
    ("href", "requested", "gap"),
    [
        ("odd.xml", ["odd.xml"], None),
        ("./odd.xml", ["odd.xml"], None),
        ("  odd.xml#x  ", ["odd.xml"], None),
        ("UPPER_DEF.XML", ["UPPER_DEF.XML"], None),
        ("a_def.xml", [], None),  # its name was enough
        ("R1.htm", [], "needed_linkbase_not_xml"),
        ("odd%2Exml", [], "needed_linkbase_not_listed"),  # names are compared as written
        ("sub/odd.xml", [], "needed_linkbase_not_listed"),
        ("../odd.xml", [], "linkbase_reference_invalid"),
        ("/odd.xml", [], "linkbase_reference_invalid"),
        ("a\\odd.xml", [], "linkbase_reference_invalid"),
        (archive_url(NVDA.cik, ACCESSION, "odd.xml"), [], "needed_linkbase_by_url"),
        ("https://standard.example/s_def.xml", [], None),  # supplied by a person
    ],
)
def test_no_needed_linkbase_is_left_out_silently(
    href: str, requested: list[str], gap: str | None
) -> None:
    """Whatever a reference looks like: it is requested, supplied by a person, or a gap."""
    names = ["a_htm.xml", "a.xsd", "a_def.xml", "odd.xml", "UPPER_DEF.XML", "R1.htm"]
    schemas = {"a.xsd": schema_with(reference(href), reference(href, "definition"))}  # twice
    planned = frozenset({"a_htm.xml", "a.xsd", "a_def.xml"})
    more, gaps = dependency_requests(NVDA, ACCESSION, names, schemas, planned)
    assert [r.filename for r in more] == requested
    assert {g.code for g in gaps} == ({gap} if gap else set())
    assert set(requested) <= set(may_be_needed(names, planned)) == {"odd.xml", "UPPER_DEF.XML"}


def test_a_reference_without_an_href_is_a_gap() -> None:
    schemas = {"a.xsd": schema_with("")}
    _, gaps = dependency_requests(NVDA, ACCESSION, ["a.xsd"], schemas, frozenset())
    assert [g.code for g in gaps] == ["linkbase_reference_invalid"]


# The budget ---------------------------------------------------------------------------------


def test_the_estimate_is_the_plan_of_ordinary_filings() -> None:
    """The mock has two filings that are not: one needs no linkbase, one needs three more."""
    real, estimate = budget(DryRun(SPIKE_A, CORPUS_AS_OF, CORPUS).requests), expected(97, pages=1)
    assert real.planned == estimate.planned - 1 + 3 == 451
    assert {k: v for k, v in real.requests.items() if k != "R6"} == {
        k: v for k, v in estimate.requests.items() if k != "R6"
    }
    assert real.spare == 600 - 451 - STAGE_2


def test_the_budget_says_when_a_plan_does_not_fit() -> None:
    assert expected(131, pages=6).spare >= 0 > expected(132, pages=6).spare


def test_the_estimate_shows_what_unstated_linkbases_would_cost() -> None:
    assert expected(96, pages=0, unstated=True).planned == expected(96, pages=0).planned + 3 * 84
    assert expected(96, pages=0, unstated=True).spare < 0 < expected(96, pages=0).spare
