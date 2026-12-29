"""API response models. Separate from database models by design.

Exact values travel as strings (``value``), never as JSON numbers; ``shown`` is the same
value as the briefing displays it. Every value carries the id of its evidence.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

from weekly_intel.publish.company import WrittenReport
from weekly_intel.validate.config import Origin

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
    unit: Literal["ratio", "points", "multiple", "USD"]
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
    limit: str | None
    """Why the figure means something else at this company."""
    ranked: bool
    """False for a figure that is shown and never compared."""


class PeerHistory(BaseModel):
    ticker: str
    points: list[MetricPoint | None]
    """One for each of ``history_quarters``."""


class PeerComparison(BaseModel):
    group: PeerGroup
    metric: MetricDefinition
    calendar_quarter: str | None
    quarters: list[str]
    median: str | None
    shown_median: str | None
    rows: list[PeerRow]
    history_quarters: list[str]
    """Up to eight calendar quarters ending with the one compared, oldest first."""
    history: list[PeerHistory]


Check = Literal[
    "human_reviewed", "programmatically_matched", "partially_matched", "not_checked", "unresolved"
]
"""How far a figure was compared with a printed statement. Only a person's review of the filing
makes it ``human_reviewed``; a program that finds the same number does not."""


class CoverageRow(BaseModel):
    ticker: str
    name: str
    filings: int
    unreadable_filings: int
    cells: dict[CoverageState, int]
    checks: dict[Check, int]
    """Figures that apply to the company by how far they were checked; empty if never."""
    first_quarter: str | None
    latest_quarter: str | None
    quarters: int
    missing_quarters: list[str]
    """Between the first and the last report, and covered by none."""
    facts: int
    unsupported_facts: int
    """Set aside unread, because the reader does not support how they are tagged."""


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


class Citation(BaseModel):
    """A claim of a briefing's latest revision that cites something."""

    week_start: date
    section: int
    text: str


class FiledValue(BaseModel):
    value: str
    shown: str
    filing: Filing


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
    original: FiledValue | None
    """What the first filing said, if a later one restated it; None if nothing changed."""


class FigureValidation(BaseModel):
    """What `wi validate` last concluded about one figure of the company."""

    figure: str
    status: str
    reason: str
    origin: Origin | None
    check: Check
    applies: bool
    """False for a figure that the company does not report by its nature."""
    compared: int
    """How many printed values it was compared with."""
    matched: int


class MetricInput(BaseModel):
    alias: str
    concept: str
    validation: FigureValidation | None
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
    validation: FigureValidation | None
    """Of the metric itself, where it is a checked figure."""
    limitations: list[str]
    inputs: list[MetricInput]
    peer_groups: list[str]
    cited_by: list[Citation]


class HypothesisEvent(BaseModel):
    """One observation and the evaluation it left behind. The kind and the evaluation are None
    for events stored before revision 0007."""

    evidence_id: str
    kind: Literal["opened", "test", "background", "indicator", "withdrawn", "deadline"] | None
    from_status: str | None
    status: str
    judgment: Literal["supports", "contradicts", "neutral"] | None
    explanation: str
    reason: str | None
    confidence: Literal["low", "medium", "high"] | None
    supporting: int | None
    contradicting: int | None
    neutral: int | None
    observed_at: datetime | None
    metric_evidence_id: str | None
    filing_ids: list[str]


class Bearing(BaseModel):
    """The latest value of one company that speaks for or against a hypothesis."""

    ticker: str
    text: str
    kind: str
    evidence: str


class Hypothesis(BaseModel):
    slug: str
    ticker: str
    statement: str
    mechanism: str
    status: str
    confidence: Literal["low", "medium", "high"] | None
    identified_on: date | None
    resolve_by: date | None
    metric_key: str
    test: str
    confirm_after: int | None
    reject_after: int | None
    indicators: list[str]
    supporting: list[Bearing]
    contradicting: list[Bearing]
    strengthened_by: str | None
    """What would confirm it. None once it is settled."""
    invalidated_by: str | None
    next_observation: str | None
    events: list[HypothesisEvent]  # oldest first
    cited_by: list[Citation]


class ValidationReport(BaseModel):
    """Every checked figure of a company. Empty if `wi validate` never ran."""

    figures: list[FigureValidation]


class SegmentGrowth(BaseModel):
    segment: str
    name: str
    revenue: str
    shown_revenue: str
    growth: str | None
    growth_low: str | None
    growth_high: str | None
    shown_growth: str | None
    shown_operating_income: str | None
    """As the company measures it, before corporate costs. None if it is not tagged so."""
    shown_margin: str | None
    evidence: list[str]


class SegmentReport(BaseModel):
    """Revenue growth by segment, both years from one filing, or why it is withheld."""

    filing: Filing
    period_start: date
    period_end: date
    withheld: str | None
    segments: list[SegmentGrowth]


class FigurePoint(BaseModel):
    quarter: str
    period_end: date
    value: str
    shown: str
    evidence_id: str


class FigureSeries(BaseModel):
    """One figure per quarter, as filed or as one reported period less another. A quarter that
    no stored filing gives is left out."""

    key: str
    name: str
    unit: Literal["USD", "USD/share", "shares"]
    points: list[FigurePoint]


class CompanyReport(BaseModel):
    """What `wi company-report` last wrote."""

    is_current: bool
    """Whether it was written from exactly the filings that are read now."""
    report: WrittenReport


class CalculationEvidence(BaseModel):
    """A quarter that no filing states: one reported period less another."""

    ticker: str
    name: str
    quarter: str
    period_start: date
    period_end: date
    value: str
    shown: str
    is_current: bool
    validation: FigureValidation | None
    facts: list[SourceFact]


class FactEvidence(BaseModel):
    ticker: str
    fact: SourceFact
    segment: str | None
    limitations: list[str]
    cited_by: list[Citation]


class Evidence(BaseModel):
    """What one evidence id stands for: exactly one of the five is set."""

    id: str
    is_synthetic: bool
    metric: MetricEvidence | None = None
    filing: Filing | None = None
    hypothesis: Hypothesis | None = None
    fact: FactEvidence | None = None
    calculation: CalculationEvidence | None = None
