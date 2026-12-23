"""Standard taxonomy documents, supplied locally by a person.

A filing's own schema imports standard schemas (us-gaap, dei, the XBRL core) by absolute URL.
Nothing here or anywhere else fetches them: a library is a directory holding

    manifest.json   {"origin": "official" | "synthetic", "documents": [
                       {"location": URL, "file": path, "sha256": hash}, ...]}
    <files>

``location`` is the exact URL the referring documents use. ``official`` files are ones a
person downloaded from their publisher; ``synthetic`` ones are the invented stand-ins of
``wi synthetic write``, which may only ever serve fictional companies.

Bytes are read when asked for, and must match their hash: an altered file is an error, not
a missing document.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from weekly_intel.extract.locations import is_url

MANIFEST = "manifest.json"
Origin = Literal["official", "synthetic"]


class TaxonomyLibraryError(ValueError):
    """The library is malformed, or a file is not the one its manifest names."""


class _Document(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    location: str
    file: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _usable(self) -> Self:
        if not is_url(self.location) or "#" in self.location:
            raise ValueError(f"{self.location!r} is not a document URL")
        path = PurePosixPath(self.file)
        if path.is_absolute() or ".." in path.parts or "\\" in self.file:
            raise ValueError(f"{self.file!r} is outside the library")
        return self


class _Manifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    origin: Origin
    documents: tuple[_Document, ...]


class TaxonomyLibrary(Mapping[str, bytes]):
    """Document location to bytes, verified on every read. Empty when nothing was supplied."""

    def __init__(
        self, root: Path | None = None, origin: Origin | None = None, *documents: _Document
    ) -> None:
        self._root = root
        self.origin = origin
        self._documents = {d.location: d for d in documents}
        if len(self._documents) != len(documents):
            raise TaxonomyLibraryError("a location is listed twice")

    @classmethod
    def open(cls, root: Path) -> TaxonomyLibrary:
        """The library in ``root``, or an empty one if the directory does not exist."""
        if not root.is_dir():
            return cls()
        try:
            manifest = _Manifest.model_validate(json.loads((root / MANIFEST).read_text("utf-8")))
        except (OSError, ValueError, ValidationError) as exc:
            raise TaxonomyLibraryError(f"{root / MANIFEST}: {exc}") from exc
        return cls(root, manifest.origin, *manifest.documents)

    def __getitem__(self, location: str) -> bytes:
        document = self._documents[location]
        path = Path(str(self._root)) / document.file
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise TaxonomyLibraryError(f"{path}: {exc}") from exc
        if hashlib.sha256(data).hexdigest() != document.sha256:
            raise TaxonomyLibraryError(f"{path} does not match its sha256")
        return data

    def __iter__(self) -> Iterator[str]:
        return iter(self._documents)

    def __len__(self) -> int:
        return len(self._documents)

    def __contains__(self, location: object) -> bool:
        return location in self._documents
