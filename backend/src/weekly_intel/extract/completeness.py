"""One status over every extraction stage, so a missing check never looks like a passed one.

``extraction_status`` takes whatever results exist and gives each stage a state:
- ``done``: performed, and nothing is open;
- ``failed``: performed, and it failed, or its result belongs to another document or
  taxonomy set;
- ``incomplete``: performed, but part of its input was missing or rejected;
- ``unresolved``: performed, but something is open;
- ``not_performed``: no result. This is never treated as success.

``production_eligible`` needs every stage ``done`` and the normaliser's own eligibility
(every governing decision approved, no pending check). The semantic checks (dimension
defaults, namespace registry, item types) are ``not_performed`` until the spikes and
decisions exist, so today no extraction can be eligible. ``blockers`` lists every reason.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from weekly_intel.extract.dimension_defaults import TAXONOMY_CHECKS
from weekly_intel.extract.instance import InstanceReadError, RawInstance
from weekly_intel.extract.normalize import NormalizationResult
from weekly_intel.extract.taxonomy_check import TaxonomyAssessment
from weekly_intel.extract.taxonomy_set import TaxonomySet

StageName = Literal["read", "normalize", "taxonomy_set", "taxonomy_evidence", "semantic_checks"]
StageState = Literal["done", "failed", "incomplete", "unresolved", "not_performed"]


@dataclass(frozen=True)
class StageStatus:
    name: StageName
    state: StageState
    detail: str


@dataclass(frozen=True)
class ExtractionStatus:
    stages: tuple[StageStatus, ...]
    production_eligible: bool
    blockers: tuple[str, ...]

    def stage(self, name: StageName) -> StageStatus:
        return next(s for s in self.stages if s.name == name)


def _read_stage(raw: RawInstance | None, error: InstanceReadError | None) -> StageStatus:
    if error is not None:
        return StageStatus("read", "failed", str(error))
    if raw is None:
        return StageStatus("read", "not_performed", "no instance was read")
    return StageStatus("read", "done", f"{len(raw.facts)} facts, sha256 {raw.sha256}")


def _normalize_stage(raw: RawInstance | None, result: NormalizationResult | None) -> StageStatus:
    if result is None:
        return StageStatus("normalize", "not_performed", "no normalisation result")
    if raw is None or raw.sha256 != result.sha256:
        return StageStatus("normalize", "failed", "the result belongs to a different document")
    if not result.facts:
        return StageStatus("normalize", "incomplete", "the instance has no facts to normalise")
    states: dict[str, StageState] = {
        "complete": "done",
        "incomplete": "incomplete",
        "unresolved": "unresolved",
        "failed": "failed",
    }
    detail = (
        f"{result.count('accepted')} accepted, {result.count('rejected')} rejected, "
        f"{result.count('unresolved')} unresolved, {result.count('nil')} nil; "
        f"{len(result.document_findings)} document findings"
    )
    return StageStatus("normalize", states[result.outcome], detail)


def _taxonomy_stage(taxonomy: TaxonomySet | None) -> StageStatus:
    if taxonomy is None:
        return StageStatus("taxonomy_set", "not_performed", "no taxonomy set was supplied")
    if not taxonomy.documents:
        return StageStatus("taxonomy_set", "incomplete", "no document was read")
    blocking = [f for f in taxonomy.findings if f.blocking]
    detail = f"{len(taxonomy.documents)} documents, {len(blocking)} blocking findings"
    return StageStatus("taxonomy_set", "done" if taxonomy.complete else "incomplete", detail)


def _evidence_stage(
    raw: RawInstance | None,
    taxonomy: TaxonomySet | None,
    evidence: TaxonomyAssessment | None,
) -> StageStatus:
    if evidence is None:
        return StageStatus("taxonomy_evidence", "not_performed", "no taxonomy evidence")
    if raw is None or evidence.instance_sha256 != raw.sha256:
        return StageStatus("taxonomy_evidence", "failed", "evidence for a different document")
    if taxonomy is None or evidence.taxonomy_fingerprint != taxonomy.fingerprint:
        return StageStatus("taxonomy_evidence", "failed", "evidence from a different taxonomy set")
    observed = sum(bool(e.observations) for e in evidence.facts)
    unverified = evidence.unverified_types
    if observed or unverified or not taxonomy.complete:
        noun = "fact" if unverified == 1 else "facts"
        detail = f"{observed} facts with observations, {unverified} {noun} without a verified type"
        if not taxonomy.complete:
            detail += "; the taxonomy set is incomplete, so absence of observations proves nothing"
        return StageStatus("taxonomy_evidence", "unresolved", detail)
    return StageStatus("taxonomy_evidence", "done", f"{len(evidence.facts)} facts, no observation")


def extraction_status(
    *,
    raw: RawInstance | None = None,
    read_error: InstanceReadError | None = None,
    normalization: NormalizationResult | None = None,
    taxonomy: TaxonomySet | None = None,
    evidence: TaxonomyAssessment | None = None,
) -> ExtractionStatus:
    """Combine whatever stage results exist. Missing results are ``not_performed``."""
    checks = "; ".join(f"{c.id}: {c.needs}" for c in TAXONOMY_CHECKS)
    stages = (
        _read_stage(raw, read_error),
        _normalize_stage(raw, normalization),
        _taxonomy_stage(taxonomy),
        _evidence_stage(raw, taxonomy, evidence),
        StageStatus("semantic_checks", "not_performed", checks),
    )
    blockers = [f"{s.name}: {s.state}: {s.detail}" for s in stages if s.state != "done"]
    eligible = normalization is not None and normalization.eligibility.production_eligible
    if normalization is not None:
        eligibility = normalization.eligibility
        if eligibility.unapproved_decisions:
            blockers.append("unapproved decisions: " + ", ".join(eligibility.unapproved_decisions))
        blockers += [f"pending check: {check}" for check in eligibility.pending_checks]
    return ExtractionStatus(stages, eligible and not blockers, tuple(blockers))
