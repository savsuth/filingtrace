"""``config/fiscal_labels.yaml``: reports whose cover states a wrong fiscal year.

The label is the company's own mistake, so it is corrected in writing, one report at a time, and
never guessed. Only the label changes: dates and amounts stay as filed, and the corrected label
has to fit the calendar of the company's other reports like any other.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from weekly_intel.extract.calendar import Cover
from weekly_intel.extract.facts import ExtractionError

FILE = "fiscal_labels.yaml"


class LabelCorrection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    accession: str = Field(pattern=r"^\d{10}-\d{2}-\d{6}$")
    stated: int  # what the cover says; the correction is refused for any other label
    fiscal_year: int
    why: str = Field(min_length=1)


class _File(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    corrections: tuple[LabelCorrection, ...]


def load_label_corrections(config_dir: Path) -> dict[str, LabelCorrection]:
    path = config_dir / FILE
    if not path.is_file():
        return {}
    found = _File.model_validate(yaml.safe_load(path.read_text("utf-8"))).corrections
    by_accession = {c.accession: c for c in found}
    if len(by_accession) != len(found):
        raise ValueError(f"{FILE} corrects a report twice")
    return by_accession


def corrected(cover: Cover, accession: str, corrections: Mapping[str, LabelCorrection]) -> Cover:
    correction = corrections.get(accession)
    if correction is None:
        return cover
    if cover.fiscal_year != correction.stated:
        raise ExtractionError(
            "label_correction",
            f"{FILE} corrects {correction.stated}, but the cover states {cover.fiscal_year}",
        )
    return replace(cover, fiscal_year=correction.fiscal_year, stated_fiscal_year=correction.stated)
