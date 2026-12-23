"""``wi coverage``: per company of the universe, what is stored and what is missing."""

from __future__ import annotations

from sqlalchemy import Engine, text

from weekly_intel.universe import Universe

STATES = ("present", "needs_review", "pending", "failed", "not_reported")
_SQL = """
SELECT c.ticker,
  (SELECT count(*) FROM filing f WHERE f.company_id = c.id) AS filings,
  (SELECT count(*) FROM filing f WHERE f.company_id = c.id AND EXISTS (
     SELECT 1 FROM fact_extraction e WHERE e.filing_id = f.id AND e.status = 'succeeded'
     AND e.ended_change_set_id IS NULL)) AS read,
  (SELECT count(*) FROM filing f WHERE f.company_id = c.id
     AND (f.collection_status = 'failed'
       OR EXISTS (SELECT 1 FROM fact_extraction e WHERE e.filing_id = f.id))
     AND NOT EXISTS (SELECT 1 FROM fact_extraction e WHERE e.filing_id = f.id
       AND e.status = 'succeeded' AND e.ended_change_set_id IS NULL)) AS unreadable,
  (SELECT coalesce(jsonb_object_agg(state, n), '{}') FROM (
     SELECT state, count(*) AS n FROM coverage_current v
     WHERE v.company_id = c.id GROUP BY state) s) AS cells
FROM company c WHERE c.enabled
"""


def coverage_report(engine: Engine, universe: Universe) -> str:
    """A text table. A company without filings says so; it is never left out."""
    with engine.connect() as connection:
        rows = {row["ticker"]: row for row in connection.execute(text(_SQL)).mappings()}
    header = ("ticker", "filings", "read", "unreadable", *(s.replace("_", " ") for s in STATES))
    lines = ["  ".join(f"{h:>12}" for h in header)]
    empty = 0
    for company in universe.enabled:
        row = rows.get(company.ticker)
        if row is None or row["filings"] == 0:
            empty += 1
            lines.append(f"{company.ticker:>12}  no filings collected")
            continue
        cells = (row["filings"], row["read"], row["unreadable"])
        cells += tuple(row["cells"].get(state, 0) for state in STATES)
        lines.append("  ".join(f"{value!s:>12}" for value in (company.ticker, *cells)))
    lines.append(f"{len(universe.enabled) - empty} of {len(universe.enabled)} companies have data")
    return "\n".join(lines)
