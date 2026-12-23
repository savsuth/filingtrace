"""Which linkbases the facts of a filing depend on. One rule for collecting and for reading.

Facts depend on definition linkbases only: these hold the dimension defaults (C7). A schema
says what a linkbase it refers to holds with a standard role. A reference that does not say
so may hold definitions, so it is needed too. Labels, presentation, calculations and
references describe facts and change none.
"""

from __future__ import annotations

from collections.abc import Mapping

from weekly_intel.extract.locations import resolve_href
from weekly_intel.extract.schema import read_schema_bytes

_NOT_FOR_FACTS = frozenset(
    f"http://www.xbrl.org/2003/role/{kind}LinkbaseRef"
    for kind in ("label", "presentation", "calculation", "reference")
)


def facts_depend_on(role: str | None) -> bool:
    """Whether a ``linkbaseRef`` with this ``xlink:role`` must be at hand to use facts."""
    return role not in _NOT_FOR_FACTS


def needed_linkbases(schemas: Mapping[str, bytes]) -> tuple[str, ...]:
    """The locations of the linkbases these schemas refer to and facts depend on.

    ``schemas`` maps locations to content. A location is relative to the filing, or a URL.
    An href that leads nowhere is left to the taxonomy resolution, which refuses the filing.
    """
    found = {
        target
        for location, data in schemas.items()
        for ref in read_schema_bytes(data).linkbase_refs
        if facts_depend_on(ref.role) and ref.href is not None
        if (target := resolve_href(location, ref.href).document) is not None
    }
    return tuple(sorted(found))
