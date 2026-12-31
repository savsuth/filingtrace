"""One person's installation for tests, with invented companies and mock publishers.

The product has never heard of these companies, and the installation starts with nothing.
"""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from sqlalchemy import text

from tests.conftest import REPO_DIR
from tests.integration.own_tags import standard_documents
from tests.integration.posing import Posing, published
from tests.spike_a_helpers import CORPUS, PLENTY, REAL_IDENTITY, OfflineReal
from weekly_intel.collect.campaign import SecLedger
from weekly_intel.collect.http import PoliteClient, build_client
from weekly_intel.collect.sec import DEFINITIONS_HOST
from weekly_intel.onboard.add import Added, Installation, add_company
from weekly_intel.onboard.directory import TICKERS_URL
from weekly_intel.onboard.permission import write_permission
from weekly_intel.onboard.workspace import create_workspace
from weekly_intel.pipeline import Pipeline
from weekly_intel.spike_a.mock_sec import Handler, MockSec, answer
from weekly_intel.spike_a.runner import Host
from weekly_intel.spike_a.scope import SpikeCompany, companyfacts_url, submissions_url
from weekly_intel.synthetic.dataset import COMPANIES
from weekly_intel.universe import load_universe

NOW = datetime(2026, 12, 21, 12, tzinfo=UTC)
OWNER = SpikeCompany("OWNR", "0001999999", ("1231", "1231"), week_based=False)
BANK = SpikeCompany("OWN.B", "0001999998", ("1231", "1231"), week_based=False)
FOREIGN = SpikeCompany("ELSE", "0001999997", ("1231", "1231"), week_based=False)
INDUSTRY = {
    OWNER.cik: {"sic": "3674", "sicDescription": "Semiconductors & Related Devices"},
    BANK.cik: {"sic": "6021", "sicDescription": "National Commercial Banks"},
}


def host_from(start: datetime) -> Host:
    """A clock that moves a millisecond with every look at it, so that no two runs share a name."""
    looks = itertools.count()
    return Host(
        now=lambda: start + timedelta(milliseconds=next(looks)), free_bytes=lambda _: PLENTY
    )


@dataclass
class Bench:
    """One person's installation, and everything the mock publishers were asked for."""

    at: Installation
    mock: MockSec
    others: dict[str, bytes]
    asked: list[str] = field(default_factory=list[str])
    said: list[str] = field(default_factory=list[str])

    def add(self, wanted: str, **changes: Any) -> Added:
        self.mock.seen.clear()
        return add_company(replace(self.at, **changes), wanted, say=self.said.append)

    @property
    def listed(self) -> list[str]:
        return [c.ticker for c in load_universe(self.at.pipeline.config_dir).companies]

    def ledger(self) -> SecLedger:
        return SecLedger(self.at.data / "ledger")

    def values(self, ticker: str) -> dict[tuple[str, Any], Any]:
        with self.at.pipeline.engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT m.metric_key, p.end_date, m.value FROM metric_value m "
                    "JOIN fiscal_period p ON p.id = m.period_id JOIN company c "
                    "ON c.id = m.company_id WHERE c.ticker = :t AND m.state = 'present' "
                    "AND m.ended_change_set_id IS NULL"
                ),
                {"t": ticker},
            ).all()
        return {(r.metric_key, r.end_date): r.value for r in rows}


def invented_documents(pages: Path) -> dict[str, bytes]:
    """What SEC would answer for three companies that the product has never heard of."""
    documents: dict[str, bytes] = {}
    for company, like in ((OWNER, 3), (BANK, 5)):
        facts = json.loads(CORPUS[companyfacts_url("0000789019")])
        CORPUS[companyfacts_url(company.cik)] = json.dumps(
            {**facts, "cik": int(company.cik)}
        ).encode()
        given: dict[str, Any] = {**vars(COMPANIES[like]), "stands_for": company}
        posing = Posing(**given)
        try:
            documents |= published(posing, pages / company.ticker)
        finally:
            del CORPUS[companyfacts_url(company.cik)]
        listing = json.loads(documents[submissions_url(company.cik)])
        documents[submissions_url(company.cik)] = json.dumps(
            {**listing, **INDUSTRY[company.cik]}
        ).encode()
    listing = json.loads(documents[submissions_url(OWNER.cik)])
    recent = {k: v[:1] for k, v in listing["filings"]["recent"].items()} | {"form": ["20-F"]}
    documents[submissions_url(FOREIGN.cik)] = json.dumps(
        {"cik": FOREIGN.cik, "filings": {"recent": recent, "files": []}}
    ).encode()
    documents[companyfacts_url(FOREIGN.cik)] = json.dumps(
        {**json.loads(documents[companyfacts_url(OWNER.cik)]), "cik": int(FOREIGN.cik)}
    ).encode()
    rows = [(OWNER, "OWNER DEVICES INC"), (BANK, "Owner Bank Corp"), (FOREIGN, "Elsewhere plc")]
    documents[TICKERS_URL] = json.dumps(
        {
            str(i): {"cik_str": int(c.cik), "ticker": c.ticker.replace(".", "-"), "title": name}
            for i, (c, name) in enumerate(rows)
        }
    ).encode()
    return documents


@pytest.fixture(scope="module")
def sec_documents(tmp_path_factory: pytest.TempPathFactory) -> dict[str, bytes]:
    return invented_documents(tmp_path_factory.mktemp("pages"))


@pytest.fixture
def bench(fresh: Pipeline, tmp_path: Path, sec_documents: dict[str, bytes]) -> Bench:
    return new_bench(fresh, tmp_path, sec_documents)


def new_bench(
    fresh: Pipeline, tmp_path: Path, sec_documents: dict[str, bytes], *, ready: bool = True
) -> Bench:
    """An installation. Unless it is ``ready``, its owner has still to do the setup."""
    data, ledger = tmp_path / "data", tmp_path / "data" / "ledger"
    if ready:
        ledger.mkdir(parents=True)
        (data / "collection").mkdir(mode=0o700)
        SecLedger.create(ledger, ledger_id="owners-ledger")
        write_permission(data, SecLedger(ledger).state, now=NOW)
        create_workspace(tmp_path / "config", REPO_DIR / "config")

    definitions = {
        "https://" + location.partition("://")[2]: body
        for location, body in standard_documents(range(2023, 2028)).items()
    }
    secs = {u: b for u, b in definitions.items() if httpx2.URL(u).host == DEFINITIONS_HOST}
    others = {u: b for u, b in definitions.items() if u not in secs}
    asked: list[str] = []

    def publisher(request: httpx2.Request) -> httpx2.Response:
        asked.append(str(request.url))
        assert "@" not in request.headers["User-Agent"]  # the contact is for SEC only
        body = others.get(str(request.url))
        return httpx2.Response(404) if body is None else httpx2.Response(200, content=body)

    mock = MockSec({**sec_documents, **secs})
    at = Installation(
        pipeline=replace(
            fresh, config_dir=tmp_path / "config", taxonomies=tmp_path / "data" / "taxonomies"
        ),
        sec=OfflineReal(mock, ledger),
        data=data,
        product=REPO_DIR / "config",
        identity=REAL_IDENTITY,
        publishers=PoliteClient(
            build_client("tests", transport=httpx2.MockTransport(publisher)), sleep=lambda _: None
        ),
        host=host_from(NOW),
    )
    return Bench(at, mock, others, asked)


def interrupted(url_part: str, status: int) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response | None:
        return answer(status) if url_part in str(request.url) else None

    return handler
