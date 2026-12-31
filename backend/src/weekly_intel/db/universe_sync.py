"""Mirror ``config/universe.yaml`` into the company and peer-group tables."""

from __future__ import annotations

from datetime import date

from sqlalchemy import Connection, text

from weekly_intel.universe import Universe


def sync_universe(connection: Connection, universe: Universe, *, today: date) -> dict[str, int]:
    """Upsert companies and memberships; return company ids by ticker.

    Nothing is deleted: a company that leaves the file is disabled, and a dropped membership
    is closed today.
    """
    if universe.companies:
        connection.execute(
            text(
                "INSERT INTO company (cik, ticker, name, other_tickers, archetype, flags, enabled) "
                "VALUES (:cik, :ticker, :name, :other, :archetype, :flags, :enabled) "
                "ON CONFLICT (cik) DO UPDATE SET name = excluded.name, "
                "other_tickers = excluded.other_tickers, archetype = excluded.archetype, "
                "flags = excluded.flags, enabled = excluded.enabled"
            ),
            [
                {
                    "cik": c.cik,
                    "ticker": c.ticker,
                    "name": c.name,
                    "other": list(c.other_tickers),
                    "archetype": c.archetype,
                    "flags": list(c.flags),
                    "enabled": c.enabled,
                }
                for c in universe.companies
            ],
        )
    connection.execute(
        text("UPDATE company SET enabled = false WHERE NOT cik = ANY(:ciks)"),
        {"ciks": [c.cik for c in universe.companies]},
    )
    if universe.peer_groups:
        connection.execute(
            text(
                "INSERT INTO peer_group (slug, name, description) "
                "VALUES (:slug, :name, :description) "
                "ON CONFLICT (slug) DO UPDATE SET name = excluded.name, "
                "description = excluded.description"
            ),
            [g.model_dump() for g in universe.peer_groups],
        )
    companies = {
        str(ticker): int(i)
        for ticker, i in connection.execute(text("SELECT ticker, id FROM company"))
    }
    groups = {
        str(slug): int(i) for slug, i in connection.execute(text("SELECT slug, id FROM peer_group"))
    }
    wanted = {(companies[c.ticker], groups[g]) for c in universe.companies for g in c.peer_groups}
    current = {
        (int(c), int(g))
        for c, g in connection.execute(
            text("SELECT company_id, peer_group_id FROM company_peer_group WHERE valid_to IS NULL")
        )
    }
    for company_id, group_id in sorted(wanted - current):
        connection.execute(
            text(
                "INSERT INTO company_peer_group (company_id, peer_group_id, valid_from) "
                "VALUES (:c, :g, :today)"
            ),
            {"c": company_id, "g": group_id, "today": today},
        )
    for company_id, group_id in sorted(current - wanted):
        connection.execute(
            text(
                "UPDATE company_peer_group SET valid_to = :today WHERE company_id = :c "
                "AND peer_group_id = :g AND valid_to IS NULL AND valid_from < :today"
            ),
            {"c": company_id, "g": group_id, "today": today},
        )
    return {c.ticker: companies[c.ticker] for c in universe.companies}
