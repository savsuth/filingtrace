"""The statements code writes itself, from the fact sheet and nothing else."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

SECTIONS = {
    1: "Executive summary",
    2: "Company developments",
    3: "Financial performance and notable changes",
    4: "Cross-company and industry trends",
    5: "Competitor comparisons",
    6: "Risks and anomalies",
    7: "Upcoming events",
    8: "Scenarios and implications",
    9: "Tracked hypotheses",
}
# What an empty section says. "Nothing" and "not looked at" must never read the same.
EMPTY = {
    1: "No filings were accepted this week.",
    2: "No filings were accepted this week.",
    3: "No company with readable results reported this week.",
    4: "No interpretation was generated. This section is written only with a model (--ai).",
    5: "No peer group has two members with comparable values for a shared quarter.",
    6: "Every filing of the week was read, and no input or metric is missing or in doubt.",
    7: "No report is expected in the next four weeks, judging by last year's dates.",
    8: "No scenarios were generated. This section is written only with a model (--ai).",
    9: "No hypotheses are configured.",
}

Label = Literal["fact", "calculated", "interpretation", "hypothesis"]
Confidence = Literal["low", "medium", "high"]


@dataclass(frozen=True)
class Statement:
    section: int
    label: Label
    text: str
    evidence: tuple[str, ...]
    ticker: str | None = None
    confidence: Confidence | None = None
    author: Literal["code", "model"] = "code"


def _day(iso: str) -> str:
    day = date.fromisoformat(iso)
    return f"{day.day} {day:%B %Y}"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _change(signal: Mapping[str, Any]) -> str:
    since = "the quarter before" if signal["against"] == "previous_quarter" else "a year earlier"
    return (
        f"{signal['name']} {signal['direction']} {signal['shown_change']} to "
        f"{signal['now']['shown']} in {signal['now']['quarter']}, from "
        f"{signal['before']['shown']} {since}."
    )


def write_statements(sheet: Mapping[str, Any]) -> list[Statement]:
    filings, signals = sheet["filings"], sheet["signals"]
    companies = {c["ticker"]: c for c in sheet["companies"]}
    names = {f["ticker"]: f["name"] for f in filings}
    out: list[Statement] = []
    if filings:
        out.append(
            Statement(
                1,
                "fact",
                _filings_summary(filings, len(names), sheet["companies_covered"]),
                tuple(f["evidence"] for f in filings),
            )
        )
    for signal in signals[:3]:
        out.append(_signal_statement(1, signal, f"{names[signal['ticker']]}: "))
    for filing in filings:
        read = {
            "succeeded": "",
            "failed": " It could not be read, so none of its figures are used.",
        }.get(filing["extraction"], " Its figures have not been extracted.")
        out.append(
            Statement(
                2,
                "fact",
                f"{filing['name']} filed its {filing['form']} for the period ended "
                f"{_day(filing['period_end'])}, accepted on {_day(filing['accepted_at'][:10])}."
                f"{read}",
                (filing["evidence"],),
                filing["ticker"],
            )
        )
    for ticker, company in companies.items():
        shown = {m["metric_key"]: m for m in company["metrics"]}
        headline = [
            shown[key]
            for key in (
                "revenue_growth_yoy",
                "operating_margin",
                "net_margin",
                "free_cash_flow",
                "efficiency_ratio",
            )
            if key in shown
        ]
        if headline:
            listed = "; ".join(f"{m['name']} {m['shown']}" for m in headline)
            out.append(
                Statement(
                    3,
                    "calculated",
                    f"{company['name']}, {company['quarter']}: {listed}.",
                    tuple(m["evidence"] for m in headline),
                    ticker,
                )
            )
        out += [_signal_statement(3, s) for s in signals if s["ticker"] == ticker]
    out += [_peer_statement(table) for table in sheet["peers"]]
    for filing in filings:
        if filing["extraction"] == "failed":
            out.append(
                Statement(
                    6,
                    "fact",
                    f"The {filing['form']} of {filing['name']} could not be read. Its quarter is "
                    "missing, not zero.",
                    (filing["evidence"],),
                    filing["ticker"],
                )
            )
    out += _review_statements(sheet, names)
    out += _gap_statements(sheet)
    out += [
        Statement(
            7,
            "calculated",
            f"{event['name']} is estimated to file a {event['form']} around "
            f"{_day(event['estimated_date'])}, 52 weeks after last year's. Not an announced date.",
            (event["evidence"],),
            event["ticker"],
        )
        for event in sheet["upcoming"]
    ]
    out += [
        Statement(
            9,
            "calculated",
            f"{h['statement']} Status: {h['status']}. {h['explanation']}",
            (h["evidence"],),
            h["ticker"],
        )
        for h in sheet["hypotheses"]
    ]
    return out


def _signal_statement(section: int, signal: Mapping[str, Any], prefix: str = "") -> Statement:
    return Statement(
        section,
        "calculated",
        prefix + _change(signal),
        (signal["now"]["evidence"], signal["before"]["evidence"]),
        signal["ticker"],
    )


def _peer_statement(table: Mapping[str, Any]) -> Statement:
    ranked = ", ".join(f"{r['ticker']} {r['shown']}" for r in table["rows"])
    without = (
        f" No comparable value: {', '.join(table['without_value'])}."
        if table["without_value"]
        else ""
    )
    return Statement(
        5,
        "calculated",
        f"{table['group_name']}, {table['name']}, quarters nearest calendar "
        f"{table['calendar_quarter']}: {ranked}; median {table['shown_median']}.{without}",
        tuple(r["evidence"] for r in table["rows"]),
    )


def _review_statements(sheet: Mapping[str, Any], names: Mapping[str, str]) -> list[Statement]:
    grouped: dict[tuple[str, str, str], list[str]] = {}
    for item in sheet["review"]:
        key = (item["ticker"], item["quarter"], item["reason"])
        grouped.setdefault(key, []).append(item["concept"].replace("_", " "))
    filing_of = {f["ticker"]: f["evidence"] for f in sheet["filings"]}
    return [
        Statement(
            6,
            "fact",
            f"{names[ticker]}, {quarter}: {', '.join(concepts)} withheld for review ({reason}).",
            (filing_of[ticker],),
            ticker,
        )
        for (ticker, quarter, reason), concepts in grouped.items()
    ]


def _gap_statements(sheet: Mapping[str, Any]) -> list[Statement]:
    """Metrics that could not be calculated for the quarter just reported."""
    filing_of = {f["ticker"]: f["evidence"] for f in sheet["filings"]}
    return [
        Statement(
            6,
            "fact",
            f"{company['name']}, {company['quarter']}: not calculated for want of a usable "
            f"input: {', '.join(gap['metric'] for gap in company['gaps'])}.",
            (filing_of[company["ticker"]],),
            company["ticker"],
        )
        for company in sheet["companies"]
        if company["gaps"]
    ]


def _filings_summary(filings: list[Mapping[str, Any]], companies: int, covered: int) -> str:
    who = "1 company" if companies == 1 else f"{companies} companies"
    unread = sum(1 for f in filings if f["extraction"] != "succeeded")
    tail = f" {unread} could not be used." if unread else ""
    return f"{_count(len(filings), 'filing')} from {who}, of {covered} covered.{tail}"
