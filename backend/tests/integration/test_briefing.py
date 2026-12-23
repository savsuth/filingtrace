"""The weekly briefing: stored, evidenced, repeatable, and honest about what it is."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.integration.helpers import scalar
from weekly_intel.llm.gateway import ModelGateway, ModelOutputError, ModelReply, ModelRequest
from weekly_intel.pipeline import Pipeline, last_full_week
from weekly_intel.publish.basis import describe, warnings

pytestmark = pytest.mark.db

WEEK = date(2026, 12, 14)
OTHER_WEEK = date(2026, 11, 2)


def test_the_briefing_is_stored_with_evidence_for_every_claim(computed: Pipeline) -> None:
    briefing = computed.briefing(WEEK)

    with computed.engine.connect() as connection:
        row = (
            connection.execute(text("SELECT * FROM briefing WHERE id = :b"), {"b": briefing.id})
            .mappings()
            .one()
        )
        without = connection.execute(
            text(
                "SELECT count(*) FROM claim c WHERE c.briefing_id = :b AND NOT EXISTS "
                "(SELECT 1 FROM claim_evidence e WHERE e.claim_id = c.id)"
            ),
            {"b": briefing.id},
        ).scalar_one()
        authors = set(
            connection.execute(
                text("SELECT DISTINCT author || ':' || label FROM claim WHERE briefing_id = :b"),
                {"b": briefing.id},
            ).scalars()
        )
    assert (row["mode"], row["llm_call_id"]) == ("deterministic", None)
    assert row["is_synthetic"]
    assert row["is_provisional"]
    assert "SYNTHETIC DATA" in row["markdown"]
    assert "No language model was used" in row["markdown"]
    assert without == 0
    assert authors == {"code:fact", "code:calculated"}


def test_the_same_week_and_content_is_published_once(computed: Pipeline) -> None:
    first = computed.briefing(WEEK)
    again = computed.briefing(WEEK)

    assert (again.id, again.created) == (first.id, False)


def test_a_week_without_filings_says_so(computed: Pipeline) -> None:
    briefing = computed.briefing(date(2026, 7, 6))

    assert "No filings were accepted this week." in briefing.markdown


def test_an_unreadable_filing_is_reported_as_missing(computed: Pipeline) -> None:
    with computed.engine.connect() as connection:
        accepted = connection.execute(
            text(
                "SELECT (f.accepted_at AT TIME ZONE 'UTC')::date FROM filing f "
                "JOIN fact_extraction e ON e.filing_id = f.id WHERE e.status = 'failed'"
            )
        ).scalar_one()
    monday = date.fromordinal(accepted.toordinal() - accepted.weekday())

    assert "missing, not zero" in computed.briefing(monday).markdown


def test_the_briefing_says_what_it_rests_on(computed: Pipeline) -> None:
    before = computed.briefing(WEEK)
    computed.validate(computed.config_dir.parent / "filings")
    after = computed.briefing(WEEK)

    assert "ZELMS: no figure was checked against a printed statement." in before.markdown
    assert after.revision == before.revision + 1  # a new conclusion is new content
    top, _, rest = after.markdown.partition("## 1.")
    assert "Incomplete evidence" in top
    assert "1 stored report(s) could not be used (ZELMS)" in top
    basis = rest.partition("## What this briefing rests on")[2]
    assert "Elm Systems (synthetic): the 10-Q for the period ended 2026-07-31 is not read" in basis
    assert "Birch Silicon (synthetic): the 10-Q for the period ended 2026-05-02 was read" in basis
    assert "ZALDR: 16 figure(s) agreeing with invented statements." in basis
    assert "validated against" not in basis


def test_quarters_companies_and_contradictions_are_disclosed() -> None:
    basis: dict[str, Any] = {
        "without_filings": ["AAA"],
        "unread": [],
        "partial": [],
        "missing_quarters": [{"ticker": "BBB", "quarters": ["Q2 FY2026"]}],
        "validation": [
            {"ticker": "BBB", "figures": {"validated": ["revenue"], "contradicted": ["net income"]}}
        ],
    }
    assert [w.split(".")[0] for w in warnings(basis)] == [
        "Reports are missing between others already stored (BBB)",
        "Printed statements contradict these figures: BBB net income",
    ]
    assert describe(basis) == [
        "BBB: no report is stored for Q2 FY2026.",
        "BBB: 1 figure(s) contradicted by the printed statement (net income); "
        "1 figure(s) validated against printed statements.",
        "Nothing is stored for AAA.",
    ]


def test_a_quarter_nobody_filed_is_named(fresh: Pipeline) -> None:
    root = fresh.config_dir.parent / "filings"
    for company in root.iterdir():
        for package in company.iterdir():
            keep = company.name == "9999999901" and not package.name.endswith("-000006")
            if not keep:
                shutil.rmtree(package)
    fresh.ingest(root, today=date(2026, 12, 21))
    fresh.extract()
    fresh.compute()

    markdown = fresh.briefing(WEEK).markdown
    assert "Reports are missing between others already stored (ZALDR)" in markdown
    assert "ZALDR: no report is stored for Q2 FY2025." in markdown
    assert "Nothing is stored for ZBRCH, ZCEDR, ZDOGW, ZELMS, ZFIRB." in markdown


def test_a_week_starts_on_a_monday(computed: Pipeline) -> None:
    with pytest.raises(ValueError, match="not a Monday"):
        computed.briefing(date(2026, 12, 15))
    assert last_full_week(date(2026, 12, 21)) == WEEK
    assert last_full_week(date(2026, 12, 20)) == date(2026, 12, 7)


def test_a_published_briefing_cannot_be_changed(computed: Pipeline) -> None:
    briefing = computed.briefing(WEEK)

    with (
        pytest.raises(IntegrityError, match="immutable"),
        computed.engine.begin() as connection,
    ):
        connection.execute(
            text("UPDATE briefing SET markdown = 'x' WHERE id = :b"), {"b": briefing.id}
        )


# --- With a model. Every reply here comes from this file: no request leaves the machine. -------


class Double:
    """Answers with what ``write`` makes of the fact sheet in the prompt."""

    def __init__(
        self, write: Callable[[dict[str, Any], int], list[dict[str, Any]]], stop: str = "end_turn"
    ) -> None:
        self.write, self.stop = write, stop
        self.requests: list[ModelRequest] = []

    def __call__(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        sheet = json.loads(request.user.split("<fact_sheet>")[1].split("</fact_sheet>")[0])
        claims = self.write(sheet, len(self.requests))
        return ModelReply("test-double", self.stop, json.dumps({"claims": claims}), 100, 50)


def claim(sheet: dict[str, Any], text: str, **changes: Any) -> dict[str, Any]:
    signal = sheet["signals"][0]
    return {
        "section": 6,
        "label": "interpretation",
        "ticker": signal["ticker"],
        "confidence": "low",
        "text": text.format(now=signal["now"]["shown"]),
        "evidence": [signal["now"]["evidence"]],
        **changes,
    }


def test_supported_claims_are_stored_and_the_rest_dropped(computed: Pipeline) -> None:
    def write(sheet: dict[str, Any], call: int) -> list[dict[str, Any]]:
        if call == 2:  # the repair round fixes one of the two refused claims
            return [claim(sheet, "Repaired: {now} may point to cost pressure.")]
        return [
            claim(sheet, "At {now}, pressure on costs may be building."),
            claim(sheet, "It may reach 99.9% soon."),
            claim(sheet, "It rests on nothing.", evidence=["M999999"]),
        ]

    double = Double(write)
    gateway = ModelGateway(computed.engine, double, simulated=True)

    briefing = computed.briefing(WEEK, gateway=gateway)

    assert len(double.requests) == 2
    assert "99.9%" in double.requests[1].user  # the refusal goes back with its reason
    assert "99.9%" not in briefing.markdown
    assert "Repaired: " in briefing.markdown
    assert "SIMULATED MODEL OUTPUT" in briefing.markdown
    assert "1 claim(s) dropped" in briefing.markdown
    with computed.engine.connect() as connection:
        call = connection.execute(
            text(
                "SELECT l.model_requested, l.model_returned, l.prompt_version, l.simulated, "
                "l.input_tokens, b.dropped_claims FROM briefing b "
                "JOIN llm_call l ON l.id = b.llm_call_id WHERE b.id = :b"
            ),
            {"b": briefing.id},
        ).one()
    assert tuple(call) == ("claude-opus-5-6", "test-double", "synthesis/2", True, 100, 1)

    again = computed.briefing(WEEK, gateway=gateway)
    assert again.id == briefing.id
    assert len(double.requests) == 2  # nothing is asked twice


@pytest.mark.parametrize("stop", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_an_unusable_answer_publishes_nothing(computed: Pipeline, stop: str) -> None:
    def write(sheet: dict[str, Any], _: int) -> list[dict[str, Any]]:
        return [claim(sheet, "Cut sh")]

    count = "SELECT (SELECT count(*) FROM briefing) + (SELECT count(*) FROM llm_call)"
    before = scalar(computed.engine, count)

    with pytest.raises(ModelOutputError, match=stop):
        computed.briefing(
            OTHER_WEEK, gateway=ModelGateway(computed.engine, Double(write, stop), simulated=True)
        )

    assert scalar(computed.engine, count) == before


def test_the_database_refuses_a_fact_written_by_a_model(computed: Pipeline) -> None:
    briefing = computed.briefing(WEEK)

    with pytest.raises(IntegrityError), computed.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO claim (briefing_id, section, position, label, author, confidence, "
                "text) VALUES (:b, 1, 99, 'calculated', 'model', NULL, 'Revenue was $1.')"
            ),
            {"b": briefing.id},
        )


def test_hypotheses_carry_their_history(computed: Pipeline) -> None:
    with computed.engine.connect() as connection:
        history = {
            row.slug: row.statuses
            for row in connection.execute(
                text(
                    "SELECT h.slug, array_agg(e.to_status ORDER BY e.id) AS statuses "
                    "FROM hypothesis h JOIN hypothesis_event e ON e.hypothesis_id = h.id "
                    "GROUP BY h.slug"
                )
            )
        }

    assert history["alder-growth-persists"][0] == "emerging"
    assert history["alder-growth-persists"][-1] == "supported"
    assert history["birch-margin-holds"][-1] in ("unsupported", "reversed")
