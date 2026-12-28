"""Offline XBRL fixtures: the manifest, its provenance rules, and a neutral inventory.

The fixtures live under ``tests/fixtures/xbrl/``:
- ``synthetic/``: hand-written instances. Each starts with ``SYNTHETIC_BANNER`` and uses
  invented CIKs and namespaces. They are test inputs, never evidence about SEC filings.
- ``sec/<accession>/``: excerpts of real public filings, added only through the collector
  once SEC access is configured (none exist yet). Each needs its accession number, source
  URL and retrieval date in the manifest.

Every file is listed in ``manifest.yaml`` with its sha256, so a fixture cannot change
without the manifest changing too. ``inventory`` counts elements with the standard
library and applies no XBRL semantics. It checks the files, not an extractor.
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "xbrl"
SYNTHETIC_BANNER = "<!-- SYNTHETIC fixture for weekly-intel tests. Hand-written; not SEC data. -->"
OUTCOMES = frozenset({"accepted", "rejected_fact", "failed_extraction"})
SEC_FIELDS = ("accession", "source_url", "retrieved_at")
ACCESSION = re.compile(r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")

XBRLI = "{http://www.xbrl.org/2003/instance}"
XBRLDI = "{http://xbrl.org/2006/xbrldi}"
LINK = "{http://www.xbrl.org/2003/linkbase}"
XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"


class FixtureManifestError(ValueError):
    pass


@dataclass(frozen=True)
class Expected:
    outcome: str
    code: str | None
    rule: str
    extra: dict[str, Any]


@dataclass(frozen=True)
class Fixture:
    id: str
    path: Path
    provenance: str
    sha256: str
    expected: Expected
    inventory: dict[str, Any]
    source: dict[str, str]
    reader_error: str | None  # set only when the raw reader must refuse the bytes
    normalization: dict[str, Any] | None  # hand-authored; None when the reader refuses

    @property
    def cik(self) -> str:
        url = self.source.get("source_url")  # https://www.sec.gov/Archives/edgar/data/CIK/...
        return url.split("/")[6].zfill(10) if url else "0000000001"


def _fixture(root: Path, row: dict[str, Any]) -> Fixture:
    fid = str(row["id"])
    path = root / str(row["file"])
    if not path.is_file():
        raise FixtureManifestError(f"{fid}: {path} does not exist")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != row["sha256"]:
        raise FixtureManifestError(f"{fid}: sha256 of {path.name} does not match the manifest")
    provenance = str(row["provenance"])
    relative = path.relative_to(root)
    source = {k: str(row[k]) for k in SEC_FIELDS if k in row}
    banner = SYNTHETIC_BANNER.encode() in data
    if provenance == "synthetic":
        if relative.parts[0] != "synthetic" or source:
            raise FixtureManifestError(f"{fid}: synthetic fixtures live in synthetic/, no source")
        if not banner:
            raise FixtureManifestError(f"{fid}: a synthetic fixture must carry the banner")
    elif provenance == "sec":
        missing = [k for k in SEC_FIELDS if k not in source]
        if missing or relative.parts[0] != "sec" or banner:
            raise FixtureManifestError(
                f"{fid}: a sec fixture lives in sec/<accession>/, has no synthetic banner and "
                f"records {', '.join(SEC_FIELDS)} (missing: {missing})"
            )
        if not ACCESSION.fullmatch(source["accession"]) or relative.parts[1] != source["accession"]:
            raise FixtureManifestError(f"{fid}: accession {source['accession']!r} is malformed")
        if not source["source_url"].startswith("https://www.sec.gov/Archives/edgar/data/"):
            raise FixtureManifestError(f"{fid}: source_url must be an EDGAR archive URL")
    else:
        raise FixtureManifestError(f"{fid}: unknown provenance {provenance!r}")
    expected = cast("dict[str, Any]", row["expected"])
    outcome = str(expected["outcome"])
    if outcome not in OUTCOMES:
        raise FixtureManifestError(f"{fid}: unknown expected outcome {outcome!r}")
    code = expected.get("code")
    extra = {k: v for k, v in expected.items() if k not in ("outcome", "code", "rule")}
    return Fixture(
        id=fid,
        path=path,
        provenance=provenance,
        sha256=str(row["sha256"]),
        expected=Expected(
            outcome, None if code is None else str(code), str(expected["rule"]), extra
        ),
        inventory=cast("dict[str, Any]", row["inventory"]),
        source=source,
        reader_error=None if row.get("reader_error") is None else str(row["reader_error"]),
        normalization=cast("dict[str, Any] | None", row.get("normalization")),
    )


def load_manifest(root: Path = FIXTURES_DIR) -> list[Fixture]:
    """Load and check ``manifest.yaml``. Raises ``FixtureManifestError`` on any violation."""
    with (root / "manifest.yaml").open(encoding="utf-8") as handle:
        document = cast("dict[str, Any]", yaml.safe_load(handle))
    if document.get("schema_version") != 1:
        raise FixtureManifestError("unsupported manifest schema_version")
    fixtures = [_fixture(root, cast("dict[str, Any]", r)) for r in document["fixtures"]]
    if len({f.id for f in fixtures}) != len(fixtures):
        raise FixtureManifestError("duplicate fixture id")
    listed = {f.path for f in fixtures}
    for path in sorted(root.rglob("*.xml")):
        if path not in listed:
            raise FixtureManifestError(f"{path.relative_to(root)} is not listed in the manifest")
    return fixtures


def inventory(path: Path) -> dict[str, int]:
    """Count contexts, units, facts and members. No XBRL semantics are applied."""
    data = path.read_bytes()
    if b"<!DOCTYPE" in data:
        raise FixtureManifestError(f"{path.name}: a DOCTYPE is not allowed in fixtures")
    try:
        root = ET.fromstring(data)  # noqa: S314 - local, banner-checked fixtures without DOCTYPE
    except ET.ParseError as error:
        raise FixtureManifestError(f"{path.name}: not well-formed XML ({error})") from None
    facts = [element for element in root.iter() if "contextRef" in element.attrib]
    return {
        "contexts": len(root.findall(f"{XBRLI}context")),
        "units": len(root.findall(f"{XBRLI}unit")),
        "facts": len(facts),
        "explicit_members": len(root.findall(f".//{XBRLDI}explicitMember")),
        "typed_members": len(root.findall(f".//{XBRLDI}typedMember")),
        "nil_facts": sum(1 for f in facts if f.attrib.get(XSI_NIL) == "true"),
        "schema_refs": len(root.findall(f"{LINK}schemaRef")),
    }
