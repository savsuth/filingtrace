"""The inventory of what every filing needs and what a run holds of it. Synthetic, offline."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.conftest import REPO_DIR
from tests.spike_a_helpers import CORPUS, Fault, host, run_dir, sec
from weekly_intel.cli import main
from weekly_intel.spike_a.mock_sec import CORPUS_AS_OF, MockSec
from weekly_intel.spike_a.runner import (
    RunView,
    inspect_dependencies,
    inspect_run,
    start_run,
)
from weekly_intel.spike_a.scope import SPIKE_A, Scope
from weekly_intel.spike_a.walk import DryRun

pytestmark = pytest.mark.usefixtures("no_network")

ONE = replace(SPIKE_A, companies=(SPIKE_A.company("CAT"),))
WINDOWS = {
    ticker: [f.accession for f in window.filings]
    for ticker, window in DryRun(SPIKE_A, CORPUS_AS_OF, CORPUS).windows.items()
}


def directory(accession: str) -> str:
    return f"/{accession.replace('-', '')}/"


def start(root: Path, offline: MockSec, scope: Scope = SPIKE_A) -> RunView:
    return start_run(root, offline, scope=scope, run_id="r", host=host())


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
    unstated = {
        url: re.sub(rb'xlink:role="[^"]*LinkbaseRef" ', b"", data) if url.endswith(".xsd") else data
        for url, data in CORPUS.items()
    }
    view = start(tmp_path / "x", sec(documents=unstated))
    read = sum(1 for r in view.record.outcomes if r.startswith("R5"))
    assert 0 < read < 97  # the count was certain before the last schema
    before = snapshot(tmp_path / "x")
    assert spike("dependencies", "r") == 0
    out = capsys.readouterr().out
    assert "SYNTHETIC" in out
    assert "result:     CLOSED INCOMPLETE" in out
    assert re.search(rf"with the schemas of {97 - read} filings not read: cannot fit", out)
    assert out.count("needs linkbases whose content its schemas do not state") == read
    assert out.count("need not known") == 97 - read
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
    tmp_path: Path,
    spike: Callable[..., int],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The run's own free-space check stays; only this machine's disk is not what is tested.
    def disk_usage(path: Path) -> SimpleNamespace:
        return SimpleNamespace(total=2**40, used=0, free=2**40)

    monkeypatch.setattr("weekly_intel.spike_a.runner.shutil.disk_usage", disk_usage)
    assert spike("run", "--mock", "--run-id", "one") == 0
    assert spike("supplement", "one", "--mock", "--run-id", "two") == 0
    capsys.readouterr()
    assert spike("dependencies", "two") == 2
    assert "stage 1" in capsys.readouterr().err
