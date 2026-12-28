"""Whether a printed value really stands on the page it is said to come from.

The page is the filing's own statement (HTML), kept outside the repository and named by hash.
A value counts only if one table row holds both its label and the value as a whole cell: a
number that appears somewhere is not evidence for a line item.
"""

from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser
from pathlib import Path

from weekly_intel.validate.config import Evidence, Source, Transcription

_VOID_OF_MEANING = {"", "$", "%", "US$"}
_CLOSES = {")", ")%"}
_TEXT_ROW = re.compile(r"\s*(\S.*?)(?:\s{2,}|\s+(?=\$))(?=[$(\u2014\d])(.*)")
_TEXT_AMOUNT = re.compile(r"\(?\$?\s*\(?\d[\d,]*(?:\.\d+)?\)?|\u2014")


class EvidenceError(ValueError):
    """The page is missing, altered or not a statement."""


def text_row(line: str) -> list[str] | None:
    """Label and amounts of one line of a PDF's text. None if it holds no amount."""
    found = _TEXT_ROW.fullmatch(line.rstrip())
    if found is None:
        return None
    amounts = [re.sub(r"[$\s]", "", a) for a in _TEXT_AMOUNT.findall(found[2])]
    return [" ".join(found[1].split()), *amounts]


class _Rows(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._cells: list[list[str]] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._end_row()
            self._cells = []
        elif tag in ("td", "th") and self._cells is not None:
            self._cells.append([])

    def handle_endtag(self, tag: str) -> None:
        if tag in ("tr", "table"):
            self._end_row()

    def handle_data(self, data: str) -> None:
        if self._cells:
            self._cells[-1].append(data)

    def _end_row(self) -> None:
        if self._cells:
            self.rows.append([re.sub(r"\s+", " ", "".join(c)).strip() for c in self._cells])
        self._cells = None


def _value_cells(row: list[str]) -> list[str]:
    """Statements split ``$ (1,234)`` over several cells; put each amount back together."""
    amounts: list[str] = []
    for cell in row:
        if cell in _CLOSES and amounts:
            amounts[-1] += ")"
        elif cell not in _VOID_OF_MEANING:
            amounts.append(cell.replace("$", "").replace(" ", ""))
    return amounts


def against_pages(evidence: Evidence, root: Path) -> Evidence:
    """The same evidence, with every review void whose page is no longer what was reviewed."""

    def looked_at(filing: Transcription) -> Transcription:
        path = root / filing.source.file
        if filing.review is None or filing.void is not None or not path.is_file():
            return filing  # a page that is not at hand is reported for each value
        if hashlib.sha256(path.read_bytes()).hexdigest() == filing.review.page_sha256:
            return filing
        return filing.model_copy(update={"void": "the page changed after it was reviewed"})

    return evidence.model_copy(update={"filings": tuple(map(looked_at, evidence.filings))})


class Page:
    """A statement page whose bytes match the hash given for it."""

    def __init__(self, root: Path, source: Source) -> None:
        path = root / source.file
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise EvidenceError(f"{source.file} is not at hand") from exc
        if hashlib.sha256(data).hexdigest() != source.sha256:
            raise EvidenceError(f"{source.file} does not match its sha256")
        content = data.decode("utf-8", "replace")
        if path.suffix == ".txt":
            self._rows = [row for line in content.splitlines() if (row := text_row(line))]
            return
        parser = _Rows()
        parser.feed(content)
        parser.close()
        self._rows = parser.rows

    def prints(self, label: str, printed: str) -> bool:
        wanted, amount = " ".join(label.split()).casefold(), printed.replace("$", "")
        return any(
            row and row[0].casefold() == wanted and amount in _value_cells(row[1:])
            for row in self._rows
        )
