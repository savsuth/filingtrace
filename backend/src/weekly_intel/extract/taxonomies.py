"""Namespace registry: a namespace URI to a taxonomy id and its release (ADR 0001, 4.1).

The patterns are revision 9's recommendation (D7, D9), provisional until spike A lists the
namespaces real filings use. Anything else raises: an unknown namespace fails the extraction,
so a new taxonomy is noticed instead of being read wrongly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TAXONOMY_REGISTRY_VERSION = "taxonomy-registry/1"

# EDGAR XBRL Guide, Table 6-5, restricted to what a 10-K or 10-Q can use.
_SEC = "dei|ecd|cyd|country|currency|exch|naics|sic|stpr|snj"
_RELEASE = r"(?P<release>\d{4}(q[234])?)"
_PATTERNS = (
    re.compile(rf"^https?://(xbrl\.)?fasb\.org/(?P<id>us-gaap|srt)/{_RELEASE}$"),
    re.compile(rf"^https?://xbrl\.sec\.gov/(?P<id>{_SEC})/{_RELEASE}$"),
)
_FIXED = {
    "http://www.xbrl.org/2003/iso4217": "iso4217",
    "http://www.xbrl.org/2003/instance": "xbrli",
    "http://www.xbrl.org/2009/utr": "utr",
}


class UnknownNamespaceError(ValueError):
    pass


@dataclass(frozen=True)
class Taxonomy:
    id: str
    release: str | None
    extension: bool


def extension_id(cik: str) -> str:
    """The taxonomy id of a company's own concepts (ADR service check S1)."""
    return f"ext.{int(cik):010d}"


def resolve_namespace(uri: str, *, cik: str, extension_namespace: str) -> Taxonomy:
    """The taxonomy of ``uri``; the filing's own extension is ``extension_namespace``."""
    if uri in _FIXED:
        return Taxonomy(_FIXED[uri], None, False)
    for pattern in _PATTERNS:
        if match := pattern.fullmatch(uri):
            return Taxonomy(match["id"], match["release"], False)
    if uri and uri == extension_namespace:
        return Taxonomy(extension_id(cik), None, True)
    raise UnknownNamespaceError(uri or "(no namespace)")
