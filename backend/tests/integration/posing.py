"""Invented accounts under a company number that SEC would answer for."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.integration.own_tags import write_filing
from tests.spike_a_helpers import (
    CORPUS,
)
from weekly_intel.spike_a.scope import (
    SPIKE_A,
    SpikeCompany,
    archive_directory,
    archive_url,
    companyfacts_url,
    submissions_url,
)
from weekly_intel.synthetic.dataset import SyntheticCompany

MSFT = SPIKE_A.company("MSFT")


@dataclass(frozen=True)
class Posing(SyntheticCompany):
    """Invented accounts under the CIK of a real company with the same kind of fiscal year."""

    stands_for: SpikeCompany = MSFT

    @property
    def cik(self) -> str:
        return self.stands_for.cik


def published(company: Posing, root: Path) -> dict[str, bytes]:
    """The mock SEC's answers for one company: its filings, their listings, the filing index."""
    cik = company.cik
    rows: list[Mapping[str, Any]] = []
    documents: dict[str, bytes] = {companyfacts_url(cik): CORPUS[companyfacts_url(cik)]}
    for index in range(4, len(company.revenue)):
        write_filing(company, index, root)
    for manifest in sorted((root / cik).glob("*/filing.json")):
        package = json.loads(manifest.read_text())
        accession = package["accession_no"]
        names = [f["filename"] for f in package["files"]]
        for name in names:
            documents[archive_url(cik, accession, name)] = (manifest.parent / name).read_bytes()
        documents[archive_url(cik, accession, "FilingSummary.xml")] = b"<FilingSummary/>"
        listing = {
            "directory": {
                "name": archive_directory(cik, accession),
                "item": [{"name": n} for n in (*names, "FilingSummary.xml")],
            }
        }
        documents[archive_url(cik, accession, "index.json")] = json.dumps(listing).encode()
        rows.append(package)
    rows.reverse()
    columns = {
        "accessionNumber": [r["accession_no"] for r in rows],
        "filingDate": [r["filed_at"] for r in rows],
        "reportDate": [r["period_of_report"] for r in rows],
        "acceptanceDateTime": [r["accepted_at"].replace("+00:00", ".000Z") for r in rows],
        "form": [r["form"] for r in rows],
        "primaryDocument": [r["primary_document"] for r in rows],
    }
    documents[submissions_url(cik)] = json.dumps(
        {"cik": cik, "filings": {"recent": columns, "files": []}}
    ).encode()
    return documents
