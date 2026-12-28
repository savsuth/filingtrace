"""An instance to storable facts: the synthetic files are read, damaged ones are refused."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from tests.conftest import REPO_DIR
from weekly_intel.extract.facts import ExtractedInstance, ExtractionError, extract_instance
from weekly_intel.extract.taxonomies import UnknownNamespaceError, resolve_namespace
from weekly_intel.ingest.extract_facts import choose_instance
from weekly_intel.synthetic.dataset import COMPANIES, write_dataset
from weekly_intel.synthetic.taxonomy import BANNER, standard_documents

ALDER = COMPANIES[0]
STANDARD = standard_documents([2025])


@pytest.fixture(scope="module")
def filing(tmp_path_factory: pytest.TempPathFactory) -> dict[str, bytes]:
    """Alder's 10-Q for Q2 FY2025."""
    out = tmp_path_factory.mktemp("data") / "synthetic"
    write_dataset(out, REPO_DIR / "config" / "metrics.yaml")
    directory = next((out / "filings" / ALDER.cik).glob("*-000006"))
    return {path.name: path.read_bytes() for path in directory.iterdir()}


def read(
    filing: dict[str, bytes], old: str = "", new: str = "", *, annual: bool = False
) -> ExtractedInstance:
    name = next(n for n in filing if n.endswith("_htm.xml"))
    source = filing[name].decode()
    assert old in source
    data = (source.replace(old, new) if old else source).encode()
    suffixes = (".xsd", "_def.xml", "_pre.xml", "_cal.xml", "_lab.xml")
    files = {n: d for n, d in filing.items() if n.endswith(suffixes)}
    return extract_instance(data, cik=ALDER.cik, files=files, library=STANDARD, annual=annual)


def test_values_come_out_exactly_as_generated(filing: dict[str, bytes]) -> None:
    result = read(filing)
    quarter = {
        str(f.key.concept): f.value
        for f in result.facts
        if (f.key.start, f.key.end) == (date(2025, 4, 1), date(2025, 6, 30))
        and not f.key.dimensions
    }

    assert quarter["us-gaap:Revenues"] == Decimal(ALDER.revenue[5]) * 1_000_000
    assert "us-gaap:NetCashProvidedByUsedInOperatingActivities" not in quarter
    assert (result.cover.fiscal_year, result.cover.quarter) == (2025, 2)
    assert result.duplicate_count == 4  # net income, twice in each of four contexts
    assert result.non_numeric_count == 5  # the cover labels
    assert result.taxonomy.status == "resolved"
    assert result.pending_checks  # provisional until the spikes have run


def test_every_generated_file_says_it_is_synthetic(filing: dict[str, bytes]) -> None:
    for name, data in filing.items():
        assert (BANNER.encode() in data) or b'"origin": "synthetic"' in data, name


@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        ("fasb.org/us-gaap/2025", "fasb.org/ifrs/2025", "unknown_namespace"),
        (">Q2<", ">Q4<", "cover_incomplete"),
        ("DocumentFiscalYearFocus", "DocumentOther", "cover_incomplete"),
        ("</xbrli:xbrl>", "", "instance_unreadable"),
        ("20250630.xsd", "missing.xsd", "dts_unsupported"),
    ],
)
def test_a_filing_that_cannot_be_trusted_is_refused_whole(
    filing: dict[str, bytes], old: str, new: str, code: str
) -> None:
    with pytest.raises(ExtractionError) as refused:
        read(filing, old, new)
    assert refused.value.code == code


def test_a_filing_of_another_company_is_refused(filing: dict[str, bytes]) -> None:
    with pytest.raises(ExtractionError):
        read(filing, ALDER.cik, "9999999977")


def test_no_fact_comes_out_unless_its_taxonomy_resolved(filing: dict[str, bytes]) -> None:
    without = {n: d for n, d in filing.items() if not n.endswith("_def.xml")}

    with pytest.raises(ExtractionError, match="missing_linkbase") as refused:
        read(without)
    assert refused.value.code == "taxonomy_unresolved"
    assert refused.value.taxonomy is not None
    assert refused.value.taxonomy.status == "unresolved"


def typed(name: str, axis: str, value: str, start: str, end: str) -> str:
    """Two amounts on a typed axis, in the form of the NVIDIA excerpt."""
    return (
        f'<xbrli:context id="{name}"><xbrli:entity><xbrli:identifier '
        f'scheme="http://www.sec.gov/CIK">{ALDER.cik}</xbrli:identifier><xbrli:segment>'
        f'<xbrldi:typedMember dimension="us-gaap:{axis}">{value}</xbrldi:typedMember>'
        f"</xbrli:segment></xbrli:entity><xbrli:period><xbrli:startDate>{start}</xbrli:startDate>"
        f"<xbrli:endDate>{end}</xbrli:endDate></xbrli:period></xbrli:context>"
        f'<us-gaap:Revenues contextRef="{name}" unitRef="usd" decimals="0">123</us-gaap:Revenues>'
        f'<us-gaap:CostOfRevenue contextRef="{name}" unitRef="usd" decimals="0">456'
        "</us-gaap:CostOfRevenue>"
    )


def test_amounts_on_a_typed_axis_are_left_out_and_counted(filing: dict[str, bytes]) -> None:
    """They must never be taken for the company's totals of the same months."""
    place = "<us-gaap:QName.domain>us-gaap:CostOfRevenue</us-gaap:QName.domain>"
    quarter = ("2025-04-01", "2025-06-30")
    added = typed("t1", "StatementOfIncomeLocationBalanceAxis", place, *quarter) + typed(
        "t2", "SomeStartDateAxis", "<us-gaap:date.domain>2025-07-01</us-gaap:date.domain>", *quarter
    )
    result = read(filing, "</xbrli:xbrl>", f"{added}</xbrli:xbrl>")

    assert result.facts == read(filing).facts
    assert (result.rejections, result.unread_count) == ((), 4)
    assert [c for c in result.pending_checks if c.startswith("D19")] == [
        "D19 typed dimensions are not supported: 4 facts were not read"
    ]
    assert result.taxonomy.status == "partial"
    assert {(f.subject.split("}")[1], f.count) for f in result.taxonomy.findings} == {
        ("Revenues", 1),
        ("CostOfRevenue", 1),
    }
    assert {f.detail for f in result.taxonomy.findings} == {
        "not read: typed dimension us-gaap:StatementOfIncomeLocationBalanceAxis",
        "not read: typed dimension us-gaap:SomeStartDateAxis",
    }


def test_a_filing_without_typed_dimensions_says_nothing_of_them(filing: dict[str, bytes]) -> None:
    result = read(filing)

    assert result.unread_count == 0
    assert not [c for c in result.pending_checks if "D19" in c]


def test_a_missing_label_linkbase_is_disclosed_and_changes_no_value(
    filing: dict[str, bytes],
) -> None:
    result = read({n: d for n, d in filing.items() if not n.endswith("_lab.xml")})

    assert result.taxonomy.status == "partial"
    assert result.facts == read(filing).facts


def test_segments_extensions_and_per_share_amounts_keep_their_identity(
    filing: dict[str, bytes],
) -> None:
    result = read(filing)
    by_name = {str(f.key.concept) for f in result.facts}
    members = {str(d[1]) for f in result.facts for d in f.key.dimensions}
    eps = {
        f.key.unit for f in result.facts if f.key.concept.local_name == "EarningsPerShareDiluted"
    }

    assert f"ext.{ALDER.cik}:AdjustedIncome" in by_name
    assert members == {f"ext.{ALDER.cik}:ComputeMember", f"ext.{ALDER.cik}:DevicesMember"}
    assert eps == {"iso4217:USD/xbrli:shares"}


def test_an_annual_form_must_say_so(filing: dict[str, bytes]) -> None:
    with pytest.raises(ExtractionError, match="cover_incomplete"):
        read(filing, annual=True)


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("http://fasb.org/us-gaap/2026", ("us-gaap", "2026", False)),
        ("http://xbrl.sec.gov/dei/2025q3", ("dei", "2025q3", False)),
        ("http://www.xbrl.org/2003/iso4217", ("iso4217", None, False)),
        ("http://nvidia.example/20260125", ("ext.0001045810", None, True)),
    ],
)
def test_known_namespaces(uri: str, expected: tuple[str, str | None, bool]) -> None:
    found = resolve_namespace(
        uri, cik="0001045810", extension_namespace="http://nvidia.example/20260125"
    )
    assert (found.id, found.release, found.extension) == expected


@pytest.mark.parametrize(
    "uri", ["", "http://fasb.org/us-gaap/2026/x", "http://evil.example/us-gaap/2026"]
)
def test_unknown_namespaces_raise(uri: str) -> None:
    with pytest.raises(UnknownNamespaceError):
        resolve_namespace(uri, cik="0001045810", extension_namespace="http://nvidia.example/1")


def test_the_one_authoritative_instance() -> None:
    inline = ("x_htm.xml", "XML", 1, "a")
    classic = ("x.xml", "EX-101.INS", 2, "b")

    assert choose_instance([classic, inline]) == inline
    assert choose_instance([classic]) == classic
    with pytest.raises(ExtractionError, match="no_instance"):
        choose_instance([("x.htm", "10-Q", 3, "c")])
    with pytest.raises(ExtractionError, match="ambiguous_instance"):
        choose_instance([classic, classic])


def test_the_generator_only_replaces_its_own_output(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("mine")

    with pytest.raises(FileExistsError):
        write_dataset(tmp_path, REPO_DIR / "config" / "metrics.yaml")
    assert (tmp_path / "notes.txt").read_text() == "mine"
