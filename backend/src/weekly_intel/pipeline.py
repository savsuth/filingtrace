"""The product's offline stages, each as one recorded run (PLAN.md section 7).

Every stage holds its lock, records its build, component versions and configuration
snapshot, and can be run again: a repeated stage writes nothing new. None of them sends a
request to SEC.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import Engine, text

from weekly_intel.analyze.comparison import ComparisonConfig, load_comparison
from weekly_intel.analyze.compute import (
    COVERAGE_RULES_VERSION,
    FORMULA_VERSION,
    compute_metrics,
    cover,
    derive_quarters,
    enabled_companies,
    store_concept_map,
)
from weekly_intel.analyze.config import MetricsConfig, load_metrics
from weekly_intel.analyze.formula import FORMULA_ENGINE_VERSION
from weekly_intel.db.config_snapshots import read_config_files
from weekly_intel.db.knowledge import knowledge_transaction
from weekly_intel.db.runs import stage_run
from weekly_intel.db.universe_sync import sync_universe
from weekly_intel.document_store import DocumentStore
from weekly_intel.extract.taxonomy_library import TaxonomyLibrary
from weekly_intel.ingest.extract_facts import COMPONENTS as EXTRACT_COMPONENTS
from weekly_intel.ingest.extract_facts import STAGE as EXTRACT_STAGE
from weekly_intel.ingest.extract_facts import ExtractSummary, extract_facts
from weekly_intel.ingest.filings import SYNTHETIC_CIK_PREFIX, read_packages, register_filing
from weekly_intel.ingest.fiscal_labels import load_label_corrections
from weekly_intel.llm.gateway import ModelGateway, anthropic_transport
from weekly_intel.provenance import RunProvenance, component_versions
from weekly_intel.publish.briefing import BRIEFING_VERSION, Published, publish_briefing
from weekly_intel.publish.company import Interpret, Interpretation, WrittenReport
from weekly_intel.reason.hypotheses import load_hypotheses, review_hypotheses
from weekly_intel.reason.synthesis import interpret_report
from weekly_intel.universe import Universe, load_universe
from weekly_intel.validate.config import ValidationRules, load_expected, load_rules
from weekly_intel.validate.reconcile import RULES_VERSION as VALIDATION_RULES_VERSION
from weekly_intel.validate.report import ValidationReport, validate


def last_full_week(today: date) -> date:
    """The Monday of the last week that is over."""
    return today - timedelta(days=today.weekday() + 7)


class MixedDataError(RuntimeError):
    """Synthetic and real companies must never share a database."""


class UniverseNotLoadedError(RuntimeError):
    """The configured universe has companies the database does not know."""


@dataclass(frozen=True)
class Pipeline:
    engine: Engine
    store: DocumentStore
    config_dir: Path
    provenance: RunProvenance
    taxonomies: Path

    @property
    def universe(self) -> Universe:
        return load_universe(self.config_dir)

    @property
    def metrics(self) -> MetricsConfig:
        config = load_metrics(self.config_dir)
        config.check_universe(self.universe)
        return config

    @property
    def comparison(self) -> ComparisonConfig | None:
        return load_comparison(self.config_dir, self.metrics, self.universe)

    @contextmanager
    def run(self, stage: str, components: Mapping[str, str]) -> Generator[int]:
        self._require_one_kind(self.universe)
        with stage_run(
            self.engine,
            stage=stage,
            provenance=self.provenance,
            components={**component_versions(), **components},
            config_files=read_config_files(self.config_dir),
        ) as run_id:
            yield run_id

    def sync_companies(self, *, today: date) -> None:
        """Make the database list the companies of the configuration, and show no other."""
        with self.engine.begin() as connection:
            sync_universe(connection, self.universe, today=today)

    def ingest(self, filings: Path, *, today: date) -> int:
        """Record every new filing package accepted by ``today``; return how many were new."""
        universe = self.universe
        packages = [d for d in read_packages(filings) if d.package.accepted_at.date() <= today]
        added = 0
        with self.run("ingest", {}) as run_id:
            self.store.remove_abandoned_temporary_files()
            with self.engine.begin() as connection:
                sync_universe(connection, universe, today=today)
            for directory in packages:
                with knowledge_transaction(
                    self.engine, run_id=run_id, stage="ingest"
                ) as change_set:
                    added += register_filing(change_set, self.store, directory, run_id)
        return added

    def extract(self, *, retry_failed: bool = False) -> ExtractSummary:
        with self.run(EXTRACT_STAGE, EXTRACT_COMPONENTS) as run_id:
            library = TaxonomyLibrary.open(self.taxonomies)
            return extract_facts(
                self.engine,
                self.store,
                library,
                run_id=run_id,
                labels=load_label_corrections(self.config_dir),
                retry_failed=retry_failed,
            )

    def compute(self) -> dict[str, int]:
        """Derived quarters, coverage, metrics: rows written by each."""
        config = self.metrics
        _ = self.comparison  # a mistake in it stops here, not in the briefing
        self._require_loaded(self.universe)
        with self.run("derive", {"formulas": FORMULA_VERSION}) as run_id:
            with knowledge_transaction(self.engine, run_id=run_id, stage="derive") as change_set:
                store_concept_map(change_set, config, run_id)
            derived = derive_quarters(self.engine, run_id=run_id)
        with self.run("coverage", {"coverage_rules": COVERAGE_RULES_VERSION}) as run_id:
            covered = cover(self.engine, config, run_id=run_id)
        with self.run("metrics", {"metrics": FORMULA_ENGINE_VERSION}) as run_id:
            metrics = compute_metrics(self.engine, config, run_id=run_id)
        return {"derived_quarters": derived, "coverage_cells": covered, "metrics": metrics}

    def validate(self, evidence: Path) -> tuple[ValidationReport, ValidationRules]:
        """Hold what is stored against what the filings print; ``evidence`` has the pages."""
        config, rules = self.metrics, load_rules(self.config_dir)
        rules.check(config, self.universe)
        expected = load_expected(self.config_dir, rules)
        for company in self.universe.companies:
            fictional = company.cik.startswith(SYNTHETIC_CIK_PREFIX)
            values = expected.get(company.ticker)
            if values is not None and fictional != (values.origin == "synthetic"):
                raise MixedDataError(f"{company.ticker}: expected values of {values.origin} origin")
        self._require_loaded(self.universe)
        with (
            self.run("validate", {"validation": VALIDATION_RULES_VERSION}) as run_id,
            knowledge_transaction(self.engine, run_id=run_id, stage="validate") as change_set,
        ):
            report = validate(
                change_set,
                self.store,
                run_id=run_id,
                companies=enabled_companies(self.engine),
                rules=rules,
                metrics=config,
                expected=expected,
                evidence=evidence,
            )
        return report, rules

    def review_hypotheses(self) -> int:
        config = self.metrics
        hypotheses = load_hypotheses(self.config_dir, config)
        with self.run("hypotheses", {}) as run_id:
            return review_hypotheses(self.engine, hypotheses, config, run_id=run_id)

    def briefing(self, week_start: date, *, gateway: ModelGateway | None = None) -> Published:
        with self.run("briefing", {"briefing": BRIEFING_VERSION}) as run_id:
            return publish_briefing(
                self.engine,
                self.metrics,
                week_start,
                run_id=run_id,
                gateway=gateway,
                comparison=self.comparison,
            )

    def interpret_report(self, gateway: ModelGateway | None = None) -> Interpret:
        """Asks a model for the interpretive part of a company's report, as a recorded run."""
        door = gateway or ModelGateway(self.engine, anthropic_transport())

        def interpret(report: WrittenReport) -> Interpretation:
            with self.run("company_report", {}) as run_id:
                found = interpret_report(door, report.model_dump(mode="json"), run_id=run_id)
            return Interpretation(found.statements, found.model, found.dropped, door.simulated)

        return interpret

    def weekly(self, week_start: date, *, gateway: ModelGateway | None = None) -> Published:
        """Everything after collection: read new filings, compute, review, publish."""
        self._require_loaded(self.universe)
        self.extract()
        self.compute()
        self.review_hypotheses()
        return self.briefing(week_start, gateway=gateway)

    def _require_loaded(self, universe: Universe) -> None:
        self._require_one_kind(universe)
        with self.engine.connect() as connection:
            known = set(connection.execute(text("SELECT ticker FROM company")).scalars())
        missing = [c.ticker for c in universe.enabled if c.ticker not in known]
        if missing:
            raise UniverseNotLoadedError(
                f"not in the database: {', '.join(missing)}; run wi ingest first"
            )

    def _require_one_kind(self, universe: Universe) -> None:
        kinds = {c.cik.startswith(SYNTHETIC_CIK_PREFIX) for c in universe.companies}
        with self.engine.connect() as connection:
            kinds |= set(
                connection.execute(text("SELECT DISTINCT is_synthetic FROM company")).scalars()
            )
        if len(kinds) > 1:
            raise MixedDataError(
                "synthetic and real companies cannot share a universe or a database; "
                "give the synthetic dataset its own (docs/product.md)"
            )
