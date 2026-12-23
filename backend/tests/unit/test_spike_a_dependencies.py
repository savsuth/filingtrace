"""What the schemas ask for: the look at a few filings before the rest, and the inventory of
what every filing needs. Everything is synthetic and offline."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.conftest import REPO_DIR
from tests.spike_a_helpers import CORPUS, Fault, events, host, run_dir, sec
from weekly_intel.cli import main
from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF, MockSec, answer
from weekly_intel.spike_a.plan import Filing, Window
from weekly_intel.spike_a.probe import Sample, forecast, rounds
from weekly_intel.spike_a.runner import (
    RunRefusedError,
    RunView,
    inspect_dependencies,
    inspect_run,
    resume_run,
    start_run,
)
from weekly_intel.spike_a.scope import SPIKE_A, Scope
from weekly_intel.spike_a.walk import DryRun

pytestmark = pytest.mark.usefixtures("no_network")

ROLES = re.compile(rb'xlink:role="[^"]*LinkbaseRef" ')
LISTS = 13  # submissions of six companies, one older page, and Company Facts
NVDA = SPIKE_A.company("NVDA")
ONE = replace(SPIKE_A, companies=(SPIKE_A.company("CAT"),))
WINDOWS = {
    ticker: [f.accession for f in window.filings]
    for ticker, window in DryRun(SPIKE_A, CORPUS_AS_OF, CORPUS).windows.items()
}


def directory(accession: str) -> str:
    return f"/{accession.replace('-', '')}/"


def without_roles(accessions: Iterable[str]) -> dict[str, bytes]:
    """The corpus, with schemas of these filings that do not say what linkbases hold."""
    changed = tuple(directory(a) for a in accessions)
    return {
        url: ROLES.sub(b"", data)
        if url.endswith(".xsd") and any(c in url for c in changed)
        else data
        for url, data in CORPUS.items()
    }


def picked(choose: Callable[[int, int], bool]) -> list[str]:
    """The filings whose position in their company's window ``choose`` accepts."""
    return [a for own in WINDOWS.values() for i, a in enumerate(own) if choose(i, len(own))]


def everything(position: int, count: int) -> bool:
    return True


def start(root: Path, offline: MockSec, scope: Scope = SPIKE_A) -> RunView:
    return start_run(root, offline, scope=scope, run_id="r", host=host())


def stop(view: RunView) -> tuple[str, str | None]:
    return view.state, view.record.stop_reason


# The look at a few filings first ----------------------------------------------------------------


def test_a_plan_that_cannot_fit_stops_after_three_filings_per_company(tmp_path: Path) -> None:
    documents = without_roles(picked(everything))
    offline = sec(documents=documents)
    view = start(tmp_path, offline)
    assert stop(view) == ("stopped", "projected_budget")
    assert view.record.attempts == len(offline.seen) == LISTS + 3 * 6 * 2  # listing and schema
    assert not any(url.endswith(("_htm.xml", "_def.xml")) for url in offline.seen)
    found = view.record.forecast
    assert found is not None
    planned = len(DryRun(SPIKE_A, CORPUS_AS_OF, documents).requests)
    assert (found["least"], planned, found["most"]) == (698, 703, 704)  # one is an amendment
    assert found["limit"] == 600
    assert {s["need"] for s in found["samples"]} == {"unstated"}
    assert "at least 698 attempts" in view.record.detail
    assert not view.record.resumable
    with pytest.raises(RunRefusedError, match="projected_budget"):
        resume_run(run_dir(tmp_path), offline, host=host())
    summary = json.loads((view.run_dir / "outputs-001" / "summary.json").read_text())
    assert summary["forecast"] == found


def test_an_ordinary_corpus_is_foreseen_and_completes(tmp_path: Path) -> None:
    offline = sec()
    view = start(tmp_path, offline)
    assert (view.state, len(offline.seen), len(set(offline.seen))) == ("completed", 451, 451)
    [found] = events(view.run_dir, "forecast")
    assert (found["data"]["least"], found["data"]["most"]) == (446, 449)
    assert {s["need"] for s in found["data"]["samples"]} == {"definitions"}


def test_a_plan_that_fits_is_not_stopped_by_its_first_and_last_filings(tmp_path: Path) -> None:
    """The dearest filings are the ones looked at first. The one in the middle shows it."""
    documents = without_roles(picked(lambda i, n: i in (0, n - 1)))
    offline = sec(documents=documents)
    view = start(tmp_path, offline)
    whole = [r.url for r in DryRun(SPIKE_A, CORPUS_AS_OF, documents).requests]
    assert view.state == "completed"
    assert sorted(offline.seen) == sorted(whole)
    first, second = (e["data"] for e in events(view.run_dir, "forecast"))
    assert first["least"] > 600 >= second["least"]
    assert second["most"] > 600  # recorded, and not enough to stop


def test_what_the_samples_did_not_show_stops_as_soon_as_it_is_certain(tmp_path: Path) -> None:
    """Company by company, not after the last schema."""
    documents = without_roles(picked(lambda i, n: 0 < i < n - 1))
    offline = sec(documents=documents)
    view = start(tmp_path, offline)
    assert stop(view) == ("stopped", "request_budget")
    schemas = sum(1 for url in offline.seen if url.endswith(".xsd"))
    assert LISTS + 97 + schemas == view.record.attempts
    assert schemas < 97 - 10
    assert len(DryRun(SPIKE_A, CORPUS_AS_OF, documents).requests) > 600


@pytest.mark.parametrize(
    "cut",
    [
        LISTS + 1,  # the first listing of the probe
        LISTS + 12 + 5,  # a schema of the probe
        LISTS + 24 + 1,  # the first listing after it
        LISTS + 97 + 20,  # a schema after it
        400,
    ],
)
def test_an_interruption_changes_neither_the_plan_nor_the_answer(tmp_path: Path, cut: int) -> None:
    documents = without_roles(picked(lambda i, n: i == 0))  # some dear ones, and it still fits
    whole = DryRun(SPIKE_A, CORPUS_AS_OF, documents)
    offline = sec(documents=documents)

    def interrupt(_: httpx2.Request) -> httpx2.Response | None:
        if len(offline.seen) == cut:
            raise KeyboardInterrupt
        return None

    offline.intercept = interrupt
    with pytest.raises(KeyboardInterrupt):
        start(tmp_path, offline)
    view = resume_run(run_dir(tmp_path), offline, host=host())
    assert view.state == "completed"
    assert view.record.attempts == len(whole.requests) + 1  # only the one cut short is repeated
    assert {r.id for r in view.record.planned.values()} == {r.id for r in whole.requests}


@pytest.mark.parametrize("cut", [LISTS + 3, LISTS + 20, LISTS + 30])
def test_an_interrupted_look_comes_to_the_same_stop(tmp_path: Path, cut: int) -> None:
    offline = sec(documents=without_roles(picked(everything)))

    def interrupt(_: httpx2.Request) -> httpx2.Response | None:
        if len(offline.seen) == cut:
            raise KeyboardInterrupt
        return None

    offline.intercept = interrupt
    with pytest.raises(KeyboardInterrupt):
        start(tmp_path, offline)
    view = resume_run(run_dir(tmp_path), offline, host=host())
    assert stop(view) == ("stopped", "projected_budget")
    assert view.record.attempts == LISTS + 36 + 1


def test_a_malformed_schema_in_the_look_stops_nothing_and_is_asked_for_again(
    tmp_path: Path,
) -> None:
    newest = next(u for u in CORPUS if directory(WINDOWS["CAT"][-1]) in u and u.endswith(".xsd"))
    view = start(tmp_path, sec({newest: [answer(200, b"<xs:schema")]}), ONE)
    assert view.state == "failed"
    [filing] = [f for f in inspect_dependencies(view)["filings"] if f["unsupported"]]
    assert (filing["accession"], filing["need"]) == (WINDOWS["CAT"][-1], None)
    assert list(filing["schemas"].values()) == ["invalid"]
    [problem] = filing["unsupported"]
    assert problem["code"] == "document_unreadable"
    assert "malformed_xml" in problem["detail"]
    view = resume_run(run_dir(tmp_path), sec(), host=host())
    assert view.state == "completed"
    assert all(f["complete"] for f in inspect_dependencies(view)["filings"])


# The forecast alone -----------------------------------------------------------------------------


def filing(serial: int, form: str = "10-Q") -> Filing:
    day = date(2024, 1, 1).replace(year=2020 + serial)
    accepted = datetime(day.year, 1, 1, tzinfo=UTC)
    return Filing(f"0009999001-26-{serial:06d}", form, day, day, accepted, "x.htm")


def sample(found: Filing, *linkbases: str) -> Sample:
    return Sample(NVDA, found, ("a_htm.xml", *linkbases), {})


def test_the_samples_are_reports_from_both_ends_and_then_the_middle() -> None:
    first, middle, last = filing(1), filing(2), filing(4)
    window = Window((filing(0, "10-K/A"), first, middle, last, filing(5, "10-K/A")), 3, ())
    assert rounds(window) == ((last, first), (middle,))
    assert rounds(Window((first,), 1, ())) == ((first,), ())
    assert rounds(Window((first, last), 2, ())) == ((last, first), ())
    assert rounds(Window((), 0, ())) == ((), ())


def test_what_is_not_known_never_counts_towards_a_stop() -> None:
    ends, amendment = [filing(1), filing(5)], filing(3, "10-Q/A")
    window = Window((ends[0], filing(2), amendment, ends[1]), 3, ())
    cheap, dear = sample(ends[0]), sample(ends[1], "a_def.xml", "b_def.xml")
    both = forecast({"NVDA": window}, {"NVDA": [cheap, dear]}).others
    assert both == {filing(2).accession: (1, 3), amendment.accession: (0, 3)}
    one = forecast({"NVDA": window}, {"NVDA": [dear, None]}).others  # one was not readable
    assert one[filing(2).accession] == (0, 3)
    assert one[ends[0].accession] == (0, 3)
    none = forecast({"NVDA": window}, {"NVDA": [None, None]}).others
    assert set(none.values()) == {(0, 6)}


# The inventory ----------------------------------------------------------------------------------

CAT = WINDOWS["CAT"]


def with_schema(accession: str, change: Callable[[bytes], bytes]) -> dict[str, bytes]:
    [url] = [u for u in CORPUS if directory(accession) in u and u.endswith(".xsd")]
    return {**CORPUS, url: change(CORPUS[url])}


def inserted(text: str) -> Callable[[bytes], bytes]:
    return lambda data: data.replace(b"</xs:schema>", text.encode() + b"</xs:schema>")


def inventory(root: Path, documents: dict[str, bytes], accession: str = CAT[3]) -> dict[str, Any]:
    view = start(root, sec(documents=documents), ONE)
    [found] = [f for f in inspect_dependencies(view)["filings"] if f["accession"] == accession]
    return found


def test_a_redefine_is_unsupported_and_not_missing(tmp_path: Path) -> None:
    where = "https://standard.example/s.xsd"
    text = f'<xs:redefine schemaLocation="{where}"/>'
    found = inventory(tmp_path, with_schema(CAT[3], inserted(text)))
    assert [u["code"] for u in found["unsupported"]] == ["redefine_unsupported"]
    assert found["complete"]  # nothing more can be collected
    assert where in found["standard_documents"]


def test_an_include_that_is_not_there_is_missing_and_not_unsupported(tmp_path: Path) -> None:
    found = inventory(
        tmp_path, with_schema(CAT[3], inserted('<xs:include schemaLocation="types.xsd"/>'))
    )
    assert (found["unsupported"], found["complete"]) == ([], False)
    assert found["schemas"]["types.xsd"] == "not listed"


def test_an_include_without_a_namespace_is_unsupported(tmp_path: Path) -> None:
    documents = with_schema(CAT[3], inserted('<xs:include schemaLocation="types.xsd"/>'))
    base = next(u for u in CORPUS if directory(CAT[3]) in u).rpartition("/")[0]
    listing = json.loads(documents[f"{base}/index.json"])
    listing["directory"]["item"].append({"name": "types.xsd"})
    documents[f"{base}/index.json"] = json.dumps(listing).encode()
    documents[f"{base}/types.xsd"] = b'<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>'
    found = inventory(tmp_path, documents)
    assert found["schemas"]["types.xsd"] == "collected"
    assert [u["code"] for u in found["unsupported"]] == ["chameleon_include"]


def test_unusual_references_are_named_for_what_they_are(tmp_path: Path) -> None:
    base = next(u for u in CORPUS if directory(CAT[3]) in u).rpartition("/")[0]
    refs = "".join(
        f'<link:linkbaseRef xlink:type="simple" xlink:href="{href}"/>'
        for href in (f"{base}/odd.xml", "sub/odd.xml", "../odd.xml", "gone.xml", "./gone.xml")
    )
    found = inventory(
        tmp_path,
        with_schema(
            CAT[3], lambda d: d.replace(b"</xs:appinfo>", refs.encode() + b"</xs:appinfo>")
        ),
    )
    assert found["need"] == "unstated"
    states = {n: s for n, s in found["linkbases"].items() if s != "collected"}
    assert states == {
        "gone.xml": "not listed",
        "sub/odd.xml": "not listed",
        f"{base}/odd.xml": "named by a URL",
    }
    assert found["duplicates"] == ["gone.xml"]
    assert [(u["code"], u["detail"]) for u in found["unsupported"]] == [
        ("reference_invalid", "../odd.xml")
    ]
    assert not found["complete"]


def test_embedded_definitions_are_seen(tmp_path: Path) -> None:
    scope = replace(SPIKE_A, companies=(SPIKE_A.company("ORCL"),))
    view = start(tmp_path, sec(), scope)
    [found] = [f for f in inspect_dependencies(view)["filings"] if f["embedded_linkbases"]]
    assert (found["need"], found["linkbases"], found["complete"]) == ("nothing", {}, True)


# The command ------------------------------------------------------------------------------------


@pytest.fixture
def spike(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., int]:
    monkeypatch.setenv("WI_CONFIG_DIR", str(REPO_DIR / "config"))
    monkeypatch.setenv("WI_DOCUMENTS_DIR", str(tmp_path / "real-documents"))
    root = str(tmp_path / "x")
    return lambda *arguments: main(["spike-a", *arguments, "--root", root])


def snapshot(root: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_the_command_explains_a_stopped_run_and_changes_nothing(
    tmp_path: Path, spike: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    view = start(tmp_path / "x", sec(documents=without_roles(picked(everything))))
    before = snapshot(tmp_path / "x")
    assert spike("dependencies", "r") == 0
    out = capsys.readouterr().out
    assert "SYNTHETIC" in out
    assert "18 sampled filings: does not fit" in out
    assert out.count("needs linkbases whose content its schemas do not state") == 18
    assert out.count("listing not collected") == 97 - 18
    assert "_lab.xml: planned, not requested yet" in out
    assert spike("dependencies", "r", "--json") == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown == json.loads((view.run_dir / "outputs-001" / "dependencies.json").read_text())
    assert spike("dependencies", "r") == 0
    assert capsys.readouterr().out == out
    assert snapshot(tmp_path / "x") == before


def test_the_command_reads_an_interrupted_run(
    tmp_path: Path, spike: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    faults: dict[str, list[Fault]] = {".xsd": [KeyboardInterrupt()]}
    with pytest.raises(KeyboardInterrupt):
        start(tmp_path / "x", sec(faults), ONE)
    assert inspect_run(run_dir(tmp_path / "x")).state == "interrupted"
    assert spike("dependencies", "r") == 0
    out = capsys.readouterr().out
    assert "state:      interrupted" in out
    assert "0 complete, 16 incomplete" in out


def test_the_command_has_nothing_to_say_about_stage_2(
    tmp_path: Path, spike: Callable[..., int], capsys: pytest.CaptureFixture[str]
) -> None:
    assert spike("run", "--mock", "--run-id", "one") == 0
    assert spike("supplement", "one", "--mock", "--run-id", "two") == 0
    capsys.readouterr()
    assert spike("dependencies", "two") == 2
    assert "stage 1" in capsys.readouterr().err
