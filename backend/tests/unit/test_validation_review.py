"""Transcriptions, corrections and reviews as files: which are in force, and which are refused."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.conftest import REPO_DIR
from weekly_intel.validate.config import (
    Evidence,
    EvidenceFileError,
    Transcription,
    load_expected,
    load_rules,
)
from weekly_intel.validate.evidence import against_pages

RULES = load_rules(REPO_DIR / "config")
ACCESSION = "0000000000-26-000001"
PAGE = b"<table><tr><td>Total revenue</td><td>1,234</td></tr></table>"
Document = dict[str, Any]
Change = Callable[[Document], object]

VALUE: Document = {
    "figure": "revenue",
    "label": "Total revenue",
    "where": "Statements of income, page 4",
    "printed": "1,234",
    "scale": 1_000_000,
    "unit": "USD",
    "vintage": "first_reported",
    "start": "2026-01-01",
    "end": "2026-03-31",
}
TRANSCRIPTION: Document = {
    "ticker": "MSFT",
    "origin": "manual",
    "prepared_by": "A. First",
    "prepared_on": "2026-12-22",
    "filings": [
        {
            "accession_no": ACCESSION,
            "form": "10-Q",
            "fiscal_period": "Q3 FY2026",
            "period_of_report": "2026-03-31",
            "accepted_at": "2026-04-29T20:05:00+00:00",
            "source": {"file": "a.htm", "sha256": hashlib.sha256(PAGE).hexdigest()},
            "values": [VALUE, {**VALUE, "figure": "net_income", "label": "Net income"}],
        }
    ],
}


def _nothing(_: Document) -> None: ...


def put(*path: str | int, **change: Any) -> Change:
    """Change fields of the mapping at ``path``."""

    def apply(document: Any) -> None:
        for step in path:
            document = document[step]
        document.update(change)

    return apply


def drop(*path: str | int) -> Change:
    def apply(document: Any) -> None:
        for step in path[:-1]:
            document = document[step]
        document.pop(path[-1])

    return apply


def twice(*path: str) -> Change:
    """Repeat the first entry of the list at ``path``."""

    def apply(document: Any) -> None:
        for step in path:
            document = document[step]
        document.append(document[0])

    return apply


FIRST = ("filings", 0, "values", 0)


@dataclass
class Folder:
    root: Path
    base: str = f"MSFT.{ACCESSION}.yaml"
    written: list[str] = field(default_factory=list[str])

    def transcribe(self, change: Change = _nothing, name: str = "") -> str:
        document = deepcopy(TRANSCRIPTION)
        change(document)
        return self._write(name or self.base, document)

    def review(self, change: Change = _nothing, of: str = "", name: str = "r.yaml") -> str:
        transcription = self.root / "validation" / (of or self.base)
        keys = ("figure", "start", "end")
        document: Document = {
            "transcription": transcription.name,
            "transcription_sha256": hashlib.sha256(transcription.read_bytes()).hexdigest(),
            "accession_no": ACCESSION,
            "page_sha256": hashlib.sha256(PAGE).hexdigest(),
            "reviewed_by": "R. Second",
            "reviewed_at": "2026-12-23 14:05",
            "decision": "approve",
            "values": [
                {**{k: v[k] for k in keys}, "decision": "approve"}
                for v in TRANSCRIPTION["filings"][0]["values"]
            ],
        }
        change(document)
        return self._write(f"reviews/{name}", document)

    def _write(self, name: str, document: Mapping[str, Any]) -> str:
        path = self.root / "validation" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(dict(document), sort_keys=False))
        return name

    def load(self) -> Evidence:
        return load_expected(self.root, RULES)["MSFT"]

    def filing(self) -> Transcription:
        [filing] = self.load().filings
        return filing

    def standing(self) -> list[str]:
        filing = self.filing()
        return [filing.standing(v) for v in filing.values]


@pytest.fixture
def folder(tmp_path: Path) -> Folder:
    return Folder(tmp_path)


# --- The transcription ---------------------------------------------------------------------------


def test_a_transcription_stands_alone_until_somebody_reviews_it(folder: Folder) -> None:
    folder.transcribe()
    assert folder.standing() == ["unreviewed", "unreviewed"]
    folder.review()
    assert folder.standing() == ["approved", "approved"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (put(prepared_on=None), "prepared_on is empty"),
        (put(prepared_by="AF, 2026-12-22"), "prepared_by: must be a name"),
        (put(prepared_by="AF 2"), "prepared_by: must be a name"),
        (put(prepared_by=" "), "prepared_by: must be a name"),
        (drop("filings", 0, "form"), "form is empty"),
        (drop("filings", 0, "accepted_at"), "accepted_at is empty"),
        (
            drop(*FIRST, "where"),
            "revenue, 2026-01-01 to 2026-03-31: where is empty",
        ),
        (drop(*FIRST, "vintage"), "vintage is empty"),
        (
            put(*FIRST, start="2025-01-01", end="2025-03-31"),
            "not the period of this report",
        ),
        (put(*FIRST, figure="ebitda"), "ebitda"),
        (put(*FIRST, unit="USD/share"), "scale is 1"),
        (put(*FIRST, printed="12 million"), "copy the number"),
        (twice("filings"), "transcribed twice"),
        (put("filings", 0, review={"reviewed_by": "B"}), "review: is not a field"),
        (put(*FIRST, rejected="no"), "rejected: is not a field"),
    ],
)
def test_what_is_missing_or_wrong_is_said_in_the_words_of_the_form(
    folder: Folder, change: Change, message: str
) -> None:
    folder.transcribe(change)
    with pytest.raises(EvidenceFileError, match=message):
        folder.load()


def test_one_company_can_have_a_file_per_transcription(folder: Folder) -> None:
    folder.transcribe()
    other = "0000000000-26-000002"

    def another(document: Document) -> None:
        document["prepared_by"] = "B. Third"
        document["filings"][0]["accession_no"] = other

    folder.transcribe(another, name=f"MSFT.{other}.yaml")
    assert [f.prepared_by for f in folder.load().filings] == ["A. First", "B. Third"]
    folder.transcribe(name="MSFTX.yaml")
    with pytest.raises(EvidenceFileError, match="MSFTX"):
        folder.load()


# --- Corrections ----------------------------------------------------------------------------------


def corrected(name: str, by: str = "A. First") -> Change:
    return put(prepared_by=by, corrects={"file": name, "reason": "misread"})


def test_a_correction_takes_the_place_of_the_old_file_and_keeps_it(folder: Folder) -> None:
    folder.transcribe()
    folder.review()
    folder.transcribe(corrected(folder.base), name=f"MSFT.{ACCESSION}.2.yaml")
    found = folder.load()
    assert [f.file for f in found.filings] == [f"MSFT.{ACCESSION}.2.yaml"]
    assert [(r.file, r.by, r.reason) for r in found.replaced] == [
        (folder.base, f"MSFT.{ACCESSION}.2.yaml", "misread")
    ]
    assert folder.standing() == ["unreviewed", "unreviewed"]  # the review was of the old one


def test_nobody_reviews_a_correction_of_their_own_transcription(folder: Folder) -> None:
    folder.transcribe()
    second = folder.transcribe(corrected(folder.base, "B. Third"), f"MSFT.{ACCESSION}.2.yaml")
    folder.review(put(reviewed_by="a first"), of=second)
    with pytest.raises(EvidenceFileError, match="a first cannot review their own work"):
        folder.load()


def test_a_second_file_that_does_not_say_what_it_corrects_is_refused(folder: Folder) -> None:
    second = f"MSFT.{ACCESSION}.2.yaml"
    folder.transcribe()
    folder.transcribe(name=second)
    with pytest.raises(EvidenceFileError, match="transcribed twice"):
        folder.load()
    folder.transcribe(corrected("MSFT.other.yaml"), name=second)
    with pytest.raises(EvidenceFileError, match="which is not there"):
        folder.load()
    folder.transcribe(corrected(second))
    folder.transcribe(corrected(folder.base), name=second)
    with pytest.raises(EvidenceFileError, match="correct each other"):
        folder.load()


# --- The review -----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["A. First", "a first", " A.FIRST "])
def test_nobody_reviews_their_own_transcription(folder: Folder, name: str) -> None:
    folder.transcribe()
    folder.review(put(reviewed_by=name))
    with pytest.raises(EvidenceFileError, match="cannot review their own work"):
        folder.load()


def test_a_review_is_void_once_the_transcription_or_the_page_changed(folder: Folder) -> None:
    folder.transcribe()
    folder.review()
    (folder.root / "a.htm").write_bytes(PAGE)
    assert against_pages(folder.load(), folder.root) == folder.load()

    (folder.root / "a.htm").write_bytes(PAGE + b" ")
    [filing] = against_pages(folder.load(), folder.root).filings
    assert (filing.void, filing.standing(filing.values[0])) == (
        "the page changed after it was reviewed",
        "out_of_date",
    )
    folder.transcribe(put(*FIRST, label="Revenue"))
    assert folder.standing() == ["out_of_date", "out_of_date"]


def test_a_void_rejection_no_longer_rejects(folder: Folder) -> None:
    folder.transcribe()
    folder.review(put(decision="reject", notes="another company"))
    filing = folder.filing()
    assert filing.rejection(filing.values[0]) == "another company"
    folder.transcribe(put(prepared_on="2026-12-21"))
    filing = folder.filing()
    assert (filing.rejection(filing.values[0]), folder.standing()[0]) == (None, "out_of_date")


def test_the_review_in_force_is_the_one_that_fits(folder: Folder) -> None:
    folder.transcribe()
    folder.review(name="MSFT.review.yaml")
    folder.transcribe(put(prepared_on="2026-12-21"))
    folder.review(name="MSFT.review.2.yaml")
    assert folder.filing().review_file == "MSFT.review.2.yaml"
    folder.review(name="MSFT.review.3.yaml")
    with pytest.raises(EvidenceFileError, match="only one can decide"):
        folder.load()


def value(**change: Any) -> Change:
    return put("values", 0, **change)


@pytest.mark.parametrize(
    ("change", "standing"),
    [
        (put(decision="pending"), ["pending", "pending"]),
        (drop("decision"), ["pending", "pending"]),
        (put(decision=None), ["pending", "pending"]),
        (value(decision="pending"), ["pending", "approved"]),
        (value(decision=None), ["pending", "approved"]),
        (drop("values", 0), ["pending", "approved"]),
        (value(decision="reject", discrepancy="sign", notes="a loss"), ["rejected", "approved"]),
        (put(decision="reject", notes="wrong"), ["rejected", "rejected"]),
        (value(discrepancy="program_differs"), ["approved", "approved"]),
    ],
)
def test_approval_is_said_and_never_assumed(
    folder: Folder, change: Change, standing: list[str]
) -> None:
    folder.transcribe()
    folder.review(change)
    assert folder.standing() == standing


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (value(decision="yes"), "decision: must be approve, reject or pending"),
        (value(discrepancy="typo"), "discrepancy: must be none, label"),
        (value(discrepancy="sign"), "approved with the discrepancy 'sign'"),
        (value(decision="reject"), "a rejection says which discrepancy"),
        (value(decision="reject", discrepancy="sign"), "explains it in notes"),
        (value(decision="reject", discrepancy="program_differs", notes="x"), "a rejection says"),
        (value(figure="gross_profit"), "gross_profit, .* is not in the transcription"),
        (twice("values"), "reviewed twice for one period"),
        (put(decision="reject"), "why the whole transcription is rejected"),
        (put(reviewed_by=None), "a name and a time"),
        (put(reviewed_at=None), "a name and a time"),
        (put(reviewed_at="2026-12-23"), "the date and the time"),
        (put(reviewed_at="2026-12-21 14:05"), "before the transcription"),
        (put(accession_no="0000000000-26-000009"), "which is not there"),
        (put(transcription="AMZN.yaml"), "which is not there"),
        (put(transcription="../../x.yaml"), "transcription: "),
    ],
)
def test_a_review_that_says_two_things_or_nothing_is_refused(
    folder: Folder, change: Change, message: str
) -> None:
    folder.transcribe()
    folder.review(change)
    with pytest.raises(EvidenceFileError, match=message):
        folder.load()
