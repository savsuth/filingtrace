"""Invented reports of a configured company, with the XBRL tags that company really uses.

``concept_overrides`` in metrics.yaml names them, as read from its filings. A report under the CIK
of Caterpillar that tags its profit as most companies do is not one the product should accept.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.conftest import REPO_DIR
from weekly_intel.synthetic import dataset, taxonomy
from weekly_intel.universe import load_universe

_ELEMENTS = (
    taxonomy.Element("RevenuesNetOfInterestExpense", balance="credit"),
    taxonomy.Element("NetIncomeLossAvailableToCommonStockholdersBasic", balance="credit"),
    *(
        taxonomy.Element(name, period="instant", balance="credit")
        for name in (
            "NotesPayableCurrent",
            "LongTermNotesAndLoans",
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        )
    ),
)


def standard_documents(years: Iterable[int]) -> Any:
    """The stand-in taxonomies with the tags that only one company uses."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(taxonomy, "US_GAAP", (*taxonomy.US_GAAP, *_ELEMENTS))
        return taxonomy.standard_documents(years)


def write_filing(company: dataset.SyntheticCompany, *arguments: Any) -> Any:
    config = REPO_DIR / "config"
    ticker = {c.cik: c.ticker for c in load_universe(config).companies}.get(company.cik)
    chosen = _overrides(config).get(ticker or "", {})
    with pytest.MonkeyPatch.context() as patch:
        for tags in (dataset.STANDARD_TAGS, dataset.STANDARD_BALANCES, dataset.BANK_TAGS):
            for key in tags.keys() & chosen.keys():
                patch.setitem(tags, key, chosen[key][0].removeprefix("us-gaap:"))
        return dataset._write_filing(company, *arguments)  # pyright: ignore[reportPrivateUsage]


def _overrides(config: Path) -> dict[str, dict[str, list[str]]]:
    return yaml.safe_load((config / "metrics.yaml").read_text())["concept_overrides"]
