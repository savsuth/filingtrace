"""Check that a complete response is the document that was asked for.

The checks reuse the readers that later interpret the document, so a page that is not the
right kind of file (SEC can answer 200 with an HTML notice) never counts as downloaded.
"""

from __future__ import annotations

from weekly_intel.extract.instance import read_instance_bytes
from weekly_intel.extract.linkbase import read_linkbase_bytes
from weekly_intel.extract.schema import read_schema_bytes
from weekly_intel.extract.xmlsafe import ReadLimits, SecureXmlParser, XmlReadError, feed_all
from weekly_intel.spike_a.observe import CompanyFacts
from weekly_intel.spike_a.plan import (
    PlannedRequest,
    ResponseInvalidError,
    parse_index,
    parse_submissions,
    parse_submissions_page,
)
from weekly_intel.spike_a.scope import Scope


def validate_document(scope: Scope, request: PlannedRequest, data: bytes) -> None:
    """Return if ``data`` is what ``request`` asked for; else ``ResponseInvalidError``."""
    company = scope.company(request.ticker)
    try:
        match request.kind:
            case "submissions":
                parse_submissions(data, company)
            case "submissions_page":
                parse_submissions_page(data)
            case "companyfacts":
                _company_facts(data, company.cik)
            case "index":
                parse_index(data, company, str(request.accession))
            case "instance":
                read_instance_bytes(data)
            case "schema":
                read_schema_bytes(data)
            case "linkbase":
                read_linkbase_bytes(data, location=str(request.filename))
            case "filing_summary":
                _filing_summary(data)
    except XmlReadError as exc:
        raise ResponseInvalidError(exc.code, str(exc)) from None


def _company_facts(data: bytes, cik: str) -> None:
    try:
        facts = CompanyFacts(data)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError) as exc:
        detail = f"{type(exc).__name__} while reading Company Facts"
        raise ResponseInvalidError("invalid_companyfacts", detail) from None
    if facts.cik.zfill(10) != cik:
        raise ResponseInvalidError("wrong_company", f"CIK {facts.cik} is not {cik}")


def _filing_summary(data: bytes) -> None:
    parser = SecureXmlParser(ReadLimits(), _xml_error)
    feed_all(parser, [data])
    root = parser.finish_parse()
    if root.qname.local != "FilingSummary":
        raise ResponseInvalidError("not_a_filing_summary", f"the root is {root.qname.clark}")


def _xml_error(code: str, detail: str, line: int | None = None) -> XmlReadError:
    return XmlReadError(code, detail, line)
