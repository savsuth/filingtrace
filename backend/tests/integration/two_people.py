"""What two people leave behind under ``config/validation``, for tests that need it done."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

import yaml


def transcribe(
    config_dir: Path,
    ticker: str,
    filings: Sequence[Mapping[str, Any]],
    packages: Path,
    *,
    on: date,
    unreviewed: Collection[str] = (),
) -> None:
    """One person transcribed ``filings`` and another approved each, but not ``unreviewed``.

    ``filings`` are what ``synthetic.dataset`` says that its pages print."""
    directory = config_dir / "validation"
    (directory / "reviews").mkdir(parents=True, exist_ok=True)
    for old in directory.glob("reviews/*.yaml"):
        if old.name.startswith(f"{ticker}."):
            old.unlink()
    document = {
        "ticker": ticker,
        "origin": "manual",
        "prepared_by": "first person",
        "prepared_on": on,
        "filings": [named(filing, packages) for filing in filings],
    }
    path = directory / f"{ticker}.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False))
    for filing in filings:
        accession = filing["accession_no"]
        if accession not in unreviewed:
            review = approval(path, filing, at=f"{on} 15:00")
            (directory / "reviews" / f"{ticker}.{accession}.yaml").write_text(
                yaml.safe_dump(review, sort_keys=False)
            )


def named(filing: Mapping[str, Any], packages: Path) -> dict[str, Any]:
    """The filing with what its first page and its headings say."""
    package = json.loads((packages / filing["source"]["file"]).with_name("filing.json").read_text())
    end = date.fromisoformat(package["period_of_report"])
    return {
        "accession_no": filing["accession_no"],
        "form": package["form"],
        "fiscal_period": f"period ended {end}",
        "period_of_report": end,
        "accepted_at": package["accepted_at"],
        "source": filing["source"],
        "values": [
            {
                **value,
                "where": "the only statement, page 1",
                "vintage": "first_reported" if value["end"] == end else "comparative",
            }
            for value in filing["values"]
        ],
    }


def approval(transcription: Path, filing: Mapping[str, Any], *, at: str) -> dict[str, Any]:
    return {
        "transcription": transcription.name,
        "transcription_sha256": hashlib.sha256(transcription.read_bytes()).hexdigest(),
        "accession_no": filing["accession_no"],
        "page_sha256": filing["source"]["sha256"],
        "reviewed_by": "second person",
        "reviewed_at": at,
        "decision": "approve",
        "values": [
            {**{k: v[k] for k in ("figure", "start", "end")}, "decision": "approve"}
            for v in filing["values"]
        ],
    }
