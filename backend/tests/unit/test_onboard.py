"""Setting up an installation, finding a company, and which addresses are ever followed."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import httpx2
import pytest

from tests.conftest import REPO_DIR
from tests.unit.test_sec_bypass import where
from weekly_intel.collect.campaign import SecLedger
from weekly_intel.collect.sec import IdentityError
from weekly_intel.extract.taxonomy_library import TaxonomyLibrary
from weekly_intel.onboard import cli
from weekly_intel.onboard.definitions import fetch_definitions, permitted, publisher_client
from weekly_intel.onboard.directory import CompanyNotFoundError, Listed, describe, find
from weekly_intel.onboard.permission import PermissionMissingError, read_permission
from weekly_intel.onboard.scope import check_company_scope, company_scope
from weekly_intel.onboard.workspace import WorkspaceError
from weekly_intel.settings import Settings
from weekly_intel.spike_a.scope import SPIKE_A, ScopeError
from weekly_intel.synthetic.taxonomy import standard_documents
from weekly_intel.universe import load_universe

LIST = json.dumps(
    {
        "0": {"cik_str": 1, "ticker": "GOOGL", "title": "ALPHABET EXAMPLE INC"},
        "1": {"cik_str": 1, "ticker": "GOOG", "title": "ALPHABET EXAMPLE INC"},
        "2": {"cik_str": 2, "ticker": "BRK-B", "title": "Holding Example Inc"},
        "3": {"cik_str": 3, "ticker": "LONGNAME1", "title": "Fund"},
    }
).encode()


@pytest.mark.parametrize(
    ("wanted", "ticker", "cik"),
    [
        ("googl", "GOOGL", "0000000001"),
        ("GOOG", "GOOG", "0000000001"),
        ("brk.b", "BRK.B", "0000000002"),
        ("BRK-B", "BRK.B", "0000000002"),
        ("0000000001", "GOOGL", "0000000001"),
    ],
)
def test_a_company_is_found_by_ticker_or_number(wanted: str, ticker: str, cik: str) -> None:
    found = find(LIST, wanted)
    assert (found.ticker, found.cik) == (ticker, cik)


@pytest.mark.parametrize(("content", "wanted"), [(LIST, "LONGNAME1"), (LIST, ""), (b"<html>", "A")])
def test_what_cannot_be_used_is_refused(content: bytes, wanted: str) -> None:
    with pytest.raises(CompanyNotFoundError):
        find(content, wanted)


@pytest.mark.parametrize(
    ("sic", "archetype", "financial"),
    [("6021", "bank", False), ("6331", "standard", True), ("3674", "standard", False)],
)
def test_the_industry_code_decides_the_measures(sic: str, archetype: str, financial: bool) -> None:
    profile = json.dumps({"sic": sic, "sicDescription": "An Industry"}).encode()
    found = describe(Listed("ABC", "0000000009", "Abc"), profile)
    assert (found.company.archetype, found.financial) == (archetype, financial)
    assert found.group.slug == f"sic_{sic}_an_industry"


def test_a_company_without_an_industry_code_is_still_grouped() -> None:
    assert describe(Listed("ABC", "0000000009", "Abc"), b'{"sic": ""}').group.slug == "other"


@pytest.mark.parametrize(
    ("location", "allowed"),
    [
        ("https://xbrl.fasb.org/us-gaap/2026/elts/us-gaap-2026.xsd", True),
        ("http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd", True),
        ("https://xbrl.sec.gov/dei/2026/dei-2026.xsd", True),
        ("https://example.org/us-gaap-2026.xsd", False),
        ("https://xbrl.fasb.org.example.org/a.xsd", False),
        ("https://user@xbrl.fasb.org/a.xsd", False),
        ("https://xbrl.fasb.org:8443/a.xsd", False),
        ("https://xbrl.fasb.org/a.xsd?next=b", False),
        ("https://xbrl.fasb.org/../a.xsd", False),
        ("https://xbrl.fasb.org/a.html", False),
        ("https://xbrl.fasb.org/%2e%2e/a.xsd", False),
        ("ftp://xbrl.fasb.org/a.xsd", False),
        ("https://www.sec.gov/a.xsd", False),
        ("https://[broken/a.xsd", False),
    ],
)
def test_only_the_publishers_definition_files_are_requested(location: str, allowed: bool) -> None:
    assert permitted(location) is allowed


def test_what_arrives_must_be_the_definition_it_should_be(tmp_path: Path) -> None:
    documents = standard_documents([2026])
    good = next(u for u in documents if "us-gaap" in u)
    base = good.rpartition("/")[0]
    asked: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append(str(request.url))
        if request.url.path.endswith("page.xsd"):
            return httpx2.Response(200, content=b"<html>not found</html>")
        if request.url.path.endswith("moved.xsd"):
            return httpx2.Response(302, headers={"Location": "https://example.org/moved.xsd"})
        if request.url.path.endswith("gone.xsd"):
            return httpx2.Response(404)
        return httpx2.Response(200, content=documents[good])

    client = publisher_client(httpx2.MockTransport(answer))
    wanted = [good, *(f"{base}/{n}.xsd" for n in ("page", "moved", "gone")), "https://a.test/a.xsd"]
    found = fetch_definitions(wanted, tmp_path / "library", client)
    assert found.added == (good,)
    assert set(found.failed) == set(wanted[1:])
    library = TaxonomyLibrary.open(tmp_path / "library")
    assert dict(library) == {good: documents[good]}
    assert library.origin == "official"
    assert {httpx2.URL(url).host for url in asked} == {"xbrl.fasb.org"}  # nor the redirect's


def test_the_owners_scope_has_limits() -> None:
    scope = company_scope("ABC", "0000000009", years=3)
    assert scope.quarters == 13
    with pytest.raises(ScopeError):
        company_scope("ABC", "0000000009", years=11)
    with pytest.raises(ScopeError):
        check_company_scope(SPIKE_A)


# Setup -----------------------------------------------------------------------------------


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    ledger = tmp_path / "state"

    def installation(*, create: bool = False) -> tuple[None, SecLedger]:
        return None, SecLedger.create(ledger) if create else SecLedger(ledger)

    monkeypatch.setattr(cli, "installation_ledger", installation)
    return Settings(
        database_url="postgresql+psycopg://unused/never",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
    )


def replies(*given: str) -> cli.Ask:
    left = iter(given)
    return lambda _: next(left)


def test_setup_records_the_contact_and_the_agreement(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.set_up(settings, replies("Pat Tester", "pat@tester-mail.org", "yes"))
    assert cli.contact(settings) == "Pat Tester pat@tester-mail.org"
    for name in (cli.CONTACT, "sec-permission.json"):
        assert stat.S_IMODE((settings.data_dir / name).stat().st_mode) == 0o600
    assert read_permission(settings.data_dir).daily_requests == 1000
    assert load_universe(settings.config_dir).companies == ()
    assert "pat@tester-mail.org" not in capsys.readouterr().out
    assert "pat@" not in (settings.data_dir / "sec-permission.json").read_text()


@pytest.mark.parametrize("reply", ["", "no", "y"])
def test_without_agreement_nothing_is_written(settings: Settings, reply: str) -> None:
    assert not cli.set_up(settings, replies("Pat Tester", "pat@tester-mail.org", reply))
    assert not settings.data_dir.exists()
    assert not settings.config_dir.exists()
    with pytest.raises(PermissionMissingError):
        read_permission(settings.data_dir)


@pytest.mark.parametrize("email", ["", "pat", "pat@example.com", "pat@tester.test"])
def test_a_contact_that_nobody_can_reach_is_refused(settings: Settings, email: str) -> None:
    with pytest.raises(IdentityError):
        cli.set_up(settings, replies("Pat Tester", email, "yes"))
    assert not settings.data_dir.exists()


def test_setup_from_the_site_writes_the_same(settings: Settings) -> None:
    with pytest.raises(WorkspaceError, match="email address that SEC can reach"):
        cli.set_up_from_site(settings, "Pat Tester", "pat@example.com")
    assert not settings.data_dir.exists()
    cli.set_up_from_site(settings, " Pat Tester ", "pat@tester-mail.org")
    assert cli.contact(settings) == "Pat Tester pat@tester-mail.org"
    assert read_permission(settings.data_dir).daily_requests == 1000
    assert load_universe(settings.config_dir).companies == ()


def test_setup_again_keeps_the_ledger_and_the_companies(settings: Settings) -> None:
    cli.set_up(settings, replies("Pat Tester", "pat@tester-mail.org", "yes"))
    before = read_permission(settings.data_dir)
    listed = (settings.config_dir / "universe.yaml").read_bytes()
    cli.set_up(settings, replies("yes"))  # the contact is known
    after = read_permission(settings.data_dir)
    assert (after.ledger_id, after.ledger_genesis) == (before.ledger_id, before.ledger_genesis)
    assert (settings.config_dir / "universe.yaml").read_bytes() == listed


def test_setup_refuses_the_places_that_adding_would_refuse(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    def synced_folders(_: Path) -> tuple[Path, ...]:
        return (tmp_path / "synced",)

    monkeypatch.setattr(cli, "synced_folders", synced_folders)
    synced = settings.model_copy(update={"data_dir": tmp_path / "synced" / "data"})
    with pytest.raises(WorkspaceError, match="Set WI_DATA"):
        cli.set_up(synced, replies())  # before any question
    by_hand = settings.model_copy(update={"config_dir": REPO_DIR / "config"})
    with pytest.raises(WorkspaceError, match="written by hand"):
        cli.set_up(by_hand, replies())
    assert not (tmp_path / "synced").exists()
    assert not settings.data_dir.exists()


def test_only_setup_writes_the_permission() -> None:
    assert where(r"\bwrite_permission\(") == {"onboard/permission.py", "onboard/cli.py"}


def test_the_product_configuration_is_found() -> None:
    assert cli.PRODUCT == REPO_DIR / "config"
