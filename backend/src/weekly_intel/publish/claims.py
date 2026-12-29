"""The statements code writes itself, from the fact sheet and nothing else."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any, Literal

from weekly_intel.publish.crosscompany import in_a_row, signed
from weekly_intel.publish.format import count_of, joined

SECTIONS = {
    1: "Executive summary",
    2: "Most important developments",
    3: "Company-by-company changes",
    4: "Cross-company comparisons",
    5: "Industry trends",
    6: "Significant risks",
    7: "Emerging hypotheses",
    8: "Contradicting evidence",
    9: "What to monitor next week",
}
# What an empty section says. "Nothing" and "not looked at" must never read the same.
EMPTY = {
    1: "No filings were accepted this week.",
    2: "No filings were accepted this week.",
    3: "No company with readable results reported this week.",
    4: "No two companies have comparable values for the quarter reported this week.",
    5: "No move was shared by two thirds of the comparable members of a group that reported.",
    6: "Every filing of the week was read, no input or metric is missing or in doubt, and no "
    "figures of a company that reported pull against each other.",
    7: "No hypothesis was being tracked by the end of this week.",
    8: "Nothing reported this week contradicts the statements above.",
    9: "No report is expected in the next four weeks, judging by last year's dates, and no "
    "tracked hypothesis is open.",
}
# A week without filings changes nothing, and says so once.
EMPTY_IN_A_QUIET_WEEK = {
    **dict.fromkeys(range(1, 9), "Nothing new this week."),
    7: EMPTY[7],
    9: EMPTY[9],
}

# Briefings before briefing/5 are shown under the titles they were written for.
SECTIONS_BEFORE_COMPARISON = {
    1: "Executive summary",
    2: "Company developments",
    3: "Financial performance and notable changes",
    4: "Cross-company and industry trends",
    5: "Competitor comparisons",
    6: "Risks and anomalies",
    7: "Upcoming events",
    8: "What to monitor, and scenarios",
    9: "Tracked hypotheses",
}
EMPTY_BEFORE_COMPARISON = {
    1: "No filings were accepted this week.",
    2: "No filings were accepted this week.",
    3: "No company with readable results reported this week.",
    4: "No move was shared by two thirds of the comparable members of a group that reported.",
    5: "No peer group has two members with comparable values for a shared quarter.",
    6: "Every filing of the week was read, and no input or metric is missing or in doubt.",
    7: "No report is expected in the next four weeks, judging by last year's dates.",
    8: "No tracked hypothesis is open. Scenarios are written only with a model (--ai).",
    9: "No hypotheses are configured.",
}
# Sections 4 and 8 of a briefing made before the trends (briefing/4) were left to a model.
EMPTY_BEFORE_TRENDS = {
    **EMPTY_BEFORE_COMPARISON,
    4: "No interpretation was generated. This section is written only with a model (--ai).",
    8: "No scenarios were generated. This section is written only with a model (--ai).",
}


def outline(sheet: Mapping[str, Any]) -> list[tuple[int, str, str]]:
    """Number, title and empty text of every section, for the version ``sheet`` was made by."""
    if "comparison" in sheet:
        titles, empty = SECTIONS, EMPTY if sheet["filings"] else EMPTY_IN_A_QUIET_WEEK
    elif "trends" in sheet:
        titles, empty = SECTIONS_BEFORE_COMPARISON, EMPTY_BEFORE_COMPARISON
    else:
        titles, empty = SECTIONS_BEFORE_COMPARISON, EMPTY_BEFORE_TRENDS
    return [(number, title, empty[number]) for number, title in titles.items()]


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


def _change(signal: Mapping[str, Any]) -> str:
    if signal["before"] is None:
        return (
            f"{signal['name']} was {signal['now']['shown']} in {signal['now']['quarter']}: "
            f"{signal['meaning']}."
        )
    # "Rose 1.4x to 2.9x" would read as a multiplication.
    size = "" if signal["shown_change"].endswith("x") else f" {signal['shown_change']}"
    return (
        f"{signal['name']} {signal['direction']}{size} to "
        f"{signal['now']['shown']} in {signal['now']['quarter']}, from {_earlier(signal)}."
    )


def _earlier(signal: Mapping[str, Any]) -> str:
    since = "the quarter before" if signal["against"] == "previous_quarter" else "a year earlier"
    return f"{signal['before']['shown']} {since}"


_TOO_FEW = " Too few peers can be compared to say whether it is shared."


def _breadth(signal: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
    """Whether peers moved the same way, in the first group that can tell."""
    known = [b for b in signal["breadth"] if b["verdict"] != "unknown"]
    if not known:
        if not signal["breadth"]:
            return "", ()
        return _TOO_FEW, ()
    found = known[0]
    of = f"{found['observed']} comparable peers in {found['group_name']}"
    words = {
        "shared": f" Shared: {len(found['same'])} of {of} moved the same way.",
        "mixed": f" {len(found['same'])} of {of} moved the same way.",
        "specific": f" Specific to it so far: none of {of} moved the same way.",
    }
    return words[found["verdict"]], tuple(found["evidence"])


def write_statements(sheet: Mapping[str, Any]) -> list[Statement]:
    if not sheet["filings"]:
        return _quiet_week(sheet)
    names = {f["ticker"]: f["name"] for f in sheet["filings"]}
    summary = _summary(sheet, names)
    developments = _developments(sheet, {s.evidence for s in summary})
    return [
        *summary,
        *developments,
        *_performance(sheet, {s.evidence for s in (*summary, *developments)}),
        *(_peer_statement(table) for table in sheet["peers"]),
        *_divergences(sheet),
        *(_trend_statement(5, trend) for trend in sheet["trends"]),
        *_industry(sheet),
        *_waiting(sheet),
        *_tensions(sheet, names),
        *_risks(sheet, names),
        *(_hypothesis_statement(h) for h in sheet["hypotheses"]),
        *_contradictions(sheet, names),
        *_expected(sheet),
        *_to_monitor(sheet),
    ]


def _quiet_week(sheet: Mapping[str, Any]) -> list[Statement]:
    """No filing, so no figure changed: what still stands, and what comes next."""
    out: list[Statement] = []
    last = sheet["last_filing"]
    if last is not None:
        out.append(
            Statement(
                1,
                "fact",
                "A quiet week: no covered company filed a report, so no figure and no comparison "
                f"changed. The latest report is the {last['form']} of {last['name']}, accepted on "
                f"{_day(last['accepted_at'][:10])}.",
                (last["evidence"],),
            )
        )
    waiting = [h for h in sheet["hypotheses"] if _open(h)]
    changed = [h for h in sheet["hypotheses"] if h["this_week"]]
    out += [_hypothesis_statement(h) for h in changed]
    if rest := [h for h in waiting if h not in changed]:
        out.append(
            Statement(
                7,
                "calculated",
                f"{count_of(len(rest), 'tracked hypothesis')} without new evidence: "
                f"{' '.join(h['statement'] for h in rest)}",
                tuple(h["evidence"] for h in rest),
            )
        )
    return [*out, *_expected(sheet), *_to_monitor(sheet)]


def _summary(sheet: Mapping[str, Any], names: Mapping[str, str]) -> list[Statement]:
    """What the week brought, who drives it, what speaks against it, what it changed."""
    filings, signals = sheet["filings"], sheet["signals"]
    if not filings:
        return []
    out = [
        Statement(
            1,
            "fact",
            _filings_summary(filings, len(names), sheet["companies_covered"]),
            tuple(f["evidence"] for f in filings),
        )
    ]
    companies = sheet["companies"]
    if companies:
        ends = sorted(c["quarter_end"] for c in companies)
        when = _day(ends[0]) if ends[0] == ends[-1] else f"{_day(ends[0])} to {_day(ends[-1])}"
        reporting = {c["ticker"] for c in companies}
        out.append(
            Statement(
                1,
                "fact",
                "The filings are this week's events. Their figures are quarterly: they describe "
                f"fiscal quarters that ended {'on' if ends[0] == ends[-1] else 'from'} {when} and "
                "were first reported this week.",
                tuple(f["evidence"] for f in filings if f["ticker"] in reporting),
            )
        )
    # Each company's largest move first, so that one company cannot fill the summary.
    leads = {s["ticker"]: s for s in reversed(signals)}.values()
    top = sorted(signals, key=lambda s: (s not in leads, signals.index(s)))[:3]
    moves = [_signal_statement(1, s, f"{names[s['ticker']]}: ") for s in top]
    for ticker in dict.fromkeys(s["ticker"] for s in top):
        lead = next(s for s in top if s["ticker"] == ticker)
        other = _opposite(lead, signals)
        if other is not None and other not in top:
            moves.append(_signal_statement(1, other, f"{names[ticker]}, pointing the other way: "))
    # What holds for several moves is said once, after the last of them.
    silent = [s.text.endswith(_TOO_FEW) for s in moves]
    out += [
        replace(s, text=s.text.removesuffix(_TOO_FEW)) if any(silent[i + 1 :]) else s
        for i, s in enumerate(moves)
    ]
    if sum(silent) > 1:
        last = len(out) - len(moves) + max(i for i, s in enumerate(silent) if s)
        several = out[last].text.replace("whether it is shared", "whether these moves are shared")
        out[last] = replace(out[last], text=several)
    if companies and not signals:
        out.append(
            Statement(
                1,
                "calculated",
                "No tracked metric of the companies that reported moved past its threshold.",
                tuple(m["evidence"] for c in companies for m in c["metrics"][:1])
                or tuple(f["evidence"] for f in filings),
            )
        )
    out += [_trend_statement(1, trend) for trend in sheet["trends"][:2]]
    out += [replace(statement, section=1) for statement in _divergences(sheet)[:1]]
    out += [
        Statement(
            1,
            "calculated",
            f"Tracked hypothesis on {h['ticker']} went from {h['status_before']} to "
            f"{h['status']}: {h['statement']} {h['reason']}",
            (h["evidence"],),
            h["ticker"],
        )
        for h in sheet["hypotheses"]
        if h["this_week"] and h["status_before"] not in (None, h["status"])
    ]
    return out


def _opposite(
    signal: Mapping[str, Any], signals: list[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    """The company's largest move of the other tone. Signals come largest first."""
    against = {"positive": "negative", "negative": "positive"}.get(signal["tone"])
    return next(
        (s for s in signals if s["ticker"] == signal["ticker"] and s["tone"] == against), None
    )


def _developments(sheet: Mapping[str, Any], said: set[tuple[str, ...]]) -> list[Statement]:
    """The reports of the week, and the largest moves the summary had no room for."""
    out: list[Statement] = []
    for filing in sheet["filings"]:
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
    names = {f["ticker"]: f["name"] for f in sheet["filings"]}
    rest = [_signal_statement(2, s, f"{names[s['ticker']]}: ") for s in sheet["signals"]]
    return out + [s for s in rest if s.evidence not in said][:3]


def _performance(sheet: Mapping[str, Any], said: set[tuple[str, ...]]) -> list[Statement]:
    """Each company's headline figures, and the moves that sections 1 and 2 did not state."""
    out: list[Statement] = []
    for company in sheet["companies"]:
        ticker = company["ticker"]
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
        moves = [
            _signal_statement(3, s, f"{company['name']}: ")
            for s in sheet["signals"]
            if s["ticker"] == ticker
        ]
        out += [s for s in moves if s.evidence not in said]
        if company["segments"] and company["segments"]["segments"]:
            out.append(_segment_statement(company))
    return out


def _segment_statement(company: Mapping[str, Any]) -> Statement:
    found = company["segments"]
    listed = "; ".join(
        f"{s['name']} {s['shown_revenue']}"
        + (f", growth {s['shown_growth']}" if s["shown_growth"] else ", growth not meaningful")
        for s in found["segments"]
    )
    return Statement(
        3,
        "calculated",
        f"{company['name']}, revenue by segment, {_day(found['period']['start'])} to "
        f"{_day(found['period']['end'])}: {listed}. Growth compares the two years as this "
        "report states them.",
        tuple(e for s in found["segments"] for e in s["evidence"]),
        company["ticker"],
    )


def _moved(move: Mapping[str, Any]) -> str:
    if move["before"] is None:
        return f"{move['ticker']} {move['now']['shown']}"
    return f"{move['ticker']} {signed(move['direction'], move['shown_change'])}"


def _trend_statement(section: int, trend: Mapping[str, Any]) -> Statement:
    agreeing, against = trend["agreeing"], trend["counterexamples"]
    since = {
        "previous_quarter": ", change over the quarter before",
        "year_ago": ", change over a year",
        "zero": "",
    }[trend["against"]]
    text = (
        f"{trend['group_name']}, quarters nearest calendar {trend['calendar_quarter']}: "
        f"{trend['statement']} at {len(agreeing)} of {len(agreeing) + len(against)} comparable "
        f"companies ({in_a_row(trend['name'] + since, [*map(_moved, agreeing)])})."
    )
    if against:
        text += f" The others: {', '.join(map(_moved, against))}."
    if trend["without_value"]:
        text += f" No data for {joined(trend['without_value'])}."
    evidence = [
        side["evidence"]
        for move in (*agreeing, *against)
        for side in (move["now"], move["before"])
        if side is not None
    ]
    return Statement(section, "calculated", text, tuple(evidence))


def _waiting(sheet: Mapping[str, Any]) -> list[Statement]:
    filing_of = {f["ticker"]: f["evidence"] for f in sheet["filings"]}
    return [
        Statement(
            5,
            "fact",
            f"{group['group_name']}, quarters nearest calendar {group['calendar_quarter']}: at "
            f"most {group['observed']} of {group['members']} companies can be compared on any "
            f"metric. A shared trend is stated only when {group['needed']} or more can be.",
            tuple(filing_of[t] for t in group["reported_this_week"]),
        )
        for group in sheet["trends_waiting"]
    ]


def _risks(sheet: Mapping[str, Any], names: Mapping[str, str]) -> list[Statement]:
    out = [
        Statement(
            6,
            "fact",
            f"The {filing['form']} of {filing['name']} was not read. Its quarter is "
            "missing, not zero.",
            (filing["evidence"],),
            filing["ticker"],
        )
        for filing in sheet["filings"]
        if filing["extraction"] != "succeeded"
    ]
    out += [
        Statement(
            6,
            "fact",
            f"{r['name']} restated {r['concept']} for {r['period']} in its {r['form']}: "
            f"{r['after']}, first reported as {r['before']}.",
            (r["evidence"], *r["facts"]),
            r["ticker"],
        )
        for r in sheet["restatements"]
    ]
    out += _review_statements(sheet, names)
    out += _gap_statements(sheet)
    filing_of = {f["ticker"]: f["evidence"] for f in sheet["filings"]}
    out += [
        Statement(
            6,
            "fact",
            f"{c['name']}, {c['quarter']}: segment growth is withheld, because "
            f"{c['segments']['withheld']}.",
            (filing_of[c["ticker"]],),
            c["ticker"],
        )
        for c in sheet["companies"]
        if c["segments"] and c["segments"]["withheld"]
    ]
    return out


def _expected(sheet: Mapping[str, Any]) -> list[Statement]:
    next_week = date.fromisoformat(sheet["week_end"]) + timedelta(days=7)
    open_tests = {
        ticker: [h["test"] for h in sheet["hypotheses"] if h["ticker"] == ticker and _open(h)]
        for ticker in {e["ticker"] for e in sheet["upcoming"]}
    }
    out: list[Statement] = []
    for event in sheet["upcoming"]:
        soon = date.fromisoformat(event["estimated_date"]) <= next_week
        tests = open_tests[event["ticker"]]
        out.append(
            Statement(
                9,
                "calculated",
                f"{'Next week: ' if soon else ''}{event['name']} is estimated to file its "
                f"{event['form']} around {_day(event['estimated_date'])}, 52 weeks after last "
                "year's. This is not an announced date."
                + (f" It would test: {'; '.join(tests)}." if tests else ""),
                (event["evidence"],),
                event["ticker"],
            )
        )
    return out


def _open(hypothesis: Mapping[str, Any]) -> bool:
    return hypothesis["status"] not in ("confirmed", "rejected", "inconclusive")


def _to_monitor(sheet: Mapping[str, Any]) -> list[Statement]:
    """What the next reports would have to show to settle each open hypothesis."""
    return [
        Statement(
            9,
            "calculated",
            f"{h['ticker']}, {h['test']}: "
            f"{count_of(h['confirm_after'] - h['supporting'], 'more quarter')} meeting it would "
            f"confirm the hypothesis; {h['reject_after'] - h['contradicting']} missing it would "
            f"reject it. Only quarters that end by {_day(h['resolve_by'])} count.",
            (h["evidence"],),
            h["ticker"],
        )
        for h in sheet["hypotheses"]
        if _open(h)
    ]


def _hypothesis_statement(h: Mapping[str, Any]) -> Statement:
    moved = (
        f", {h['status_before']} before this week"
        if h["this_week"] and h["status_before"] not in (None, h["status"])
        else ""
    )
    counted = (
        f"{h['supporting']} for, {h['contradicting']} against, {h['neutral']} undecided"
        if h["supporting"] or h["contradicting"] or h["neutral"]
        else "no quarter yet"
    )
    return Statement(
        7,
        "calculated",
        f"{h['statement']} Status: {h['status']}{moved}; {h['confidence']} confidence in it. "
        f"{h['reason']} Since it was written on {_day(h['identified_on'])}: {counted}. "
        f"Latest: {h['explanation']}",
        (h["evidence"],),
        h["ticker"],
    )


def _across(sheet: Mapping[str, Any]) -> tuple[Mapping[str, Any], set[str]]:
    """The comparison of the core companies, and those of them that reported this week."""
    return sheet["comparison"] or {}, {c["ticker"] for c in sheet["companies"]}


def _sides(moves: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    return tuple(
        side["evidence"] for m in moves for side in (m["now"], m["before"]) if side is not None
    )


def _nearest(found: Mapping[str, Any]) -> str:
    """The comparison may be a quarter behind a company that has already reported the next."""
    return f" Based on the fiscal quarters nearest calendar {found['calendar_quarter']}."


def _divergences(sheet: Mapping[str, Any]) -> list[Statement]:
    found, reported = _across(sheet)
    out: list[Statement] = []
    for item in found.get("divergences", ()):
        moves = [*item["up"], *item["down"]]
        if reported & {m["ticker"] for m in moves}:
            text = item["text"] + _nearest(found)
            out.append(Statement(4, "calculated", text, _sides(moves)))
    return out


def _industry(sheet: Mapping[str, Any]) -> list[Statement]:
    """Developments across companies, where enough of them can be read to say anything."""
    found, reported = _across(sheet)
    out: list[Statement] = []
    undecided: list[str] = []
    filings = {f["ticker"]: f["evidence"] for f in sheet["filings"]}
    for theme in found.get("developments", ()):
        for finding in theme["findings"]:
            if not reported & {m["ticker"] for m in finding["moves"]}:
                continue
            if finding["verdict"] not in ("shared", "opposite"):
                undecided.append(f"{theme['name']} ({finding['name']})")
            else:
                text = f"{theme['name']}: {finding['text']}{_nearest(found)}"
                out.append(Statement(5, "calculated", text, _sides(finding["moves"])))
    if undecided:
        out.append(
            Statement(
                5,
                "fact",
                "No common direction, or too few companies to tell, for "
                f"{joined([*dict.fromkeys(undecided)])}.",
                tuple(filings[t] for t in sorted(reported & set(filings))),
            )
        )
    return out


def _tensions(sheet: Mapping[str, Any], names: Mapping[str, str]) -> list[Statement]:
    """Figures of one company that pull against each other, and rising customer concentration."""
    found, reported = _across(sheet)
    out = [
        Statement(
            6, "calculated", f"{names[t['ticker']]}: {t['text']}", _sides(t["moves"]), t["ticker"]
        )
        for t in found.get("tensions", ())
        if t["ticker"] in reported
    ]
    shares = {
        c["ticker"]: c for theme in found.get("developments", ()) for c in theme["concentration"]
    }
    out += [
        Statement(6, "calculated", c["text"], tuple(c["evidence"]), ticker)
        for ticker, c in shares.items()
        if ticker in reported and c["rising"]
    ]
    return out


def _contradictions(sheet: Mapping[str, Any], names: Mapping[str, str]) -> list[Statement]:
    """What speaks against the statements above: moves of the other tone, members that did not
    follow a trend, and evidence against a hypothesis."""
    out: list[Statement] = []
    signals = sheet["signals"]
    for ticker in dict.fromkeys(s["ticker"] for s in signals):
        mine = [s for s in signals if s["ticker"] == ticker and s["tone"] != "neutral"]
        if not mine:
            continue
        against = {"positive": "negative", "negative": "positive"}.get(mine[0]["tone"])
        if opposed := [s for s in mine if s["tone"] == against][:3]:
            listed = "; ".join(map(_beside, opposed))
            out.append(
                Statement(
                    8,
                    "calculated",
                    f"{names[ticker]}: {mine[0]['name']} moved to {mine[0]['now']['shown']}. "
                    f"Pointing the other way: {listed}.",
                    _sides((mine[0], *opposed)),
                    ticker,
                )
            )
    for trend in sheet["trends"]:
        if against := trend["counterexamples"]:
            out.append(
                Statement(
                    8,
                    "calculated",
                    f"{trend['group_name']}: not every company follows the trend that "
                    f"{trend['statement']}. The others: {', '.join(map(_moved, against))} "
                    f"({trend['name']}).",
                    _sides(against),
                )
            )
    out += [
        Statement(
            8,
            "calculated",
            f'Against the hypothesis "{h["statement"]}": '
            + " ".join(e["text"] for e in h["against"]),
            tuple(e["evidence"] for e in h["against"]),
            h["ticker"],
        )
        for h in sheet["hypotheses"]
        if h["against"]
    ]
    return out


def _beside(signal: Mapping[str, Any]) -> str:
    said = f"{signal['name']} {signal['now']['shown']}"
    return said if signal["before"] is None else f"{said}, from {_earlier(signal)}"


def _signal_statement(section: int, signal: Mapping[str, Any], prefix: str = "") -> Statement:
    words, peers = _breadth(signal)
    if section != 1 and not peers:
        words = ""  # section 4 says which groups cannot be compared yet
    sides = [side["evidence"] for side in (signal["now"], signal["before"]) if side is not None]
    return Statement(
        section,
        "calculated",
        prefix + _change(signal) + words,
        (*sides, *peers),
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
        4,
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
            f"{company['name']}, {company['quarter']}: not calculated, because an input is "
            f"missing or not usable: {', '.join(gap['metric'] for gap in company['gaps'])}.",
            (filing_of[company["ticker"]],),
            company["ticker"],
        )
        for company in sheet["companies"]
        if company["gaps"]
    ]


def _filings_summary(filings: list[Mapping[str, Any]], companies: int, covered: int) -> str:
    unread = sum(1 for f in filings if f["extraction"] != "succeeded")
    tail = f" {unread} could not be used." if unread else ""
    said = (
        f"{count_of(len(filings), 'filing')} from {companies} of the {covered} companies covered."
    )
    return said + tail
