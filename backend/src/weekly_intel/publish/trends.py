"""Whether a move is one company's own or shared by its peers.

One rule of ``config/metrics.yaml`` (``signals``) is applied to every member of a peer group,
for the fiscal quarters nearest one calendar quarter. A trend is stated only if at least
``MIN_OBSERVED`` members have a usable value and two thirds of those moved the same way past
the threshold. The members that did not are always named, and so are those without a value:
the reader sees what speaks against a trend and how much of the group it rests on.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from weekly_intel.analyze.config import Metric, SignalRule
from weekly_intel.publish.format import format_change, format_value

MIN_OBSERVED = 3
Quarter = tuple[int, int]
Row = Mapping[str, Any]
Series = Mapping[Quarter, Mapping[str, Row]]


def quarter_label(quarter: Quarter) -> str:
    return f"Q{quarter[1]} FY{quarter[0]}"


def back(quarter: Quarter, count: int) -> Quarter:
    index = quarter[0] * 4 + quarter[1] - 1 - count
    return index // 4, index % 4 + 1


def shown(row: Row, name: str, unit: str) -> dict[str, Any]:
    return {
        "evidence": f"M{row['id']}",
        "metric_key": row["metric_key"],
        "name": name,
        "quarter": quarter_label((row["fiscal_year"], row["fiscal_quarter"])),
        "value": format(row["value"], "f"),
        "shown": format_value(row["value"], unit),
    }


def movement(
    ticker: str, series: Series, quarter: Quarter, rule: SignalRule, metric: Metric
) -> dict[str, Any] | None:
    """How far the metric moved by the rule; None unless every value it needs is usable."""
    now = series.get(quarter, {}).get(rule.metric)
    if not now or now["state"] != "present":
        return None
    before = None
    change: Decimal = now["value"]
    if rule.against != "zero":
        before = series.get(back(quarter, 1 if rule.against == "previous_quarter" else 4), {}).get(
            rule.metric
        )
        if not before or before["state"] != "present":
            return None
        change = now["value"] - before["value"]
    size = "flat" if abs(change) < rule.threshold else "up" if change > 0 else "down"
    better = {"up": change > 0, "down": change < 0}.get(metric.direction)
    return {
        "ticker": ticker,
        "metric_key": rule.metric,
        "name": metric.name,
        "moved": size,
        "meaning": {"up": rule.up, "down": rule.down}.get(size),
        "direction": "rose" if change > 0 else "fell" if change < 0 else "did not move",
        "tone": "neutral" if better is None else "positive" if better else "negative",
        "change": format(change, "f"),
        "shown_change": format_change(change, metric.shown_unit),
        "against": rule.against,
        "materiality": str(round(abs(change) / rule.threshold, 2)),
        "now": shown(now, metric.name, metric.shown_unit),
        "before": shown(before, metric.name, metric.shown_unit) if before else None,
    }


def _at(series: Series, nearest: str) -> Quarter | None:
    """The fiscal quarter of a company nearest a calendar quarter."""
    for quarter, metrics in series.items():
        if any(row["calendar_quarter"] == nearest for row in metrics.values()):
            return quarter
    return None


def calendar_quarter(series: Series, quarter: Quarter) -> str | None:
    return next((row["calendar_quarter"] for row in series.get(quarter, {}).values()), None)


def group_movements(
    tickers: Sequence[str],
    values: Mapping[str, Series],
    nearest: str,
    rule: SignalRule,
    metric: Metric,
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for ticker in tickers:
        series = values.get(ticker, {})
        quarter = _at(series, nearest)
        moved = movement(ticker, series, quarter, rule, metric) if quarter else None
        if moved is not None:
            found.append(moved)
    return found


def breadth(
    signal: Mapping[str, Any],
    group: Mapping[str, Any],
    values: Mapping[str, Series],
    quarter: Quarter,
    rule: SignalRule,
    metric: Metric,
) -> dict[str, Any] | None:
    """How many peers with a usable value moved the way ``signal`` did."""
    peers = [t for t in group["tickers"] if t != signal["ticker"]]
    nearest = calendar_quarter(values[signal["ticker"]], quarter)
    if not peers or nearest is None:
        return None
    others = group_movements(peers, values, nearest, rule, metric)
    same = [o["ticker"] for o in others if o["moved"] == signal["moved"]]
    if len(others) < MIN_OBSERVED - 1:
        verdict = "unknown"
    elif not same:
        verdict = "specific"
    else:
        verdict = "shared" if len(same) * 3 >= len(others) * 2 else "mixed"
    return {
        "group": group["slug"],
        "group_name": group["name"],
        "verdict": verdict,
        "observed": len(others),
        "peers": len(peers),
        "same": same,
        "evidence": [o["now"]["evidence"] for o in others],
    }


def group_trends(
    groups: Sequence[Mapping[str, Any]],
    values: Mapping[str, Series],
    latest: Mapping[str, Quarter],
    rules: Sequence[SignalRule],
    metrics: Mapping[str, Metric],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Trends of the groups that ``latest`` (the companies reporting this week) belong to, and
    the groups for which too few members can be compared yet."""
    trends: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    for group in groups:
        reporting = {t: q for t, q in latest.items() if t in group["tickers"]}
        quarters = {calendar_quarter(values[t], q) for t, q in reporting.items()} - {None}
        if not quarters or len(group["tickers"]) < 2:
            continue
        nearest = max(str(q) for q in quarters)
        most = 0
        for rule in rules:
            metric = metrics[rule.metric]
            moves = group_movements(group["tickers"], values, nearest, rule, metric)
            most = max(most, len(moves))
            if len(moves) < MIN_OBSERVED:
                continue
            for way in ("up", "down"):
                agreeing = [m for m in moves if m["moved"] == way]
                if len(agreeing) * 3 < len(moves) * 2:
                    continue
                agreeing.sort(key=lambda m: (-abs(Decimal(m["change"])), m["ticker"]))
                trends.append(
                    {
                        "group": group["slug"],
                        "group_name": group["name"],
                        "metric_key": rule.metric,
                        "name": metric.name,
                        "statement": rule.up if way == "up" else rule.down,
                        "against": rule.against,
                        "calendar_quarter": nearest,
                        "agreeing": agreeing,
                        "counterexamples": [m for m in moves if m["moved"] != way],
                        "without_value": sorted(
                            set(group["tickers"]) - {m["ticker"] for m in moves}
                        ),
                        "reported_this_week": sorted(set(reporting) & {m["ticker"] for m in moves}),
                    }
                )
        if most < MIN_OBSERVED:
            waiting.append(
                {
                    "group": group["slug"],
                    "group_name": group["name"],
                    "calendar_quarter": nearest,
                    "observed": most,
                    "members": len(group["tickers"]),
                    "needed": MIN_OBSERVED,
                    "reported_this_week": sorted(reporting),
                }
            )
    trends.sort(
        key=lambda t: (
            len(t["counterexamples"]),
            -max(Decimal(m["materiality"]) for m in t["agreeing"]),
            t["group"],
            t["metric_key"],
        )
    )
    return trends, waiting
