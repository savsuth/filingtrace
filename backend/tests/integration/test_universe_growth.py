"""The configured universe beyond Stage 1: twenty companies, a further one, and restatements.

The documents are invented (``synthetic.dataset``). They carry real CIKs because only then can
the product's own configuration be used; they live in a temporary directory and a throwaway
database. No number here says anything about a real company.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import text

from tests.conftest import REPO_DIR
from tests.integration import two_people
from weekly_intel.api.queries import evidence
from weekly_intel.pipeline import Pipeline
from weekly_intel.spike_a.scope import SPIKE_A, check_universe
from weekly_intel.synthetic import dataset
from weekly_intel.synthetic.dataset import COMPANIES, SyntheticCompany
from weekly_intel.synthetic.taxonomy import standard_documents, write_library
from weekly_intel.universe import load_universe
from weekly_intel.universe_report import render_universe
from weekly_intel.validate.config import load_rules
from weekly_intel.validate.report import CompanyReport, ValidationReport

pytestmark = pytest.mark.db

LATER = date(2027, 6, 30)
WRITE: Any = dataset._write_filing  # pyright: ignore[reportPrivateUsage]
MONTH_YEARS = {"1231": date(2024, 1, 1), "0630": date(2023, 7, 1), "0531": date(2023, 6, 1),
               "0131": date(2023, 2, 1), "0930": date(2023, 10, 1)}  # fmt: skip


@dataclass(frozen=True)
class Stand(SyntheticCompany):
    """Invented accounts under a configured company's CIK."""

    real_cik: str = ""

    @property
    def cik(self) -> str:
        return self.real_cik


def stand(cik: str, like: int, **changes: Any) -> Stand:
    given: dict[str, Any] = {**vars(COMPANIES[like]), "real_cik": cik, **changes}
    return Stand(**given)


def write(company: Stand, indices: Sequence[int], out: Path) -> dict[int, dict[str, Any]]:
    """Filing packages as a collection would leave them; returns what each page prints."""
    figures = {f.key for f in load_rules(REPO_DIR / "config").figures if f.concept is not None}
    printed: dict[int, dict[str, Any]] = {
        index: WRITE(company, index, out, figures) for index in indices
    }
    for path in (out / company.cik).glob("*/filing.json"):
        package = json.loads(path.read_text())
        package["origin"] = "sec_edgar"
        for file in package["files"]:
            url = f"https://www.sec.gov/Archives/invented/{file['filename']}"
            file["retrieval"] = {"url": url, "fetched_at": package["accepted_at"]}
        path.write_text(json.dumps(package))
    return printed


@pytest.fixture
def product(fresh: Pipeline, tmp_path: Path) -> Pipeline:
    """A copy of the product's own configuration without what real reports print, as the
    documents here are invented, and stand-in taxonomies labelled as real."""
    write_library(tmp_path / "standard", standard_documents([2024, 2025, 2026]))
    manifest = tmp_path / "standard" / "manifest.json"
    manifest.write_text(manifest.read_text().replace('"synthetic"', '"official"'))
    config = tmp_path / "product"
    shutil.copytree(REPO_DIR / "config", config, ignore=shutil.ignore_patterns("validation"))
    return replace(fresh, config_dir=config, taxonomies=tmp_path / "standard")


def run(pipeline: Pipeline, packages: Path) -> None:
    pipeline.ingest(packages, today=LATER)
    read = pipeline.extract()
    assert read.failed == 0
    pipeline.compute()


def metric_states(pipeline: Pipeline, end: Mapping[str, date]) -> dict[str, dict[str, str]]:
    """Per company, the state of each metric in its latest quarter."""
    found: dict[str, dict[str, str]] = {}
    with pipeline.engine.connect() as connection:
        for ticker, key, state, period in connection.execute(
            text(
                "SELECT c.ticker, m.metric_key, m.state, p.end_date FROM metric_value m "
                "JOIN company c ON c.id = m.company_id JOIN fiscal_period p ON p.id = m.period_id "
                "WHERE m.ended_change_set_id IS NULL"
            )
        ):
            if period == end[ticker]:
                found.setdefault(ticker, {})[key] = state
    return found


def test_twenty_companies_reach_metrics_on_the_products_configuration(
    product: Pipeline, tmp_path: Path
) -> None:
    universe, rules = load_universe(product.config_dir), load_rules(product.config_dir)
    ends: dict[str, date] = {}
    for company in universe.companies:
        window = rules.companies[company.ticker].fiscal_year_end
        if company.archetype == "bank":
            invented = stand(company.cik, 5, first_start=MONTH_YEARS[window.to])
        elif window.week_based:
            # 52 weeks are a day or two short of a year, so both year ends stay in the window.
            last = date(2025, int(window.to[:2]), int(window.to[2:])) - timedelta(days=4)
            start = last - timedelta(weeks=104) + timedelta(days=1)
            invented = stand(company.cik, 1, first_start=start, unlabelled=frozenset())
        else:
            invented = stand(company.cik, 0, first_start=MONTH_YEARS[window.to])
        write(invented, (6, 7), tmp_path / "packages")
        ends[company.ticker] = invented.bounds(7)[1]
    run(product, tmp_path / "packages")

    report, _ = product.validate(tmp_path)
    assert len(report.companies) == 20
    assert report.contradictions == []  # every invented year ends where the table says
    assert {c.content["calendar"]["state"] for c in report.companies} == {"agrees"}
    assert {x.state for c in report.companies for x in c.conclusions} == {
        "awaiting_evidence",
        "not_applicable",
    }

    states = metric_states(product, ends)
    assert set(states) == {c.ticker for c in universe.companies}
    standard = {m.key for m in product.metrics.metrics if "bank" not in m.applies_to}
    for ticker, found in states.items():
        applicable = {
            m.key
            for m in product.metrics.metrics
            if ("bank" if ticker == "JPM" else "standard") in m.applies_to
        }
        shown = {key for key, state in found.items() if state != "not_applicable"}
        assert shown <= applicable, ticker
        assert found["revenue_growth_yoy"] == found["net_margin"] == "present", ticker
    # The bank has its own metrics, and the standard ones are named as not applicable.
    assert {states["JPM"].get(key, "not_applicable") for key in standard} == {"not_applicable"}
    assert states["JPM"]["efficiency_ratio"] == "present"
    assert states["CAT"]["gross_margin"] == "present"
    # Its figures are used as filed, and every metric says what they include.
    for ticker, warned in (("CAT", True), ("MSFT", False)):
        with product.engine.connect() as connection:
            identity = connection.execute(
                text(
                    "SELECT min(m.id) FROM metric_value m JOIN company c ON c.id = m.company_id "
                    "WHERE c.ticker = :t AND m.state = 'present'"
                ),
                {"t": ticker},
            ).scalar_one()
            found_evidence = evidence(connection, "M", identity)
        assert found_evidence is not None
        assert ("financing business" in found_evidence.model_dump_json()) is warned


def test_a_further_company_needs_configuration_and_no_code(
    product: Pipeline, tmp_path: Path
) -> None:
    scope = SPIKE_A.fingerprint
    config = product.config_dir
    universe = yaml.safe_load((config / "universe.yaml").read_text())
    universe["companies"].append(
        {
            "ticker": "NEWCO",
            "name": "Invented for this test",
            "cik": "0000000021",
            "archetype": "standard",
            "peer_groups": ["industrials"],
        }
    )
    (config / "universe.yaml").write_text(yaml.safe_dump(universe))
    rules = yaml.safe_load((config / "validation.yaml").read_text())
    rules["companies"]["NEWCO"] = {
        "fiscal_year_end": {"from": "1231", "to": "1231", "week_based": False}
    }
    (config / "validation.yaml").write_text(yaml.safe_dump(rules))

    newcomer = stand("0000000021", 0)
    write(newcomer, (6, 7), tmp_path / "packages")
    run(product, tmp_path / "packages")

    found = metric_states(product, dict.fromkeys(["NEWCO"], newcomer.bounds(7)[1]))["NEWCO"]
    assert found["revenue_growth_yoy"] == found["operating_margin"] == "present"
    report, checked = product.validate(tmp_path)
    assert len(report.companies) == 21
    assert "NEWCO: fiscal year end" not in report.contradictions

    # Stage 1 is what it was, accepts the larger universe, and does not collect the newcomer.
    grown = load_universe(config)
    check_universe(SPIKE_A, grown)
    stage_1 = [c.ticker for c in SPIKE_A.companies]
    assert (SPIKE_A.fingerprint, len(stage_1)) == (scope, 6)
    shown = render_universe(grown, product.metrics, checked, stage_1)
    [row] = [line for line in shown.splitlines() if line.startswith("| NEWCO")]
    assert row.endswith("| no |")
    assert "industrials" not in shown.partition("## Comparisons")[2]  # no longer alone


# --- A restatement so small that rounding would explain it ---------------------------------------


def transcribe(
    pipeline: Pipeline,
    filings: Collection[dict[str, Any]],
    packages: Path,
    *,
    unreviewed: Collection[str] = (),
) -> None:
    """Two people, every mapping approved: nothing but the numbers stands in the way."""
    two_people.transcribe(
        pipeline.config_dir,
        "CAT",
        [*filings],
        packages,
        on=date(2027, 7, 1),
        unreviewed=unreviewed,
    )
    rules = pipeline.config_dir / "validation.yaml"
    rules.write_text(rules.read_text().replace("mapping: proposed", "mapping: approved"))


def caterpillar(report: ValidationReport) -> CompanyReport:
    return next(c for c in report.companies if c.ticker == "CAT")


def test_a_small_restatement_never_passes_for_the_first_statement(
    product: Pipeline, tmp_path: Path
) -> None:
    """The second quarter of 2025 loses one million, the last printed digit, a year later."""
    cat = next(c.cik for c in SPIKE_A.companies if c.ticker == "CAT")
    company = stand(cat, 0, restated={5: (9, -1)})
    packages = tmp_path / "packages"
    early = write(company, range(4, 9), packages)
    run(product, packages)
    late = write(company, (9,), tmp_path / "later")

    # One report without a second person's review holds back everything read from it.
    transcribe(product, early.values(), packages, unreviewed=[early[5]["accession_no"]])
    alone = caterpillar(product.validate(packages)[0])
    assert {(c.status, c.state) for c in alone.conclusions} == {("provisional", "unreviewed")}
    assert all(early[5]["accession_no"] in c.reason for c in alone.conclusions)

    # Before the restatement is stored, the first statements prove the figures.
    transcribe(product, early.values(), packages)
    first = caterpillar(product.validate(packages)[0])
    states = {c.figure: c.state for c in first.conclusions}
    assert states["revenue"] == states["gross_profit_calculated"] == "validated"

    # The restated page says nothing for a product that has not read that report.
    shutil.copytree(tmp_path / "later", tmp_path / "all")
    shutil.copytree(packages, tmp_path / "all", dirs_exist_ok=True)
    transcribe(product, [*early.values(), *late.values()], tmp_path / "all")
    ahead = caterpillar(product.validate(tmp_path / "all")[0])
    assert {c.status for c in ahead.conclusions} <= {"provisional", "unsupported"}
    assert "filing_not_stored" in {c["outcome"] for c in ahead.content["checks"]}

    # The report is stored, and only the first statements are transcribed.
    run(product, tmp_path / "later")
    transcribe(product, early.values(), packages)
    report = product.validate(packages)[0]
    assert report.contradictions == []
    behind = caterpillar(report)
    states = {c.figure: c.state for c in behind.conclusions}
    assert states["revenue"] == states["gross_profit_calculated"] == "unresolved"
    assert states["cash_and_equivalents"] == "validated"  # nothing of it was restated
    original, restating = early[5]["accession_no"], late[9]["accession_no"]
    vintage = [c for c in behind.content["checks"] if c["outcome"] == "other_vintage"]
    quarter = company.bounds(5)[1].isoformat()
    assert {(c["figure"], c["basis"]) for c in vintage if c["end"] == quarter} >= {
        ("revenue", "filing"),
        ("revenue", "quarter"),
        ("gross_profit_calculated", "quarter"),  # its interval contains the first amount
    }
    for found in vintage:
        if found["end"] == quarter:
            assert original in found["detail"], found
            assert restating in found["detail"], found
    calculated = next(
        c for c in vintage if (c["figure"], c["end"]) == ("gross_profit_calculated", quarter)
    )
    assert abs(int(calculated["expected"]) - int(calculated["found"])) == 1_000_000
