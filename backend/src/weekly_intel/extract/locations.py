"""Document locations and hrefs in a local document set.

A document location is a URL (``https://...``) or a POSIX relative path
(``dir/ext.xsd``). Every location is used exactly as written: no case folding,
percent-decoding, ``http``/``https`` equivalence or Windows separators.

``resolve_href`` resolves an href against the location of the document that contains it:
- against a URL base, by RFC 3986 (``urllib.parse.urljoin``), including its rule that
  ``..`` never climbs above the site root;
- against a relative-path base, by the same dot-segment rules, except that a path that
  climbs above the root of the set is ``outside_root``. Python's ``urljoin`` would clamp
  it, and so could match a different document inside the set.

Resolution is a string operation. Nothing is opened or fetched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urljoin

# Two or more letters: a single letter followed by ":" is a Windows drive, not a scheme.
_URL = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]+:")


@dataclass(frozen=True)
class ResolvedHref:
    document: str | None  # the document location, without the fragment
    fragment: str | None
    problem: Literal["outside_root", "invalid_href"] | None


def is_url(location: str) -> bool:
    return bool(_URL.match(location))


def check_location(location: str) -> str:
    """Return ``location`` if it is a URL or a POSIX relative path; else raise ValueError."""
    if "#" in location:
        raise ValueError(f"document location must not contain a fragment: {location!r}")
    if is_url(location) and "\\" not in location:
        return location
    parts = location.split("/")
    if not location or "\\" in location or re.match(r"^[A-Za-z]:", location) or "" in parts:
        raise ValueError(f"document location must be a URL or a relative path: {location!r}")
    if any(part in (".", "..") for part in parts):
        raise ValueError(f"document location must not contain dot segments: {location!r}")
    return location


def resolve_href(base: str, href: str) -> ResolvedHref:
    body, _, fragment = href.strip(" \t\r\n").partition("#")  # xs:anyURI collapses whitespace
    kept = fragment or None
    if "\\" in body:
        return ResolvedHref(None, kept, "invalid_href")
    if is_url(body):
        return ResolvedHref(body, kept, None)
    if is_url(base):
        return ResolvedHref(urljoin(base, body).partition("#")[0], kept, None)
    if not body:
        return ResolvedHref(base, kept, None)
    if body.startswith("/"):
        return ResolvedHref(None, kept, "outside_root")
    path, separator, query = body.partition("?")
    segments = base.partition("?")[0].split("/")[:-1]
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not segments:
                return ResolvedHref(None, kept, "outside_root")
            segments.pop()
        else:
            segments.append(part)
    return ResolvedHref("/".join(segments) + separator + query, kept, None)
