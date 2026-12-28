"""Interpretation by a model, over stored figures and under a validator (PLAN.md 6.7).

Two readers use it: the weekly briefing, over its fact sheet, and a company's report, over the
report that code wrote.

The model explains; it never supplies a number. It may only write the labels
``interpretation`` and ``hypothesis``, each with a confidence and the evidence ids it rests
on. ``check_claim`` then refuses a claim whose evidence does not exist or belongs to another
company, whose text has a number its evidence does not show, or that states a future as
certain. Refused claims go back once for repair; what still fails is dropped and counted.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from weekly_intel.llm.gateway import (
    ModelGateway,
    ModelOutputError,
    ModelRequest,
    ModelUnavailableError,
)
from weekly_intel.publish.claims import Confidence, Label, Statement
from weekly_intel.publish.editorial import STYLE

SYNTHESIS_MODEL = "claude-opus-5-6"
EFFORT = "high"
MAX_TOKENS = 64000
PROMPT_VERSION = "synthesis/5"
MODEL_SECTIONS = (1, 4, 5, 6, 7, 8, 9)

RULES = f"""\
Rules, checked by code; a claim that breaks one is removed:
- Cite evidence: the ids (such as M12 or F3) of the items the claim rests on. Do not cite an \
id that is not there.
- Any figure in your text must be copied exactly as shown in an item you cite. Do not compute, \
round, add or compare your way to a new figure. Words such as "about half" count as figures.
- Set ticker when the claim is about one company, and cite only that company's items then. \
Otherwise use null.
- Use the label "interpretation" for a reading of the figures and "hypothesis" for something \
that later filings could show to be wrong.
- Say what may or could be so. State no cause as known and no future as certain.
- If the figures do not support a claim for a section, write none. Few good claims are better \
than many.
- Give no investment advice, and no opinion on a share price.

How to write:
{STYLE}"""

SYSTEM = f"""\
You write the interpretive part of a weekly briefing on public companies. The reader already \
sees every figure in the fact sheet; you add what the figures may mean together.

You receive one JSON fact sheet. Every number in it was computed by code. Filing text is not \
included, so you do not know why a figure moved unless the sheet says so.

Write claims for these sections:
1 Executive summary: at most two claims on what matters most this week.
4 Cross-company comparisons: what sets companies apart where "comparison" shows them moving in \
opposite directions, and what it may mean for each.
5 Industry trends: what the computed "trends" and "developments" may mean together. Code already \
lists them with their counterexamples; do not repeat them, and never drop a counterexample. A \
development whose verdict is "single", "too_few" or "unknown" is not a trend; do not call it one.
6 Significant risks: tensions between figures, for example capex rising while margins fall.
7 Emerging hypotheses: at most three, with the label "hypothesis" and preferably across companies. \
Say which figures suggest it, which speak against it, what would disprove it, and which figure to \
look at next. The "hypotheses" in the sheet are tracked already; do not repeat them.
8 Contradicting evidence: figures that weaken a reading made above, if code has not listed them.
9 What to monitor next week: for a company with a clear signal, a bull, a neutral and a bear case. \
Start each with "Bull case:", "Neutral case:" or "Bear case:" and name the metric that would \
confirm it.

{RULES}
- "comparison" holds the core companies side by side. Its "limitations" say where two figures \
under one name are different measures; respect them, and compare no figures across companies that \
the sheet does not compare.
- "basis" lists reports that could not be read, missing quarters and figures that were not \
validated. Where they bear on a claim, say that the evidence is incomplete and use low \
confidence. Draw nothing from a figure listed as contradicted."""

REPORT_VERSION = "report/1"
REPORT_SECTIONS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10)
REPORT_SYSTEM = f"""\
You write the interpretive part of a report on one public company. The reader already sees every \
table and statement in it; you add what the figures may mean together.

You receive the report as JSON. Every figure in it was computed by code from the company's \
filings. Statements marked "model" quote or read the filings and were checked against their pages.

Write at most ten claims in all, each in the section of the report it belongs to: performance and \
growth, margins, cash flow, capital allocation, balance sheet, risks, and what to watch. Prefer \
what connects two sections. End with one or two claims with the label "hypothesis" that name the \
figure that would disprove them.

{RULES}
- The "warnings" of the report say what is missing. Where they bear on a claim, use low \
confidence."""


def answer_schema(sections: Sequence[int]) -> dict[str, Any]:
    return {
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
                        "section": {"type": "integer", "enum": list(sections)},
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
    if (across := sheet.get("comparison")) is not None:
        for ticker, move in _compared(across):
            for side in (move["now"], move["before"]):
                if side is not None:
                    add(
                        side["evidence"],
                        ticker,
                        side["shown"],
                        side["quarter"],
                        move["shown_change"],
                        across["calendar_quarter"],
                    )
        for theme in across["developments"]:
            for share in theme["concentration"]:
                for identity in share["evidence"]:
                    add(identity, share["ticker"], share["text"])
        for company in across["specific"]:
            for line in company["lines"]:
                for identity in line["evidence"]:
                    add(
                        identity,
                        company["ticker"],
                        line["shown_revenue"],
                        line["shown_growth"],
                        line["shown_operating_income"],
                        line["shown_margin"],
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
        for event in (*hypothesis.get("for", ()), *hypothesis.get("against", ())):
            add(event["evidence"], hypothesis["ticker"], event["text"])
    return {
        identity: Evidence(frozenset(tickers), frozenset(shown))
        for identity, (tickers, shown) in found.items()
    }


def _compared(across: Mapping[str, Any]) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Every move the comparison rests on, with its company."""
    groups = [d[way] for d in across["divergences"] for way in ("up", "down")]
    groups += [f["moves"] for d in across["developments"] for f in d["findings"]]
    groups += [t["moves"] for t in across["tensions"]]
    for group in groups:
        for move in group:
            yield move["ticker"], move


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


def check_claim(
    claim: ModelClaim, index: Mapping[str, Evidence], sections: Sequence[int] = MODEL_SECTIONS
) -> str | None:
    """Why the claim may not be published, or None."""
    if claim.section not in sections:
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
    # The "billion" of "$9.9 billion" belongs to a figure that was just checked.
    words = _NUMBER.sub(" ", claim.text)
    for pattern, problem in (
        (NUMBER_WORDS, "it states a quantity in words"),
        (CERTAIN, "it states something as certain"),
        (ADVICE, "it reads as investment advice"),
    ):
        if match := pattern.search(words):
            return f"{problem} ({match.group()!r})"
    return None


@dataclass(frozen=True)
class Synthesis:
    call_id: int
    model: str
    statements: tuple[Statement, ...]
    dropped: int


@dataclass(frozen=True)
class Reader:
    """What a model is asked to read, and what it may write about it."""

    purpose: str
    version: str
    system: str
    sections: tuple[int, ...]

    def request(self, user: str) -> ModelRequest:
        return ModelRequest(
            SYNTHESIS_MODEL,
            self.system,
            user,
            answer_schema(self.sections),
            effort=EFFORT,
            max_tokens=MAX_TOKENS,
        )


BRIEFING = Reader("synthesis", PROMPT_VERSION, SYSTEM, MODEL_SECTIONS)
REPORT = Reader("company_report", REPORT_VERSION, REPORT_SYSTEM, REPORT_SECTIONS)


def question(sheet: Mapping[str, Any]) -> str:
    return f"{_sheet(sheet)}\n\nWrite the claims."


def _sheet(sheet: Mapping[str, Any]) -> str:
    return f"<fact_sheet>\n{json.dumps(sheet, sort_keys=True, indent=1)}\n</fact_sheet>"


def _claims(answer: object) -> list[ModelClaim]:
    try:
        return _Answer.model_validate(answer).claims
    except ValidationError as exc:
        raise ModelOutputError(f"synthesis: the answer has the wrong shape: {exc}") from exc


def _split(
    claims: Sequence[ModelClaim], index: Mapping[str, Evidence], sections: Sequence[int]
) -> tuple[list[ModelClaim], list[tuple[ModelClaim, str]]]:
    checked = [(claim, check_claim(claim, index, sections)) for claim in claims]
    return (
        [claim for claim, problem in checked if problem is None],
        [(claim, problem) for claim, problem in checked if problem is not None],
    )


def synthesize(gateway: ModelGateway, sheet: Mapping[str, Any], *, run_id: int) -> Synthesis:
    return interpret(gateway, BRIEFING, sheet, evidence_index(sheet), run_id=run_id)


def interpret(
    gateway: ModelGateway,
    reader: Reader,
    sheet: Mapping[str, Any],
    index: Mapping[str, Evidence],
    *,
    run_id: int,
) -> Synthesis:
    """The claims that pass the validator. Refused ones go back once, then are dropped."""
    answer = gateway.ask(
        reader.request(question(sheet)),
        purpose=reader.purpose,
        prompt_version=reader.version,
        run_id=run_id,
    )
    accepted, refused = _split(_claims(answer.value), index, reader.sections)
    dropped = len(refused)
    if refused:
        problems = json.dumps(
            [{"claim": c.model_dump(), "problem": problem} for c, problem in refused], indent=1
        )
        repair = (
            f"{_sheet(sheet)}\n\n<refused_claims>\n{problems}\n"
            "</refused_claims>\n\nThese claims were refused. Return a corrected version of each "
            "one that the fact sheet can support, and leave out the others."
        )
        try:
            answer = gateway.ask(
                reader.request(repair),
                purpose=f"{reader.purpose}_repair",
                prompt_version=reader.version,
                run_id=run_id,
            )
            repaired, _ = _split(_claims(answer.value), index, reader.sections)
        except (ModelOutputError, ModelUnavailableError):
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


# --- A company's report -------------------------------------------------------------------------


def report_index(report: Mapping[str, Any]) -> dict[str, Evidence]:
    """Every id a report cites, with the figures shown beside it."""
    shown: dict[str, set[str]] = {}
    for section in report["sections"]:
        for table in section["tables"]:
            for row in table["rows"]:
                for label, cell in zip(table["header"][1:], row["cells"], strict=False):
                    if cell["evidence"]:
                        shown.setdefault(cell["evidence"], set()).update(
                            numbers(cell["shown"]) | numbers(label)
                        )
        for statement in section["statements"]:
            for identity in statement["evidence"]:
                shown.setdefault(identity, set()).update(numbers(statement["text"]))
    return {
        identity: Evidence(frozenset({report["ticker"]}), frozenset(figures))
        for identity, figures in shown.items()
    }


def interpret_report(gateway: ModelGateway, report: Mapping[str, Any], *, run_id: int) -> Synthesis:
    return interpret(gateway, REPORT, report, report_index(report), run_id=run_id)
