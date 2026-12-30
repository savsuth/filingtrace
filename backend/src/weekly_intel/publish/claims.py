"""The statements code writes itself, from the fact sheet and nothing else."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any, Literal

from weekly_intel.publish.format import count_of, joined
from weekly_intel.publish.words import (
    amounts,
    basis,
    beside,
    clause,
    day,
    days_in_words,
    filed,
    in_a_row,
    in_prose,
    months,
    number,
    possessive,
    sentence,
    span,
    status,
)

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
    1: "No company filed a report this week.",
    2: "No company filed a report this week.",
    3: "No company filed a report with readable figures this week.",
    4: "Fewer than two companies have comparable figures for the quarter reported this week.",
    5: "No change was shared by at least two thirds of the comparable companies.",
    6: "All reports of the week were processed, no figure is missing or under review, and no "
    "adverse combination of measures was identified.",
    7: "No hypothesis had been recorded by the end of this week. Hypotheses recorded since "
    "then are listed on the Hypotheses page.",
    8: "No figure reported this week contradicts the statements above.",
    9: "No report is expected in the next four weeks, based on last year's filing dates, and no "
    "hypothesis was open at the end of this week.",
}
# A week without filings changes nothing, and says so once.
EMPTY_IN_A_QUIET_WEEK = {
    **dict.fromkeys(range(1, 9), "No new information this week."),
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


_TOO_FEW = " Too few peers have reported to determine whether they moved in the same direction."


def _breadth(signal: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
    """Whether peers moved the same way, in the first group that can tell."""
    known = [b for b in signal["breadth"] if b["verdict"] != "unknown"]
    if not known:
        if not signal["breadth"]:
            return "", ()
        return _TOO_FEW, ()
    found = known[0]
    same, observed = len(found["same"]), found["observed"]
    if observed == 1:
        peers = f"the only comparable peer {'moved' if same else 'did not move'}"
    elif observed == 2 and same != 1:
        peers = f"{'both' if same else 'neither of the two'} comparable peers moved"
    else:
        some = "all" if same == observed else f"{number(same) if same else 'none'} of the"
        peers = f"{some} {number(observed)} comparable peers moved"
    return (
        f" In the {found['group_name']} group, {peers} in the same direction.",
        tuple(found["evidence"]),
    )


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
        *(_peer_statement(table, sheet["names"]) for table in sheet["peers"]),
        *_divergences(sheet),
        *(_trend_statement(5, trend, sheet["names"]) for trend in sheet["trends"]),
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
                "None of the companies covered filed a report this week. All figures and "
                f"comparisons are unchanged. {last['name']} filed the most recent report, a "
                f"{filed(last['form'])}, on {day(last['accepted_at'][:10])}.",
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
                f"There is no new evidence on {count_of(len(rest), 'open hypothesis')}: "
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
            _filings_summary(filings, [*names.values()], sheet["companies_covered"]),
            tuple(f["evidence"] for f in filings),
        )
    ]
    companies = sheet["companies"]
    if companies:
        ends = sorted(c["quarter_end"] for c in companies)
        reporting = {c["ticker"] for c in companies}
        when = (
            f"for the fiscal quarter that ended on {day(ends[0])}"
            if ends[0] == ends[-1]
            else f"for fiscal quarters that ended between {day(ends[0])} and {day(ends[-1])}"
        )
        out.append(
            Statement(
                1,
                "fact",
                f"The new figures are {when}.",
                tuple(f["evidence"] for f in filings if f["ticker"] in reporting),
            )
        )
    # Each company's largest move first, so that one company cannot fill the summary.
    leads = {s["ticker"]: s for s in reversed(signals)}.values()
    top = sorted(signals, key=lambda s: (s not in leads, signals.index(s)))[:3]
    moves = [_signal_statement(1, s, names[s["ticker"]]) for s in top]
    for ticker in dict.fromkeys(s["ticker"] for s in top):
        lead = next(s for s in top if s["ticker"] == ticker)
        other = _opposite(lead, signals)
        if other is not None and other not in top:
            moves.append(_signal_statement(1, other, names[ticker], "In contrast, "))
    # What holds for several moves is said once, after the last of them.
    silent = [s.text.endswith(_TOO_FEW) for s in moves]
    out += [
        replace(s, text=s.text.removesuffix(_TOO_FEW)) if any(silent[i + 1 :]) else s
        for i, s in enumerate(moves)
    ]
    if sum(silent) > 1:
        last = len(out) - len(moves) + max(i for i, s in enumerate(silent) if s)
        several = (
            " Too few peers have reported to determine whether others moved in the same direction."
        )
        out[last] = replace(out[last], text=out[last].text.removesuffix(_TOO_FEW) + several)
    if companies and not signals:
        out.append(
            Statement(
                1,
                "calculated",
                "None of the tracked measures changed enough to count at the companies that "
                "reported.",
                tuple(m["evidence"] for c in companies for m in c["metrics"][:1])
                or tuple(f["evidence"] for f in filings),
            )
        )
    out += [_trend_statement(1, trend, sheet["names"]) for trend in sheet["trends"][:2]]
    out += [replace(statement, section=1) for statement in _divergences(sheet)[:1]]
    out += [
        Statement(
            1,
            "calculated",
            f"The status of a hypothesis changed from {status(h['status_before'])} "
            f"to {status(h['status'])}: "
            f"{h['statement']} {h['reason']}",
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
            "failed": " It could not be processed, and none of its figures are used.",
        }.get(filing["extraction"], " Its figures have not been extracted.")
        out.append(
            Statement(
                2,
                "fact",
                f"{filing['name']} filed its {filed(filing['form'])} for the period ended "
                f"{day(filing['period_end'])} on {day(filing['accepted_at'][:10])}.{read}",
                (filing["evidence"],),
                filing["ticker"],
            )
        )
    names = {f["ticker"]: f["name"] for f in sheet["filings"]}
    rest = [_signal_statement(2, s, names[s["ticker"]]) for s in sheet["signals"]]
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
            listed = joined([f"{in_prose(m['name'])} {m['shown']}" for m in headline])
            out.append(
                Statement(
                    3,
                    "calculated",
                    f"{company['name']} in {company['quarter']}: {listed}.",
                    tuple(m["evidence"] for m in headline),
                    ticker,
                )
            )
        moves = [
            _signal_statement(3, s, company["name"])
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
        f"{s['name']} {s['shown_revenue']} ({_signed_growth(s['shown_growth'])})"
        for s in found["segments"]
    )
    return Statement(
        3,
        "calculated",
        f"{possessive(company['name'])} revenue by segment from "
        f"{span(found['period']['start'], found['period']['end'])}, with growth from a year "
        f"earlier: {listed}.",
        tuple(e for s in found["segments"] for e in s["evidence"]),
        company["ticker"],
    )


def _trend_statement(section: int, trend: Mapping[str, Any], names: Mapping[str, str]) -> Statement:
    agreeing, against = trend["agreeing"], trend["counterexamples"]
    count = len(agreeing) + len(against)
    where = f"{number(len(agreeing))} of {number(count)}" if against else f"all {number(count)}"
    listed = in_a_row(basis(trend["name"], trend["against"]), amounts([*agreeing, *against], names))
    text = (
        f"{trend['group_name']}, {months(trend['calendar_quarter'])}: "
        f"{sentence(trend['statement'])} at "
        f"{where} comparable companies. {listed}."
    )
    if trend["without_value"]:
        text += f" No data for {_named(trend['without_value'], names)}."
    evidence = [
        side["evidence"]
        for move in (*agreeing, *against)
        for side in (move["now"], move["before"])
        if side is not None
    ]
    return Statement(section, "calculated", text, tuple(evidence))


def _named(tickers: Iterable[str], names: Mapping[str, str]) -> str:
    return joined([names.get(t, t) for t in tickers])


def _waiting(sheet: Mapping[str, Any]) -> list[Statement]:
    filing_of = {f["ticker"]: f["evidence"] for f in sheet["filings"]}
    by_quarter: dict[str, list[Mapping[str, Any]]] = {}
    for group in sheet["trends_waiting"]:
        by_quarter.setdefault(group["calendar_quarter"], []).append(group)
    out: list[Statement] = []
    for quarter, groups in by_quarter.items():
        listed = joined(
            [f"{g['group_name']} ({g['observed']} of {g['members']} companies)" for g in groups]
        )
        out.append(
            Statement(
                5,
                "fact",
                f"Too few companies have reported for {months(quarter)} to identify a shared trend "
                f"in {listed}. At least {number(groups[0]['needed'])} are required.",
                tuple(dict.fromkeys(filing_of[t] for g in groups for t in g["reported_this_week"])),
            )
        )
    return out


def _risks(sheet: Mapping[str, Any], names: Mapping[str, str]) -> list[Statement]:
    out = [
        Statement(
            6,
            "fact",
            f"{possessive(filing['name'])} {filed(filing['form'])} could not be processed. "
            "Its figures are missing and are not treated as zero.",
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
            f"{r['name']} restated {in_prose(r['concept'])} {days_in_words(r['period'])} in its "
            f"{filed(r['form'])}. It is now {r['after']}, first reported as {r['before']}.",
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
            f"{possessive(c['name'])} segment growth for {c['quarter']} is not shown, because "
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
                f"{'Next week: ' if soon else ''}{event['name']} is likely to file its next "
                f"{filed(event['form'])} around {day(event['estimated_date'])}, 52 weeks after "
                "last year's filing. This date is an estimate and has not been announced."
                + (
                    f" The report would test the following hypothesis: {'; '.join(tests)}."
                    if tests
                    else ""
                ),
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
            f"{h['statement']} The test is {h['test']}. "
            f"{sentence(count_of(h['confirm_after'] - h['supporting'], 'more quarter'))} meeting "
            f"the test would confirm the hypothesis, and {h['reject_after'] - h['contradicting']} "
            f"failing it would reject it. Only quarters ending by {day(h['resolve_by'])} "
            "are counted.",
            (h["evidence"],),
            h["ticker"],
        )
        for h in sheet["hypotheses"]
        if _open(h)
    ]


def _hypothesis_statement(h: Mapping[str, Any]) -> Statement:
    moved = (
        f", {status(h['status_before'])} before this week"
        if h["this_week"] and h["status_before"] not in (None, h["status"])
        else ""
    )
    counted = (
        f"{h['supporting']} supporting, {h['contradicting']} contradicting, {h['neutral']} neutral"
        if h["supporting"] or h["contradicting"] or h["neutral"]
        else "none"
    )
    return Statement(
        7,
        "calculated",
        f"{h['statement']} Status: {status(h['status'])}{moved}, "
        f"with {h['confidence']} confidence. "
        f"{h['reason']} Quarters counted since it was recorded on {day(h['identified_on'])}: "
        f"{counted}. Latest figure: {h['explanation']}",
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


def _divergences(sheet: Mapping[str, Any]) -> list[Statement]:
    found, reported = _across(sheet)
    out: list[Statement] = []
    for item in found.get("divergences", ()):
        moves = [*item["up"], *item["down"]]
        if reported & {m["ticker"] for m in moves}:
            text = f"{months(found['calendar_quarter'])}: {item['text']}"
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
                undecided.append(in_prose(finding["name"]))
            else:
                text = f"{theme['name']}, {months(found['calendar_quarter'])}: {finding['text']}"
                out.append(Statement(5, "calculated", text, _sides(finding["moves"])))
    if undecided:
        out.append(
            Statement(
                5,
                "fact",
                "No shared trend was identified, or the data are insufficient, for "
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
            other = "worsened" if against == "negative" else "improved"
            these = "this measure" if len(opposed) == 1 else "these measures"
            out.append(
                Statement(
                    8,
                    "calculated",
                    f"{possessive(names[ticker])} {clause(mine[0])}. By contrast, {these} "
                    f"{other}: {joined([*map(beside, opposed)])}.",
                    _sides((mine[0], *opposed)),
                    ticker,
                )
            )
    for trend in sheet["trends"]:
        if against := trend["counterexamples"]:
            exceptions = amounts(against, sheet["names"])
            out.append(
                Statement(
                    8,
                    "calculated",
                    f"{trend['group_name']}: {sentence(trend['statement'])} at most "
                    "companies, with "
                    f"{'an exception that' if len(against) == 1 else 'exceptions that'} "
                    "moved in the opposite direction or by less than the threshold. "
                    f"{in_a_row(basis(trend['name'], trend['against']), exceptions)}.",
                    _sides(against),
                )
            )
    out += [
        Statement(
            8,
            "calculated",
            f'Evidence against the hypothesis "{h["statement"]}" '
            + " ".join(e["text"] for e in h["against"]),
            tuple(e["evidence"] for e in h["against"]),
            h["ticker"],
        )
        for h in sheet["hypotheses"]
        if h["against"]
    ]
    return out


def _signal_statement(
    section: int, signal: Mapping[str, Any], name: str, lead: str = ""
) -> Statement:
    words, peers = _breadth(signal)
    if section != 1 and not peers:
        words = ""  # section 4 says which groups cannot be compared yet
    sides = [side["evidence"] for side in (signal["now"], signal["before"]) if side is not None]
    return Statement(
        section,
        "calculated",
        f"{lead}{possessive(name)} {clause(signal)}.{words}",
        (*sides, *peers),
        signal["ticker"],
    )


def _peer_statement(table: Mapping[str, Any], names: Mapping[str, str]) -> Statement:
    ranked = ", ".join(f"{names[r['ticker']]} {r['shown']}" for r in table["rows"])
    missing = table["without_value"]
    without = f" No data for {_named(missing, names)}." if missing else ""
    return Statement(
        4,
        "calculated",
        f"{table['group_name']}, {months(table['calendar_quarter'])}, {in_prose(table['name'])}: "
        f"{ranked}. The median is {table['shown_median']}.{without}",
        tuple(r["evidence"] for r in table["rows"]),
    )


def _review_statements(sheet: Mapping[str, Any], names: Mapping[str, str]) -> list[Statement]:
    grouped: dict[tuple[str, str, str], list[str]] = {}
    for item in sheet["review"]:
        key = (item["ticker"], item["quarter"], item["reason"])
        grouped.setdefault(key, []).append(in_prose(item["name"]))
    filing_of = {f["ticker"]: f["evidence"] for f in sheet["filings"]}
    return [
        Statement(
            6,
            "fact",
            f"Withheld for review at {names[ticker]} in {quarter}: {joined(concepts)}. The reason: "
            f"{reason}.",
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
            f"Not calculated for {company['name']} in {company['quarter']}, because a required "
            "figure is missing or cannot be used: "
            f"{joined([in_prose(gap['metric']) for gap in company['gaps']])}.",
            (filing_of[company["ticker"]],),
            company["ticker"],
        )
        for company in sheet["companies"]
        if company["gaps"]
    ]


def _signed_growth(shown: str | None) -> str:
    if shown is None:
        return "growth not meaningful"
    return shown if shown.startswith("-") or not re.search("[1-9]", shown) else f"+{shown}"


def _filings_summary(filings: list[Mapping[str, Any]], names: Sequence[str], covered: int) -> str:
    unread = sum(1 for f in filings if f["extraction"] != "succeeded")
    tail = f" {sentence(number(unread))} could not be processed." if unread else ""
    filed_what = (
        "a report" if len(filings) == len(names) else f"{number(len(filings))} reports in all"
    )
    said = (
        f"{sentence(number(len(names)))} of the {number(covered)} companies covered filed "
        f"{filed_what} this week: {joined(names)}."
    )
    return said + tail
