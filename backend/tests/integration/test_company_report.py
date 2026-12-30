"""From a printed report to a company's report, on the invented companies.

The text of the PDF is made here from the dataset's own transcription, so ``pdftotext`` is not
needed: what is tested is everything after it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text

from tests.integration import two_people
from tests.integration.helpers import scalar
from weekly_intel.api.app import create_app
from weekly_intel.db.concepts import COMPANY_CONCEPTS
from weekly_intel.db.knowledge import knowledge_transaction
from weekly_intel.llm.gateway import ModelGateway, ModelReply, ModelRequest
from weekly_intel.pipeline import Pipeline
from weekly_intel.publish import company as report_module
from weekly_intel.publish.company import (
    SECTIONS,
    CompanyNotes,
    CompanyReport,
    Interpret,
    NotesError,
    ReportTable,
    WrittenReport,
    company_report,
)
from weekly_intel.publish.editorial import style_problems
from weekly_intel.settings import Settings
from weekly_intel.synthetic.dataset import COMPANIES
from weekly_intel.validate import printed
from weekly_intel.validate.config import (
    CompanyExpectation,
    Evidence,
    ExpectedValues,
    ValidationRules,
    load_expected,
    load_rules,
)
from weekly_intel.validate.crosscheck import SEGMENTS
from weekly_intel.validate.printed import PrintedError, transcribe, write_transcription

pytestmark = pytest.mark.db
ALDER = COMPANIES[0]
OWN = f"ext.{ALDER.cik}"  # how a company's own names are stored
HEADING = (
    "        Three Months Ended            Nine Months Ended\n"
    "  Sep 30, 2026  Sep 30, 2025   Sep 30, 2026  Sep 30, 2025\n"
)
COLUMNS = [(date(y, m, 1), date(y, 9, 30)) for m in (7, 1) for y in (2026, 2025)]


def pages(given: dict[str, Any]) -> str:
    """The last report of ZALDR as the text of a PDF."""
    names = {"revenue": "Revenue", "gross_profit": "Gross profit"}
    rows: dict[str, dict[tuple[date | None, date], str]] = {}
    for v in given["values"]:
        label: str = names.get(v["figure"]) or v["label"]
        rows.setdefault(label, {})[v["start"], v["end"]] = v["printed"]
    income = [
        f"{label}   {'   '.join(values[c] for c in COLUMNS)}"
        for label, values in rows.items()
        if set(COLUMNS) <= set(values)
    ]
    now, before = ALDER.segment_revenue(10, 10), ALDER.segment_revenue(6, 10)
    split = "".join(  # as NVIDIA prints it: a table per period, a column per segment
        f"Three Months Ended Sep 30, {year}\n(In millions)\n"
        f"Revenue  {part['ComputeMember']:,}  {part['DevicesMember']:,}  {total}\n"
        for year, part, total in ((2026, now, "9,900"), (2025, before, "6,000"))
    )
    return "\f".join(
        [
            "FORM 10-Q\nFor the quarterly period ended September 30, 2026\n",
            "Consolidated Statements of Income\n(In millions)\n" + HEADING + "\n".join(income),
            "Three Months Ended\n(In millions)\nSep 30, 2026  Sep 30, 2025\n"
            "Revenue  9,900  6,000\nGross margin  64.0 %  61.6 %\n" + split,
            "Alder expects demand to stay strong and named 3 customers.",
        ]
    )


@dataclass
class Bench:
    pipeline: Pipeline
    root: Path
    rules: ValidationRules
    accession: str
    text: str
    monkeypatch: pytest.MonkeyPatch

    def read(self, text: str | None = None) -> ExpectedValues:
        content = self.text if text is None else text

        def text_of(_: Path) -> str:
            return content

        self.monkeypatch.setattr(printed, "text_of", text_of)
        (self.root / "q3.pdf").write_bytes(b"%PDF")
        with self.pipeline.engine.connect() as connection:
            expected, _ = transcribe(
                connection,
                self.accession,
                self.rules,
                self.pipeline.metrics,
                evidence=self.root,
                pdf="q3.pdf",
            )
        return expected

    def evidence(self, text: str | None = None) -> Evidence:
        write_transcription(self.read(text), self.root)
        return load_expected(self.root, self.rules)["ZALDR"]

    def report(
        self,
        evidence: Evidence | None = None,
        notes: list[dict[str, Any]] | None = None,
        interpret: Interpret | None = None,
    ) -> CompanyReport:
        given = (
            None
            if notes is None
            else CompanyNotes.model_validate(
                {
                    "ticker": "ZALDR",
                    "written_by": "a test",
                    "documents": {"10-Q": {"title": "Q3", "accession_no": self.accession}},
                    "notes": notes,
                }
            )
        )
        with self.pipeline.engine.connect() as connection:
            return company_report(
                connection,
                "ZALDR",
                config=self.pipeline.metrics,
                rules=self.rules,
                expected=evidence,
                notes=given,
                root=self.root,
                interpret=interpret,
            )


@pytest.fixture
def bench(computed: Pipeline, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    given = yaml.safe_load((computed.config_dir / "validation" / "ZALDR.yaml").read_text())
    last = given["filings"][-1]
    rules = load_rules(computed.config_dir)
    named = rules.companies["ZALDR"].model_dump(by_alias=True) | {
        "breakdowns": {SEGMENTS: {f"{OWN}:{n}Member": n for n in ("Compute", "Devices")}}
    }
    split = {**rules.companies, "ZALDR": CompanyExpectation.model_validate(named)}
    rules = rules.model_copy(update={"companies": split})
    return Bench(computed, tmp_path, rules, last["accession_no"], pages(last), monkeypatch)


def test_the_program_reads_what_the_statement_prints(bench: Bench) -> None:
    expected = bench.read()
    given = yaml.safe_load((bench.pipeline.config_dir / "validation" / "ZALDR.yaml").read_text())
    by_hand = {
        (v["figure"], v["start"], v["end"]): v["printed"] for v in given["filings"][-1]["values"]
    }
    assert expected.origin == "automated"
    found = {(v.figure, *v.span): v.printed for v in expected.filings[0].values}
    assert len(found) >= 20
    assert found.items() <= by_hand.items()

    path, new = write_transcription(expected, bench.root)
    assert new
    assert write_transcription(expected, bench.root) == (path, False)
    with pytest.raises(PrintedError, match="other content"):
        write_transcription(bench.read(bench.text.replace("9,900", "9,901")), bench.root)
    with pytest.raises(PrintedError, match="is not the 10-Q"):
        bench.read(bench.text.replace("September 30, 2026", "June 30, 2026"))


def test_a_person_s_transcription_replaces_every_automated_one(bench: Bench) -> None:
    write_transcription(bench.read(), bench.root)
    config = bench.pipeline.config_dir
    given = yaml.safe_load((config / "validation" / "ZALDR.yaml").read_text())
    last = two_people.named(given["filings"][-1], config.parent / "filings")
    by_hand = given | {
        "origin": "manual",
        "prepared_by": "First Person",
        "prepared_on": date(2026, 12, 22),
        "filings": [last],
    }
    (bench.root / "validation" / "ZALDR.yaml").write_text(yaml.safe_dump(by_hand))

    found = load_expected(bench.root, bench.rules)["ZALDR"]
    assert found.origin == "manual"
    assert [f.source.file for f in found.filings] == [last["source"]["file"]]


def test_the_report_has_its_sections_and_an_id_for_every_value(bench: Bench) -> None:
    before = scalar(bench.pipeline.engine, "SELECT count(*) FROM change_set")
    evidence = bench.evidence()
    found = bench.report(evidence)
    again = bench.report(evidence)

    assert (found.markdown, found.evidence) == (again.markdown, again.evidence)
    assert scalar(bench.pipeline.engine, "SELECT count(*) FROM change_set") == before
    titles = [line for line in found.markdown.splitlines() if line.startswith("## ")]
    assert titles[:10] == [f"## {n}. {t}" for n, t in SECTIONS.items()]
    assert "| Revenue | " in found.markdown
    assert (
        "Revenue was $9.9 billion in Q3 FY2026, up 16.5% from the previous quarter"
        in found.markdown
    )
    said = [s for section in found.written.sections for s in section.statements]
    assert said
    assert [p for s in said for p in style_problems(s.text, s.label)] == []
    now, year = ALDER.segment_revenue(10, 10), ALDER.segment_revenue(6, 10)
    growth = now["ComputeMember"] / year["ComputeMember"] - 1
    row = next(x for x in found.markdown.splitlines() if x.startswith("| Compute | "))
    assert f"| {growth * 100:.1f}% | X" in row
    assert {c.status for c in found.checks} == {"agrees"}
    assert {c.name for c in found.checks} >= {"revenue", "gross_margin", "revenue of Compute"}


def test_the_api_serves_the_report_as_written(bench: Bench) -> None:
    found = bench.report(bench.evidence())
    path = bench.root / "reports" / "zaldr" / "report.json"
    path.parent.mkdir(parents=True)
    url = bench.pipeline.engine.url.render_as_string(hide_password=False)
    settings = Settings(database_url=url, data_dir=bench.root)

    def served(report: WrittenReport) -> Any:
        path.write_text(report.model_dump_json())
        with TestClient(create_app(settings)) as client:
            return client.get("/api/v1/companies/zaldr/report").json()

    answer = served(found.written)
    assert answer["is_current"]
    assert WrittenReport.model_validate(answer["report"]) == found.written
    for section in answer["report"]["sections"]:
        assert all(s["text"] in found.markdown for s in section["statements"])
    fewer = found.written.model_copy(update={"filings": found.written.filings[:-1]})
    assert not served(fewer)["is_current"]


def test_the_lead_of_a_section_comes_before_what_code_writes(bench: Bench) -> None:
    cites = [{"document": "10-Q", "page": 4, "find": "named 3 customers"}]
    given = [
        {"section": 2, "label": "fact", "text": "Alder named 3 customers.", "cites": cites},
        {"section": 2, "label": "fact", "text": "It expects demand.", "cites": cites, "lead": True},
    ]
    section = bench.report(bench.evidence(), given).written.sections[1]
    assert [s.author for s in section.statements] == ["model", "code", "model"]
    assert section.statements[0].text == "It expects demand."


def test_a_value_that_was_not_compared_is_on_record_beside_its_sources(bench: Bench) -> None:
    read = bench.report(bench.evidence())
    assert "unchecked" not in read.markdown
    assert "On no printed statement that was compared: " in read.evidence


def test_a_segment_no_printed_table_confirms_is_not_shown(bench: Bench) -> None:
    compute = ALDER.segment_revenue(10, 10)["ComputeMember"]
    wrong = bench.text.replace(f"{compute:,}", f"{compute + 5:,}")
    assert wrong != bench.text
    found = bench.report(bench.evidence(wrong))
    row = next(x for x in found.markdown.splitlines() if x.startswith("| Compute | "))
    assert row.startswith("| Compute | REQUIRES REVIEW | $")
    assert [c.name for c in found.checks if c.status == "DIFFERS"] == ["revenue of Compute"]


def test_a_contradicted_figure_is_withheld_with_all_that_uses_it(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: Callable[..., report_module.Company] = report_module.read_company

    def contradicted(*args: Any) -> report_module.Company:
        found = read(*args)
        return replace(found, standing={**found.standing, "revenue": "contradicted"})

    monkeypatch.setattr(report_module, "read_company", contradicted)
    text = bench.report(bench.evidence()).markdown
    for name in ("Revenue", "Revenue growth, year over year", "Gross margin", "Net margin"):
        rows = [x for x in text.splitlines() if x.startswith(f"| {name} | ")]
        assert rows
        for row in rows:
            shown = [c.strip() for c in row.strip("|").split("|")][1:]
            assert set(shown) - {"\u2013"} <= {"REQUIRES REVIEW"} | {
                c for c in shown if c[0] == "X"
            }
    assert "Revenue was $" not in text


def test_a_note_is_printed_with_its_page_or_the_report_is_refused(bench: Bench) -> None:
    evidence = bench.evidence()
    note = {
        "section": 6,
        "label": "fact",
        "lead": True,
        "text": "Alder named 3 customers.",
        "cites": [{"document": "10-Q", "page": 4, "find": "named 3 customers"}],
    }
    assert "- [fact] Alder named 3 customers. (10-Q p.4)" in bench.report(evidence, [note]).markdown
    with pytest.raises(NotesError, match="do not show 4") as refused:
        bench.report(evidence, [note | {"text": "It named 4."}, note | {"text": "It named 5."}])
    assert "do not show 5" in str(refused.value)

    (bench.root / "q3.txt").write_text(bench.text + " changed")
    with pytest.raises(NotesError, match="does not match its sha256"):
        bench.report(evidence, [note])


@pytest.mark.parametrize("ticker", [c.ticker for c in COMPANIES])
def test_every_kind_of_company_has_a_report(bench: Bench, ticker: str) -> None:
    with bench.pipeline.engine.connect() as connection:
        found = company_report(
            connection,
            ticker,
            config=bench.pipeline.metrics,
            rules=bench.rules,
            expected=None,
            notes=None,
            root=bench.root,
        )
    assert "## 10. What to monitor next" in found.markdown
    if ticker == "ZFIRB":  # a bank has no gross margin and no free cash flow
        assert "| Gross margin | " not in found.markdown
        assert "| Free cash flow | " not in found.markdown


def test_a_bank_s_report_has_banking_figures_and_says_what_is_missing(bench: Bench) -> None:
    with bench.pipeline.engine.connect() as connection:
        found = company_report(
            connection,
            "ZFIRB",
            config=bench.pipeline.metrics,
            rules=bench.rules,
            expected=None,
            notes=None,
            root=bench.root,
        )
    for name in ("Net interest income", "Efficiency ratio", "Deposits"):
        assert f"| {name} | " in found.markdown
    cash, words, later = (found.written.sections[n - 1] for n in (4, 6, 10))
    assert (cash.tables, cash.missing) == (
        (),
        "Operating cash flow and capital expenditure are not meaningful measures for a bank.",
    )
    assert words.missing
    assert "has not been analyzed" in words.missing
    assert any("is an estimate and has not been announced." in s.text for s in later.statements)
    said = [s for section in found.written.sections for s in section.statements]
    assert [p for s in said for p in style_problems(s.text, s.label)] == []


def test_a_concept_chosen_for_one_company_is_not_read_for_another(bench: Bench) -> None:
    """Costs named as the revenue of one company must stay costs at every other."""

    def tables(connection: Connection) -> list[ReportTable]:
        found = company_report(
            connection,
            "ZALDR",
            config=bench.pipeline.metrics,
            rules=bench.rules,
            expected=None,
            notes=None,
            root=bench.root,
        )
        return [t for section in found.written.sections[:2] for t in section.tables]

    def revenue(connection: Connection) -> dict[str, set[str]]:
        rows = connection.execute(
            text(
                f"SELECT c.ticker, q.local_name FROM {COMPANY_CONCEPTS} x "
                "JOIN company c ON c.id = x.company_id JOIN xbrl_concept q ON q.id = x.concept_id "
                "WHERE x.key = 'revenue'"
            )
        )
        found: dict[str, set[str]] = {}
        for ticker, name in rows:
            found.setdefault(ticker, set()).add(name)
        return found

    class UndoError(Exception):
        """Ends the transaction, so that no other test sees the changed map."""

    def with_costs_as_revenue_of_the_bank(pipeline: Pipeline) -> None:
        with (
            pipeline.run("coverage", {}) as run_id,
            knowledge_transaction(pipeline.engine, run_id=run_id, stage="coverage") as change_set,
        ):
            connection = change_set.connection
            before, chosen = tables(connection), revenue(connection)
            added = connection.execute(
                text(
                    "INSERT INTO concept_map (snapshot_id, canonical_concept_id, scope_company_id, "
                    "priority, concept_id, concept_owner_key, created_change_set_id) "
                    "SELECT m.snapshot_id, k.id, c.id, 1, m.concept_id, 0, :change "
                    "FROM concept_map m "
                    "JOIN canonical_concept k ON k.key = 'revenue' "
                    "JOIN company c ON c.ticker = 'ZFIRB' "
                    "JOIN canonical_concept cost ON cost.id = m.canonical_concept_id "
                    "WHERE cost.key = 'cost_of_revenue' AND m.scope_archetype = 'standard' "
                    "AND m.priority = 1"
                ),
                {"change": change_set.id},
            )
            assert added.rowcount >= 1
            assert revenue(connection) == {**chosen, "ZFIRB": {"CostOfRevenue"}}
            assert tables(connection) == before
            raise UndoError

    with pytest.raises(UndoError):
        with_costs_as_revenue_of_the_bank(bench.pipeline)


def test_a_model_adds_only_what_the_report_shows(bench: Bench) -> None:
    """The answer comes from this test: no request leaves the machine."""
    plain = bench.report()
    row = plain.written.sections[1].tables[0].rows[0]
    cell = next(c for c in reversed(row.cells) if c.evidence)

    def answer(request: ModelRequest) -> ModelReply:
        good = {
            "section": 2,
            "label": "interpretation",
            "ticker": "ZALDR",
            "confidence": "low",
            "text": f"{row.name} of {cell.shown} may reflect stronger orders.",
            "evidence": [cell.evidence],
        }
        claims = (
            []
            if "refused_claims" in request.user
            else [
                good,
                {**good, "text": "It may reach $777.7 billion."},
                {**good, "evidence": ["M99999999"]},
            ]
        )
        return ModelReply("test-double", "end_turn", json.dumps({"claims": claims}), 1, 1)

    gateway = ModelGateway(bench.pipeline.engine, answer, simulated=True)
    found = bench.report(interpret=bench.pipeline.interpret_report(gateway))

    added = found.written.sections[1].statements[-1]
    assert (added.author, added.label) == ("model", "interpretation")
    assert "may reflect stronger orders" in found.markdown
    assert "$777.7 billion" not in found.markdown
    assert found.written.interpreted_by == "test-double"
    assert "Simulated model output." in found.markdown
    # Not one figure or statement of the report itself changed.
    assert found.written.sections[1].tables == plain.written.sections[1].tables
    assert found.written.sections[1].statements[:-1] == plain.written.sections[1].statements
    assert found.evidence == plain.evidence
