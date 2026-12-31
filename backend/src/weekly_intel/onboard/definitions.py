"""The standard definitions that filings refer to, fetched from their three publishers.

A filing's schema imports the year's us-gaap, dei and XBRL schemas by address. Only an address
at a known publisher, of a schema or linkbase file, is ever requested: any other address in a
filing is reported as missing and never followed, and neither is a redirect to one. What arrives
is read as the schema or linkbase it must be before it joins the library, which holds each
document once, under its hash.

SEC's own go through the SEC gate, with the declared contact. The other two publishers get a
plain program name: the contact is for SEC only.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2

from weekly_intel.collect.http import PoliteClient, TokenBucket, build_client
from weekly_intel.collect.sec import DEFINITIONS_HOST, SecGateway
from weekly_intel.extract.linkbase import read_linkbase_bytes
from weekly_intel.extract.schema import read_schema_bytes
from weekly_intel.extract.taxonomy_library import add_documents
from weekly_intel.extract.xmlsafe import XmlReadError

PUBLISHERS = frozenset({"www.xbrl.org", "xbrl.fasb.org", DEFINITIONS_HOST})
PROGRAM = "FilingTrace (open-source reader of SEC filings)"
MAX_BYTES = 50_000_000
_PATH = re.compile(r"^(/[A-Za-z0-9_-][A-Za-z0-9._-]*)+\.(xsd|xml)$")


class DownloadError(RuntimeError):
    """A document could not be fetched, or is not what its address promises."""


class RefusedError(DownloadError):
    """The site turned the program away. Nothing more should be asked of it for now."""


def permitted(location: str) -> bool:
    """Whether ``location`` is a definition file at one of the publishers."""
    try:
        parts = urlsplit(location)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme in ("http", "https")
        and parts.hostname in PUBLISHERS
        and port is None
        and parts.username is None
        and not (parts.query or parts.fragment)
        and _PATH.fullmatch(parts.path) is not None
    )


def is_secs(location: str) -> bool:
    return urlsplit(location).hostname == DEFINITIONS_HOST


def publisher_client(transport: httpx2.BaseTransport | None = None) -> PoliteClient:
    """The client for the publishers other than SEC: two requests a second, and no redirect
    followed, as it could lead anywhere."""
    client = build_client(PROGRAM, transport=transport, max_redirects=0)
    return PoliteClient(client, TokenBucket(rate=2))


def sec_client(gateway: SecGateway[Any], sleep: Callable[[float], None]) -> PoliteClient:
    return PoliteClient(gateway.client("onboard"), sleep=sleep)


def download(client: PoliteClient, url: str, *, limit: int = MAX_BYTES) -> bytes:
    """The document at ``url``, whole, within ``limit`` bytes and from the host it names."""
    try:
        with closing(client.open(url)) as response:
            if response.status_code in (403, 429):
                raise RefusedError(f"{url} answered {response.status_code}: access was refused")
            if response.status_code != 200:
                raise DownloadError(f"{url} answered {response.status_code}")
            if response.url.host != httpx2.URL(url).host:
                raise DownloadError(f"{url} led to another site")
            data = bytearray()
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > limit:
                    raise DownloadError(f"{url} is larger than {limit} bytes")
    except httpx2.RequestError as exc:
        raise DownloadError(f"{url} could not be read: {type(exc).__name__}") from None
    return bytes(data)


@dataclass(frozen=True)
class Fetched:
    added: tuple[str, ...]
    failed: dict[str, str]  # location: why


def fetch_definitions(locations: Sequence[str], library: Path, client: PoliteClient) -> Fetched:
    """Put each permitted location in ``library``."""
    added: list[str] = []
    failed: dict[str, str] = {}
    for location in locations:
        if not permitted(location):
            failed[location] = "not a definition file of a known publisher"
            continue
        address = "https://" + location.partition("://")[2]  # some filings still write http
        try:
            data = download(client, address)
            _check(data, location)
        except (DownloadError, XmlReadError) as exc:
            failed[location] = str(exc)
            continue
        _keep(library, location, data)
        added.append(location)
    return Fetched(tuple(added), failed)


def _check(data: bytes, location: str) -> None:
    if location.endswith(".xsd"):
        read_schema_bytes(data)
    else:
        read_linkbase_bytes(data, location=location)


def _keep(library: Path, location: str, data: bytes) -> None:
    """Through ``add_documents``, which refuses other bytes for a location it has."""
    base, _, name = location.rpartition("/")
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / name).write_bytes(data)
        add_documents(library, Path(directory), base)
