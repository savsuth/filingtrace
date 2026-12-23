"""The two stages of Spike A: O18 waits for a real filing, and stage 1 never changes.

All filings are synthetic. NVIDIA's invented fiscal 2027 ends on 2027-01-31 with a 14-week
quarter, and its annual report appears on 2027-03-22.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.spike_a_helpers import events, host, run_dir, sec, stored
from weekly_intel.document_store import DocumentStore
from weekly_intel.spike_a import runner
from weekly_intel.spike_a.journal import Journal, ManifestError
from weekly_intel.spike_a.mock_sec import (
    CORPUS_AS_OF,
    STAGE_2_AS_OF,
    MockSec,
    answer,
    synthetic_corpus,
)
from weekly_intel.spike_a.runner import (
    RunRefusedError,
    RunView,
    inspect_run,
    report_run,
    resume_run,
    start_run,
    start_supplement,
)
from weekly_intel.spike_a.scope import O18_TARGET, SPIKE_A, Scope, submissions_url

pytestmark = pytest.mark.usefixtures("no_network")

NVDA = SPIKE_A.company("NVDA")
NVIDIA = replace(SPIKE_A, companies=(NVDA,))  # enough of stage 1 for most of these tests
LIST = submissions_url(NVDA.cik)
LATER = synthetic_corpus(as_of=STAGE_2_AS_OF)
ANNUAL = "0009999001-26-000019"
ANNUAL_URL = next(u for u in LATER if u.endswith("nvda-20270131_htm.xml"))
Documents = dict[str, bytes]


def on(day: date) -> Any:
    """The host on ``day``."""
    return host(start=datetime.combine(day, time(), tzinfo=UTC))


def first(root: Path, scope: Scope = NVIDIA, **kwargs: Any) -> RunView:
    view = start_run(root, sec(), scope=scope, run_id="one", host=host(), **kwargs)
    assert view.state == "completed"
    return view


def second(
    root: Path,
    offline: MockSec | None = None,
    *,
    as_of: date = STAGE_2_AS_OF,
    run_id: str = "two",
    parent: str = "one",
) -> RunView:
    offline = offline or sec(documents=synthetic_corpus(as_of=as_of))
    day = as_of + timedelta(days=1)
    return start_supplement(root, parent, offline, as_of=as_of, run_id=run_id, host=on(day))


def output(view: RunView, name: str) -> Any:
    latest = sorted(view.run_dir.glob("outputs-*"))[-1]
    text = (latest / name).read_text()
    return [json.loads(x) for x in text.splitlines()] if name[-1] == "l" else json.loads(text)


def o18(view: RunView) -> dict[str, Any]:
    [row] = [r for r in output(view, "observations.jsonl") if r["id"] == "O18"]
    return row


def completion(view: RunView) -> dict[str, str]:
    rows = output(view, "summary.json")["observations"]
    return {oid: row["completion"] for oid, row in rows.items()}


def snapshot(directory: Path) -> dict[str, bytes]:
    files = (p for p in directory.rglob("*") if p.is_file())
    return {str(p.relative_to(directory)): p.read_bytes() for p in files}


def edited(url: str, *changes: tuple[str, str]) -> Documents:
    """Stage 2's documents with one of them changed."""
    text = LATER[url].decode()
    for old, new in changes:
        assert old in text, old
        text = text.replace(old, new)
    return {**LATER, url: text.encode()}


def relist(change: Callable[[dict[str, list[str]], int], None], accession: str) -> Documents:
    """Stage 2's documents with one row of NVIDIA's filing list changed."""
    document = json.loads(LATER[LIST])
    recent = document["filings"]["recent"]
    change(recent, recent["accessionNumber"].index(accession))
    return {**LATER, LIST: json.dumps(document).encode()}


def set_column(name: str, value: str) -> Callable[[dict[str, list[str]], int], None]:
    def change(recent: dict[str, list[str]], row: int) -> None:
        recent[name][row] = value

    return change


# Stage 1 ----------------------------------------------------------------------------------


def test_stage_1_completes_but_o18_stays_pending(tmp_path: Path) -> None:
    view = first(tmp_path, SPIKE_A)
    assert completion(view) == {
        **{f"O{n}": "complete" for n in (*range(1, 12), 14, 15, 16, 17)},
        "O12": "partial",  # NVIDIA's oldest year lacks its 10-Qs, which precede the window
        "O13": "unresolved",
        "O18": "pending",
    }
    row = o18(view)
    assert row["status"] == "pending"
    assert row["observed"] == {"annual_report": None, "reported_98_day_periods": []}
    assert row["calculated"]["fourteen_week_quarters_by_year"] == {
        "2024": [],
        "2025": [],
        "2026": [],
    }
    assert "is not among the filings of this evidence" in row["unresolved"][0]


def test_stage_1_keeps_its_companies_and_window(tmp_path: Path) -> None:
    view = first(tmp_path, SPIKE_A)
    assert [c.ticker for c in view.scope.companies] == [
        "NVDA",
        "MSFT",
        "AMZN",
        "ORCL",
        "CAT",
        "JPM",
    ]
    assert view.scope.quarters == 16
    assert view.record.header["as_of"] == str(CORPUS_AS_OF)
    dates = output(view, "summary.json")["timeline"]
    assert dates["research_window_cutoff"] == "2026-12-01"
    assert dates["latest_NVDA_filing_in_stage_1"]["report_date"] == "2026-10-25"
    assert dates["fiscal_year_end_expected"]["basis"] == "an expectation, not evidence"
    assert dates["fiscal_year_end_listed_by_edgar"] is None
    assert dates["fiscal_year_end_in_the_filing"] is None
    assert dates["stage_2_started"] is None


def test_a_14_week_quarter_in_a_10q_is_recorded_but_does_not_answer(tmp_path: Path) -> None:
    offline = sec(documents=synthetic_corpus(long_quarter=1))
    view = start_run(tmp_path, offline, scope=NVIDIA, run_id="one", host=host())
    row = o18(view)
    assert row["observed"]["reported_98_day_periods"] == ["2026-01-26..2026-05-03"]
    assert row["status"] == "pending"


def test_the_expected_year_end_passing_changes_nothing(tmp_path: Path) -> None:
    day = date(2027, 3, 22)  # after 31 January, on the day of the filing: not yet before it
    offline = sec(documents=synthetic_corpus(as_of=day))
    view = start_run(tmp_path, offline, scope=NVIDIA, as_of=day, run_id="one", host=on(day))
    assert o18(view)["status"] == "pending"


def test_a_failed_download_is_not_mistaken_for_pending_or_complete(tmp_path: Path) -> None:
    documents = {u: b for u, b in synthetic_corpus().items() if "nvda" not in u.split("/")[-1]}
    view = start_run(tmp_path, sec(documents=documents), scope=NVIDIA, run_id="one", host=host())
    assert view.state == "completed"  # every request was answered, some with a 404
    found = completion(view)
    assert found["O2"] == "unresolved"
    assert found["O18"] == "unresolved"
    assert found["O1"] == "complete"


def test_an_unfinished_run_has_no_complete_evidence(tmp_path: Path) -> None:
    offline = sec({"nvda-20261025_htm.xml": [answer(500) for _ in range(5)]})
    view = start_run(tmp_path, offline, scope=NVIDIA, run_id="one", host=host())
    assert view.state == "failed"
    assert set(completion(view).values()) == {"partial", "pending", "unresolved"}


# Stage 2 ----------------------------------------------------------------------------------


def test_stage_2_is_linked_and_asks_only_for_what_o18_needs(tmp_path: Path) -> None:
    one = first(tmp_path, SPIKE_A)
    offline = sec(documents=LATER)
    two = second(tmp_path, offline)
    assert two.state == "completed"
    assert [u.rsplit("/", 1)[1] for u in offline.seen] == [
        "CIK0001045810.json",
        "index.json",
        "nvda-20270131_htm.xml",
    ]
    earlier = {r.url for r in one.record.planned.values() if r.accession}
    assert not earlier & set(offline.seen)  # nothing of stage 1 is downloaded again
    header = two.record.header
    end = [e for e in events(one.run_dir) if e["event"] == "state"][-1]
    assert header["role"] == "supplemental"
    assert header["parent"] == {
        "run_id": "one",
        "completed_by_event": end["seq"],
        "event_hash": end["hash"],
        "as_of": "2026-12-01",
        "runner_version": one.record.header["runner_version"],
    }
    assert header["target"]["fiscal_year"] == 2027
    assert [c.ticker for c in two.scope.companies] == ["NVDA"]
    assert two.scope.max_requests == 600
    assert len(two.record.stage_1_documents) == 17  # the filing list and 16 instances


def test_stage_2_answers_o18_from_the_filing(tmp_path: Path) -> None:
    first(tmp_path)
    two = second(tmp_path)
    row = o18(two)
    assert row["status"] == "collected"
    assert row["observed"]["annual_report"] == ANNUAL
    assert row["calculated"]["fourteen_week_quarters_by_year"]["2027"] == ["Q4"]
    assert row["decisions"] == {}


def test_nothing_of_stage_1_is_changed(tmp_path: Path) -> None:
    one = first(tmp_path)
    before = snapshot(one.run_dir)
    kept = {p: p.read_bytes() for p in stored(tmp_path)}
    second(tmp_path)
    assert snapshot(one.run_dir) == before
    assert {p: p.read_bytes() for p in kept} == kept
    assert inspect_run(one.run_dir).state == "completed"


def test_a_later_report_of_stage_1_shows_what_was_known_then(tmp_path: Path) -> None:
    one = first(tmp_path)
    original = snapshot(one.run_dir / "outputs-001")
    second(tmp_path)
    again = report_run(one.run_dir, host=on(date(2027, 6, 1)))
    assert again.name == "outputs-002"
    assert snapshot(again) == original
    assert ANNUAL not in "".join(p.read_text() for p in again.iterdir())


def test_the_combined_assessment_changes_only_o18(tmp_path: Path) -> None:
    first(tmp_path, SPIKE_A)
    combined = output(second(tmp_path), "combined.json")
    rows = combined["observations"]
    assert [oid for oid, row in rows.items() if row["changed"]] == ["O18"]
    assert rows["O18"]["stage_1"]["completion"] == "pending"
    assert rows["O18"]["combined"]["completion"] == "complete"
    assert {o for o, r in rows.items() if r["stage_2_contributed"]} == {"O1", "O12", "O18"}
    assert rows["O1"]["combined"]["answered"] == rows["O1"]["stage_1"]["answered"] + 1
    assert {s for r in rows.values() for s in r["decisions"].values()} == {"unresolved"}
    assert combined["stage_1"]["observations_reproduced"] is True
    assert combined["corrections"] == combined["filings_listed_differently"] == []
    assert combined["requests"]["stage_1"] == 451
    assert combined["requests"]["stage_2"] == 3
    assert "for each run" in combined["requests"]["note"]


def test_every_date_is_kept_apart(tmp_path: Path) -> None:
    first(tmp_path)
    dates = output(second(tmp_path), "combined.json")["timeline"]
    assert dates["research_window_cutoff"] == "2026-12-01"
    assert dates["stage_1_started"].startswith("2026-12-21")
    assert dates["latest_filing_in_stage_1"]["filed"] == "2026-11-24"
    assert dates["fiscal_year_end_expected"]["date"] == str(O18_TARGET.expected_year_end)
    assert dates["fiscal_year_end_listed_by_edgar"] == "2027-01-31"
    assert dates["fiscal_year_end_in_the_filing"] == "2027-01-31"
    assert dates["annual_report_accession"] == ANNUAL
    assert dates["annual_report_filed"] == "2027-03-22"
    assert dates["annual_report_accepted"] == "2027-03-22T21:05:00+00:00"
    assert dates["stage_2_started"].startswith("2027-04-02")
    assert dates["combined_evidence_cutoff"] == "2027-04-01"


def test_both_stages_are_deterministic(tmp_path: Path) -> None:
    for name in ("a", "b"):
        first(tmp_path / name)
        second(tmp_path / name)
    for run in ("one", "two"):
        a, b = (snapshot(run_dir(tmp_path / n, run)) for n in ("a", "b"))
        assert a == b


# The trigger ------------------------------------------------------------------------------


def test_without_the_filing_o18_stays_pending_at_the_cost_of_one_request(tmp_path: Path) -> None:
    first(tmp_path)
    day = date(2027, 2, 10)  # after the expected year end, before the filing
    offline = sec(documents=synthetic_corpus(as_of=day))
    early = second(tmp_path, offline, as_of=day, run_id="early")
    assert (early.state, len(offline.seen)) == ("completed", 1)
    assert [g.code for g in early.record.gaps] == ["target_not_filed"]
    assert o18(early)["status"] == "pending"
    combined = output(early, "combined.json")
    assert not any(row["changed"] for row in combined["observations"].values())
    assert combined["timeline"]["annual_report_filed"] is None
    assert o18(second(tmp_path))["status"] == "collected"  # a later attempt is a new run


def test_a_filing_made_on_or_after_the_cutoff_is_not_used(tmp_path: Path) -> None:
    """Even if the list already shows it: the run's evidence ends at its cutoff."""
    first(tmp_path)
    offline = sec(documents=LATER)
    view = second(tmp_path, offline, as_of=date(2027, 3, 22))
    assert [g.code for g in view.record.gaps] == ["target_not_filed"]
    assert offline.seen == [LIST]
    assert o18(view)["status"] == "pending"


def test_only_an_original_10k_is_the_awaited_filing(tmp_path: Path) -> None:
    first(tmp_path)
    amended = relist(set_column("form", "10-K/A"), ANNUAL)
    view = second(tmp_path, sec(documents=amended))
    assert [g.code for g in view.record.gaps] == ["target_not_filed"]


def test_an_amendment_alone_does_not_answer_o18_in_a_primary_run_either(tmp_path: Path) -> None:
    amended = sec(documents=relist(set_column("form", "10-K/A"), ANNUAL))
    view = start_run(
        tmp_path, amended, scope=NVIDIA, as_of=STAGE_2_AS_OF, run_id="late", host=on(STAGE_2_AS_OF)
    )
    assert any(r.accession == ANNUAL for r in view.record.planned.values())  # it was collected
    assert o18(view)["status"] == "pending"


@pytest.mark.parametrize("period", ["2026-12-31", "2027-02-28", "2028-01-30", "2026-01-25"])
def test_a_10k_for_an_unexpected_period_is_not_collected(tmp_path: Path, period: str) -> None:
    first(tmp_path)
    offline = sec(documents=relist(set_column("reportDate", period), ANNUAL))
    view = second(tmp_path, offline)
    [gap] = view.record.gaps
    assert gap.code == "target_period_unexpected"
    assert ANNUAL in gap.detail
    assert period in gap.detail
    assert offline.seen == [LIST]
    assert o18(view)["status"] == "pending"


def test_two_matching_filings_are_not_chosen_between(tmp_path: Path) -> None:
    def duplicate(recent: dict[str, list[str]], row: int) -> None:
        for column in recent.values():
            column.insert(row, column[row])
        recent["accessionNumber"][row] = "0009999001-26-000777"

    first(tmp_path)
    offline = sec(documents=relist(duplicate, ANNUAL))
    view = second(tmp_path, offline)
    assert [g.code for g in view.record.gaps] == ["target_ambiguous"]
    assert offline.seen == [LIST]


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ([(">2027</dei:DocumentFiscalYearFocus", ">2026</dei:DocumentFiscalYearFocus")], "2026"),
        ([(">10-K</dei:DocumentType", ">10-KT</dei:DocumentType")], "10-KT"),
        (
            [(">2027-01-31</dei:DocumentPeriodEndDate", ">2026-12-31</dei:DocumentPeriodEndDate")],
            "2026-12-31",
        ),
        ([("<xbrli:startDate>2026-01-26", "<xbrli:startDate>2026-02-02")], "cannot be built"),
    ],
)
def test_a_filing_that_contradicts_the_expectation_does_not_answer(
    tmp_path: Path, changes: list[tuple[str, str]], why: str
) -> None:
    first(tmp_path)
    view = second(tmp_path, sec(documents=edited(ANNUAL_URL, *changes)))
    assert view.state == "completed"
    row = o18(view)
    assert row["status"] == "unresolved"
    assert why in " ".join(row["unresolved"])
    rows = output(view, "combined.json")["observations"]
    assert rows["O18"]["combined"]["completion"] == "unresolved"
    dates = output(view, "combined.json")["timeline"]
    assert dates["fiscal_year_end_listed_by_edgar"] == "2027-01-31"
    if "PeriodEndDate" in changes[0][0]:  # the list and the filing disagree: both are shown
        assert dates["fiscal_year_end_in_the_filing"] == "2026-12-31"


def test_a_52_week_year_does_not_answer_the_question(tmp_path: Path) -> None:
    first(tmp_path)
    offline = sec(documents=synthetic_corpus(as_of=STAGE_2_AS_OF, long_quarter=0))
    row = o18(second(tmp_path, offline))
    assert row["status"] == "unresolved"
    assert row["unresolved"] == ["the filed fiscal year has 52 weeks, not 53"]


def test_a_missing_instance_leaves_o18_open_and_allows_another_attempt(tmp_path: Path) -> None:
    first(tmp_path)
    without = {u: b for u, b in LATER.items() if u != ANNUAL_URL}
    view = second(tmp_path, sec(documents=without))
    assert view.state == "completed"
    assert o18(view)["status"] == "unresolved"
    assert o18(second(tmp_path, run_id="three"))["status"] == "collected"


# Filings that stage 1 did not have --------------------------------------------------------

EARLY = date(2026, 10, 1)  # before the 10-Q for the quarter that ends 2026-10-25


def early_first(root: Path) -> RunView:
    offline = sec(documents=synthetic_corpus(as_of=EARLY))
    return start_run(root, offline, scope=NVIDIA, as_of=EARLY, run_id="one", host=host())


def test_quarterly_reports_of_the_year_that_stage_1_lacks_are_collected(tmp_path: Path) -> None:
    early_first(tmp_path)
    offline = sec(documents=LATER)
    view = second(tmp_path, offline)
    assert [u.rsplit("/", 1)[1] for u in offline.seen[1:]] == [
        "index.json",
        "index.json",
        "nvda-20261025_htm.xml",
        "nvda-20270131_htm.xml",
    ]
    assert o18(view)["status"] == "collected"


def test_new_evidence_about_an_earlier_year_is_a_correction_not_a_rewrite(tmp_path: Path) -> None:
    one = early_first(tmp_path)
    before = snapshot(one.run_dir)
    quarterly = next(u for u in LATER if u.endswith("nvda-20261025_htm.xml"))
    # The new 10-Q claims to be the third quarter of fiscal 2026, which stage 1 already had.
    mislabelled = edited(
        quarterly, (">2027</dei:DocumentFiscalYearFocus", ">2026</dei:DocumentFiscalYearFocus")
    )
    view = second(tmp_path, sec(documents=mislabelled))
    combined = output(view, "combined.json")
    [correction] = combined["corrections"]
    assert correction["fiscal_year"] == 2026
    assert correction["stage_1"][0]["end"] == "2026-01-25"
    assert correction["combined"] == []
    assert "Stage 1's record is unchanged" in correction["explanation"]
    assert o18(view)["status"] == "unresolved"
    assert snapshot(one.run_dir) == before


def test_a_stage_1_filing_that_edgar_lists_differently_is_reported(tmp_path: Path) -> None:
    first(tmp_path)
    changed = relist(set_column("reportDate", "2026-10-24"), "0009999001-26-000018")
    [entry] = output(second(tmp_path, sec(documents=changed)), "combined.json")[
        "filings_listed_differently"
    ]
    assert entry["accession"] == "0009999001-26-000018"
    assert entry["stage_1"]["report_date"] == "2026-10-25"
    assert entry["now"]["report_date"] == "2026-10-24"


def test_older_pages_are_read_until_the_list_meets_stage_1(tmp_path: Path) -> None:
    """If newer filings pushed the older ones to another page, none may be overlooked."""
    early_first(tmp_path)
    document = json.loads(LATER[LIST])
    recent = document["filings"]["recent"]
    name = f"CIK{NVDA.cik}-submissions-001.json"
    older = {k: v[1:] for k, v in recent.items()}
    document["filings"]["recent"] = {k: v[:1] for k, v in recent.items()}
    document["filings"]["files"] = [{"name": name, "filingTo": "2026-11-24"}]
    page = f"https://data.sec.gov/submissions/{name}"
    documents = {**LATER, LIST: json.dumps(document).encode(), page: json.dumps(older).encode()}
    offline = sec(documents=documents)
    view = second(tmp_path, offline)
    assert page in offline.seen
    assert o18(view)["status"] == "collected"  # the missing 10-Q was on the older page


# Links and refusals -----------------------------------------------------------------------


def test_stage_2_needs_a_completed_primary_run(tmp_path: Path) -> None:
    offline = sec(documents=LATER)
    with pytest.raises(ManifestError):
        second(tmp_path, offline)
    with pytest.raises(RunRefusedError, match="not a usable run id"):
        second(tmp_path, offline, parent="../one")
    faults = sec({"companyfacts": [answer(500) for _ in range(5)]})
    start_run(tmp_path, faults, scope=NVIDIA, run_id="failed", host=host())
    with pytest.raises(RunRefusedError, match="must be completed"):
        second(tmp_path, offline, parent="failed")
    first(tmp_path)
    second(tmp_path)
    with pytest.raises(RunRefusedError, match="not a primary run"):
        second(tmp_path, offline, parent="two", run_id="three")
    assert offline.seen == []


def test_stage_2_is_refused_when_there_is_nothing_it_could_add(tmp_path: Path) -> None:
    offline = sec(documents=LATER)
    microsoft = replace(SPIKE_A, companies=(SPIKE_A.company("MSFT"),), quarters=2)
    start_run(tmp_path, sec(), scope=microsoft, run_id="msft", host=host())
    with pytest.raises(RunRefusedError, match="NVDA is not in the scope"):
        second(tmp_path, offline, parent="msft")
    after = on(STAGE_2_AS_OF)
    start_run(
        tmp_path, sec(documents=LATER), scope=NVIDIA, as_of=STAGE_2_AS_OF, run_id="late", host=after
    )
    assert o18(inspect_run(run_dir(tmp_path, "late")))["status"] == "collected"
    with pytest.raises(RunRefusedError, match="already has the awaited filing"):
        second(tmp_path, offline, parent="late", as_of=STAGE_2_AS_OF + timedelta(days=9))
    assert offline.seen == []


def test_cutoffs_must_follow_each_other_and_lie_in_the_past(tmp_path: Path) -> None:
    offline = sec(documents=LATER)
    with pytest.raises(RunRefusedError, match="in the future"):
        start_run(tmp_path, offline, scope=NVIDIA, as_of=STAGE_2_AS_OF, run_id="x", host=host())
    first(tmp_path)
    with pytest.raises(RunRefusedError, match="after stage 1's"):
        second(tmp_path, offline, as_of=CORPUS_AS_OF)
    with pytest.raises(RunRefusedError, match="in the future"):
        start_supplement(tmp_path, "one", offline, as_of=STAGE_2_AS_OF, run_id="two", host=host())
    assert offline.seen == []
    assert not run_dir(tmp_path, "two").exists()


def test_the_awaited_filing_is_collected_only_once(tmp_path: Path) -> None:
    first(tmp_path)
    second(tmp_path)
    offline = sec(documents=LATER)
    with pytest.raises(RunRefusedError, match="already collected"):
        second(tmp_path, offline, run_id="three")
    assert offline.seen == []


def test_a_later_stage_2_never_goes_back_before_an_earlier_ones_cutoff(tmp_path: Path) -> None:
    """A second stage 2 is a new run; what was known only grows, and nothing is rewritten."""
    first(tmp_path)
    late = date(2027, 2, 20)  # after the expected year end, before the filing
    early = second(tmp_path, sec(documents=synthetic_corpus(as_of=late)), as_of=late)
    assert o18(early)["status"] == "pending"
    stage_1, stage_2 = (snapshot(run_dir(tmp_path, r)) for r in ("one", "two"))
    offline = sec(documents=synthetic_corpus(as_of=date(2027, 2, 10)))
    with pytest.raises(RunRefusedError, match="later cutoff 2027-02-20"):
        second(tmp_path, offline, as_of=date(2027, 2, 10), run_id="three")
    assert offline.seen == []
    assert not run_dir(tmp_path, "three").exists()
    view = second(tmp_path, run_id="four")  # a later cutoff is a new attempt
    assert o18(view)["status"] == "collected"
    assert view.record.header["parent"] == early.record.header["parent"]  # one stage 1
    assert snapshot(run_dir(tmp_path, "one")) == stage_1  # neither earlier run was rewritten
    assert snapshot(run_dir(tmp_path, "two")) == stage_2


def test_an_unfinished_stage_2_is_resumed_not_duplicated(tmp_path: Path) -> None:
    first(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        second(tmp_path, sec({ANNUAL_URL: [KeyboardInterrupt()]}, LATER))
    with pytest.raises(RunRefusedError, match="resume the supplemental run two"):
        second(tmp_path, run_id="three")
    offline = sec(documents=LATER)
    view = resume_run(run_dir(tmp_path, "two"), offline, host=on(date(2027, 4, 5)))
    assert view.state == "completed"
    assert offline.seen == [ANNUAL_URL]
    assert o18(view)["status"] == "collected"


def test_only_one_of_several_concurrent_starts_wins(tmp_path: Path) -> None:
    first(tmp_path)
    results: list[str] = []
    barrier = threading.Barrier(4)

    def attempt(number: int) -> None:
        barrier.wait(10)
        try:
            results.append(second(tmp_path, run_id=f"try-{number}").state)
        except RuntimeError:  # refused, or the lock was taken
            results.append("refused")

    threads = [threading.Thread(target=attempt, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(results) == ["completed", "refused", "refused", "refused"]


def test_two_starts_that_both_checked_cannot_both_proceed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deterministic: each start waits after its duplicate check until the other has checked
    too, or for two seconds. Only the lock on stage 1 keeps the second from going on."""
    first(tmp_path)
    check = runner._refuse_duplicate  # pyright: ignore[reportPrivateUsage]
    both_checked = threading.Barrier(2, timeout=2)

    def check_then_wait(*args: Any) -> None:
        check(*args)
        with contextlib.suppress(threading.BrokenBarrierError):
            both_checked.wait()

    monkeypatch.setattr(runner, "_refuse_duplicate", check_then_wait)
    results: list[str] = []

    def attempt(number: int) -> None:
        try:
            results.append(second(tmp_path, run_id=f"try-{number}").state)
        except RuntimeError:  # refused, or the lock was taken
            results.append("refused")

    threads = [threading.Thread(target=attempt, args=(n,)) for n in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(results) == ["completed", "refused"]


def test_a_403_in_stage_2_is_final_and_leaves_stage_1_alone(tmp_path: Path) -> None:
    one = first(tmp_path)
    before = snapshot(one.run_dir)
    offline = sec({"index.json": [answer(403, b"no")]}, LATER)
    view = second(tmp_path, offline)
    assert (view.state, view.record.stop_reason) == ("stopped", "http_403")
    assert len(offline.seen) == 2
    assert not view.record.resumable
    assert o18(view)["status"] != "collected"
    assert snapshot(one.run_dir) == before


def test_stage_2_has_its_own_request_limit(tmp_path: Path) -> None:
    """The limit is per run: stage 1 used all of its own, and stage 2 starts at zero."""
    one = first(tmp_path, replace(NVIDIA, quarters=1, max_requests=10))
    assert one.record.attempts == 10
    offline = sec({"index.json": [answer(503) for _ in range(9)]}, LATER)
    view = second(tmp_path, offline)
    assert (view.state, view.record.stop_reason) == ("stopped", "request_budget")
    assert view.record.attempts == len(offline.seen) <= 10


def damage(root: Path, name: str) -> None:
    view = inspect_run(run_dir(root, "one"))
    sha = next(str(o.sha256) for r, o in view.record.outcomes.items() if r.endswith(name))
    path = DocumentStore(root / "documents").path_for(sha)
    path.chmod(0o644)
    path.write_bytes(b"changed")


def test_stage_1_documents_are_verified_before_they_are_reused(tmp_path: Path) -> None:
    first(tmp_path)
    damage(tmp_path, "nvda-20250427_htm.xml")
    offline = sec(documents=LATER)
    with pytest.raises(RunRefusedError, match="no longer verify"):
        second(tmp_path, offline)
    assert offline.seen == []
    assert not run_dir(tmp_path, "two").exists()


def test_resume_and_report_verify_stage_1_again(tmp_path: Path) -> None:
    first(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        second(tmp_path, sec({ANNUAL_URL: [KeyboardInterrupt()]}, LATER))
    damage(tmp_path, "nvda-20250427_htm.xml")
    offline = sec(documents=LATER)
    later = on(date(2027, 4, 5))
    with pytest.raises(RunRefusedError, match="no longer verify"):
        resume_run(run_dir(tmp_path, "two"), offline, host=later)
    with pytest.raises(RunRefusedError, match="no longer verify"):
        report_run(run_dir(tmp_path, "two"), host=later)
    assert offline.seen == []


def rebuilt(directory: Path, change: Callable[[dict[str, Any]], None]) -> None:
    """Rewrite a run's whole chain with changed events, as a forger could. Times are kept."""
    history = events(directory)
    (directory / "journal.jsonl").unlink()
    times = iter([datetime.fromisoformat(e["at"]) for e in history])
    journal = Journal(directory, lambda: next(times))
    for event in history:
        change(event)
        journal.append(event["event"], **event["data"])


def test_another_history_of_stage_1_breaks_the_link(tmp_path: Path) -> None:
    one = first(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        second(tmp_path, sec({ANNUAL_URL: [KeyboardInterrupt()]}, LATER))

    def change(event: dict[str, Any]) -> None:
        if event["event"] == "response":
            event["data"]["headers"] = {}

    rebuilt(one.run_dir, change)
    offline = sec(documents=LATER)
    later = on(date(2027, 4, 5))
    with pytest.raises(RunRefusedError, match="not the stage 1"):
        resume_run(run_dir(tmp_path, "two"), offline, host=later)
    with pytest.raises(RunRefusedError, match="not the stage 1"):
        report_run(run_dir(tmp_path, "two"), host=later)
    assert offline.seen == []


@pytest.mark.parametrize("key", ["parent", "target", "role"])
def test_a_supplemental_run_without_its_link_cannot_resume(tmp_path: Path, key: str) -> None:
    first(tmp_path)
    with pytest.raises(KeyboardInterrupt):
        second(tmp_path, sec({LIST: [KeyboardInterrupt()]}, LATER))

    def change(event: dict[str, Any]) -> None:
        if event["event"] == "run_created":
            event["data"][key] = None

    directory = run_dir(tmp_path, "two")
    if key == "role":  # its stage 1 documents then make no sense
        with pytest.raises(ManifestError):
            rebuilt(directory, change)
        return
    rebuilt(directory, change)
    with pytest.raises(RunRefusedError, match="does not name its stage 1"):
        resume_run(directory, sec(documents=LATER), host=on(date(2027, 4, 5)))


def test_a_report_says_when_stage_1_no_longer_reproduces(tmp_path: Path) -> None:
    one = first(tmp_path)

    def change(event: dict[str, Any]) -> None:
        if event["event"] == "outputs":  # as if other code had made the recorded report
            event["data"]["files"]["observations.jsonl"] = "0" * 64

    rebuilt(one.run_dir, change)
    view = second(tmp_path)
    assert output(view, "combined.json")["stage_1"]["observations_reproduced"] is False
    text = (view.run_dir / "outputs-001" / "combined.md").read_text()
    assert "NO: review before use" in text
