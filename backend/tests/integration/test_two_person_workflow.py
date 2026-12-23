"""One person transcribes, another reviews, and neither can change what the other did.

This types the commands of docs/first-company-validation.md on the synthetic dataset.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import text

from weekly_intel.cli import main
from weekly_intel.pipeline import Pipeline
from weekly_intel.synthetic.dataset import LABELS

pytestmark = pytest.mark.db

# --- The rehearsal, as two people type it --------------------------------------------------------


@dataclass
class Desk:
    """The configuration, the pages and the commands that both people use."""

    config: Path
    pages: Path
    out: Path
    capsys: pytest.CaptureFixture[str]

    def wi(self, *arguments: str) -> tuple[int, str]:
        self.capsys.readouterr()
        code = main([*arguments, "--evidence", str(self.pages)])
        said = self.capsys.readouterr()
        return code, said.out + said.err

    def validate(self) -> tuple[int, str, str]:
        code, said = self.wi("validate", "--out", str(self.out))
        return code, said, (self.out / "validation.md").read_text()

    @property
    def beside(self) -> str:
        return (self.out / "reconciliation.md").read_text()


@pytest.fixture
def desk(
    computed: Pipeline,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Desk:
    """ZALDR with nothing transcribed yet, as the guide leaves it after its preparation."""
    root = computed.config_dir.parent
    shutil.copytree(computed.config_dir, tmp_path / "config")
    shutil.copytree(root / "filings", tmp_path / "pages")
    (tmp_path / "config" / "validation" / "ZALDR.yaml").unlink()
    monkeypatch.setenv("WI_DATABASE_URL", computed.engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("WI_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("WI_DOCUMENTS_DIR", str(tmp_path / "documents"))
    return Desk(tmp_path / "config", tmp_path / "pages", tmp_path / "report", capsys)


def reports(pipeline: Pipeline) -> list[tuple[str, str]]:
    """The accession number and page of one annual report and of the quarterly one after it."""
    with pipeline.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT f.accession_no, f.form, c.cik FROM filing f JOIN company c "
                "ON c.id = f.company_id WHERE c.ticker = 'ZALDR' ORDER BY f.accepted_at"
            )
        ).all()
    annual = next(i for i, row in enumerate(rows) if row.form == "10-K")
    root = pipeline.config_dir.parent / "filings"
    found: list[tuple[str, str]] = []
    for row in rows[annual : annual + 2]:
        [page] = (root / row.cik / row.accession_no).glob("*.htm")
        found.append((row.accession_no, str(page.relative_to(root))))
    return found


def read_page(page: Path) -> dict[tuple[str, str], str]:
    """What a person sees: the number in each row and column, with the words of both."""
    rows = [
        re.findall(r"<t[dh]>(.*?)</t[dh]>", row)
        for row in re.findall(r"<tr>(.*?)</tr>", page.read_text())
    ]
    return {
        (row[0], heading): number
        for row in rows[1:]
        for heading, number in zip(rows[0][1:], row[1:], strict=True)
        if number
    }


def fill(form: Path, pages: Path) -> dict[str, Any]:
    """Do what the form asks, from the page alone."""
    document = yaml.safe_load(form.read_text())
    document |= {"prepared_by": "Ada First", "prepared_on": date(2026, 12, 23)}
    [filing] = document["filings"]
    seen = read_page(pages / filing["source"]["file"])
    kept: list[dict[str, Any]] = []
    for value in filing["values"]:
        start, end = value["start"], value["end"]
        heading = f"As of {end}" if start is None else f"{start} to {end}"
        label = LABELS[value["figure"]]
        if (printed := seen.get((label, heading))) is None:
            continue  # "Delete an entry that the statement does not print."
        kept.append(
            value
            | {
                "label": label,
                "where": "Statements, page 1",
                "printed": printed,
                "scale": 1 if value["unit"] == "USD/share" else 1_000_000,
                "outflow": value["figure"] == "capital_expenditure",
            }
        )
    filing["values"] = kept
    form.write_text(yaml.safe_dump(document, sort_keys=False))
    return document


def decide(sheet: Path, change: Callable[[dict[str, Any]], None] | None = None) -> None:
    review = yaml.safe_load(sheet.read_text())
    review |= {"reviewed_by": "Ben Second", "reviewed_at": "2026-12-23 16:20"}
    review["decision"] = "approve"
    for value in review["values"]:
        value["decision"] = "approve"
    if change is not None:
        change(review)
    sheet.write_text(yaml.safe_dump(review, sort_keys=False))


def files(directory: Path) -> dict[str, bytes]:
    return {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*.yaml")}


def handed_in(desk: Desk, computed: Pipeline) -> list[Path]:
    """Both reports transcribed, checked and handed in."""
    done: list[Path] = []
    for accession, page in reports(computed):
        form = desk.pages / f"ZALDR.{accession}.yaml"
        code, _ = desk.wi(
            "transcription-template", "--accession", accession, "--page", page, "--comparatives"
        )
        assert code == 0
        fill(form, desk.pages)
        code, said = desk.wi("validation-check", str(form), "--submit")
        assert (code, "complete: " in said) == (0, True), said
        done.append(desk.config / "validation" / form.name)
    return done


def test_the_rehearsal_from_an_empty_form_to_a_reconciled_figure(
    desk: Desk, computed: Pipeline
) -> None:
    [(accession, page), _] = reports(computed)
    form = desk.pages / f"ZALDR.{accession}.yaml"
    code, _ = desk.wi("transcription-template", "--accession", accession, "--page", page)
    assert code == 0

    # An empty form names the report exactly and says in words what every field is.
    blank = yaml.safe_load(form.read_text())["filings"][0]
    assert (blank["form"], blank["fiscal_period"]) == ("10-K", "FY2025")
    assert blank["accepted_at"].utcoffset() is not None
    assert {v["vintage"] for v in blank["values"]} == {"first_reported"}
    for word in ("scale", "outflow", "vintage", "US dollars", "In thousands", str(form)):
        assert word in form.read_text(), word
    correcting = re.sub(r"(?m)^#(corrects|  file|  reason)", r"\1", form.read_text())
    assert yaml.safe_load(correcting)["corrects"] == {"file": form.name, "reason": None}
    code, said = desk.wi("validation-check", str(form))
    assert code == 1
    assert "- prepared_by: empty" in said
    assert "- revenue, 2025-01-01 to 2025-12-31: label, printed, scale, outflow: empty" in said
    form.unlink()

    first, second = handed_in(desk, computed)
    assert (first.stat().st_mode & 0o222, second.stat().st_mode & 0o222) == (0, 0)
    _, _, summary = desk.validate()
    alder = summary.partition("## ZALDR")[2].partition("\n## ")[0]
    assert alder.count("NOT REVIEWED") == 2

    sheets: list[Path] = []
    for transcription in (first, second):
        code, said = desk.wi("review-sheet", str(transcription))
        assert code == 0, said
        sheets.append(desk.config / "validation/reviews" / f"{transcription.stem}.review.yaml")
        written = sheets[-1].read_text()
        # Only the reviewer sees what the program extracted, beside what was transcribed.
        assert "tagged us-gaap:" in written
        assert "#   result      matched" in written
        code, said = desk.wi("validation-check", str(sheets[-1]))
        assert (code, "decision is pending" in said) == (1, True)

    # A sheet that nobody has decided on is pending, and that is not approval.
    code, _, summary = desk.validate()
    assert code == 0
    assert "| Revenue | review pending |" in summary
    assert "REVIEW PENDING" in desk.beside

    for sheet in sheets:
        decide(sheet)
        code, said = desk.wi("validation-check", str(sheet))
        assert (code, " approved" in said) == (0, True), said
    code, said, summary = desk.validate()
    assert (code, "out of date" in said) == (0, False)
    assert "| Revenue | reconciled synthetic |" in summary
    assert "approved by Ben Second, 2026-12-23T16:20:00" in summary
    assert summary.startswith("# Validation report\n\nSYNTHETIC DATA.")
    assert "No figure is validated." in summary
    alder = desk.beside.partition("## ZALDR")[2].partition("\n## ")[0]
    assert "SYNTHETIC DATA." in desk.beside
    assert "| figure | period | page | program | difference | result | review |" in alder
    assert f"approved | {LABELS['revenue']}: " in alder
    assert "MISMATCH" not in alder


def test_nothing_that_was_written_is_ever_replaced(desk: Desk, computed: Pipeline) -> None:
    [first, _] = handed_in(desk, computed)
    form = desk.pages / first.name
    assert desk.wi("review-sheet", first.name)[0] == 0
    decide(desk.config / "validation/reviews" / f"{first.stem}.review.yaml")
    before, pages = files(desk.config), files(desk.pages)

    accession, page = reports(computed)[0]
    for again, why in (
        (("transcription-template", "--accession", accession, "--page", page), "left as it is"),
        (("validation-check", str(form), "--submit"), "which is kept"),
        (("review-sheet", first.name), "has a review in force"),
    ):
        code, said = desk.wi(*again)
        assert (code, why in said) == (1, True), said
        assert (files(desk.config), files(desk.pages)) == (before, pages)


def test_a_correction_is_a_new_file_and_needs_a_new_review(desk: Desk, computed: Pipeline) -> None:
    """The reviewer rejects a value, the transcriber corrects it, and all four files remain."""
    [first, _] = handed_in(desk, computed)
    assert desk.wi("review-sheet", first.name)[0] == 0
    reviews = desk.config / "validation/reviews"
    sheet = reviews / f"{first.stem}.review.yaml"

    def reject(review: dict[str, Any]) -> None:
        value = next(v for v in review["values"] if v["figure"] == "revenue")
        value |= {"decision": "reject", "discrepancy": "label", "notes": "the row is called Sales"}

    decide(sheet, reject)
    _, _, summary = desk.validate()
    assert "| Revenue | rejected |" in summary
    assert "label: the row is called Sales" in summary
    old = files(desk.config)

    form = desk.pages / first.name
    document = yaml.safe_load(form.read_text())
    document["corrects"] = {"file": first.name, "reason": "the reviewer found a wrong label"}
    form.write_text(yaml.safe_dump(document, sort_keys=False))
    code, said = desk.wi("validation-check", str(form), "--submit")
    second = first.with_name(f"{first.stem}.2.yaml")
    assert (code, second.is_file()) == (0, True), said

    _, _, summary = desk.validate()
    assert "| Revenue | rejected |" not in summary  # the review was of the other file
    assert f"{first.name} (sha256" in summary.partition("Corrected since")[2]
    assert "the reviewer found a wrong label" in summary
    assert desk.wi("review-sheet", first.name)[0] == 1  # nobody reviews what was replaced
    assert desk.wi("review-sheet", second.name)[0] == 0
    now = files(desk.config)
    assert {name: now[name] for name in old} == old
    assert len(now) == len(old) + 2


def test_a_change_after_the_review_is_seen_and_reviewed_again(
    desk: Desk, computed: Pipeline
) -> None:
    [first, _] = handed_in(desk, computed)
    assert desk.wi("review-sheet", first.name)[0] == 0
    sheet = desk.config / "validation/reviews" / f"{first.stem}.review.yaml"
    decide(sheet)
    first.chmod(0o644)
    first.write_text(first.read_text() + "# looked at again\n")

    code, said, summary = desk.validate()
    assert code == 0  # nothing is contradicted, and nothing is proven either
    assert f"review out of date: reviews/{sheet.name}: the transcription changed" in said
    assert "| Revenue | review out of date |" in summary
    assert "REVIEW OUT OF DATE" in desk.beside
    code, said = desk.wi("validation-check", str(sheet))
    assert (code, "out of date" in said) == (1, True)

    decided = sheet.read_bytes()
    assert desk.wi("review-sheet", first.name)[0] == 0
    again = sheet.with_name(f"{first.stem}.review.2.yaml")
    assert "decision: pending" in again.read_text()  # nothing is carried over
    assert sheet.read_bytes() == decided
    assert "| Revenue | review pending |" in desk.validate()[2]


def test_the_check_opens_no_database_and_names_a_wrong_reading(
    desk: Desk, computed: Pipeline, monkeypatch: pytest.MonkeyPatch
) -> None:
    accession, page = reports(computed)[0]
    form = desk.pages / f"ZALDR.{accession}.yaml"
    desk.wi("transcription-template", "--accession", accession, "--page", page)
    document = fill(form, desk.pages)
    revenue, *_ = document["filings"][0]["values"]
    printed = revenue["printed"]
    monkeypatch.setenv("WI_DATABASE_URL", "postgresql+psycopg://nobody@127.0.0.1:1/none")

    def said(**change: Any) -> str:
        revenue.update(change)
        form.write_text(yaml.safe_dump(document, sort_keys=False))
        code, output = desk.wi("validation-check", str(form), "--submit")
        assert code == 1
        assert not (desk.config / "validation" / form.name).exists()
        return output

    assert f"the page has no row {LABELS['revenue']!r} with 1" in said(printed="1")
    assert "unit is shares, and this figure is in USD" in said(printed=printed, unit="shares")
    assert "scale: must be 1, 1000, 1000000 or 1000000000" in said(unit="USD", scale=100)
    assert "printed: copy the number as printed" in said(scale=1_000_000, printed=12.5)
    assert "is not the period of this report" in said(
        printed=printed, start=date(2023, 1, 1), end=date(2023, 12, 31)
    )
    form.write_text("filings: [\n  - printed: '1")
    assert "cannot be read" in desk.wi("validation-check", str(form))[1]
