"""``wi validate``: per company, what is there, what is missing and what is proven.

One report answers six questions for each company of ``config/validation.yaml``:

- inventory: which quarterly and annual reports are expected, and which were read;
- calendar: whether the fiscal years found in the filings end where they should;
- taxonomy: how far each filing's own definitions resolved, and why not further;
- coverage: how many quarters have each concept and metric, and in what state;
- reconciliation: whether the numbers agree with what the filings print;
- review: who transcribed and who reviewed, what was rejected, which review is out of date,
  which transcription was corrected, and which tolerance was set.

The JSON form is complete and is the same for the same database and configuration. It is
kept in the document store under the hash that ``metric_validation`` names. Two Markdown forms
are for reading: ``render`` sums up, and ``render_reconciliation`` puts every printed amount
beside the program's.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

from weekly_intel.analyze.compute import CompanyRow
from weekly_intel.analyze.config import MetricsConfig
from weekly_intel.db.facts import company_calendar
from weekly_intel.db.knowledge import ChangeSet
from weekly_intel.document_store import DocumentStore
from weekly_intel.extract.periods import FiscalCalendar
from weekly_intel.validate.config import (
    CompanyExpectation,
    Evidence,
    ExpectedValue,
    ValidationRules,
)
from weekly_intel.validate.evidence import against_pages
from weekly_intel.validate.reconcile import (
    CONTRADICTIONS,
    RULES_VERSION,
    Conclusion,
    Reconciliation,
    State,
    reconcile_company,
)

Json = dict[str, Any]
_QUARTER_DAYS = 365.25 / 4
# 52- and 53-week years move a quarter end by up to a week from the calendar's.
_TOLERANCE = timedelta(days=10)
_PERIODIC = ("10-K", "10-K/A", "10-Q", "10-Q/A")


@dataclass(frozen=True)
class CompanyReport:
    ticker: str
    company_id: int | None  # None if the database does not know the company
    content: Json
    conclusions: tuple[Conclusion, ...]

    @property
    def data(self) -> bytes:
        return (json.dumps(self.content, indent=2, ensure_ascii=False) + "\n").encode()

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass(frozen=True)
class ValidationReport:
    companies: tuple[CompanyReport, ...]

    @property
    def contradictions(self) -> list[str]:
        """What must not be published: numbers or calendars the evidence speaks against."""
        found: list[str] = []
        for company in self.companies:
            if company.content["calendar"]["state"] == "contradicted":
                found.append(f"{company.ticker}: fiscal year end")
            found += [
                f"{company.ticker}: {c.figure}"
                for c in company.conclusions
                if c.status == "contradicted"
            ]
        return found

    @property
    def void_reviews(self) -> list[str]:
        return [
            f"reviews/{filing['review_file']}: {filing['review_void']}"
            for company in self.companies
            for filing in (company.content["evidence"] or {"filings": ()})["filings"]
            if filing["review_void"] is not None
        ]

    def as_json(self) -> str:
        document = {
            "rules_version": RULES_VERSION,
            "companies": [c.content for c in self.companies],
        }
        return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


# --- The parts ---------------------------------------------------------------------------------


_FILINGS = """
SELECT f.accession_no, f.form, f.period_of_report, f.collection_status, f.collection_error,
  e.id AS extraction_id, e.status AS extraction, e.error, t.status AS taxonomy, t.findings
FROM filing f
LEFT JOIN LATERAL (SELECT id, status, error FROM fact_extraction WHERE filing_id = f.id
  ORDER BY (status = 'succeeded' AND ended_change_set_id IS NULL) DESC, id DESC LIMIT 1) e ON true
LEFT JOIN taxonomy_resolution t ON t.extraction_id = e.id
WHERE f.company_id = :c ORDER BY f.accepted_at, f.accession_no
"""


def _filing_entry(row: Mapping[str, Any]) -> Json:
    findings: list[Json] = row["findings"] or []
    if row["collection_status"] == "failed":
        state, reason = "not_collected", row["collection_error"]
    elif row["extraction"] is None:
        state, reason = "not_extracted", None
    elif row["extraction"] != "succeeded":
        state, reason = "not_read", row["error"]
    else:
        state, reason = "read", None
    return {
        "accession_no": row["accession_no"],
        "form": row["form"],
        "period_of_report": row["period_of_report"].isoformat()
        if row["period_of_report"]
        else None,
        "state": state,
        "reason": reason,
        "taxonomy": row["taxonomy"],
        "findings": sorted(
            {f"{f['severity']}: {f['code']}" for f in findings if f["severity"] != "note"}
        ),
    }


def _expected_ends(
    expectation: CompanyExpectation, calendar: FiscalCalendar | None
) -> tuple[str, list[date]]:
    """The quarter ends to look for. Without a stated range, only the span of what was filed."""
    first, last = expectation.first_period_end, expectation.last_period_end
    if first is not None and last is not None:
        count = round((last - first).days / _QUARTER_DAYS)
        ends = [first + timedelta(days=round(_QUARTER_DAYS * i)) for i in range(count + 1)]
        return "configured", ends
    if calendar is None:
        return "unknown", []
    return "from the filings found", [
        y.quarter_bounds(q)[1] for y in calendar.years for q in (1, 2, 3, 4)
    ]


def _inventory(
    expectation: CompanyExpectation, calendar: FiscalCalendar | None, filings: Sequence[Json]
) -> Json:
    basis, ends = _expected_ends(expectation, calendar)
    periodic = [f for f in filings if f["form"] in _PERIODIC and f["period_of_report"]]
    periods: list[Json] = []
    for end in ends:
        found = [
            f
            for f in periodic
            if abs(date.fromisoformat(f["period_of_report"]) - end) <= _TOLERANCE
        ]
        if not found:
            state = "missing"
        else:
            state = "read" if any(f["state"] == "read" for f in found) else "not_read"
        periods.append(
            {
                "period_end": found[0]["period_of_report"] if found else end.isoformat(),
                "state": state,
                "filings": [f["accession_no"] for f in found],
            }
        )
    return {
        "basis": basis,
        "expected": len(ends),
        "read": sum(1 for p in periods if p["state"] == "read"),
        "periods": periods,
        "filings": list(filings),
    }


def _calendar(expectation: CompanyExpectation, calendar: FiscalCalendar | None) -> Json:
    window = expectation.fiscal_year_end
    expected = {"from": window.from_, "to": window.to, "week_based": window.week_based}
    if calendar is None:
        return {"state": "unknown", "expected": expected, "years": []}
    years = [
        {
            "label": y.label,
            "start": y.start.isoformat(),
            "end": y.end.isoformat(),
            "week_based": y.week_based_year,
            "agrees": window.includes(y.end) and y.week_based_year == window.week_based,
        }
        for y in calendar.years
    ]
    state = "agrees" if all(y["agrees"] for y in years) else "contradicted"
    return {"state": state, "expected": expected, "years": years}


def _coverage(connection: Connection, company_id: int) -> Json:
    def states(sql: str) -> dict[str, dict[str, int]]:
        found: dict[str, dict[str, int]] = {}
        for key, state, count in connection.execute(text(sql), {"c": company_id}):
            found.setdefault(key, {})[state] = count
        return found

    return {
        "concepts": states(
            "SELECT k.key, v.state, count(*) FROM coverage_current v "
            "JOIN canonical_concept k ON k.id = v.canonical_concept_id "
            "WHERE v.company_id = :c GROUP BY 1, 2 ORDER BY 1, 2"
        ),
        "metrics": states(
            "SELECT metric_key, state, count(*) FROM metric_value "
            "WHERE company_id = :c AND ended_change_set_id IS NULL GROUP BY 1, 2 ORDER BY 1, 2"
        ),
    }


def _restatements(connection: Connection, company_id: int) -> list[Json]:
    """Consolidated amounts that two filings give differently, beyond what rounding explains."""
    rows = connection.execute(
        text(
            "SELECT x.taxonomy || ':' || x.local_name AS tag, p.start_date, p.end_date, "
            "array_agg(g.accession_no || ' ' || trim_scale(k.value) "
            "  ORDER BY g.accepted_at, g.accession_no) AS values "
            "FROM fact k JOIN fact_extraction e ON e.id = k.extraction_id "
            "AND e.status = 'succeeded' AND e.ended_change_set_id IS NULL "
            "JOIN filing g ON g.id = k.filing_id JOIN xbrl_concept x ON x.id = k.concept_id "
            "JOIN fiscal_period p ON p.id = k.period_id "
            "WHERE k.company_id = :c AND k.dimension_set_id = 0 "
            "GROUP BY x.taxonomy, x.local_name, p.start_date, p.end_date, k.unit "
            "HAVING max(k.value_low) > min(k.value_high) "
            "ORDER BY p.end_date, p.start_date, 1"
        ),
        {"c": company_id},
    ).mappings()
    return [
        {
            "tag": row["tag"],
            "start": row["start_date"].isoformat() if row["start_date"] else None,
            "end": row["end_date"].isoformat(),
            "values": list(row["values"]),
        }
        for row in rows
    ]


def _evidence(expected: Evidence | None) -> Json | None:
    """Who stands behind the expected values, and what they set aside."""
    if expected is None:
        return None
    filings: list[Json] = []
    for filing in expected.filings:
        review = filing.review
        filings.append(
            {
                "accession_no": filing.accession_no,
                "form": filing.form,
                "fiscal_period": filing.fiscal_period,
                "transcription": filing.file,
                "transcription_sha256": filing.sha256,
                "file": filing.source.file,
                "sha256": filing.source.sha256,
                "values": len(filing.values),
                "prepared_by": filing.prepared_by,
                "prepared_on": filing.prepared_on.isoformat() if filing.prepared_on else None,
                "corrects": None if filing.corrects is None else filing.corrects.model_dump(),
                "review_file": filing.review_file,
                "review_void": filing.void,
                "review": None if review is None else review.model_dump(mode="json"),
                "standing": dict(sorted(Counter(map(filing.standing, filing.values)).items())),
                "rejected": [
                    {**_named(v), "reason": reason}
                    for v in filing.values
                    if (reason := filing.rejection(v)) is not None
                ],
                "tolerances": [
                    {
                        **_named(v),
                        "plus_minus": format(v.tolerance.plus_minus * v.scale, "f"),
                        "reason": v.tolerance.reason,
                    }
                    for v in filing.values
                    if v.tolerance is not None
                ],
            }
        )
    return {
        "origin": expected.origin,
        "filings": filings,
        "replaced": [r.model_dump() for r in expected.replaced],
    }


def _named(value: ExpectedValue) -> Json:
    return {
        "figure": value.figure,
        "start": value.start.isoformat() if value.start else None,
        "end": value.end.isoformat(),
        "printed": value.printed,
    }


def _company(
    connection: Connection,
    company: CompanyRow,
    rules: ValidationRules,
    metrics: MetricsConfig,
    expected: Evidence | None,
    evidence: Path,
) -> CompanyReport:
    expected = None if expected is None else against_pages(expected, evidence)
    expectation = rules.companies[company.ticker]
    rows = connection.execute(text(_FILINGS), {"c": company.id}).mappings()
    filings = [_filing_entry(dict(row)) for row in rows]
    calendar = company_calendar(connection, company.id)
    result: Reconciliation = reconcile_company(
        connection, company, rules, metrics, expected, evidence
    )
    content: Json = {
        "ticker": company.ticker,
        "archetype": company.archetype,
        "stored": True,
        "open_questions": list(expectation.notes),
        "inventory": _inventory(expectation, calendar, filings),
        "calendar": _calendar(expectation, calendar),
        "taxonomy": dict(Counter(str(f["taxonomy"]) for f in filings if f["taxonomy"])),
        "coverage": _coverage(connection, company.id),
        "restatements": _restatements(connection, company.id),
        "evidence": _evidence(expected),
        "figures": [
            {
                "figure": c.figure,
                "state": c.state,
                "status": c.status,
                "reason": c.reason,
                "expected": c.expected_count,
                "matched": c.matched_count,
            }
            for c in result.conclusions
        ],
        "checks": [c.as_json() for c in result.checks],
    }
    return CompanyReport(company.ticker, company.id, content, result.conclusions)


def _absent_company(ticker: str, rules: ValidationRules) -> CompanyReport:
    expectation = rules.companies[ticker]
    content: Json = {
        "ticker": ticker,
        "archetype": None,
        "stored": False,
        "open_questions": list(expectation.notes),
        "inventory": _inventory(expectation, None, []),
        "calendar": _calendar(expectation, None),
        "taxonomy": {},
        "coverage": {"concepts": {}, "metrics": {}},
        "restatements": [],
        "evidence": None,
        "figures": [],
        "checks": [],
    }
    return CompanyReport(ticker, None, content, ())


def validate(
    change_set: ChangeSet,
    store: DocumentStore,
    *,
    run_id: int,
    companies: Sequence[CompanyRow],
    rules: ValidationRules,
    metrics: MetricsConfig,
    expected: Mapping[str, Evidence],
    evidence: Path,
) -> ValidationReport:
    """Build the report and record each conclusion that differs from the last one."""
    connection = change_set.connection
    known = {c.ticker: c for c in companies}
    reports: list[CompanyReport] = []
    for ticker in rules.companies:
        if (company := known.get(ticker)) is None:
            reports.append(_absent_company(ticker, rules))
            continue
        report = _company(connection, company, rules, metrics, expected.get(ticker), evidence)
        store.put(report.data, expected_sha256=report.sha256)
        _record(change_set, report, run_id)
        reports.append(report)
    return ValidationReport(tuple(reports))


def _record(change_set: ChangeSet, report: CompanyReport, run_id: int) -> None:
    for c in report.conclusions:
        change_set.connection.execute(
            text(
                "INSERT INTO metric_validation (company_id, figure, status, reason, "
                "evidence_origin, expected_count, matched_count, report_sha256, run_id, "
                "rules_version, created_change_set_id) SELECT s.* FROM (SELECT "
                "CAST(:company AS bigint) AS company_id, CAST(:figure AS text) AS figure, "
                "CAST(:status AS text), CAST(:reason AS text), CAST(:origin AS text), "
                "CAST(:expected AS integer), CAST(:matched AS integer), CAST(:sha AS text), "
                "CAST(:run AS bigint), CAST(:rules AS text), CAST(:cs AS bigint)) s "
                "WHERE NOT EXISTS (SELECT 1 FROM metric_validation v WHERE v.id = ("
                "  SELECT max(id) FROM metric_validation "
                "  WHERE company_id = s.company_id AND figure = s.figure) "
                "AND v.report_sha256 = :sha AND v.rules_version = :rules)"
            ),
            {
                "company": report.company_id,
                "figure": c.figure,
                "status": c.status,
                "reason": c.reason,
                "origin": c.evidence_origin,
                "expected": c.expected_count,
                "matched": c.matched_count,
                "sha": report.sha256,
                "run": run_id,
                "rules": RULES_VERSION,
                "cs": change_set.id,
            },
        )


# --- For reading -------------------------------------------------------------------------------


# From the strongest to the weakest, each with what it means to the reader.
_STATES: tuple[tuple[State, str], ...] = (
    ("validated", "reviewed, approved, and every check agrees"),
    ("reconciled", "agrees; a person's reading, an approval or a kind of report is missing"),
    ("reconciled_synthetic", "agrees, on invented data"),
    ("unresolved", "reviewed or invented, and something could not be matched"),
    ("review_pending", "a second person has begun and has not decided on every value"),
    ("review_out_of_date", "the transcription or its page changed after the review: review again"),
    ("unreviewed", "transcribed by one person; nobody has checked the transcription"),
    ("rejected", "the reviewer set a transcribed value aside"),
    ("contradicted", "a printed number says otherwise"),
    ("awaiting_evidence", "nobody has transcribed a value"),
    ("not_applicable", "not used for this kind of company"),
)


def _cell(value: object) -> str:
    return " ".join(str(value).split()).replace("|", "\\|")


def _table(header: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    return [
        "| " + " | ".join(header) + " |",
        "|" + "---|" * len(header),
        *("| " + " | ".join(_cell(v) for v in row) + " |" for row in rows),
        "",
    ]


def _banner(report: ValidationReport) -> list[str]:
    origins = {c.content["evidence"]["origin"] for c in report.companies if c.content["evidence"]}
    if "synthetic" not in origins:
        return []
    return [
        "SYNTHETIC DATA. Agreement here shows that the program works, and says nothing "
        "about any real filing.",
        "",
    ]


def render(report: ValidationReport, rules: ValidationRules) -> str:
    names = {f.key: f.name for f in rules.figures}
    lines = ["# Validation report", "", *_banner(report)]
    everything = Counter(x.state for c in report.companies for x in c.conclusions)
    proven = everything["validated"]
    lines += [
        f"{proven} of {everything.total()} figures are validated. Every other figure is "
        "provisional at best: do not quote it as checked."
        if proven
        else "No figure is validated. Every number of the product is provisional.",
        "",
        *_table(
            ("state", "figures", "meaning"),
            [(_words(s), everything[s], meaning) for s, meaning in _STATES if everything[s]],
        ),
    ]
    lines += _table(
        ("company", "reports read", "fiscal year end", "taxonomies", "figures"),
        [
            (
                c.ticker,
                f"{c.content['inventory']['read']} of {c.content['inventory']['expected']}",
                c.content["calendar"]["state"],
                _counts(c.content["taxonomy"]),
                _counts(Counter(x.state for x in c.conclusions)),
            )
            for c in report.companies
        ],
    )
    if report.contradictions:
        lines += ["Contradicted: " + "; ".join(report.contradictions) + ".", ""]
    for company in report.companies:
        lines += _company_section(company, names)
    return "\n".join(lines).rstrip() + "\n"


def _words(key: str) -> str:
    return key.replace("_", " ")


def _counts(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{n} {_words(s)}" for s, n in sorted(counts.items())) or "none"


def _company_section(company: CompanyReport, names: Mapping[str, str]) -> list[str]:
    content = company.content
    lines = [f"## {company.ticker}", ""]
    if not content["stored"]:
        return [*lines, "Not in the database: no filing was ingested.", ""]
    inventory = content["inventory"]
    if not inventory["filings"] and content["evidence"] is None:
        return [*lines, "No filing is stored and nothing was transcribed.", ""]
    if gaps := [p for p in inventory["periods"] if p["state"] != "read"]:
        lines += ["Reports expected and not read:", ""]
        lines += [f"- {p['period_end']}: {p['state'].replace('_', ' ')}" for p in gaps]
        lines.append("")
    if troubled := [f for f in inventory["filings"] if f["reason"] or f["findings"]]:
        lines += ["Filings with a gap or a finding:", ""]
        lines += [
            f"- {f['accession_no']} ({f['form']}, {f['period_of_report']}): {f['state']}, "
            f"taxonomy {f['taxonomy'] or 'not looked at'}"
            + (f"; {f['reason'] or ', '.join(f['findings'])}")
            for f in troubled
        ]
        lines.append("")
    if wrong := [y for y in content["calendar"]["years"] if not y["agrees"]]:
        lines += [f"- fiscal {y['label']} ends {y['end']}, not as expected" for y in wrong]
        lines.append("")
    order = [state for state, _ in _STATES]
    lines += _table(
        ("figure", "state", "why"),
        [
            (names[c.figure], _words(c.state), c.reason)
            for c in sorted(company.conclusions, key=lambda c: order.index(c.state))
        ],
    )
    if content["evidence"] is not None:
        lines += _transcriptions(content["evidence"])
    lines += _discrepancies(content["checks"])
    if content["restatements"]:
        lines += [
            f"{len(content['restatements'])} amounts were restated by a later filing "
            "(listed in the JSON report).",
            "",
        ]
    if content["open_questions"]:
        lines += ["Open questions:", "", *(f"- {q}" for q in content["open_questions"]), ""]
    return lines


def _reviewed(filing: Json) -> str:
    """The state of a review in one phrase, for every place that names a transcription."""
    review = filing["review"]
    if review is None:
        return "NOT REVIEWED"
    if filing["review_void"] is not None:
        return f"REVIEW OUT OF DATE: {filing['review_void']}"
    decided = _counts(filing["standing"])
    if review["decision"] == "pending":
        return f"REVIEW PENDING ({decided})"
    verdict = {"approve": "approved", "reject": "rejected"}[review["decision"]]
    return f"{verdict} by {review['reviewed_by']}, {review['reviewed_at']} ({decided})"


def _transcriptions(evidence: Json) -> list[str]:
    filings: Sequence[Json] = evidence["filings"]
    lines = [
        "Transcriptions:",
        "",
        *_table(
            ("filing", "transcription", "page", "values", "transcribed by", "review", "notes"),
            [
                (
                    f["accession_no"],
                    f"{f['transcription']} (sha256 {f['transcription_sha256'][:12]})",
                    f"{f['file']} (sha256 {f['sha256'][:12]})",
                    f["values"],
                    ", ".join(filter(None, (f["prepared_by"], f["prepared_on"]))),
                    _reviewed(f),
                    f["review"]["notes"] if f["review"] else "",
                )
                for f in filings
            ],
        ),
    ]
    if evidence["replaced"]:
        lines += ["Corrected since, kept, and used for nothing:", ""]
        lines += [
            f"- {r['file']} (sha256 {r['sha256'][:12]}), {r['accession_no']}: replaced by "
            f"{r['by']}: {r['reason']}"
            for r in evidence["replaced"]
        ]
        lines.append("")
    for key, title in (
        ("rejected", "Rejected by the reviewer, and used for nothing:"),
        ("tolerances", "Wider tolerances set by a person, which rule out validation:"),
    ):
        if rows := [(f["accession_no"], v) for f in filings for v in f[key]]:
            lines += [title, ""]
            lines += [
                f"- {accession}: {v['figure']} {v['start'] or 'at'} {v['end']}, printed "
                f"{v['printed']}"
                + (f", plus or minus {v['plus_minus']}" if key == "tolerances" else "")
                + f": {v['reason']}"
                for accession, v in rows
            ]
            lines.append("")
    return lines


def _discrepancies(checks: Sequence[Json]) -> list[str]:
    rows = [c for c in checks if c["outcome"] != "matched"]
    if not rows:
        return []
    rows.sort(key=lambda c: (c["outcome"] not in CONTRADICTIONS, c["figure"], c["end"]))
    return [
        "Checks that did not agree:",
        "",
        *_table(
            ("figure", "period", "from", "expected", "found", "outcome", "detail"),
            [
                (
                    c["figure"],
                    f"{c['start'] or 'at'} {c['end']}",
                    c["accession_no"] or "the product's quarter",
                    c["expected"],
                    c["found"] or "",
                    c["outcome"].replace("_", " "),
                    c["detail"],
                )
                for c in rows
            ],
        ),
    ]


# --- Page beside program -------------------------------------------------------------------------


def render_reconciliation(report: ValidationReport, rules: ValidationRules) -> str:
    """Every printed amount beside the program's, the differences first."""
    names = {f.key: f.name for f in rules.figures}
    lines = [
        "# Reconciliation: the page beside the program",
        "",
        *_banner(report),
        "Amounts are in single units: dollars, dollars per share or shares. The difference is "
        "the program's amount less the page's. A result in capitals needs a person.",
        "",
    ]
    compared = [c for c in report.companies if c.content["evidence"] is not None]
    if not compared:
        lines += ["Nothing has been transcribed, so there is nothing to compare.", ""]
    for company in compared:
        lines += [f"## {company.ticker}", ""]
        checks: list[Json] = company.content["checks"]
        for filing in company.content["evidence"]["filings"]:
            accession = filing["accession_no"]
            about = ", ".join(filter(None, (accession, filing["form"], filing["fiscal_period"])))
            lines += [
                f"### {about}",
                "",
                f"Transcribed by {filing['prepared_by']} in {filing['transcription']}. "
                f"Review: {_reviewed(filing)}.",
                "",
                *_side_by_side([c for c in checks if c["accession_no"] == accession], names),
            ]
        if quarters := [c for c in checks if c["basis"] == "quarter"]:
            lines += [
                "### The quarters that the product shows",
                "",
                "The page's amount is worked out from the printed values alone.",
                "",
                *_side_by_side(quarters, names),
            ]
    return "\n".join(lines).rstrip() + "\n"


def _side_by_side(checks: Sequence[Json], names: Mapping[str, str]) -> list[str]:
    """``checks`` are all of one filing, or all of the product's quarters."""

    def row(c: Json) -> tuple[object, ...]:
        page, program = Decimal(c["expected"]), c["found"]
        agreed = c["outcome"] == "matched"
        shared = (
            names[c["figure"]],
            f"{c['start']} to {c['end']}" if c["start"] else f"at {c['end']}",
            f"{page:,f}",
            "" if program is None else f"{Decimal(program):,f}",
            "" if program is None else f"{Decimal(program) - page:,f}",
            "matched" if agreed else _words(c["outcome"]).upper(),
        )
        if c["basis"] == "quarter":
            return (*shared, c["detail"])
        return (
            *shared,
            _words(c["review"]) if c["review"] == "approved" else _words(c["review"]).upper(),
            f"{c['label']}: {c['printed']} (scale {c['scale']}, {c['unit']})",
            _words(c["vintage"] or ""),
            c["where"] or "",
            c["tag"] or "",
            "" if agreed else c["detail"],
        )

    header = ["figure", "period", "page", "program", "difference", "result"]
    if any(c["basis"] == "filing" for c in checks):
        header += ["review", "as printed", "vintage", "where", "tag"]
    ordered = sorted(
        checks, key=lambda c: (c["outcome"] == "matched", c["figure"], c["end"], c["start"] or "")
    )
    return _table((*header, "detail"), [row(c) for c in ordered])
