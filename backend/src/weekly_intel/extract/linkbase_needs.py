"""Which linkbases the facts of a filing depend on. One rule for collecting and for reading.

Facts depend on definition linkbases only: these hold the dimension defaults (C7). A schema
says what a linkbase it refers to holds with a standard role. A reference that does not say
so may hold definitions, so it is needed too. Labels, presentation, calculations and
references describe facts and change none.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from weekly_intel.extract.locations import resolve_href
from weekly_intel.extract.schema import read_schema_bytes

_DEFINITIONS = "http://www.xbrl.org/2003/role/definitionLinkbaseRef"
_NOT_FOR_FACTS = frozenset(
    f"http://www.xbrl.org/2003/role/{kind}LinkbaseRef"
    for kind in ("label", "presentation", "calculation", "reference")
)


def facts_depend_on(role: str | None) -> bool:
    """Whether a ``linkbaseRef`` with this ``xlink:role`` must be at hand to use facts."""
    return role not in _NOT_FOR_FACTS


@dataclass(frozen=True)
class LinkbaseReference:
    """One ``linkbaseRef`` of a schema, as written, and where it leads."""

    schema: str
    href: str | None
    role: str | None
    target: str | None  # relative to the filing, or a URL; None if it leads nowhere

    @property
    def needed(self) -> bool:
        return facts_depend_on(self.role)


# What a filing's schemas ask for: no linkbase, the ones they call definitions, or also some
# whose content they do not say, which may therefore hold definitions.
Need = Literal["nothing", "definitions", "unstated"]


def linkbase_references(schemas: Mapping[str, bytes]) -> tuple[LinkbaseReference, ...]:
    """Every ``linkbaseRef`` of these schemas (location to content), in order."""
    return tuple(
        LinkbaseReference(
            location,
            ref.href,
            ref.role,
            None if ref.href is None else resolve_href(location, ref.href).document,
        )
        for location, data in sorted(schemas.items())
        for ref in read_schema_bytes(data).linkbase_refs
    )


def need_of(references: Iterable[LinkbaseReference]) -> Need:
    roles = {ref.role for ref in references if ref.needed}
    return "nothing" if not roles else "definitions" if roles == {_DEFINITIONS} else "unstated"


def needed_linkbases(schemas: Mapping[str, bytes]) -> tuple[str, ...]:
    """The locations of the linkbases these schemas refer to and facts depend on.

    ``schemas`` maps locations to content. A location is relative to the filing, or a URL.
    An href that leads nowhere is left to the taxonomy resolution, which refuses the filing.
    """
    references = linkbase_references(schemas)
    return tuple(sorted({r.target for r in references if r.needed and r.target is not None}))
