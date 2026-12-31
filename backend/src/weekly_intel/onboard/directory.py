"""From a ticker to a company, by SEC's own list of tickers and by the company's filing list."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from weekly_intel.universe import Archetype, Company, PeerGroup

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
_TICKER = re.compile(r"^[A-Z][A-Z.]{0,5}$")  # as ``universe.Company``
# SEC's industry codes for deposit-taking banks. Only these report as the bank measures expect.
_BANKS = frozenset({"6021", "6022", "6029", "6035", "6036"})
_FINANCE = range(6000, 6800)  # insurers, brokers, lenders, real estate


class CompanyNotFoundError(LookupError):
    """SEC lists no such company, or it cannot be covered."""


class _Row(BaseModel):
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)

    cik_str: str
    ticker: str
    title: str


@dataclass(frozen=True)
class Listed:
    ticker: str  # as this product writes it: BRK.B where SEC writes BRK-B
    cik: str
    name: str


def find(tickers: bytes, wanted: str) -> Listed:
    """The company that SEC's list has for ``wanted``, a ticker or a CIK."""
    try:
        rows = TypeAdapter(dict[str, _Row]).validate_python(json.loads(tickers))
    except (ValueError, ValidationError) as exc:
        raise CompanyNotFoundError("SEC's list of tickers could not be read") from exc
    asked = wanted.strip().upper().replace(".", "-")
    is_cik = asked.isascii() and asked.isdigit()
    for row in rows.values():
        if (int(row.cik_str) == int(asked)) if is_cik else (row.ticker.upper() == asked):
            ticker = row.ticker.upper().replace("-", ".")
            if not _TICKER.fullmatch(ticker):
                raise CompanyNotFoundError(f"the ticker {ticker} cannot be used here")
            return Listed(ticker, f"{int(row.cik_str):010d}", _readable(row.title))
    raise CompanyNotFoundError(f"SEC lists no company with the ticker or number {wanted.strip()}")


def _readable(title: str) -> str:
    name = " ".join(title.split())
    return name.title() if name.isupper() else name


class _Profile(BaseModel):
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)

    sic: str | None = None
    industry: str | None = Field(default=None, alias="sicDescription")


@dataclass(frozen=True)
class Described:
    company: Company
    group: PeerGroup
    financial: bool  # a financial company that is not a bank: many measures will not fit


def describe(listed: Listed, submissions: bytes) -> Described:
    """The company as this product configures it, grouped by SEC's industry code."""
    profile = _Profile.model_validate_json(submissions)
    code = (profile.sic or "").strip()
    industry = " ".join((profile.industry or "").split())
    if code and industry:
        slug = "sic_" + re.sub(r"[^a-z0-9]+", "_", f"{code} {industry}".lower()).strip("_")
        group = PeerGroup(
            slug=slug,
            name=industry,
            description=f"Companies that SEC files under industry code {code}.",
        )
    else:
        group = PeerGroup(
            slug="other", name="Other", description="Companies without an SEC industry code."
        )
    archetype: Archetype = "bank" if code in _BANKS else "standard"
    company = Company(
        ticker=listed.ticker,
        name=listed.name,
        cik=listed.cik,
        archetype=archetype,
        peer_groups=(group.slug,),
    )
    financial = archetype == "standard" and code.isdigit() and int(code) in _FINANCE
    return Described(company, group, financial)
