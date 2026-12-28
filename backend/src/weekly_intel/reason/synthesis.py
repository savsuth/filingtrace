"""Interpretation by a model, over the fact sheet and under a validator (PLAN.md 6.7).

The model explains; it never supplies a number. It may only write the labels
``interpretation`` and ``hypothesis``, each with a confidence and the evidence ids it rests
on. ``check_claim`` then refuses a claim whose evidence does not exist or belongs to another
company, whose text has a number its evidence does not show, or that states a future as
certain. Refused claims go back once for repair; what still fails is dropped and counted.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from weekly_intel.llm.gateway import ModelGateway, ModelOutputError, ModelRequest
from weekly_intel.publish.claims import Confidence, Label, Statement
from weekly_intel.publish.editorial import STYLE

SYNTHESIS_MODEL = "claude-opus-5-6"
PROMPT_VERSION = "synthesis/4"
MODEL_SECTIONS = (1, 4, 6, 8)

SYSTEM = f"""\
You write the interpretive part of a weekly briefing on public companies. The reader already \
sees every figure in the fact sheet; you add what the figures may mean together.

You receive one JSON fact sheet. Every number in it was computed by code. Filing text is not \
included, so you do not know why a figure moved unless the sheet says so.

Write claims for these sections:
1 Executive summary: at most two claims on what matters most this week.
4 Cross-company and industry trends: what the computed "trends" may mean together. Code already \
lists them with their counterexamples; do not repeat them, and never drop a counterexample.
6 Risks and anomalies: tensions between figures, for example capex rising while margins fall.
8 Scenarios: for a company with a clear signal, a bull, a neutral and a bear case. Start each \
with "Bull case:", "Neutral case:" or "Bear case:" and name the metric that would confirm it.

Rules, checked by code; a claim that breaks one is removed:
- Cite evidence: the ids (such as M12 or F3) of the items the claim rests on. Do not cite an \
id that is not in the sheet.
- Any figure in your text must be copied exactly as shown in an item you cite. Do not compute, \
round, add or compare your way to a new figure. Words such as "about half" count as figures.
- Set ticker when the claim is about one company, and cite only that company's items then. \
Otherwise use null.
- Use the label "interpretation" for a reading of the figures and "hypothesis" for something \
that later filings could show to be wrong.
- Say what may or could be so. State no cause as known and no future as certain.
- If the sheet does not support a claim for a section, write none. Few good claims are better \
than many.
- "basis" lists reports that could not be read, missing quarters and figures that were not \
validated. Where they bear on a claim, say that the evidence is incomplete and use low \
confidence. Draw nothing from a figure listed as contradicted.
- Give no investment advice, and no opinion on a share price.

How to write:
{STYLE}"""

SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["claims"],
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["section", "label", "ticker", "confidence", "text", "evidence"],
                "properties": {
                    "section": {"type": "integer", "enum": list(MODEL_SECTIONS)},
                    "label": {"type": "string", "enum": ["interpretation", "hypothesis"]},
                    "ticker": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                    "text": {"type": "string"},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                },
            },
        }
    },
}


class ModelClaim(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    section: int
    label: Label
    ticker: str | None
    confidence: Confidence
    text: str = Field(min_length=1)
    evidence: tuple[str, ...]


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[ModelClaim]


@dataclass(frozen=True)
class Evidence:
    tickers: frozenset[str]
    shown: frozenset[str]  # figures and labels a claim citing this item may repeat


def evidence_index(sheet: Mapping[str, Any]) -> dict[str, Evidence]:
    """Every citable id, with the company it belongs to and the figures shown beside it."""
    found: dict[str, tuple[set[str], set[str]]] = {}

    def add(identity: str, ticker: str, *texts: str | None) -> None:
        tickers, shown = found.setdefault(identity, (set(), set()))
        tickers.add(ticker)
        shown.update(number for value in texts if value for number in numbers(value))

    for filing in sheet["filings"]:
        add(
            filing["evidence"],
            filing["ticker"],
            filing["form"],
            filing["period_end"],
            filing["accepted_at"][:10],
        )
    for company in sheet["companies"]:
        for metric in company["metrics"]:
            add(metric["evidence"], company["ticker"], metric["shown"], metric["quarter"])
    for signal in sheet["signals"]:
        for side in ("now", "before"):
            item = signal[side]
            if item is None:
                continue
            add(
                item["evidence"],
                signal["ticker"],
                item["shown"],
                item["quarter"],
                signal["shown_change"],
            )
    for trend in sheet["trends"]:
        for move in (*trend["agreeing"], *trend["counterexamples"]):
            for item in (move["now"], move["before"]):
                if item is not None:
                    add(
                        item["evidence"],
                        move["ticker"],
                        item["shown"],
                        item["quarter"],
                        move["shown_change"],
                        trend["calendar_quarter"],
                    )
    for change in sheet["restatements"]:
        for identity in (change["evidence"], *change["facts"]):
            add(identity, change["ticker"], change["before"], change["after"], change["period"])
    for company in sheet["companies"]:
        for segment in company["segments"]["segments"] if company["segments"] else ():
            for identity in segment["evidence"]:
                add(
                    identity,
                    company["ticker"],
                    segment["shown_revenue"],
                    segment["shown_growth"],
                )
    for table in sheet["peers"]:
        for row in table["rows"]:
            add(
                row["evidence"],
                row["ticker"],
                row["shown"],
                row["quarter"],
                table["calendar_quarter"],
                table["shown_median"],
            )
    for event in sheet["upcoming"]:
        add(event["evidence"], event["ticker"], event["form"], event["estimated_date"])
    for hypothesis in sheet["hypotheses"]:
        add(
            hypothesis["evidence"],
            hypothesis["ticker"],
            hypothesis["statement"],
            hypothesis["explanation"],
            hypothesis["reason"],
            hypothesis["test"],
        )
        for event in hypothesis["this_week"]:
            add(event["evidence"], hypothesis["ticker"], event["explanation"])
    return {
        identity: Evidence(frozenset(tickers), frozenset(shown))
        for identity, (tickers, shown) in found.items()
    }


# A number with its sign, currency and scale, so "5%" never passes for "$5 million".
_NUMBER = re.compile(
    r"[-\u2212]?\$?\d[\d,]*(?:\.\d+)?(?:\s?(?:%|percent(?:age points?)?|pp|bps|basis points|"
    r"million|billion|trillion|x\b|times))?",
    re.IGNORECASE,
)
NUMBER_WORDS = re.compile(
    r"\b(half|halv\w+|doubl\w+|tripl\w+|quadrupl\w+|twice|thrice|third of|quarter of|"
    r"two|three|four|five|six|seven|eight|nine|ten|dozen|hundred|thousand|million|billion)\b",
    re.IGNORECASE,
)
CERTAIN = re.compile(
    r"\b(will|shall|certain(ly)?|definitely|guarantee[sd]?|undoubtedly|inevitabl[ey]|"
    r"proves?|proven|must)\b",
    re.IGNORECASE,
)
ADVICE = re.compile(
    r"\b(buy|sell|overweight|underweight|undervalued|overvalued|price target)\b", re.IGNORECASE
)


def numbers(value: str) -> set[str]:
    return {
        re.sub(r"\s+", " ", match.group().replace("\u2212", "-")).strip().lower()
        for match in _NUMBER.finditer(value)
    }


def check_claim(claim: ModelClaim, index: Mapping[str, Evidence]) -> str | None:
    """Why the claim may not be published, or None."""
    if claim.section not in MODEL_SECTIONS:
        return f"section {claim.section} is not written by a model"
    if claim.label not in ("interpretation", "hypothesis"):
        return f"a model may not label a claim {claim.label!r}"
    if not claim.evidence:
        return "it cites no evidence"
    if unknown := sorted(set(claim.evidence) - set(index)):
        return f"it cites ids that are not in the fact sheet: {', '.join(unknown)}"
    cited = [index[identity] for identity in claim.evidence]
    if claim.ticker is not None and any(claim.ticker not in e.tickers for e in cited):
        return f"it is about {claim.ticker} but cites another company's evidence"
    allowed = {figure for e in cited for figure in e.shown}
    if invented := sorted(numbers(claim.text) - allowed):
        return f"its cited evidence does not show: {', '.join(invented)}"
    for pattern, problem in (
        (NUMBER_WORDS, "it states a quantity in words"),
        (CERTAIN, "it states something as certain"),
        (ADVICE, "it reads as investment advice"),
    ):
        if match := pattern.search(claim.text):
            return f"{problem} ({match.group()!r})"
    return None


@dataclass(frozen=True)
class Synthesis:
    call_id: int
    model: str
    statements: tuple[Statement, ...]
    dropped: int


def _request(user: str) -> ModelRequest:
    return ModelRequest(SYNTHESIS_MODEL, SYSTEM, user, SCHEMA, effort="high", max_tokens=32000)


def _claims(answer: object) -> list[ModelClaim]:
    try:
        return _Answer.model_validate(answer).claims
    except ValidationError as exc:
        raise ModelOutputError(f"synthesis: the answer has the wrong shape: {exc}") from exc


def _split(
    claims: Sequence[ModelClaim], index: Mapping[str, Evidence]
) -> tuple[list[ModelClaim], list[tuple[ModelClaim, str]]]:
    checked = [(claim, check_claim(claim, index)) for claim in claims]
    return (
        [claim for claim, problem in checked if problem is None],
        [(claim, problem) for claim, problem in checked if problem is not None],
    )


def synthesize(gateway: ModelGateway, sheet: Mapping[str, Any], *, run_id: int) -> Synthesis:
    index = evidence_index(sheet)
    fact_sheet = json.dumps(sheet, sort_keys=True, indent=1)
    question = f"<fact_sheet>\n{fact_sheet}\n</fact_sheet>\n\nWrite the claims."
    answer = gateway.ask(
        _request(question), purpose="synthesis", prompt_version=PROMPT_VERSION, run_id=run_id
    )
    accepted, refused = _split(_claims(answer.value), index)
    dropped = len(refused)
    if refused:
        problems = json.dumps(
            [{"claim": c.model_dump(), "problem": problem} for c, problem in refused], indent=1
        )
        repair = (
            f"<fact_sheet>\n{fact_sheet}\n</fact_sheet>\n\n<refused_claims>\n{problems}\n"
            "</refused_claims>\n\nThese claims were refused. Return a corrected version of each "
            "one that the fact sheet can support, and leave out the others."
        )
        try:
            answer = gateway.ask(
                _request(repair),
                purpose="synthesis_repair",
                prompt_version=PROMPT_VERSION,
                run_id=run_id,
            )
            repaired, _ = _split(_claims(answer.value), index)
        except ModelOutputError:
            repaired = []  # the accepted claims stand; every refused one counts as dropped
        repaired = repaired[: len(refused)]
        accepted += repaired
        dropped -= len(repaired)
    return Synthesis(
        answer.call_id,
        answer.model,
        tuple(
            Statement(
                c.section, c.label, c.text, c.evidence, c.ticker, c.confidence, author="model"
            )
            for c in accepted
        ),
        dropped,
    )
