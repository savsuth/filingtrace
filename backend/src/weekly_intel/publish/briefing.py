"""Stage ``briefing``: one stored revision per week and content, with every claim's evidence."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import Connection, Engine, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import bindparam

from weekly_intel.analyze.comparison import ComparisonConfig
from weekly_intel.analyze.config import MetricsConfig
from weekly_intel.db.knowledge import knowledge_point
from weekly_intel.llm.gateway import ModelGateway
from weekly_intel.publish.basis import describe, warnings
from weekly_intel.publish.claims import Statement, outline, write_statements
from weekly_intel.publish.factsheet import build_fact_sheet
from weekly_intel.publish.format import count_of
from weekly_intel.publish.words import span
from weekly_intel.reason.synthesis import synthesize

BRIEFING_VERSION = "briefing/11"
BASIS_TITLE = "What this briefing is based on"
_EVIDENCE = {"M": "metric_value_id", "F": "filing_id", "H": "hypothesis_event_id", "X": "fact_id"}


@dataclass(frozen=True)
class Published:
    id: int
    week_start: date
    revision: int
    markdown: str
    created: bool


def publish_briefing(
    engine: Engine,
    config: MetricsConfig,
    week_start: date,
    *,
    run_id: int,
    gateway: ModelGateway | None = None,
    comparison: ComparisonConfig | None = None,
) -> Published:
    """Write the week's briefing, or return the stored one if nothing it says would change."""
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        # One snapshot, so the sheet and its knowledge point cannot disagree.
        known_seq = knowledge_point(connection)
        sheet = build_fact_sheet(connection, config, week_start, comparison)
    mode = "deterministic" if gateway is None else "ai"
    content = json.dumps(
        [BRIEFING_VERSION, mode, gateway.simulated if gateway else None, sheet], sort_keys=True
    )
    content_sha256 = hashlib.sha256(content.encode()).hexdigest()
    with engine.connect() as connection:
        stored = connection.execute(
            text(
                "SELECT id, revision, markdown FROM briefing "
                "WHERE week_start = :w AND content_sha256 = :h"
            ),
            {"w": week_start, "h": content_sha256},
        ).one_or_none()
    if stored is not None:
        return Published(stored[0], week_start, stored[1], stored[2], created=False)
    statements = write_statements(sheet)
    call_id, model, dropped, simulated = None, None, 0, False
    if gateway is not None:
        synthesis = synthesize(gateway, sheet, run_id=run_id)
        statements += synthesis.statements
        call_id, model = synthesis.call_id, synthesis.model
        dropped, simulated = synthesis.dropped, gateway.simulated
    with engine.begin() as connection:
        revision = connection.execute(
            text("SELECT coalesce(max(revision), 0) + 1 FROM briefing WHERE week_start = :w"),
            {"w": week_start},
        ).scalar_one()
        markdown = render_markdown(
            sheet,
            statements,
            revision=revision,
            known_seq=known_seq,
            model=model,
            dropped=dropped,
            simulated=simulated,
        )
        briefing_id = connection.execute(
            text(
                "INSERT INTO briefing (week_start, revision, knowledge_seq, mode, is_synthetic, "
                "is_provisional, run_id, llm_call_id, fact_sheet, content_sha256, markdown, "
                "dropped_claims) VALUES (:w, :revision, :seq, :mode, :synthetic, :provisional, "
                ":run, :call, :sheet, :sha, :markdown, :dropped) RETURNING id"
            ).bindparams(bindparam("sheet", type_=JSONB)),
            {
                "w": week_start,
                "revision": revision,
                "seq": known_seq,
                "mode": mode,
                "synthetic": sheet["is_synthetic"],
                "provisional": sheet["is_provisional"],
                "run": run_id,
                "call": call_id,
                "sheet": sheet,
                "sha": content_sha256,
                "markdown": markdown,
                "dropped": dropped,
            },
        ).scalar_one()
        _store_claims(connection, briefing_id, statements)
    return Published(briefing_id, week_start, revision, markdown, created=True)


def _store_claims(
    connection: Connection, briefing_id: int, statements: Sequence[Statement]
) -> None:
    positions: dict[int, int] = {}
    for statement in statements:
        positions[statement.section] = positions.get(statement.section, 0) + 1
        claim_id = connection.execute(
            text(
                "INSERT INTO claim (briefing_id, section, position, label, author, confidence, "
                "company_id, text) VALUES (:b, :section, :position, :label, :author, "
                ":confidence, (SELECT id FROM company WHERE ticker = :ticker), :text) RETURNING id"
            ),
            {
                "b": briefing_id,
                "section": statement.section,
                "position": positions[statement.section],
                "label": statement.label,
                "author": statement.author,
                "confidence": statement.confidence,
                "ticker": statement.ticker,
                "text": statement.text,
            },
        ).scalar_one()
        targets = dict.fromkeys(statement.evidence)  # each cited once, in order
        for position, identity in enumerate(targets, start=1):
            column = _EVIDENCE[identity[0]]
            connection.execute(
                text(
                    f"INSERT INTO claim_evidence (claim_id, position, {column}) "  # noqa: S608
                    "VALUES (:c, :p, :target)"
                ),
                {"c": claim_id, "p": position, "target": int(identity[1:])},
            )


def render_markdown(
    sheet: Mapping[str, Any],
    statements: Sequence[Statement],
    *,
    revision: int,
    known_seq: int,
    model: str | None,
    dropped: int,
    simulated: bool,
) -> str:
    lines = [f"# Weekly briefing, {span(sheet['week_start'], sheet['week_end'])}", ""]
    if sheet["is_synthetic"]:
        lines += [
            "> **SYNTHETIC DATA.** All companies and figures are fictitious. Not research.",
            "",
        ]
    if simulated:
        lines += [
            "> **SIMULATED MODEL OUTPUT.** The interpretations come from a test double, not "
            "from a model.",
            "",
        ]
    if sheet["is_provisional"]:
        lines += [
            "> **Provisional.** The rules for extracting figures are under review, or this "
            "software version has not been formally released. Figures are subject to change.",
            "",
        ]
    for warning in warnings(sheet["basis"]):
        lines += [f"> **Incomplete evidence.** {warning}", ""]
    for section, title, empty in outline(sheet):
        lines += [f"## {section}. {title}", ""]
        found = [s for s in statements if s.section == section]
        for s in found:
            confidence = f", {s.confidence} confidence" if s.confidence else ""
            lines.append(f"- [{s.label}{confidence}] {s.text} ({', '.join(s.evidence)})")
        if not found:
            lines.append(empty)
        lines.append("")
    lines += [f"## {BASIS_TITLE}", ""]
    lines += [f"- {line}" for line in describe(sheet["basis"])]
    lines += [
        "",
        "Labels: a fact is stated directly in a filing, a calculated value is derived from "
        "reported figures, and an interpretation or hypothesis is a conclusion that is not stated "
        "in a filing. A period such as July to September 2026 denotes the fiscal quarter of each "
        "company closest to it.",
        "",
        "---",
        "",
        f"Revision {revision}, knowledge point {known_seq}. "
        f"{count_of(sheet['companies_covered'], 'company')} covered.",
    ]
    if sheet["later_filings"]:
        lines.append(
            f"{count_of(sheet['later_filings'], 'later filing')} "
            f"{'was' if sheet['later_filings'] == 1 else 'were'} on record when this briefing was "
            "generated. Information contained only in later filings is not used."
        )
    lines.append(
        f"Interpretations by {'a test double' if simulated else model}; "
        f"{count_of(dropped, 'claim')} rejected by the validator."
        if model is not None
        else "Generated from recorded figures under fixed rules. No language model was used."
    )
    lines.append("This briefing does not provide investment advice.")
    return "\n".join(lines) + "\n"
