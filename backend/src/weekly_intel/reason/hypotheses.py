"""Hypothesis tracking: a status that code derives from metric values (PLAN.md 5.6).

A hypothesis says what would confirm and what would reject it before the evidence arrives:

* its **test** judges one metric every fiscal quarter. A quarter supports it if the whole
  interval of the value passes, contradicts it if the whole interval fails, and is neutral if
  rounding leaves it open;
* a quarter that was already public when the hypothesis was written is **background**. It is
  recorded, but a claim cannot be tested by the figures it was made from;
* **indicators** are other metrics, of this company or another, that bear on the claim. They
  never decide the status. One that points the other way lowers the confidence;
* it is **resolved** by the number of quarters set in advance, or ends inconclusive when the
  company reports past ``resolve_by``.

No model takes part. Events are only added, and each stores the evaluation it left behind.
Every evaluation is recomputed from all current evidence, so a restated or withdrawn quarter
changes the status it should, and the reason says so.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from itertools import takewhile
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import Connection, Engine, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import bindparam

from weekly_intel.analyze.config import Key, Metric, MetricsConfig
from weekly_intel.db.knowledge import knowledge_transaction
from weekly_intel.db.vintage import published
from weekly_intel.publish.format import count_of, format_beside, format_value
from weekly_intel.publish.words import in_prose, possessive

Judgment = Literal["supports", "contradicts", "neutral"]
Confidence = Literal["low", "medium", "high"]
SUPPORTED_AFTER = 4  # supporting quarters in a row
UNSUPPORTED_AFTER = 2  # contradicting quarters in a row
RESOLVED = ("confirmed", "rejected", "inconclusive")
_FAVOURABLE = ("strengthening", "supported", "confirmed")


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MetricTest(_Model):
    metric: Key
    comparison: Literal["above", "below"]
    threshold: Decimal


class Indicator(MetricTest):
    """Meeting it supports the claim, unless ``bearing`` says it contradicts it."""

    ticker: str | None = None  # default: the hypothesis's own company
    bearing: Literal["supports", "contradicts"] = "supports"


class Resolution(_Model):
    confirm_after: int = Field(ge=2)  # supporting quarters in all; one quarter proves nothing
    reject_after: int = Field(ge=2)
    by: date


class HypothesisConfig(MetricTest):
    slug: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]*$")]
    ticker: str
    statement: str = Field(min_length=1)
    mechanism: str = Field(min_length=1)
    identified_on: date
    since: date
    resolution: Resolution
    indicators: tuple[Indicator, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.resolution.by <= self.identified_on:
            raise ValueError(f"{self.slug}: resolution.by must be after identified_on")
        read = [(self.ticker, self.metric)]
        read += [(i.ticker or self.ticker, i.metric) for i in self.indicators]
        if len(set(read)) != len(read):
            raise ValueError(f"{self.slug}: one metric of a company may be used only once")
        return self

    @property
    def test(self) -> dict[str, Any]:
        """Everything that decides an evaluation, as stored with the hypothesis."""
        return self.model_dump(mode="json", exclude={"slug", "ticker", "statement", "mechanism"})


class HypothesisChangedError(ValueError):
    """A stored hypothesis was edited. Its history would no longer mean what it says."""


def load_hypotheses(config_dir: Path, metrics: MetricsConfig) -> tuple[HypothesisConfig, ...]:
    path = config_dir / "hypotheses.yaml"
    if not path.is_file():
        return ()
    rows = yaml.safe_load(path.read_text("utf-8"))["hypotheses"]
    found = tuple(HypothesisConfig.model_validate(row) for row in rows)
    if len({h.slug for h in found}) != len(found):
        raise ValueError("hypothesis slugs must be unique")
    used = {t.metric for h in found for t in (h, *h.indicators)}
    if unknown := used - {m.key for m in metrics.metrics}:
        raise ValueError(f"hypotheses name unknown metrics {sorted(unknown)}")
    return found


def judge(
    low: Decimal, high: Decimal, comparison: Literal["above", "below"], threshold: Decimal
) -> Judgment:
    if low <= threshold <= high:
        return "neutral"
    return "supports" if (low > threshold) == (comparison == "above") else "contradicts"


# --- The evaluation, from observations alone ----------------------------------------------------


@dataclass(frozen=True)
class Observation:
    kind: Literal["test", "background", "indicator"]
    judgment: Judgment
    quarter_end: date
    source: str = ""  # which indicator


@dataclass(frozen=True)
class Evaluation:
    status: str
    confidence: Confidence
    supporting: int
    contradicting: int
    neutral: int
    reason: str


def evaluate(
    observations: Iterable[Observation], resolution: Resolution, *, past_deadline: bool = False
) -> Evaluation:
    """Where a hypothesis stands on this evidence. The same evidence gives the same answer in
    any order; the quarters decide the sequence."""
    ordered = sorted(observations, key=lambda o: o.quarter_end)
    status, reason = "emerging", "No quarter has been reported since the hypothesis was recorded."
    judgments: list[Judgment] = []
    for observation in ordered:
        if observation.kind != "test":
            continue
        judgments.append(observation.judgment)
        status, reason = _after(status, judgments, resolution)
        if status in RESOLVED:
            break
    supporting, contradicting = judgments.count("supports"), judgments.count("contradicts")
    if past_deadline and status not in RESOLVED:
        status = "inconclusive"
        reason = (
            f"The time limit passed with {_quarters(supporting)} supporting and {contradicting} "
            f"contradicting the hypothesis. {resolution.confirm_after} supporting or "
            f"{resolution.reject_after} contradicting were required."
        )
    latest = {o.source: o.judgment for o in ordered if o.kind == "indicator"}
    against = "contradicts" if status in _FAVOURABLE else "supports"
    conflicts = sum(1 for judgment in latest.values() if judgment == against)
    if conflicts and status not in ("emerging", "inconclusive"):
        reason += f" Secondary indicators in conflict with the status: {conflicts}."
    return Evaluation(
        status,
        _confidence(status, supporting, contradicting, conflicts),
        supporting,
        contradicting,
        judgments.count("neutral"),
        reason,
    )


# The history is never edited, so texts stored under an earlier wording are reworded when shown.
_REWORDED = {
    "Written down.": "Recorded.",
    "No quarter has been reported since it was written.": (
        "No quarter has been reported since the hypothesis was recorded."
    ),
}


def as_shown(stored: str) -> str:
    """A stored explanation or reason in the wording used today."""
    return _REWORDED.get(stored, stored)


def _after(status: str, judgments: Sequence[Judgment], resolution: Resolution) -> tuple[str, str]:
    """The status after the last of ``judgments`` (one per quarter, in order), and why."""
    supporting, contradicting = judgments.count("supports"), judgments.count("contradicts")
    if judgments[-1] == "neutral":
        return (
            status,
            "The latest quarter is inconclusive because of rounding. The status is unchanged.",
        )
    streak = _run_length(judgments)
    if judgments[-1] == "supports":
        if supporting >= resolution.confirm_after:
            return "confirmed", f"{supporting} supporting quarters, the number set in advance."
        reason = f"{count_of(streak, 'consecutive quarter')} supporting the hypothesis."
        return ("supported" if streak >= SUPPORTED_AFTER else "strengthening"), reason
    if contradicting >= resolution.reject_after:
        return "rejected", f"{contradicting} contradicting quarters, the number set in advance."
    reason = f"{count_of(streak, 'consecutive quarter')} contradicting the hypothesis."
    if streak < UNSUPPORTED_AFTER:
        return "weakening", reason
    before = judgments[:-streak]
    if before and before[-1] == "supports" and _run_length(before) >= SUPPORTED_AFTER:
        return "reversed", f"{reason[:-1]}, which was previously supported."
    return ("reversed" if status == "reversed" else "unsupported"), reason


def _quarters(number: int) -> str:
    return "1 quarter" if number == 1 else f"{number} quarters"


def _run_length(judgments: Sequence[Judgment]) -> int:
    """How many judgments at the end are the same."""
    return sum(1 for _ in takewhile(lambda j: j == judgments[-1], reversed(judgments)))


def _confidence(status: str, supporting: int, contradicting: int, conflicts: int) -> Confidence:
    """How much evidence stands behind the status. A rule, not a probability: the number of
    decided quarters, the share of them that agree, one level less if an indicator objects."""
    if status in ("emerging", "inconclusive"):
        return "low"
    decided = supporting + contradicting
    agreeing = supporting if status in _FAVOURABLE else contradicting
    level = 0
    if decided >= 2 and agreeing * 2 > decided:
        level = 1
    if decided >= 4 and agreeing * 4 >= decided * 3:
        level = 2
    levels: tuple[Confidence, ...] = ("low", "medium", "high")
    return levels[max(0, level - (conflicts > 0))]


def limit(threshold: Decimal, unit: str) -> str:
    return "zero" if threshold == 0 else format_value(threshold, unit)


def _observed(
    company: str, quarter: str, metric: Metric, value: Decimal, comparison: str, threshold: Decimal
) -> str:
    """One value beside its test, with enough digits to tell them apart."""
    shown, held = format_beside(value, threshold, metric.shown_unit)
    return (
        f"{possessive(company)} {in_prose(metric.name)} was {shown} in {quarter}. The test is "
        f"{comparison} {'zero' if threshold == 0 else held}."
    )


def explained(event: Mapping[str, Any], metric: Metric | None) -> str:
    """What an event observed, worded from the value it judged. The stored sentence is kept as
    it was written; where an event judged no value, it is all there is."""
    if metric is None or event["value"] is None:
        return event["explanation"]
    test: Mapping[str, Any] = event["test"]
    key = (event["metric_ticker"], event["metric_key"])
    rule = next(
        (
            i
            for i in test.get("indicators", ())
            if event["kind"] == "indicator" and (i["ticker"] or event["ticker"], i["metric"]) == key
        ),
        test,
    )
    restated = " (restated)" if "(restated)" in event["explanation"] else ""
    return _observed(
        event["metric_company"],
        f"Q{event['fiscal_quarter']} FY{event['fiscal_year']}{restated}",
        metric,
        event["value"],
        rule["comparison"],
        Decimal(rule["threshold"]),
    )


def bearing(
    events: Iterable[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The latest evidence of each company and metric for a hypothesis, and against it.

    ``events`` are its stored events in order, each with the ``ticker`` and ``metric_key`` of
    the value it judged. Background is included and marked: it shows where the figures stood
    when the hypothesis was written, and never counts towards its status.
    """
    latest: dict[tuple[str, str], Mapping[str, Any]] = {}
    for event in events:
        if event["judgment"] is not None and event["metric_key"] is not None:
            latest[event["metric_ticker"], event["metric_key"]] = event
    found: dict[str, list[dict[str, Any]]] = {"supports": [], "contradicts": [], "neutral": []}
    for (ticker, _), event in latest.items():
        found[event["judgment"]].append(
            {
                "ticker": ticker,
                "text": event["explanation"],
                "kind": event["kind"],
                "evidence": f"H{event['event_id']}",
            }
        )
    return found["supports"], found["contradicts"]


def outlook(test: Mapping[str, Any], supporting: int, contradicting: int) -> tuple[str, str]:
    """What would strengthen a hypothesis, and what would invalidate it, in quarters."""
    resolution = test["resolution"]
    more = max(1, resolution["confirm_after"] - supporting)
    fewer = max(1, resolution["reject_after"] - contradicting)
    return (
        f"{count_of(more, 'more quarter')} meeting the test would confirm it.",
        f"{count_of(fewer, 'more quarter')} failing the test would reject it.",
    )


# --- The stored history -------------------------------------------------------------------------


@dataclass(frozen=True)
class _Evidence:
    metric_id: int
    observation: Observation
    observed_at: datetime
    explanation: str


def review_hypotheses(
    engine: Engine, hypotheses: Sequence[HypothesisConfig], metrics: MetricsConfig, *, run_id: int
) -> int:
    """Store new hypotheses and judge new evidence; return the number of events added."""
    added = 0
    for hypothesis in hypotheses:
        with knowledge_transaction(engine, run_id=run_id, stage="hypotheses") as change_set:
            connection = change_set.connection
            evidence = _evidence(connection, hypothesis, metrics)
            if not _known(connection, hypothesis.slug) and not any(
                e.observation.kind in ("test", "background") for e in evidence
            ):
                continue  # a claim about figures that no filing has shown yet is not tracked
            identity, is_new = _identity(connection, hypothesis, change_set.id)
            history = _History(connection, identity, change_set.id)
            resolution = hypothesis.resolution
            if is_new:
                opened = datetime.combine(hypothesis.identified_on, time(), UTC)
                history.add("opened", evaluate((), resolution), opened, "Recorded.")
            known = [e for e in evidence if history.has(e)]
            new = [e for e in evidence if not history.has(e)]
            new.sort(key=lambda e: (e.observed_at, e.observation.quarter_end, e.metric_id))
            # A quarter whose value was withdrawn is no longer in ``evidence``.
            state = evaluate(
                (e.observation for e in known),
                resolution,
                past_deadline=history.status == "inconclusive",
            )
            if not history.agrees(state):
                history.add(
                    "withdrawn",
                    state,
                    new[0].observed_at if new else _latest_report(connection, hypothesis.ticker),
                    "A value judged earlier was withdrawn or replaced.",
                )
            for item in new:
                known.append(item)
                state = evaluate(
                    (e.observation for e in known),
                    resolution,
                    past_deadline=history.status == "inconclusive",
                )
                if history.status in RESOLVED and state.status == history.status:
                    continue  # settled: later quarters are not evidence any more
                history.add(item.observation.kind, state, item.observed_at, item.explanation, item)
            passed = _passed(connection, hypothesis)
            if passed is not None and history.status not in RESOLVED:
                state = evaluate((e.observation for e in known), resolution, past_deadline=True)
                history.add("deadline", state, passed, f"Time limit: {resolution.by}.")
            added += history.added
    return added


def _known(connection: Connection, slug: str) -> bool:
    return bool(
        connection.execute(
            text("SELECT EXISTS (SELECT FROM hypothesis WHERE slug = :s)"), {"s": slug}
        ).scalar_one()
    )


def _identity(
    connection: Connection, hypothesis: HypothesisConfig, change_set: int
) -> tuple[int, bool]:
    stored = connection.execute(
        text("SELECT id, statement, test FROM hypothesis WHERE slug = :s"), {"s": hypothesis.slug}
    ).one_or_none()
    if stored is not None:
        if (stored[1], stored[2]) != (hypothesis.statement, hypothesis.test):
            raise HypothesisChangedError(
                f"{hypothesis.slug} changed; add a new hypothesis with a new slug instead"
            )
        return stored[0], False
    identity = connection.execute(
        text(
            "INSERT INTO hypothesis (slug, statement, mechanism, company_id, test, "
            "identified_on, resolve_by, created_change_set_id) SELECT :slug, :statement, "
            ":mechanism, id, :test, :identified_on, :by, :cs FROM company "
            "WHERE ticker = :ticker RETURNING id"
        ).bindparams(bindparam("test", type_=JSONB)),
        {
            **hypothesis.model_dump(
                include={"slug", "statement", "mechanism", "ticker", "identified_on"}
            ),
            "by": hypothesis.resolution.by,
            "test": hypothesis.test,
            "cs": change_set,
        },
    ).scalar_one()
    return identity, True


def _evidence(
    connection: Connection, hypothesis: HypothesisConfig, metrics: MetricsConfig
) -> list[_Evidence]:
    """Every current value that bears on the hypothesis, up to its horizon."""
    found: list[_Evidence] = []
    for test in (hypothesis, *hypothesis.indicators):
        ticker = test.ticker or hypothesis.ticker
        rows = connection.execute(
            text(
                "SELECT m.id, m.company_id, m.value, m.value_low, m.value_high, p.end_date, "
                "p.fiscal_year, p.fiscal_quarter, c.name, (SELECT min(f.accepted_at) FROM filing f "
                "  JOIN fact_extraction e ON e.filing_id = f.id AND e.status = 'succeeded' "
                "  AND e.ended_change_set_id IS NULL WHERE f.company_id = m.company_id "
                "  AND (e.cover->>'end')::date = p.end_date) AS own_report FROM metric_value m "
                "JOIN fiscal_period p ON p.id = m.period_id "
                "JOIN company c ON c.id = m.company_id AND c.ticker = :t "
                "WHERE m.metric_key = :m AND m.state = 'present' "
                "AND m.ended_change_set_id IS NULL AND p.end_date BETWEEN :since AND :by"
            ),
            {
                "t": ticker,
                "m": test.metric,
                "since": hypothesis.since,
                "by": hypothesis.resolution.by,
            },
        ).all()
        if not rows:
            continue
        dates = published(connection, rows[0][1])
        metric = metrics.metric(test.metric)
        for identity, _, value, low, high, end, year, quarter, name, own_report in rows:
            first, current = dates[identity]
            judgment = judge(low, high, test.comparison, test.threshold)
            kind: Literal["test", "background", "indicator"] = "test"
            if isinstance(test, Indicator):
                kind = "indicator"
                if test.bearing == "contradicts" and judgment != "neutral":
                    judgment = "contradicts" if judgment == "supports" else "supports"
            elif end < hypothesis.identified_on and (
                own_report is None or first.date() <= hypothesis.identified_on
            ):
                # Without the quarter's own report nobody can tell when it became public, and
                # it was over when the claim was written.
                kind = "background"
            restated = " (restated)" if current > first else ""
            found.append(
                _Evidence(
                    identity,
                    Observation(kind, judgment, end, f"{ticker}/{test.metric}"),
                    current,
                    _observed(
                        name,
                        f"Q{quarter} FY{year}{restated}",
                        metric,
                        value,
                        test.comparison,
                        test.threshold,
                    ),
                )
            )
    return found


def _passed(connection: Connection, hypothesis: HypothesisConfig) -> datetime | None:
    """When the company first reported a quarter that ends after the horizon."""
    return connection.execute(
        text(
            "SELECT min(f.accepted_at) FROM filing f JOIN company c ON c.id = f.company_id "
            "JOIN fact_extraction e ON e.filing_id = f.id AND e.status = 'succeeded' "
            "AND e.ended_change_set_id IS NULL "
            "WHERE c.ticker = :t AND (e.cover->>'end')::date > :by"
        ),
        {"t": hypothesis.ticker, "by": hypothesis.resolution.by},
    ).scalar_one()


def _latest_report(connection: Connection, ticker: str) -> datetime:
    return connection.execute(
        text(
            "SELECT max(f.accepted_at) FROM filing f "
            "JOIN company c ON c.id = f.company_id AND c.ticker = :t"
        ),
        {"t": ticker},
    ).scalar_one()


class _History:
    """The stored events of one hypothesis, and the only place that adds to them."""

    def __init__(self, connection: Connection, identity: int, change_set: int) -> None:
        self._connection, self._identity, self._change_set = connection, identity, change_set
        rows = connection.execute(
            text(
                "SELECT metric_value_id, to_status, supporting, contradicting, neutral, "
                "explanation FROM hypothesis_event WHERE hypothesis_id = :h "
                "ORDER BY id"
            ),
            {"h": identity},
        ).all()
        self._judged = {row[0] for row in rows if row[0] is not None}
        self._explanations = {row[5] for row in rows}
        self.status: str | None = rows[-1][1] if rows else None
        self._counts = tuple(rows[-1][2:5]) if rows else ()
        self.added = 0

    def has(self, evidence: _Evidence) -> bool:
        """Judged before. A value recomputed to the same figure is not new evidence."""
        said = evidence.explanation
        # Events written before percentage points were named say "%" instead.
        earlier = said.replace(" percentage points", "%")
        return evidence.metric_id in self._judged or not self._explanations.isdisjoint(
            (said, earlier)
        )

    def agrees(self, state: Evaluation) -> bool:
        counts = (state.supporting, state.contradicting, state.neutral)
        return self._counts == counts and state.status == self.status

    def add(
        self,
        kind: str,
        state: Evaluation,
        observed_at: datetime,
        explanation: str,
        evidence: _Evidence | None = None,
    ) -> None:
        self._connection.execute(
            text(
                "INSERT INTO hypothesis_event (hypothesis_id, kind, from_status, to_status, "
                "judgment, metric_value_id, explanation, confidence, supporting, contradicting, "
                "neutral, reason, observed_at, created_change_set_id) VALUES (:h, :kind, :from, "
                ":status, :judgment, :m, :why, :confidence, :supporting, :contradicting, "
                ":neutral, :reason, :at, :cs)"
            ),
            {
                "h": self._identity,
                "kind": kind,
                "from": self.status,
                "status": state.status,
                "judgment": evidence.observation.judgment if evidence else None,
                "m": evidence.metric_id if evidence else None,
                "why": explanation,
                "confidence": state.confidence,
                "supporting": state.supporting,
                "contradicting": state.contradicting,
                "neutral": state.neutral,
                "reason": state.reason,
                "at": observed_at,
                "cs": self._change_set,
            },
        )
        self.status = state.status
        self._counts = (state.supporting, state.contradicting, state.neutral)
        self.added += 1
