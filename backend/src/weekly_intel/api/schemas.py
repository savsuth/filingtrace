"""API response models. Separate from database models by design.

Exact values travel as strings (``value``), never as JSON numbers; ``shown`` is the same
value as the briefing displays it. Every value carries the id of its evidence.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

CoverageState = Literal[
    "present", "needs_review", "pending", "failed", "not_reported", "not_applicable"
]
MetricState = Literal[
    "present", "missing_input", "needs_review", "not_meaningful", "not_applicable"
]


class Health(BaseModel):
    status: Literal["ok"]
    version: str


class Readiness(BaseModel):
    status: Literal["ready"]
    database: Literal["ok"]


class Problem(BaseModel):
    """RFC 9457 problem details."""

    type: str = "about:blank"
    title: str
    status: int
    detail: str | None = None


class Status(BaseModel):
    """What this database holds, for the banner every page shows."""

    is_synthetic: bool
    companies: int
    companies_with_data: int
    filings: int
    latest_briefing_week: date | None


class Company(BaseModel):
    ticker: str
    name: str
    cik: str
    archetype: str
    is_synthetic: bool
    peer_groups: list[str]
    filings: int
    latest_filing: datetime | None
    latest_quarter: str | None


class Filing(BaseModel):
    evidence_id: str
    ticker: str
    form: str
    accession_no: str
    period_end: date | None
    accepted_at: datetime
    extraction: Literal["succeeded", "failed", "not extracted"]
    error: str | None
    url: str | None  # None for a synthetic filing: SEC has no such page


class CompanyDetail(Company):
    filing_list: list[Filing]


class MetricDefinition(BaseModel):
    key: str
    name: str
    category: str
    unit: Literal["ratio", "USD"]
    formula: str


class MetricPoint(BaseModel):
    quarter: str
    period_end: date
    calendar_quarter: str | None
    state: MetricState
    reason: str | None
    value: str | None
    value_low: str | None
    value_high: str | None
    shown: str | None
    evidence_id: str


class MetricSeries(BaseModel):
    metric: MetricDefinition
    points: list[MetricPoint]


class PeerGroup(BaseModel):
    slug: str
    name: str
    description: str | None
    tickers: list[str]


class PeerRow(BaseModel):
    ticker: str
    name: str
    point: MetricPoint | None


class PeerComparison(BaseModel):
    group: PeerGroup
    metric: MetricDefinition
    calendar_quarter: str | None
    quarters: list[str]
    median: str | None
    shown_median: str | None
    rows: list[PeerRow]


class CoverageRow(BaseModel):
    ticker: str
    name: str
    filings: int
    unreadable_filings: int
    cells: dict[CoverageState, int]


class BriefingSummary(BaseModel):
    week_start: date
    revision: int
    mode: Literal["deterministic", "ai"]
    is_synthetic: bool
    is_provisional: bool
    published_at: datetime
    claims: int


class Claim(BaseModel):
    id: int
    label: Literal["fact", "calculated", "interpretation", "hypothesis"]
    author: Literal["code", "model"]
    confidence: Literal["low", "medium", "high"] | None
    ticker: str | None
    text: str
    evidence_ids: list[str]


class Section(BaseModel):
    number: int
    title: str
    empty_text: str
    claims: list[Claim]


class ModelCall(BaseModel):
    model_requested: str
    model_returned: str
    prompt_version: str
    simulated: bool


class Briefing(BriefingSummary):
    knowledge_seq: int
    dropped_claims: int
    model_call: ModelCall | None
    warnings: list[str]
    """What could change the conclusions. Empty for briefings written before briefing/2."""
    basis: list[str]
    sections: list[Section]


class SourceFact(BaseModel):
    """A value exactly as a filing states it."""

    role: Literal["reported", "minuend", "subtrahend"]
    concept: str
    value: str
    shown: str
    decimals: str
    unit: str
    period_start: date | None
    period_end: date
    filing: Filing


class MetricInput(BaseModel):
    alias: str
    concept: str
    quarter: str
    source: Literal["reported", "calculated"]
    value: str
    shown: str
    facts: list[SourceFact]


class MetricEvidence(BaseModel):
    ticker: str
    metric: MetricDefinition
    point: MetricPoint
    engine_version: str
    is_current: bool
    inputs: list[MetricInput]


class HypothesisEvent(BaseModel):
    evidence_id: str
    status: str
    judgment: Literal["supports", "contradicts", "neutral"] | None
    explanation: str
    metric_evidence_id: str | None


class Hypothesis(BaseModel):
    slug: str
    ticker: str
    statement: str
    mechanism: str
    status: str
    events: list[HypothesisEvent]  # oldest first


class Evidence(BaseModel):
    """What one evidence id stands for: exactly one of the three is set."""

    id: str
    is_synthetic: bool
    metric: MetricEvidence | None = None
    filing: Filing | None = None
    hypothesis: Hypothesis | None = None
