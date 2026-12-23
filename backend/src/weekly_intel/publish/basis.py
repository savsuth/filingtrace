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

# 52- and 53-week years move a quarter end by up to a week from the date a filing states.
_TOLERANCE = timedelta(days=10)
STATUSES = {
    "contradicted": "contradicted by the printed statement",
    "validated": "validated against printed statements",
    "reconciled_synthetic": "agreeing with invented statements",
    "provisional": "provisional",
    "awaiting_evidence": "not checked",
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
        text("SELECT ticker FROM company WHERE enabled ORDER BY ticker")
    ).scalars()
    return {
        "without_filings": [ticker for ticker in enabled if ticker not in by_company],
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
            if (quarters := _missing(connection, filings))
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
    return f"not read: {row['error']}"


def _missing(connection: Connection, filings: Sequence[Mapping[str, Any]]) -> list[str]:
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
    found: list[str] = []
    if basis["unread"]:
        who = ", ".join(sorted({f["ticker"] for f in basis["unread"]}))
        found.append(
            f"{len(basis['unread'])} stored report(s) could not be used ({who}). Growth, trends "
            "and comparisons that need them are left out, and conclusions may change."
        )
    if basis["missing_quarters"]:
        who = ", ".join(item["ticker"] for item in basis["missing_quarters"])
        found.append(f"Reports are missing between others already stored ({who}).")
    if wrong := [
        f"{item['ticker']} {', '.join(item['figures']['contradicted'])}"
        for item in basis["validation"]
        if "contradicted" in item["figures"]
    ]:
        found.append(
            f"Printed statements contradict these figures: {'; '.join(wrong)}. Do not rely on "
            "them, or on anything calculated from them."
        )
    return found


def _partial(filings: Sequence[Mapping[str, Any]]) -> list[str]:
    """One sentence per company. Most reports are collected without the files that only
    describe their facts, and a line for each would bury everything else."""
    by_company: dict[str, list[Mapping[str, Any]]] = {}
    for filing in filings:
        by_company.setdefault(filing["name"], []).append(filing)
    lines: list[str] = []
    for name, found in by_company.items():
        ends = sorted(f["period_end"] for f in found)
        which = (
            f"the {found[0]['form']} for the period ended {ends[0]} was"
            if len(found) == 1
            else f"{len(found)} reports for periods ended {ends[0]} to {ends[-1]} were"
        )
        example = "" if len(found) == 1 else "for example: "
        lines.append(
            f"{name}: {which} read with incomplete definitions ({example}{found[0]['problem']})."
        )
    return lines


def describe(basis: Mapping[str, Any]) -> list[str]:
    """The whole basis as sentences. A company that was never checked says so."""
    lines = [
        f"{f['name']}: the {f['form']} for the period ended {f['period_end']} is {f['problem']}."
        for f in basis["unread"]
    ]
    lines += _partial(basis["partial"])
    lines += [
        f"{item['ticker']}: no report is stored for {', '.join(item['quarters'])}."
        for item in basis["missing_quarters"]
    ]
    for item in basis["validation"]:
        parts = [
            f"{len(item['figures'][status])} figure(s) {words}"
            + (
                f" ({', '.join(item['figures'][status])})"
                if status in ("contradicted", "provisional")
                else ""
            )
            for status, words in STATUSES.items()
            if status in item["figures"]
        ]
        lines.append(
            f"{item['ticker']}: {'; '.join(parts)}."
            if parts
            else f"{item['ticker']}: no figure was checked against a printed statement."
        )
    if basis["without_filings"]:
        lines.append(f"Nothing is stored for {', '.join(basis['without_filings'])}.")
    return lines
