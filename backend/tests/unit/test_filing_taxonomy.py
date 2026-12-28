"""Whether a filing's taxonomy resolves: one complete filing, then one defect at a time.

The stand-in standard taxonomies come from ``synthetic.taxonomy``; the filing is written
here. Expected findings are worked out from the defect, by hand.
"""

from __future__ import annotations

import errno
import random
import socket
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from tests.spike_a_helpers import snapshot_of
from weekly_intel import durable
from weekly_intel.extract.filing_taxonomy import FilingTaxonomy, resolve_filing_taxonomy
from weekly_intel.extract.instance import read_instance_bytes
from weekly_intel.extract.linkbase_needs import needed_linkbases
from weekly_intel.extract.normalize import (
    APPROVED_DECISIONS,
    GOVERNING_DECISIONS,
    NormalizationConfig,
    normalize,
)
from weekly_intel.extract.taxonomy_library import (
    TaxonomyLibrary,
    TaxonomyLibraryError,
    add_documents,
)
from weekly_intel.spike_a.plan import dependency_requests, filing_requests
from weekly_intel.spike_a.scope import SPIKE_A
from weekly_intel.synthetic.taxonomy import (
    ARCROLE,
    CORE,
    DIMENSION_ARCROLE,
    DIMENSIONS,
    XBRLDT,
    XBRLI,
    Arc,
    Element,
    dei,
    link,
    linkbase,
    schema,
    standard_documents,
    us_gaap,
    write_library,
)

NS = "http://filing.example/2025"
GAAP, GAAP_AT = us_gaap(2025)
CIK = "9999999901"
STANDARD = standard_documents([2025])
AXIS = f"{GAAP_AT}#us-gaap_StatementBusinessSegmentsAxis"
DOMAIN = f"{GAAP_AT}#us-gaap_SegmentDomain"
MEMBER = "f.xsd#f_ComputeMember"
IMPORTS = ((XBRLI, CORE), (XBRLDT, DIMENSIONS), us_gaap(2025), dei(2025))
LINKBASES = (
    ("f_def.xml", "definition"),
    ("f_pre.xml", "presentation"),
    ("f_cal.xml", "calculation"),
    ("f_lab.xml", "label"),
)
OWN = (
    Element("ComputeMember", type="string", abstract=True),
    Element("AdjustedIncome", balance="credit"),
    Element("Headcount", type="string"),
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("the resolver opened a connection")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


def dimension(name: str, source: str, target: str, attributes: str = "") -> Arc:
    return Arc(DIMENSION_ARCROLE + name, source, target, attributes)


DEFINITION = (
    dimension("hypercube-dimension", f"{GAAP_AT}#us-gaap_StatementTable", AXIS),
    dimension("dimension-domain", AXIS, DOMAIN),
    dimension("domain-member", DOMAIN, MEMBER),
    dimension("dimension-default", AXIS, DOMAIN),
)
REVENUE, COST, GROSS = (
    f"{GAAP_AT}#us-gaap_{name}" for name in ("Revenues", "CostOfRevenue", "GrossProfit")
)
SUMMATION = (
    Arc(f"{ARCROLE}summation-item", GROSS, REVENUE, 'weight="1.0"'),
    Arc(f"{ARCROLE}summation-item", GROSS, COST, 'weight="-1.0"'),
)
PRESENTATION = (Arc(f"{ARCROLE}parent-child", GROSS, REVENUE),)
FACT = '<us-gaap:Revenues contextRef="q" unitRef="usd" decimals="-6">5000000</us-gaap:Revenues>'


@dataclass(frozen=True)
class Filing:
    elements: tuple[Element, ...] = OWN
    imports: tuple[tuple[str, str], ...] = IMPORTS
    linkbases: tuple[tuple[str, str], ...] = LINKBASES
    schema_extra: str = ""
    definition: tuple[Arc, ...] = DEFINITION
    presentation: tuple[Arc, ...] = PRESENTATION
    calculation: tuple[Arc, ...] = SUMMATION
    segment: str = (
        '<xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">'
        "f:ComputeMember</xbrldi:explicitMember>"
    )
    facts: str = FACT
    schema_ref: str = "f.xsd"
    without: frozenset[str] = frozenset()
    files: Mapping[str, bytes] = field(default_factory=lambda: {})
    standard: Mapping[str, bytes] = field(default_factory=lambda: STANDARD)
    approved: frozenset[str] = APPROVED_DECISIONS

    def documents(self) -> dict[str, bytes]:
        role = "http://filing.example/role/Segments"
        found = {
            "f.xsd": schema(
                NS,
                "f",
                self.elements,
                imports=self.imports,
                linkbases=self.linkbases,
                extra=self.schema_extra,
            ),
            "f_def.xml": linkbase(link("definition", role, self.definition)),
            "f_pre.xml": linkbase(link("presentation", role, self.presentation)),
            "f_cal.xml": linkbase(link("calculation", role, self.calculation)),
            "f_lab.xml": linkbase(
                link("label", role, [Arc(f"{ARCROLE}concept-label", REVENUE, "Net sales")])
            ),
            **self.files,
        }
        return {name: data for name, data in found.items() if name not in self.without}

    def instance(self) -> bytes:
        entity = f'<xbrli:identifier scheme="http://www.sec.gov/CIK">{CIK}</xbrli:identifier>'
        period = (
            "<xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate>"
            "<xbrli:endDate>2025-03-31</xbrli:endDate></xbrli:period>"
        )
        return (
            f'<xbrli:xbrl xmlns:xbrli="{XBRLI}" xmlns:link="http://www.xbrl.org/2003/linkbase" '
            'xmlns:xlink="http://www.w3.org/1999/xlink" '
            'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
            f'xmlns:iso4217="http://www.xbrl.org/2003/iso4217" xmlns:us-gaap="{GAAP}" '
            f'xmlns:f="{NS}"><link:schemaRef xlink:type="simple" xlink:href="{self.schema_ref}"/>'
            f'<xbrli:context id="q"><xbrli:entity>{entity}</xbrli:entity>{period}</xbrli:context>'
            f'<xbrli:context id="s"><xbrli:entity>{entity}<xbrli:segment>{self.segment}'
            f"</xbrli:segment></xbrli:entity>{period}</xbrli:context>"
            '<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>'
            f"{self.facts}"
            '<us-gaap:CostOfRevenue contextRef="s" unitRef="usd" decimals="-6">1000000'
            "</us-gaap:CostOfRevenue></xbrli:xbrl>"
        ).encode()

    def resolve(self) -> FilingTaxonomy:
        raw = read_instance_bytes(self.instance())
        normalized = normalize(raw, NormalizationConfig(CIK, self.approved))
        return resolve_filing_taxonomy(raw, normalized, self.documents(), self.standard)


COMPLETE = Filing()


def deciding(found: FilingTaxonomy) -> set[str]:
    return {f.code for f in found.findings if f.severity == found.status}


def test_a_complete_filing_resolves_and_says_from_which_documents() -> None:
    found = COMPLETE.resolve()

    assert (found.status, found.findings) == ("resolved", ())
    sources = {d.location: d.source for d in found.documents}
    assert sources == {
        **dict.fromkeys(("f.xsd", "f_def.xml", "f_pre.xml", "f_cal.xml", "f_lab.xml"), "filing"),
        **dict.fromkeys((CORE, DIMENSIONS, GAAP_AT, dei(2025)[1]), "library"),
    }
    assert found.defaults == {
        f"{{{GAAP}}}StatementBusinessSegmentsAxis": f"{{{GAAP}}}SegmentDomain"
    }
    assert found.relationships[f"{ARCROLE}summation-item"] == 2


def test_the_answer_is_reproducible_and_changes_with_the_documents() -> None:
    first, again = COMPLETE.resolve(), COMPLETE.resolve()
    other = replace(COMPLETE, elements=(*OWN, Element("Another"))).resolve()

    assert first == again
    assert other.fingerprint != first.fingerprint


INCLUDED = schema(NS, "f", [Element("Included")])
TYPED_AXIS = (
    '<xs:element id="f_IdAxis" name="IdAxis" substitutionGroup="xbrldt:dimensionItem" '
    'type="xbrli:stringItemType" abstract="true" xbrli:periodType="duration" '
    'xbrldt:typedDomainRef="#f_Id"/><xs:element id="f_Id" name="Id" type="xs:string"/>'
)

TYPED_MEMBER = '<xbrldi:typedMember dimension="f:IdAxis"><f:Id>7</f:Id></xbrldi:typedMember>'


def include(name: str) -> str:
    return f'<xs:include schemaLocation="{name}"/>'


@pytest.mark.parametrize(
    ("filing", "status", "code"),
    [
        # A document is not at hand. What it is for decides how much that matters.
        (Filing(schema_ref="other.xsd"), "unresolved", "entry_point_missing"),
        (Filing(schema_ref=GAAP_AT), "unresolved", "entry_point_missing"),
        (Filing(standard={}), "unresolved", "missing_schema"),
        (
            Filing(standard={k: v for k, v in STANDARD.items() if k != CORE}),
            "unresolved",
            "missing_schema",
        ),
        (Filing(without=frozenset({"f_def.xml"})), "unresolved", "missing_linkbase"),
        (Filing(without=frozenset({"f_lab.xml"})), "partial", "missing_linkbase"),
        (
            Filing(without=frozenset({"f_pre.xml", "f_cal.xml"})),
            "partial",
            "missing_linkbase",
        ),
        (Filing(linkbases=LINKBASES[1:]), "unresolved", "document_not_referenced"),
        # Documents that contradict themselves or each other.
        (Filing(files={"f_lab.xml": b"<link:linkbase"}), "invalid", "document_unreadable"),
        (Filing(files={"f_def.xml": INCLUDED}), "invalid", "linkbase_ref_not_linkbase"),
        (
            Filing(imports=(*IMPORTS[:2], ("http://fasb.org/us-gaap/2024", GAAP_AT), dei(2025))),
            "invalid",
            "import_namespace_mismatch",
        ),
        (Filing(elements=(*OWN, OWN[1])), "invalid", "duplicate_concept"),
        (
            Filing(schema_extra=include("p.xsd"), files={"p.xsd": schema("urn:other", "p")}),
            "invalid",
            "include_namespace_mismatch",
        ),
        (Filing(imports=(*IMPORTS, ("urn:x", "../x.xsd"))), "invalid", "reference_invalid"),
        # What these rules do not interpret.
        (
            Filing(schema_extra='<xs:redefine schemaLocation="p.xsd"/>', files={"p.xsd": INCLUDED}),
            "unsupported",
            "redefine_unsupported",
        ),
        (
            Filing(schema_extra='<xs:import namespace="urn:somewhere"/>'),
            "unsupported",
            "import_without_location",
        ),
        (
            Filing(
                definition=(*DEFINITION, dimension("domain-member", DOMAIN, "f.xsd#element(/1/2)"))
            ),
            "unsupported",
            "locator_unsupported",
        ),
        (
            Filing(
                schema_extra=TYPED_AXIS,
                segment=TYPED_MEMBER,
            ),
            "unsupported",
            "typed_member_not_assessed",
        ),
        (  # The same filing, once the normaliser may set such a fact aside (D19).
            Filing(segment=TYPED_MEMBER, approved=GOVERNING_DECISIONS),
            "partial",
            "typed_member_not_assessed",
        ),
        # Relationships that facts depend on.
        (
            Filing(definition=(*DEFINITION, dimension("domain-member", DOMAIN, "f.xsd#f_No"))),
            "invalid",
            "locator_unresolved",
        ),
        (
            Filing(definition=(*DEFINITION, dimension("domain-member", MEMBER, DOMAIN))),
            "invalid",
            "relationship_cycle",
        ),
        (
            Filing(definition=(*DEFINITION, dimension("dimension-default", AXIS, MEMBER))),
            "invalid",
            "dimension_default_conflict",
        ),
        (
            Filing(
                definition=(
                    *DEFINITION,
                    dimension("dimension-default", AXIS, DOMAIN, 'use="prohibited" priority="2"'),
                )
            ),
            "unsupported",
            "dimension_default_prohibited",
        ),
        (
            Filing(definition=(*DEFINITION, dimension("dimension-default", REVENUE, MEMBER))),
            "invalid",
            "dimension_default_not_on_axis",
        ),
        (
            Filing(
                segment='<xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">'
                "us-gaap:SegmentDomain</xbrldi:explicitMember>"
            ),
            "invalid",
            "default_member_in_context",
        ),
        # Relationships that only display and arithmetic checks depend on.
        (
            Filing(calculation=(*SUMMATION, replace(SUMMATION[1], attributes='weight="1.0"'))),
            "partial",
            "conflicting_relationships",
        ),
        (
            Filing(calculation=(replace(SUMMATION[0], attributes='weight="0"'),)),
            "partial",
            "calculation_weight_invalid",
        ),
        (
            Filing(
                calculation=(
                    *SUMMATION,
                    Arc(f"{ARCROLE}summation-item", REVENUE, GROSS, 'weight="1"'),
                )
            ),
            "partial",
            "relationship_cycle",
        ),
        (
            Filing(presentation=(Arc(f"{ARCROLE}parent-child", GROSS, "f.xsd#f_No"),)),
            "partial",
            "locator_unresolved",
        ),
        # Facts that contradict what the taxonomy declares.
        (
            Filing(facts=FACT.replace("us-gaap:Revenues", "f:Nope")),
            "invalid",
            "concept_not_declared",
        ),
        (
            Filing(facts=FACT.replace("us-gaap:Revenues", "us-gaap:Assets")),
            "invalid",
            "period_type_mismatch",
        ),
        (
            Filing(facts=FACT.replace("us-gaap:Revenues", "us-gaap:SegmentDomain")),
            "invalid",
            "abstract_concept",
        ),
        (
            Filing(facts=FACT.replace("us-gaap:Revenues", "f:Headcount")),
            "invalid",
            "numeric_mismatch",
        ),
        (
            Filing(
                segment='<xbrldi:explicitMember dimension="us-gaap:Revenues">f:ComputeMember'
                "</xbrldi:explicitMember>"
            ),
            "invalid",
            "axis_not_a_dimension",
        ),
    ],
)  # fmt: skip
def test_one_defect_gives_its_own_answer(filing: Filing, status: str, code: str) -> None:
    found = filing.resolve()

    assert (found.status, code in deciding(found)) == (status, True), found.findings
    assert found.usable == (status == "partial")
    assert code in found.explanation


def test_the_worst_finding_decides_and_the_others_stay_visible() -> None:
    found = Filing(without=frozenset({"f_lab.xml"}), elements=(*OWN, OWN[1]), standard={}).resolve()

    assert found.status == "invalid"
    assert {"partial", "unresolved", "invalid"} <= {f.severity for f in found.findings}


@pytest.mark.parametrize(
    ("arcs", "code"),
    [
        ((SUMMATION[0],), "duplicate_relationships"),
        ((replace(SUMMATION[0], attributes='weight="1" priority="3"'),), "competing_relationships"),
        (
            (replace(SUMMATION[0], attributes='weight="1.0" use="prohibited" priority="1"'),),
            "prohibited_relationship",
        ),
    ],
)
def test_repeated_relationships_are_reported_and_not_applied(
    arcs: tuple[Arc, ...], code: str
) -> None:
    found = Filing(calculation=(*SUMMATION, *arcs)).resolve()

    assert found.status == "resolved"
    assert [(f.code, f.severity) for f in found.findings if f.code == code] == [(code, "note")]


def test_an_included_schema_belongs_to_the_filing() -> None:
    fact = FACT.replace("us-gaap:Revenues", "f:Included")
    found = Filing(
        schema_extra=include("p.xsd"),
        files={"p.xsd": schema(NS, "f", [Element("Included")], imports=[(XBRLI, CORE)])},
        facts=fact,
    ).resolve()

    assert found.status == "resolved"


def test_a_dimension_without_a_declared_default_is_noted() -> None:
    found = Filing(definition=DEFINITION[:3]).resolve()

    assert found.status == "resolved"
    assert [f.code for f in found.findings] == ["dimension_without_default"]
    assert found.defaults == {}


def test_linkbases_inside_the_schema_count_like_separate_ones() -> None:
    documents = COMPLETE.documents()
    inner = documents["f_def.xml"].decode().partition("?>")[2]
    embedded = documents["f.xsd"].decode().replace("<xs:appinfo>", f"<xs:appinfo>{inner}", 1)
    found = Filing(
        linkbases=LINKBASES[1:],
        without=frozenset({"f_def.xml"}),
        files={"f.xsd": embedded.replace(
            '<link:linkbaseRef xlink:type="simple" xlink:href="f_def.xml"', "<link:none", 1
        ).encode()},
    ).resolve()  # fmt: skip

    assert found.status == "resolved"
    assert len(found.defaults) == 1


def test_the_library_is_read_verified_and_never_guessed(tmp_path: Path) -> None:
    write_library(tmp_path / "library", STANDARD)
    library = TaxonomyLibrary.open(tmp_path / "library")

    assert (library.origin, dict(library)) == ("synthetic", STANDARD)
    assert dict(TaxonomyLibrary.open(tmp_path / "none")) == {}
    (tmp_path / "library" / "us-gaap-2025.xsd").write_bytes(b"<altered/>")
    with pytest.raises(TaxonomyLibraryError, match="does not match"):
        replace(COMPLETE, standard=library).resolve()


@pytest.mark.parametrize(
    ("location", "file"), [("us-gaap.xsd", "a"), (GAAP_AT, "../a"), (GAAP_AT, "/etc/hosts")]
)
def test_a_library_entry_must_be_a_url_and_a_file_inside(
    tmp_path: Path, location: str, file: str
) -> None:
    (tmp_path / "manifest.json").write_text(
        f'{{"origin": "official", "documents": [{{"location": "{location}", "file": "{file}", '
        f'"sha256": "{"0" * 64}"}}]}}'
    )
    with pytest.raises(TaxonomyLibraryError):
        TaxonomyLibrary.open(tmp_path)


def test_a_downloaded_directory_becomes_part_of_the_library(tmp_path: Path) -> None:
    download, library = tmp_path / "us-gaap", tmp_path / "library"
    (download / "elts").mkdir(parents=True)
    (download / "elts" / "a.xsd").write_bytes(b"<a/>")
    (download / "readme.txt").write_bytes(b"not a taxonomy document")

    assert add_documents(library, download, "https://taxonomy.example/2026/") == 1
    assert add_documents(library, download, "https://taxonomy.example/2026") == 0
    found = TaxonomyLibrary.open(library)
    assert (found.origin, dict(found)) == (
        "official",
        {"https://taxonomy.example/2026/elts/a.xsd": b"<a/>"},
    )

    (download / "elts" / "a.xsd").write_bytes(b"<changed/>")
    with pytest.raises(TaxonomyLibraryError, match="other content"):
        add_documents(library, download, "https://taxonomy.example/2026")
    with pytest.raises(TaxonomyLibraryError, match="URL"):
        add_documents(library, download, "elts")


def test_a_document_published_at_two_addresses_is_kept_once(tmp_path: Path) -> None:
    download, library = tmp_path / "types", tmp_path / "library"
    download.mkdir()
    (download / "a.xsd").write_bytes(b"<a/>")
    assert add_documents(library, download, "https://taxonomy.example/2025") == 1
    [file] = (library / "files").iterdir()
    before = file.stat()
    assert add_documents(library, download, "https://taxonomy.example/2026") == 1

    assert set(TaxonomyLibrary.open(library).values()) == {b"<a/>"}
    assert [f.stat() for f in (library / "files").iterdir()] == [before]  # not written again


def test_a_failed_addition_leaves_the_library_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    download, library = tmp_path / "types", tmp_path / "library"
    download.mkdir()
    (download / "a.xsd").write_bytes(b"<a/>")
    add_documents(library, download, "https://taxonomy.example/2025")
    before = snapshot_of(library)
    (download / "b.xsd").write_bytes(b"<b/>")

    def full_disk(descriptor: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(durable, "sync", full_disk)
        with pytest.raises(OSError, match="No space"):
            add_documents(library, download, "https://taxonomy.example/2025")
    assert snapshot_of(library) == before
    assert add_documents(library, download, "https://taxonomy.example/2025") == 1


def test_official_documents_are_not_added_to_an_invented_library(tmp_path: Path) -> None:
    write_library(tmp_path / "library", standard_documents([2026]))
    (tmp_path / "download").mkdir()
    with pytest.raises(TaxonomyLibraryError, match="invented"):
        add_documents(tmp_path / "library", tmp_path / "download", "https://taxonomy.example")


# What the collection must bring ---------------------------------------------------------------

SCHEMA = schema(NS, "f", OWN, imports=IMPORTS, linkbases=LINKBASES)
CALCULATION = b'xlink:role="http://www.xbrl.org/2003/role/calculationLinkbaseRef" '
UNCLEAR = SCHEMA.replace(CALCULATION, b"")


@pytest.mark.parametrize(
    "filing",
    [
        COMPLETE,
        Filing(linkbases=LINKBASES[1:], without=frozenset({"f_def.xml"})),
        Filing(files={"f.xsd": UNCLEAR}),
    ],
    ids=["all four", "no definitions", "one without a role"],
)
def test_the_needed_linkbases_are_exactly_those_without_which_facts_are_refused(
    filing: Filing,
) -> None:
    """The planner's rule against the resolver: leave out one linkbase at a time."""
    documents = filing.documents()
    needed = needed_linkbases({"f.xsd": documents["f.xsd"]})
    for name in sorted(n for n in documents if n != "f.xsd"):
        found = replace(filing, without=filing.without | {name}).resolve()
        assert found.status == ("unresolved" if name in needed else "partial"), name
    only = replace(
        filing, without=filing.without | (documents.keys() - {"f.xsd", *needed})
    ).resolve()
    assert only.usable


def test_a_linkbase_referred_to_with_and_without_a_role_is_needed() -> None:
    """The reference without a role counts, wherever it stands: it may hold definitions."""
    [stated] = [line for line in SCHEMA.splitlines() if b"f_cal.xml" in line]
    unstated = stated.replace(CALCULATION, b"")
    for pair in ([stated, unstated], [unstated, stated]):
        data = SCHEMA.replace(stated, b"\n".join(pair))
        assert needed_linkbases({"f.xsd": data}) == ("f_cal.xml", "f_def.xml")
        filing = Filing(files={"f.xsd": data}, without=frozenset({"f_cal.xml"}))
        assert filing.resolve().status == "unresolved"


HREFS = ("{}", "{}", "{}", "./{}", "{}#part", " {} ", "sub/{}", "../{}", "f%5F{}")
ROLES = ("definition", "label", "presentation", "calculation", "reference", "other", None, None)


@pytest.mark.parametrize("seed", range(60))
def test_the_planner_and_the_resolver_never_disagree(seed: int) -> None:
    """Random references. What the planner collects without a gap can always be used, and a gap
    it records always refuses the facts: neither side is laxer than the other."""
    rnd = random.Random(seed)  # noqa: S311 - a reproducible choice, not a secret
    references = ""
    for name, _ in LINKBASES:
        for href in ["{}", *rnd.choices(HREFS, k=rnd.choice([0, 0, 1]))]:
            role = rnd.choice(ROLES)
            stated = f'xlink:role="http://www.xbrl.org/2003/role/{role}LinkbaseRef" '
            references += (
                f'<link:linkbaseRef xlink:type="simple" xlink:href="{href.format(name)}" '
                f"{stated if role else ''}"
                'xlink:arcrole="http://www.w3.org/1999/xlink/properties/linkbase"/>'
            )
    annotation = f"<xs:annotation><xs:appinfo>{references}</xs:appinfo></xs:annotation>"
    filing = Filing(files={"f.xsd": schema(NS, "f", OWN, imports=IMPORTS, extra=annotation)})
    documents = filing.documents()
    company, accession = SPIKE_A.companies[0], "0009999001-26-000001"
    names = sorted([*documents, "f_htm.xml"])
    requests, _ = filing_requests(company, accession, names, linkbases=False)
    planned = frozenset(str(r.filename) for r in requests)
    schemas = {"f.xsd": documents["f.xsd"]}
    more, gaps = dependency_requests(company, accession, names, schemas, planned)
    collected = planned | {str(r.filename) for r in more}

    found = replace(filing, without=frozenset(documents) - collected).resolve()
    assert found.usable == (not gaps), (gaps, found.explanation)
    for name in needed_linkbases(schemas):
        without = replace(filing, without=frozenset({name})).resolve()
        assert not without.usable, name
