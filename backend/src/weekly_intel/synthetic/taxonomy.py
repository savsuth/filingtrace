"""Invented taxonomies: stand-ins for the standard ones, and a filing's own schema and links.

The stand-ins declare a handful of concepts under the names and locations real filings use,
so that the resolver runs exactly as it would. They are not the published taxonomies: every
file carries the banner, and the library's manifest says ``synthetic``, which ingestion
accepts for fictional companies only.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

BANNER = "<!-- SYNTHETIC weekly-intel data. Invented company, invented numbers. Not SEC data. -->"
CORE = "http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd"
DIMENSIONS = "http://www.xbrl.org/2005/xbrldt-2005.xsd"
XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDT = "http://xbrl.org/2005/xbrldt"
ROLE = "http://www.xbrl.org/2003/role/"
ARCROLE = "http://www.xbrl.org/2003/arcrole/"
DIMENSION_ARCROLE = "http://xbrl.org/int/dim/arcrole/"
_NAMESPACES = (
    'xmlns:xs="http://www.w3.org/2001/XMLSchema" '
    f'xmlns:xbrli="{XBRLI}" xmlns:xbrldt="{XBRLDT}" '
    'xmlns:link="http://www.xbrl.org/2003/linkbase" '
    'xmlns:xlink="http://www.w3.org/1999/xlink"'
)


def us_gaap(release: int) -> tuple[str, str]:
    """Namespace and location."""
    return (
        f"http://fasb.org/us-gaap/{release}",
        f"https://xbrl.fasb.org/us-gaap/{release}/elts/us-gaap-{release}.xsd",
    )


def dei(release: int) -> tuple[str, str]:
    return (
        f"http://xbrl.sec.gov/dei/{release}",
        f"https://xbrl.sec.gov/dei/{release}/dei-{release}.xsd",
    )


@dataclass(frozen=True)
class Element:
    name: str
    type: str = "monetary"
    period: str = "duration"
    balance: str | None = None
    abstract: bool = False
    group: str = "xbrli:item"

    def xml(self, prefix: str) -> str:
        balance = f' xbrli:balance="{self.balance}"' if self.balance else ""
        return (
            f'<xs:element id="{prefix}_{self.name}" name="{self.name}" '
            f'substitutionGroup="{self.group}" type="xbrli:{self.type}ItemType" '
            f'abstract="{str(self.abstract).lower()}" nillable="true" '
            f'xbrli:periodType="{self.period}"{balance}/>'
        )


def _instant(name: str, balance: str) -> Element:
    return Element(name, period="instant", balance=balance)


US_GAAP = (
    Element("Revenues", balance="credit"),
    Element("RevenueFromContractWithCustomerExcludingAssessedTax", balance="credit"),
    Element("CostOfRevenue", balance="debit"),
    Element("GrossProfit", balance="credit"),
    Element("ResearchAndDevelopmentExpense", balance="debit"),
    Element("OperatingExpenses", balance="debit"),
    Element("OperatingIncomeLoss", balance="credit"),
    Element("NetIncomeLoss", balance="credit"),
    Element("EarningsPerShareDiluted", type="perShare"),
    Element("WeightedAverageNumberOfDilutedSharesOutstanding", type="shares"),
    Element("NetCashProvidedByUsedInOperatingActivities"),
    Element("PaymentsToAcquirePropertyPlantAndEquipment", balance="credit"),
    Element("InterestIncomeExpenseNet", balance="credit"),
    Element("NoninterestExpense", balance="debit"),
    Element("ProvisionForLoanLeaseAndOtherLosses", balance="debit"),
    _instant("Assets", "debit"),
    _instant("CashAndCashEquivalentsAtCarryingValue", "debit"),
    _instant("DebtCurrent", "credit"),
    _instant("LongTermDebtNoncurrent", "credit"),
    _instant("StockholdersEquity", "credit"),
    _instant("AssetsCurrent", "debit"),
    _instant("LiabilitiesCurrent", "credit"),
    _instant("AccountsReceivableNetCurrent", "debit"),
    _instant("InventoryNet", "debit"),
    _instant("Deposits", "credit"),
    Element(
        "StatementBusinessSegmentsAxis",
        type="string",
        abstract=True,
        group="xbrldt:dimensionItem",
    ),
    Element("StatementTable", type="string", abstract=True, group="xbrldt:hypercubeItem"),
    Element("StatementLineItems", type="string", abstract=True),
    Element("SegmentDomain", type="string", abstract=True),
)
DEI = tuple(
    Element(name, type="string")
    for name in (
        "DocumentType",
        "DocumentPeriodEndDate",
        "DocumentFiscalYearFocus",
        "DocumentFiscalPeriodFocus",
        "EntityRegistrantName",
    )
)


def schema(
    namespace: str,
    prefix: str,
    elements: Iterable[Element] = (),
    *,
    imports: Iterable[tuple[str, str]] = (),
    linkbases: Iterable[tuple[str, str]] = (),
    extra: str = "",
) -> bytes:
    """``linkbases`` are (file name, kind), the kind being for example ``definition``."""
    refs = "".join(
        f'<link:linkbaseRef xlink:type="simple" xlink:href="{name}" '
        f'xlink:role="{ROLE}{kind}LinkbaseRef" '
        'xlink:arcrole="http://www.w3.org/1999/xlink/properties/linkbase"/>\n'
        for name, kind in linkbases
    )
    lines = [
        f'<?xml version="1.0" encoding="UTF-8"?>\n{BANNER}',
        f'<xs:schema {_NAMESPACES} xmlns:{prefix}="{namespace}" targetNamespace="{namespace}" '
        'elementFormDefault="qualified">',
        f"<xs:annotation><xs:appinfo>\n{refs}</xs:appinfo></xs:annotation>" if refs else "",
        *(f'<xs:import namespace="{ns}" schemaLocation="{where}"/>' for ns, where in imports),
        *(element.xml(prefix) for element in elements),
        extra,
        "</xs:schema>\n",
    ]
    return "\n".join(line for line in lines if line).encode()


@dataclass(frozen=True)
class Arc:
    """``source`` and ``target`` are hrefs; for a label, ``target`` is its text."""

    arcrole: str
    source: str
    target: str
    attributes: str = ""


def link(kind: str, role: str, arcs: Sequence[Arc]) -> str:
    """One extended link; ``kind`` is definition, presentation, calculation or label."""
    labels: dict[str, str] = {}
    lines: list[str] = []

    def locator(href: str) -> str:
        if href not in labels:
            labels[href] = f"loc{len(labels) + 1}"
            lines.append(
                f'<link:loc xlink:type="locator" xlink:href="{href}" xlink:label="{labels[href]}"/>'
            )
        return labels[href]

    for number, arc in enumerate(arcs, start=1):
        source = locator(arc.source)
        if kind == "label":
            target = f"text{number}"
            lines.append(
                f'<link:label xlink:type="resource" xlink:label="{target}" xml:lang="en-US" '
                f'xlink:role="{ROLE}label">{escape(arc.target)}</link:label>'
            )
        else:
            target = locator(arc.target)
        lines.append(
            f'<link:{kind}Arc xlink:type="arc" xlink:arcrole="{arc.arcrole}" '
            f'xlink:from="{source}" xlink:to="{target}" order="{number}" {arc.attributes}/>'
        )
    body = "\n".join(lines)
    return (
        f'<link:{kind}Link xlink:type="extended" xlink:role={quoteattr(role)}>\n{body}\n'
        f"</link:{kind}Link>"
    )


def linkbase(*links: str) -> bytes:
    body = "\n".join(links)
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n{BANNER}\n'
        f"<link:linkbase {_NAMESPACES}>\n{body}\n</link:linkbase>\n"
    ).encode()


def _core() -> bytes:
    numeric = dict.fromkeys(("monetary", "perShare", "shares"), "xs:decimal")
    types = {**numeric, "string": "xs:string"}
    extra = "\n".join(
        f'<xs:complexType name="{name}ItemType"><xs:simpleContent><xs:extension base="{base}"/>'
        "</xs:simpleContent></xs:complexType>"
        for name, base in types.items()
    )
    items = '<xs:element id="xbrli_item" name="item" abstract="true"/>'
    return schema(XBRLI, "core", extra=f"{extra}\n{items}")


def _dimensions() -> bytes:
    elements = (
        Element("dimensionItem", type="string", abstract=True),
        Element("hypercubeItem", type="string", abstract=True),
    )
    return schema(XBRLDT, "dt", elements, imports=[(XBRLI, CORE)])


def standard_documents(releases: Iterable[int]) -> dict[str, bytes]:
    """The stand-in library: location to bytes."""
    core = [(XBRLI, CORE), (XBRLDT, DIMENSIONS)]
    documents = {CORE: _core(), DIMENSIONS: _dimensions()}
    for release in sorted(set(releases)):
        for (namespace, location), prefix, elements in (
            (us_gaap(release), "us-gaap", US_GAAP),
            (dei(release), "dei", DEI),
        ):
            documents[location] = schema(namespace, prefix, elements, imports=core)
    return documents


def write_library(out: Path, documents: Mapping[str, bytes]) -> None:
    """Write ``documents`` in the format ``extract.taxonomy_library`` reads."""
    out.mkdir(parents=True)
    rows: list[dict[str, str]] = []
    for location, data in documents.items():
        name = location.rsplit("/", 1)[1]
        (out / name).write_bytes(data)
        rows.append(
            {"location": location, "file": name, "sha256": hashlib.sha256(data).hexdigest()}
        )
    manifest = {"origin": "synthetic", "documents": rows}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", "utf-8")
