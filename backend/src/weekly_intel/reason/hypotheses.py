"""Hypothesis tracking: a status that code derives from metric values (PLAN.md 5.6).

A hypothesis is configured with a test on one metric. Every fiscal quarter that ends on or
after ``since`` is judged once its metric is known: it supports the hypothesis if the whole
interval of the value passes the test, contradicts it if the whole interval fails, and is
neutral if rounding leaves it open. No model takes part. Events are only added; the current
status is the last event's.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from itertools import takewhile
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import Engine, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import bindparam

from weekly_intel.analyze.config import Key, MetricsConfig
from weekly_intel.db.knowledge import knowledge_transaction
from weekly_intel.publish.format import format_value

Judgment = Literal["supports", "contradicts", "neutral"]
SUPPORTED_AFTER = 4  # supporting quarters in a row
REJECTED_AFTER = 2  # contradicting quarters in a row


class HypothesisConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]*$")]
    ticker: str
    statement: str = Field(min_length=1)
    mechanism: str = Field(min_length=1)
    metric: Key
    comparison: Literal["above", "below"]
    threshold: Decimal
    since: date

    @property
    def test(self) -> dict[str, str]:
        return {
            "metric": self.metric,
            "comparison": self.comparison,
            "threshold": str(self.threshold),
            "since": self.since.isoformat(),
        }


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
    if unknown := {h.metric for h in found} - {m.key for m in metrics.metrics}:
        raise ValueError(f"hypotheses name unknown metrics {sorted(unknown)}")
    return found


def judge(
    low: Decimal, high: Decimal, comparison: Literal["above", "below"], threshold: Decimal
) -> Judgment:
    if low <= threshold <= high:
        return "neutral"
    return "supports" if (low > threshold) == (comparison == "above") else "contradicts"


def status_after(previous: str, judgments: Sequence[Judgment]) -> str:
    """The status after the last of ``judgments`` (one per quarter, in order)."""
    if judgments[-1] == "neutral":
        return previous
    streak = _run_length(judgments)
    if judgments[-1] == "supports":
        return "supported" if streak >= SUPPORTED_AFTER else "strengthening"
    if streak < REJECTED_AFTER:
        return "weakening"
    before = judgments[:-streak]
    was_supported = (
        bool(before) and before[-1] == "supports" and _run_length(before) >= SUPPORTED_AFTER
    )
    return "reversed" if was_supported else "unsupported"


def _run_length(judgments: Sequence[Judgment]) -> int:
    """How many judgments at the end are the same."""
    return sum(1 for _ in takewhile(lambda j: j == judgments[-1], reversed(judgments)))


def review_hypotheses(
    engine: Engine, hypotheses: Sequence[HypothesisConfig], metrics: MetricsConfig, *, run_id: int
) -> int:
    """Store new hypotheses and judge new quarters; return the number of events added."""
    added = 0
    for hypothesis in hypotheses:
        with knowledge_transaction(engine, run_id=run_id, stage="hypotheses") as change_set:
            connection = change_set.connection
            stored = connection.execute(
                text("SELECT id, statement, test FROM hypothesis WHERE slug = :s"),
                {"s": hypothesis.slug},
            ).one_or_none()
            if stored is None:
                identity = connection.execute(
                    text(
                        "INSERT INTO hypothesis (slug, statement, mechanism, company_id, test, "
                        "created_change_set_id) SELECT :slug, :statement, :mechanism, id, :test, "
                        ":cs FROM company WHERE ticker = :ticker RETURNING id"
                    ).bindparams(bindparam("test", type_=JSONB)),
                    {
                        **hypothesis.model_dump(
                            include={"slug", "statement", "mechanism", "ticker"}
                        ),
                        "test": hypothesis.test,
                        "cs": change_set.id,
                    },
                ).scalar_one()
                connection.execute(
                    _EVENT, _event(identity, "emerging", None, None, "Added.", change_set.id)
                )
                added += 1
            elif (stored[1], stored[2]) != (hypothesis.statement, hypothesis.test):
                raise HypothesisChangedError(
                    f"{hypothesis.slug} changed; add a new hypothesis with a new slug instead"
                )
            else:
                identity = stored[0]
            quarters = connection.execute(
                text(
                    "SELECT m.id, m.value, m.value_low, m.value_high, p.fiscal_year, "
                    "p.fiscal_quarter, EXISTS (SELECT 1 FROM hypothesis_event e "
                    "  WHERE e.hypothesis_id = h.id AND e.metric_value_id = m.id) "
                    "FROM metric_value m JOIN fiscal_period p ON p.id = m.period_id "
                    "JOIN hypothesis h ON h.id = :h AND h.company_id = m.company_id "
                    "WHERE m.metric_key = :m AND m.state = 'present' "
                    "AND m.ended_change_set_id IS NULL AND p.end_date >= :since "
                    "ORDER BY p.end_date"
                ),
                {"h": identity, "m": hypothesis.metric, "since": hypothesis.since},
            ).all()
            status = connection.execute(
                text(
                    "SELECT to_status FROM hypothesis_event WHERE hypothesis_id = :h "
                    "ORDER BY id DESC LIMIT 1"
                ),
                {"h": identity},
            ).scalar_one()
            metric = metrics.metric(hypothesis.metric)
            judgments: list[Judgment] = []
            for metric_id, value, low, high, year, quarter, known in quarters:
                judgment = judge(low, high, hypothesis.comparison, hypothesis.threshold)
                judgments.append(judgment)
                if known:
                    continue
                status = status_after(status, judgments)
                explanation = (
                    f"Q{quarter} FY{year}: {metric.name} "
                    f"{format_value(value, metric.unit)}, test: {hypothesis.comparison} "
                    f"{format_value(hypothesis.threshold, metric.unit)}."
                )
                connection.execute(
                    _EVENT,
                    _event(identity, status, judgment, metric_id, explanation, change_set.id),
                )
                added += 1
    return added


_EVENT = text(
    "INSERT INTO hypothesis_event (hypothesis_id, to_status, judgment, metric_value_id, "
    "explanation, created_change_set_id) VALUES (:h, :status, :judgment, :m, :why, :cs)"
)


def _event(
    hypothesis: int,
    status: str,
    judgment: Judgment | None,
    metric_value: int | None,
    explanation: str,
    change_set: int,
) -> dict[str, object]:
    return {
        "h": hypothesis,
        "status": status,
        "judgment": judgment,
        "m": metric_value,
        "why": explanation,
        "cs": change_set,
    }
