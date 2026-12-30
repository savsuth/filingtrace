"""What a briefing rests on: the reports behind it, the ones that are missing, and how far its
figures were checked against printed statements.

It is part of the stored fact sheet, so a briefing always says what was known when it was
written. Nothing here is a claim about a company; it is about the evidence.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, text

from weekly_intel.db.facts import company_calendar
from weekly_intel.publish.format import count_of, joined
from weekly_intel.publish.words import day

# 52- and 53-week years move a quarter end by up to a week from the date a filing states.
_TOLERANCE = timedelta(days=10)
STATUSES = {
    "contradicted": "unresolved, because the printed statement differs",
    "validated": "human reviewed",
    "reconciled_synthetic": "matched to invented statements",
    "provisional": "programmatically matched to printed statements",
    "awaiting_evidence": "not compared with printed statements",
}

_FILINGS = """
SELECT f.id, c.id AS company_id, c.ticker, c.name, f.form, f.period_of_report,
  f.collection_status, f.collection_error, e.status AS extraction, e.error,
  t.status AS taxonomy, t.findings
FROM filing f JOIN company c ON c.id = f.company_id AND c.enabled
LEFT JOIN LATERAL (SELECT id, status, error FROM fact_extraction WHERE filing_id = f.id
  ORDER BY (status = 'succeeded' AND ended_change_set_id IS NULL) DESC, id DESC LIMIT 1) e ON true
LEFT JOIN taxonomy_resolution t ON t.extraction_id = e.id
WHERE f.accepted_at < :end AND f.form IN ('10-K', '10-K/A', '10-Q', '10-Q/A')
ORDER BY c.ticker, f.accepted_at, f.accession_no
"""


def evidence_basis(connection: Connection, end: datetime) -> dict[str, Any]:
    rows = [dict(r) for r in connection.execute(text(_FILINGS), {"end": end}).mappings()]
    by_company: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_company.setdefault(row["ticker"], []).append(row)
    read = {(r["ticker"], r["period_of_report"]) for r in rows if r["extraction"] == "succeeded"}
    enabled = connection.execute(
        text("SELECT ticker, name FROM company WHERE enabled ORDER BY ticker")
    ).all()
    return {
        "names": dict(enabled),
        "without_filings": [ticker for ticker, _ in enabled if ticker not in by_company],
        "unread": [
            _filing(row, _problem(row))
            for row in rows
            if row["extraction"] != "succeeded"
            and (row["ticker"], row["period_of_report"]) not in read
        ],
        "partial": [
            _filing(
                row,
                "; ".join(
                    sorted({f["detail"] for f in row["findings"] if f["severity"] == "partial"})
                ),
            )
            for row in rows
            if row["extraction"] == "succeeded" and row["taxonomy"] == "partial"
        ],
        "missing_quarters": [
            {"ticker": ticker, "quarters": quarters}
            for ticker, filings in by_company.items()
            if (quarters := missing_quarters(connection, filings))
        ],
        "validation": _validation(connection, by_company),
    }


def _filing(row: Mapping[str, Any], problem: str) -> dict[str, Any]:
    period = row["period_of_report"]
    return {
        "evidence": f"F{row['id']}",
        "ticker": row["ticker"],
        "name": row["name"],
        "form": row["form"],
        "period_end": period.isoformat() if period else None,
        "problem": problem,
    }


def _problem(row: Mapping[str, Any]) -> str:
    if row["collection_status"] == "failed":
        return f"not collected: {row['collection_error']}"
    if row["extraction"] is None:
        return "not extracted yet"
    return f"not processed: {row['error']}"


def missing_quarters(connection: Connection, filings: Sequence[Mapping[str, Any]]) -> list[str]:
    """Quarters between a company's first and last report that no stored filing covers."""
    calendar = company_calendar(connection, filings[0]["company_id"])
    reported: list[date] = [f["period_of_report"] for f in filings if f["period_of_report"]]
    if calendar is None or not reported:
        return []
    quarters = [
        (f"Q{q} FY{y.label}", y.quarter_bounds(q)[1]) for y in calendar.years for q in (1, 2, 3, 4)
    ]
    return [
        label
        for label, end in quarters
        if min(reported) < end < max(reported)
        and all(abs(period - end) > _TOLERANCE for period in reported)
    ]


def _validation(connection: Connection, tickers: Mapping[str, object]) -> list[dict[str, Any]]:
    """The current conclusion on each figure (`wi validate`), for companies with filings."""
    rows = connection.execute(
        text(
            "SELECT DISTINCT ON (c.ticker, v.figure) c.ticker, v.figure, v.status "
            "FROM metric_validation v JOIN company c ON c.id = v.company_id AND c.enabled "
            "ORDER BY c.ticker, v.figure, v.id DESC"
        )
    ).all()
    found: dict[str, dict[str, list[str]]] = {ticker: {} for ticker in tickers}
    for ticker, figure, status in rows:
        if ticker in found and status in STATUSES:
            found[ticker].setdefault(status, []).append(figure.replace("_", " "))
    return [{"ticker": ticker, "figures": figures} for ticker, figures in found.items()]


# --- In words ----------------------------------------------------------------------------------


def warnings(basis: Mapping[str, Any]) -> list[str]:
    """What could change the conclusions, for the top of the briefing."""
    names = basis.get("names", {})  # not in fact sheets before briefing/9
    found: list[str] = []
    if basis["unread"]:
        who = joined(sorted({f["name"] for f in basis["unread"]}))
        found.append(
            f"{count_of(len(basis['unread']), 'stored report')} could not be used ({who}). "
            "Growth, trends "
            "and comparisons that require them are excluded, and conclusions may change."
        )
    if basis["missing_quarters"]:
        who = joined([names.get(i["ticker"], i["ticker"]) for i in basis["missing_quarters"]])
        found.append(f"Reports are missing between others on record ({who}).")
    if wrong := [
        f"{names.get(item['ticker'], item['ticker'])} {', '.join(item['figures']['contradicted'])}"
        for item in basis["validation"]
        if "contradicted" in item["figures"]
    ]:
        found.append(
            f"Printed statements contradict these figures: {'; '.join(wrong)}. These "
            "figures, and any measure calculated from them, should not be relied upon."
        )
    return found


_LEFT_OUT = {
    "Detailed breakdowns in an unsupported format": ("typed dimension",),
    "Supporting files that contain descriptions and no amounts": ("linkbase", "roleRef"),
}
"""What a reader is told, by words of the stored finding."""


def _partial(filings: Sequence[Mapping[str, Any]]) -> list[str]:
    """What was left unread, once for all companies. The exact places stay in the stored fact
    sheet."""
    reports: dict[str, dict[str, int]] = {}
    for filing in filings:
        problem: str = filing["problem"]
        for kind in {_kind(finding) for finding in problem.split("; ") if finding}:
            names = reports.setdefault(kind, {})
            names[filing["name"]] = names.get(filing["name"], 0) + 1
    return [
        f"{kind} were not processed in {count_of(sum(names.values()), 'report')}: "
        f"{', '.join(f'{name} {number}' for name, number in names.items())}. "
        "They are not used in any figure."
        for kind, names in sorted(reports.items())
    ]


def _kind(finding: str) -> str:
    return next((k for k, words in _LEFT_OUT.items() if any(w in finding for w in words)), finding)


def describe(basis: Mapping[str, Any]) -> list[str]:
    """The whole basis as sentences. A company that was never checked says so."""
    names = basis.get("names", {})
    lines = [
        f"{f['name']}: the {f['form']} for the period ended {day(f['period_end'])} is "
        f"{f['problem']}."
        for f in basis["unread"]
    ]
    lines += _partial(basis["partial"])
    lines += [
        f"{names.get(item['ticker'], item['ticker'])}: no report is on record for "
        f"{', '.join(item['quarters'])}."
        for item in basis["missing_quarters"]
    ]
    checked: dict[str, list[str]] = {}
    for item in basis["validation"]:
        parts = [
            f"{count_of(len(item['figures'][status]), 'figure')} {words}"
            + (f" ({', '.join(item['figures'][status])})" if status == "contradicted" else "")
            for status, words in STATUSES.items()
            if status in item["figures"]
        ]
        said = "; ".join(parts) or "no figure has been compared with a printed statement"
        checked.setdefault(said, []).append(names.get(item["ticker"], item["ticker"]))
    lines += [
        f"{joined(companies)}: {said}{' at each company' if len(companies) > 1 else ''}."
        for said, companies in checked.items()
    ]
    if left := basis["without_filings"]:
        lines.append(
            f"The peer groups also name {count_of(len(left), 'company')} without reports on record "
            f"({joined([names.get(t, t) for t in left])}). They are excluded from all comparisons."
        )
    return lines
