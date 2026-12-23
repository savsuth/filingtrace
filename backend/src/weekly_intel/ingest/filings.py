"""Record filings and their files: metadata, bytes and how they were obtained.

A filing arrives as a package directory:

    <root>/<cik>/<accession>/filing.json   metadata and the list of files with their sha256
    <root>/<cik>/<accession>/<files...>

A package of a fictional company must say ``"origin": "synthetic"`` and has no retrievals:
nobody fetched it, and no row may claim so. A package of a real company must say
``"origin": "sec_edgar"`` and carry one retrieval (URL, time, HTTP status 200) per file. The
two never mix. No code here sends a request; SEC access goes through ``collect.sec`` only.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text

from weekly_intel.db.knowledge import ChangeSet
from weekly_intel.document_store import DocumentStore

SYNTHETIC_CIK_PREFIX = "99999999"  # the same rule as company.is_synthetic (migration 0003)


class FilingPackageError(ValueError):
    """The package is incomplete, altered, or claims an origin it cannot have."""


class PackageRetrieval(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = Field(pattern=r"^https://(www|data)\.sec\.gov/")
    fetched_at: datetime
    content_type: str | None = None


class PackageFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    filename: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    sec_type: str
    description: str | None = None
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    retrieval: PackageRetrieval | None = None


class FilingPackage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    origin: Literal["synthetic", "sec_edgar"]
    cik: str = Field(pattern=r"^\d{10}$")
    accession_no: str = Field(pattern=r"^\d{10}-\d{2}-\d{6}$")
    form: str
    filed_at: date
    accepted_at: datetime
    period_of_report: date | None = None
    primary_document: str | None = None
    is_xbrl: bool
    is_inline_xbrl: bool
    files: tuple[PackageFile, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _origin_is_honest(self) -> Self:
        fictional = self.cik.startswith(SYNTHETIC_CIK_PREFIX)
        if fictional != (self.origin == "synthetic"):
            raise ValueError(f"CIK {self.cik} cannot have origin {self.origin}")
        if fictional and any(f.retrieval is not None for f in self.files):
            raise ValueError("a synthetic file was never retrieved")
        if not fictional and any(f.retrieval is None for f in self.files):
            raise ValueError("every file of a real filing needs its retrieval")
        if self.accepted_at.tzinfo is None:
            raise ValueError("accepted_at needs a time zone")
        return self


@dataclass(frozen=True)
class PackageDirectory:
    path: Path
    package: FilingPackage


def read_packages(root: Path) -> list[PackageDirectory]:
    """Every package under ``root``, in acceptance order."""
    found = [
        PackageDirectory(
            path.parent, FilingPackage.model_validate(json.loads(path.read_text("utf-8")))
        )
        for path in sorted(root.glob("*/*/filing.json"))
    ]
    return sorted(found, key=lambda d: (d.package.accepted_at, d.package.accession_no))


def register_filing(
    change_set: ChangeSet, store: DocumentStore, directory: PackageDirectory, run_id: int
) -> bool:
    """Store a package's bytes and rows. False if the same filing is already recorded.

    Bytes go to the store before any row names them. A known accession with different files
    is refused: a filing never changes after acceptance.
    """
    package, connection = directory.package, change_set.connection
    known = connection.execute(
        text(
            "SELECT d.filename, o.sha256 FROM filing f "
            "JOIN filing_document d ON d.filing_id = f.id JOIN document o ON o.id = d.document_id "
            "WHERE f.accession_no = :a"
        ),
        {"a": package.accession_no},
    ).all()
    if known:
        if {(n, s) for n, s in known} != {(f.filename, f.sha256) for f in package.files}:
            raise FilingPackageError(f"{package.accession_no} is already stored with other files")
        return False
    company_id = connection.execute(
        text("SELECT id FROM company WHERE cik = :cik"), {"cik": package.cik}
    ).scalar_one_or_none()
    if company_id is None:
        raise FilingPackageError(f"CIK {package.cik} is not in the universe")
    sizes: dict[str, int] = {}
    for item in package.files:
        data = (directory.path / item.filename).read_bytes()
        if hashlib.sha256(data).hexdigest() != item.sha256:
            raise FilingPackageError(f"{directory.path / item.filename} does not match its sha256")
        sizes[item.sha256] = store.put(data, expected_sha256=item.sha256).byte_size
    filing_id = connection.execute(
        text(
            "INSERT INTO filing (company_id, accession_no, form, filed_at, accepted_at, "
            "period_of_report, primary_document, is_xbrl, is_inline_xbrl, "
            "discovered_change_set_id, collection_status, collection_attempts, collected_at) "
            "VALUES (:company, :accession, :form, :filed, :accepted, :period, :primary, :xbrl, "
            ":inline, :cs, 'collected', 1, clock_timestamp()) RETURNING id"
        ),
        {
            "company": company_id,
            "accession": package.accession_no,
            "form": package.form,
            "filed": package.filed_at,
            "accepted": package.accepted_at,
            "period": package.period_of_report,
            "primary": package.primary_document,
            "xbrl": package.is_xbrl,
            "inline": package.is_inline_xbrl,
            "cs": change_set.id,
        },
    ).scalar_one()
    for sequence, item in enumerate(package.files, start=1):
        connection.execute(
            text(
                "INSERT INTO document (sha256, byte_size) VALUES (:sha, :size) "
                "ON CONFLICT (sha256) DO NOTHING"
            ),
            {"sha": item.sha256, "size": sizes[item.sha256]},
        )
        params = {
            "filing": filing_id,
            "filename": item.filename,
            "sha": item.sha256,
            "type": item.sec_type,
            "description": item.description,
            "sequence": sequence,
            "cs": change_set.id,
        }
        connection.execute(
            text(
                "INSERT INTO filing_document (filing_id, filename, document_id, sec_type, "
                "description, sequence, created_change_set_id) SELECT :filing, :filename, id, "
                ":type, :description, :sequence, :cs FROM document WHERE sha256 = :sha"
            ),
            params,
        )
        if item.retrieval is not None:
            connection.execute(
                text(
                    "INSERT INTO retrieval (source, resource_kind, subject_company_id, "
                    "filing_id, url, fetched_at, http_status, content_type, document_id, run_id, "
                    "created_change_set_id) SELECT 'sec_edgar', 'filing_file', :company, "
                    ":filing, :url, :fetched, 200, :content, id, :run, :cs "
                    "FROM document WHERE sha256 = :sha"
                ),
                {
                    "company": company_id,
                    "filing": filing_id,
                    "url": item.retrieval.url,
                    "fetched": item.retrieval.fetched_at,
                    "content": item.retrieval.content_type,
                    "run": run_id,
                    "cs": change_set.id,
                    "sha": item.sha256,
                },
            )
    return True
