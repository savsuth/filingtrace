"""Run and build provenance (ADR 0001 revision 6, section 3).

Three sources, never environment variables:

* injected at build: ``/app/BUILD_INFO.json`` (root-owned, read-only) written by the
  Dockerfile from CI build arguments;
* verified at runtime: lockfile hash, installed distributions against ``uv.lock`` pins,
  the Python version, the PostgreSQL version;
* asserted by the host: the image digest, recorded but not verified.

Outside a container the git SHA and dirty flag come from running ``git`` and the build
source is ``local``.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import re
import subprocess
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from weekly_intel.universe import CONFIG_LOADER_VERSION

BUILD_INFO_PATH = Path("/app/BUILD_INFO.json")
CONTAINER_LOCKFILE = Path("/app/backend/uv.lock")
SHA1_HEX = re.compile(r"^[0-9a-f]{40}$")
SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")

BuildSource = Literal["ci", "local"]


class ProvenanceError(RuntimeError):
    """Provenance is missing, malformed or inconsistent; a run must not start."""


@dataclass(frozen=True)
class BuildInfo:
    git_sha: str | None
    git_dirty: bool
    build_source: BuildSource
    lockfile_sha256: str | None
    python_version: str
    built_at: str | None


@dataclass(frozen=True)
class RunProvenance:
    git_sha: str
    git_dirty: bool
    build_source: BuildSource
    lockfile_sha256: str
    environment_verified: bool
    python_version: str
    db_server_version: str
    image_digest: str | None


def lockfile_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical(name: str) -> str:
    """PEP 503 normalised distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def lock_pins(lock_path: Path) -> dict[str, frozenset[str]]:
    """Every version ``uv.lock`` allows per distribution (markers can allow several)."""
    document = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    pins: dict[str, set[str]] = {}
    for package in cast(list[dict[str, object]], document.get("package", [])):
        name, version = package.get("name"), package.get("version")
        if isinstance(name, str) and isinstance(version, str):
            pins.setdefault(_canonical(name), set()).add(version)
    return {name: frozenset(versions) for name, versions in pins.items()}


def installed_distributions() -> dict[str, str]:
    return {
        _canonical(dist.metadata["Name"]): dist.version
        for dist in importlib.metadata.distributions()
    }


def distribution_mismatches(
    pins: Mapping[str, frozenset[str]], installed: Mapping[str, str]
) -> list[str]:
    """Installed distributions that ``uv.lock`` does not pin at that version."""
    problems: list[str] = []
    for raw_name, version in sorted(installed.items()):
        name = _canonical(raw_name)
        allowed = pins.get(name)
        if allowed is None:
            problems.append(f"{name} {version} is not in uv.lock")
        elif version not in allowed:
            problems.append(f"{name} {version} is not pinned (uv.lock: {sorted(allowed)})")
    return problems


def read_build_info(path: Path = BUILD_INFO_PATH) -> BuildInfo:
    raw = cast(dict[str, object], json.loads(path.read_text(encoding="utf-8")))
    git_sha, dirty, source = raw.get("git_sha"), raw.get("git_dirty"), raw.get("build_source")
    lock, python, built = raw.get("lockfile_sha256"), raw.get("python_version"), raw.get("built_at")
    if git_sha is not None and not (isinstance(git_sha, str) and SHA1_HEX.match(git_sha)):
        raise ProvenanceError(f"{path}: git_sha must be 40 lowercase hex characters or null")
    if not isinstance(dirty, bool):
        raise ProvenanceError(f"{path}: git_dirty must be true or false")
    if source not in ("ci", "local"):
        raise ProvenanceError(f"{path}: build_source must be 'ci' or 'local'")
    if lock is not None and not (isinstance(lock, str) and SHA256_HEX.match(lock)):
        raise ProvenanceError(f"{path}: lockfile_sha256 must be a sha256 hex digest or null")
    if not isinstance(python, str):
        raise ProvenanceError(f"{path}: python_version is required")
    return BuildInfo(
        git_sha=git_sha,
        git_dirty=dirty,
        build_source=source,
        lockfile_sha256=lock,
        python_version=python,
        built_at=built if isinstance(built, str) else None,
    )


def write_build_info(
    path: Path,
    *,
    git_sha: str | None,
    git_dirty: bool,
    build_source: BuildSource,
    lockfile: Path,
    python_version: str | None = None,
    built_at: str | None = None,
) -> BuildInfo:
    """Write BUILD_INFO.json read-only. Called by the Dockerfile during the build."""
    info = BuildInfo(
        git_sha=git_sha or None,
        git_dirty=git_dirty,
        build_source=build_source,
        lockfile_sha256=lockfile_sha256(lockfile),
        python_version=python_version or platform.python_version(),
        built_at=built_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    path.write_text(json.dumps(asdict(info), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    path.chmod(0o444)
    return read_build_info(path)


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(  # noqa: S603 - fixed argument list, no shell
        ["git", "-C", str(repo), *args],  # noqa: S607 - git from PATH
        check=True,
        capture_output=True,
    ).stdout


def local_build_info(repo_dir: Path) -> BuildInfo:
    """Provenance of a run from a working tree, read from git at run start."""
    sha = _git(repo_dir, "rev-parse", "HEAD").decode().strip()
    dirty = bool(_git(repo_dir, "status", "--porcelain", "--untracked-files=normal").strip())
    committed_lock = _git(repo_dir, "show", "HEAD:backend/uv.lock")
    return BuildInfo(
        git_sha=sha,
        git_dirty=dirty,
        build_source="local",
        lockfile_sha256=hashlib.sha256(committed_lock).hexdigest(),
        python_version=platform.python_version(),
        built_at=None,
    )


def verify_runtime(
    build: BuildInfo,
    *,
    lockfile: Path,
    db_server_version: str,
    installed: Mapping[str, str] | None = None,
    python_version: str | None = None,
    image_digest: str | None = None,
) -> RunProvenance:
    """Recompute what can be recomputed; refuse to start if the image is inconsistent."""
    if build.git_sha is None:
        raise ProvenanceError(
            "this build has no git SHA; build the image with deploy/build.sh or in CI"
        )
    running = python_version or platform.python_version()
    if running != build.python_version:
        raise ProvenanceError(
            f"Python {running} is running but the build recorded {build.python_version}"
        )
    actual_lock = lockfile_sha256(lockfile)
    mismatches = distribution_mismatches(
        lock_pins(lockfile), installed if installed is not None else installed_distributions()
    )
    return RunProvenance(
        git_sha=build.git_sha,
        git_dirty=build.git_dirty,
        build_source=build.build_source,
        lockfile_sha256=actual_lock,
        environment_verified=actual_lock == build.lockfile_sha256 and not mismatches,
        python_version=running,
        db_server_version=db_server_version,
        image_digest=image_digest,
    )


def current_build(
    repo_dir: Path, build_info_path: Path = BUILD_INFO_PATH
) -> tuple[BuildInfo, Path]:
    """Container if BUILD_INFO.json exists, otherwise a local working tree."""
    if build_info_path.exists():
        return read_build_info(build_info_path), CONTAINER_LOCKFILE
    return local_build_info(repo_dir), repo_dir / "backend" / "uv.lock"


def component_versions() -> dict[str, str]:
    """Versions of the code components that exist so far (more arrive with 0003)."""
    return {
        "config_loader": CONFIG_LOADER_VERSION,
        "edgartools": importlib.metadata.version("edgartools"),
    }


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m weekly_intel.provenance write-build-info`` (used by the Dockerfile)."""
    parser = argparse.ArgumentParser(prog="python -m weekly_intel.provenance")
    commands = parser.add_subparsers(dest="command", required=True)
    write = commands.add_parser("write-build-info")
    write.add_argument("--out", type=Path, default=BUILD_INFO_PATH)
    write.add_argument("--lockfile", type=Path, default=CONTAINER_LOCKFILE)
    write.add_argument("--git-sha", default="")
    write.add_argument("--git-dirty", choices=["true", "false"], default="true")
    write.add_argument("--build-source", choices=["ci", "local"], default="local")
    args = parser.parse_args(argv)
    git_sha = cast(str, args.git_sha).strip().lower()
    if git_sha and not SHA1_HEX.match(git_sha):
        parser.error("--git-sha must be 40 hex characters")
    info = write_build_info(
        cast(Path, args.out),
        git_sha=git_sha or None,
        git_dirty=cast(str, args.git_dirty) == "true" or not git_sha,
        build_source=cast(BuildSource, args.build_source),
        lockfile=cast(Path, args.lockfile),
    )
    print(json.dumps(asdict(info), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
