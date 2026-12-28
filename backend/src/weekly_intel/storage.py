"""What the application keeps on disk: how much, of what, against which limit, since when.

- Every file under the data directories is counted once, by inode, under what it is. A
  document with several names (``DocumentStore.place``) is one document.
- Sizes are what the files occupy, not their length.
- Nothing here deletes or moves anything, and a passed limit stops nothing. The free-space
  check of a collection (``spike_a``) is separate and does stop it.
- One sample a day is kept in ``<data directory>/storage-history.jsonl``.

Docker images, Python environments and the rest of the disk are not the application's data.
``docs/storage.md`` says how to look at those.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import Engine, text

from weekly_intel.durable import replace_file
from weekly_intel.settings import Settings, StorageLimits
from weekly_intel.spike_a.scope import SPIKE_A

GIB = 1024**3
MIB = 1024**2
HISTORY = "storage-history.jsonl"
NEAR = 0.8  # of a limit: the first warning
MONTH = timedelta(days=30)

# In this order: a file with several names is counted under the first that fits.
COMPONENTS = (
    "documents",
    "database",
    "taxonomies",
    "packages",
    "records",
    "cache",
    "temporary",
)
_DOCUMENT = re.compile(r"/sha256/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{64}$")
_PACKAGED = re.compile(r"/\d{10}/\d{10}-\d{2}-\d{6}/[^/]+$")


class HistoryError(RuntimeError):
    """The history cannot be read. It is left as it is."""


@dataclass(frozen=True)
class DatabaseUsage:
    total: int  # the database and the server's write-ahead log
    tables: int
    indexes: int
    log: int | None  # None: this role may not see it
    largest: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class Report:
    day: date
    data_dir: Path
    usage: Mapping[str, int | None]  # bytes by component; None: not measured
    files: Mapping[str, int]
    duplicates: tuple[int, int]  # documents stored more than once, and the bytes that costs
    database: DatabaseUsage | None
    free: int
    limits: StorageLimits

    @property
    def total(self) -> int:
        return sum(size for size in self.usage.values() if size is not None)

    @property
    def largest(self) -> str:
        return max(COMPONENTS, key=lambda name: self.usage[name] or 0)


@dataclass(frozen=True)
class Sample:
    day: date
    usage: Mapping[str, int | None]
    free: int


def _unfinished(path: Path) -> bool:
    """A file still being written, or left by a writer that was stopped."""
    return (
        path.suffix in (".tmp", ".partial")
        or path.parent.suffix == ".unfinished"
        or path.name.startswith(".write-probe-")
    )


def _component(path: Path, settings: Settings) -> str:
    name = path.as_posix()
    if _unfinished(path):
        return "temporary"
    if _DOCUMENT.search(name):
        return "documents"
    if path.is_relative_to(settings.taxonomies_dir.absolute()):
        return "taxonomies"
    if path.is_relative_to(settings.edgar_data_dir.absolute()):
        return "cache"
    return "packages" if _PACKAGED.search(name) else "records"


def _files(settings: Settings) -> Iterator[tuple[Path, os.stat_result]]:
    """Every file of the application, with one entry per name."""

    def unreadable(error: OSError) -> None:
        raise error

    roots = {
        root.absolute()
        for root in (
            settings.data_dir,
            settings.documents_dir,
            settings.taxonomies_dir,
            settings.edgar_data_dir,
            settings.sec_state_dir,
        )
        if root.is_dir()
    }
    for root in sorted(roots):
        if any(root != other and root.is_relative_to(other) for other in roots):
            continue  # seen from the directory it is in
        for directory, _, names in os.walk(root, onerror=unreadable):
            for name in names:
                path = Path(directory, name)
                try:
                    yield path, path.lstat()
                except FileNotFoundError:  # a temporary file that has just gone
                    continue


def measure(settings: Settings, engine: Engine | None, day: date) -> Report:
    """Look, and change nothing. Without ``engine`` the database is not measured."""
    found = [(_component(path, settings), path, info) for path, info in _files(settings)]
    found.sort(key=lambda entry: COMPONENTS.index(entry[0]))
    usage: dict[str, int | None] = dict.fromkeys(COMPONENTS, 0)
    files = Counter[str]()
    seen = set[tuple[int, int]]()
    copies = defaultdict[str, list[int]](list)
    for component, path, info in found:
        if (info.st_dev, info.st_ino) in seen:
            continue
        seen.add((info.st_dev, info.st_ino))
        size = info.st_blocks * 512
        usage[component] = (usage[component] or 0) + size
        files[component] += 1
        if component == "documents":
            copies[path.name].append(size)
    database = None if engine is None else measure_database(engine)
    usage["database"] = None if database is None else database.total
    repeated = [sizes for sizes in copies.values() if len(sizes) > 1]
    at = settings.data_dir if settings.data_dir.is_dir() else Path()
    return Report(
        day=day,
        data_dir=settings.data_dir.absolute(),
        usage=usage,
        files=files,
        duplicates=(len(repeated), sum(sum(sizes[1:]) for sizes in repeated)),
        database=database,
        free=shutil.disk_usage(at).free,
        limits=settings.storage_limits,
    )


def measure_database(engine: Engine) -> DatabaseUsage:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT c.relname AS name, pg_table_size(c.oid) AS in_table, "
                "pg_indexes_size(c.oid) AS in_indexes FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relkind = 'r' AND n.nspname = 'public'"
            )
        ).all()
        size = int(
            connection.execute(text("SELECT pg_database_size(current_database())")).scalar_one()
        )
        log = None
        if connection.execute(
            text("SELECT has_function_privilege('pg_ls_waldir()', 'execute')")
        ).scalar_one():
            log = int(
                connection.execute(
                    text("SELECT coalesce(sum(size), 0) FROM pg_ls_waldir()")
                ).scalar_one()
            )
    sizes = {str(row.name): int(row.in_table) + int(row.in_indexes) for row in rows}
    largest = sorted(sizes.items(), key=lambda item: (-item[1], item[0]))[:3]
    return DatabaseUsage(
        total=size + (log or 0),
        tables=sum(int(row.in_table) for row in rows),
        indexes=sum(int(row.in_indexes) for row in rows),
        log=log,
        largest=tuple(largest),
    )


def amount(size: int) -> str:
    return f"{size / GIB:.1f} GiB" if abs(size) >= GIB else f"{size / MIB:.1f} MiB"


def _limit(limits: StorageLimits, name: str) -> int:
    return int(getattr(limits, name) * GIB)


def warnings(report: Report) -> list[str]:
    """What is near or over a limit, and which part of the data is behind it."""
    found: list[str] = []
    for name in COMPONENTS:
        used, limit = report.usage[name] or 0, _limit(report.limits, name)
        if used > limit:
            found.append(f"{name} use {amount(used)}, over the {amount(limit)} planned for them")
        elif used >= NEAR * limit:
            found.append(
                f"{name} use {amount(used)} of the {amount(limit)} planned for them "
                f"({used / limit:.0%})"
            )
    limit = _limit(report.limits, "total")
    if report.total >= NEAR * limit:
        found.append(
            f"Weekly Intel uses {amount(report.total)} of its {amount(limit)} "
            f"({report.total / limit:.0%}); most of it is {report.largest}"
        )
    wanted, needed = _limit(report.limits, "free"), SPIKE_A.min_free_bytes
    if report.free < wanted:
        blocked = f"; no collection can start below {amount(needed)}"
        own = report.total >= wanted - report.free
        cause = (
            f"most of it {report.largest}" if own else "so other programs took most of the space"
        )
        found.append(
            f"{amount(report.free)} of disk is free, less than {amount(wanted)}"
            f"{blocked if report.free < needed else ''}. "
            f"Weekly Intel holds {amount(report.total)}, {cause}"
        )
    return found


def read_history(path: Path) -> list[Sample]:
    if not path.exists():
        return []
    try:
        lines = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
        return [Sample(date.fromisoformat(x["day"]), dict(x["usage"]), x["free"]) for x in lines]
    except (ValueError, KeyError, TypeError) as exc:
        raise HistoryError(f"{path} cannot be read; move it away to begin a new one") from exc


def record(path: Path, report: Report) -> list[Sample]:
    """Keep the report as its day's sample, in place of an earlier one of that day."""
    today = Sample(report.day, dict(report.usage), report.free)
    history = [sample for sample in read_history(path) if sample.day != report.day] + [today]
    lines = (
        json.dumps({"day": s.day.isoformat(), "usage": dict(s.usage), "free": s.free})
        for s in history
    )
    replace_file(path, ("\n".join(lines) + "\n").encode())
    return history


def _growth(report: Report, history: Sequence[Sample]) -> Iterator[str]:
    """Since the sample before this one, and since about a month ago."""
    earlier = [s for s in history if s.day < report.day]
    month = [s for s in earlier if report.day - s.day >= MONTH]
    for since in dict.fromkeys(s.day for s in (*earlier[-1:], *month[-1:])):
        [then] = [s for s in earlier if s.day == since]
        change = {
            name: now - before
            for name, now in report.usage.items()
            if now is not None and (before := then.usage.get(name)) is not None
        }
        parts = ", ".join(
            f"{name} {'+' if size > 0 else ''}{amount(size)}"
            for name, size in sorted(change.items(), key=lambda item: -abs(item[1]))
            if size
        )
        total = sum(change.values())
        sign = "+" if total >= 0 else ""
        yield f"  since {since}: {sign}{amount(total)}" + (f" ({parts})" if parts else "")


def render(report: Report, history: Sequence[Sample]) -> str:
    lines = [f"storage of {report.data_dir} on {report.day}", ""]
    for name in COMPONENTS:
        used, limit = report.usage[name], _limit(report.limits, name)
        if used is None:
            lines.append(f"  {name:<11} not measured: the database does not answer")
            continue
        count = report.files.get(name, 0)
        lines.append(
            f"  {name:<11}{amount(used):>10} of {amount(limit):>9}"
            + (f"  {count} file{'' if count == 1 else 's'}" if count else "")
        )
        if name == "database" and (detail := report.database) is not None:
            log = "" if detail.log is None else f", write-ahead log {amount(detail.log)}"
            largest = ", ".join(f"{table} {amount(size)}" for table, size in detail.largest)
            lines.append(
                f"{'':>13}tables {amount(detail.tables)}, indexes {amount(detail.indexes)}{log}"
            )
            lines.append(f"{'':>13}largest: {largest}")
    lines.append(
        f"  {'total':<11}{amount(report.total):>10} of {amount(_limit(report.limits, 'total')):>9}"
    )
    lines.append(f"  {'free disk':<11}{amount(report.free):>10}")
    count, wasted = report.duplicates
    if count:
        noun = "document is" if count == 1 else "documents are"
        lines += ["", f"{count} {noun} stored more than once, which takes {amount(wasted)}"]
    if grown := list(_growth(report, history)):
        lines += ["", "growth", *grown]
    if near := warnings(report):
        lines += ["", *(f"warning: {item}" for item in near)]
    return "\n".join(lines) + "\n"
