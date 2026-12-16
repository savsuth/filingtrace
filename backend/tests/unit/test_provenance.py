"""T-BUILD and T-REPRO unit tests (ADR 0001 revision 6, section 3)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import stat
import subprocess
from pathlib import Path

import pytest

from tests.conftest import BACKEND_DIR, REPO_DIR
from weekly_intel import provenance, universe
from weekly_intel.provenance import (
    BuildInfo,
    ProvenanceError,
    component_versions,
    distribution_mismatches,
    local_build_info,
    lock_pins,
    lockfile_sha256,
    read_build_info,
    verify_runtime,
    write_build_info,
)

SHA = "0123456789abcdef0123456789abcdef01234567"

MINI_LOCK = """\
version = 1
requires-python = ">=3.12"

[[package]]
name = "SQLAlchemy"
version = "2.1.0"

[[package]]
name = "numpy"
version = "2.2.0"

[[package]]
name = "numpy"
version = "2.3.1"

[[package]]
name = "weekly-intel"
version = "0.1.0"
source = { editable = "." }
"""


@pytest.fixture
def lock(tmp_path: Path) -> Path:
    path = tmp_path / "uv.lock"
    path.write_text(MINI_LOCK, encoding="utf-8")
    return path


def build(lock: Path, **overrides: object) -> BuildInfo:
    base = BuildInfo(
        git_sha=SHA,
        git_dirty=False,
        build_source="ci",
        lockfile_sha256=lockfile_sha256(lock),
        python_version="3.14.0",
        built_at="2026-12-15T00:00:00Z",
    )
    return dataclasses.replace(base, **overrides)


INSTALLED = {"sqlalchemy": "2.1.0", "numpy": "2.3.1", "weekly-intel": "0.1.0"}


def test_build_info_round_trip_is_read_only(tmp_path: Path, lock: Path) -> None:
    path = tmp_path / "BUILD_INFO.json"
    write_build_info(
        path,
        git_sha=SHA,
        git_dirty=False,
        build_source="ci",
        lockfile=lock,
        python_version="3.14.0",
        built_at="2026-12-15T00:00:00Z",
    )
    assert read_build_info(path) == build(lock)
    assert stat.S_IMODE(path.stat().st_mode) == 0o444


def test_environment_variables_are_never_read_as_provenance(
    tmp_path: Path, lock: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "BUILD_INFO.json"
    write_build_info(path, git_sha=SHA, git_dirty=False, build_source="ci", lockfile=lock)
    for name, value in {
        "WI_GIT_SHA": "f" * 40,
        "WI_GIT_DIRTY": "true",
        "WI_BUILD_SOURCE": "local",
        "GIT_SHA": "e" * 40,
    }.items():
        monkeypatch.setenv(name, value)
    info = read_build_info(path)
    assert (info.git_sha, info.git_dirty, info.build_source) == (SHA, False, "ci")


@pytest.mark.parametrize(
    "content",
    [
        {"git_sha": "short", "git_dirty": False, "build_source": "ci"},
        {"git_sha": SHA, "git_dirty": "no", "build_source": "ci"},
        {"git_sha": SHA, "git_dirty": False, "build_source": "laptop"},
    ],
)
def test_malformed_build_info_is_refused(tmp_path: Path, content: dict[str, object]) -> None:
    path = tmp_path / "BUILD_INFO.json"
    path.write_text(
        json.dumps({**content, "lockfile_sha256": "a" * 64, "python_version": "3.14.0"}),
        encoding="utf-8",
    )
    with pytest.raises(ProvenanceError):
        read_build_info(path)


def test_verified_when_lockfile_and_packages_match(lock: Path) -> None:
    result = verify_runtime(
        build(lock),
        lockfile=lock,
        db_server_version="180007",
        installed=INSTALLED,
        python_version="3.14.0",
    )
    assert result.environment_verified
    assert result.git_sha == SHA
    assert result.db_server_version == "180007"


def test_changed_lockfile_is_not_verified(lock: Path) -> None:
    info = build(lock, lockfile_sha256="0" * 64)
    result = verify_runtime(
        info,
        lockfile=lock,
        db_server_version="180007",
        installed=INSTALLED,
        python_version="3.14.0",
    )
    assert not result.environment_verified


@pytest.mark.parametrize(
    "installed",
    [
        {**INSTALLED, "numpy": "2.4.0"},  # version not pinned
        {**INSTALLED, "requests": "2.32.0"},  # not in the lockfile at all
    ],
)
def test_package_not_matching_its_pin_is_not_verified(
    lock: Path, installed: dict[str, str]
) -> None:
    result = verify_runtime(
        build(lock),
        lockfile=lock,
        db_server_version="180007",
        installed=installed,
        python_version="3.14.0",
    )
    assert not result.environment_verified


def test_python_version_mismatch_refuses_to_start(lock: Path) -> None:
    with pytest.raises(ProvenanceError, match="Python"):
        verify_runtime(
            build(lock, python_version="3.14.0"),
            lockfile=lock,
            db_server_version="180007",
            installed=INSTALLED,
            python_version="3.12.9",
        )


def test_image_without_a_git_sha_refuses_to_start(lock: Path) -> None:
    with pytest.raises(ProvenanceError, match="git SHA"):
        verify_runtime(
            build(lock, git_sha=None),
            lockfile=lock,
            db_server_version="180007",
            installed=INSTALLED,
            python_version="3.14.0",
        )


def test_lock_pins_normalise_names_and_keep_every_version(lock: Path) -> None:
    pins = lock_pins(lock)
    assert pins["sqlalchemy"] == frozenset({"2.1.0"})
    assert pins["numpy"] == frozenset({"2.2.0", "2.3.1"})
    assert distribution_mismatches(pins, {"SQLAlchemy": "2.1.0", "Weekly_Intel": "0.1.0"}) == []


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "backend").mkdir(parents=True)
    (root / "backend" / "uv.lock").write_text(MINI_LOCK, encoding="utf-8")
    (root / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x")
    return root


def test_local_clean_checkout(repo: Path) -> None:
    info = local_build_info(repo)
    assert info.git_sha == git(repo, "rev-parse", "HEAD").strip()
    assert not info.git_dirty
    assert info.build_source == "local"
    assert info.lockfile_sha256 == lockfile_sha256(repo / "backend" / "uv.lock")


def test_untracked_file_makes_the_checkout_dirty_but_ignored_files_do_not(repo: Path) -> None:
    (repo / "ignored.txt").write_text("x", encoding="utf-8")
    assert not local_build_info(repo).git_dirty
    (repo / "new.py").write_text("x", encoding="utf-8")
    assert local_build_info(repo).git_dirty


def test_local_lockfile_is_compared_with_the_committed_copy(repo: Path) -> None:
    lockfile = repo / "backend" / "uv.lock"
    lockfile.write_text(MINI_LOCK + "\n# edited\n", encoding="utf-8")
    info = local_build_info(repo)
    assert info.git_dirty
    result = verify_runtime(
        info,
        lockfile=lockfile,
        db_server_version="180007",
        installed=INSTALLED,
        python_version=info.python_version,
    )
    assert not result.environment_verified


def test_component_versions_cover_the_0002_components() -> None:
    versions = component_versions()
    assert versions["config_loader"] == universe.CONFIG_LOADER_VERSION
    assert versions["edgartools"]


# T-REPRO version pinning: a change to the covered code without a version bump fails here.
# Bump the version constant and update the pinned hash together.
PINNED = {
    universe.CONFIG_LOADER_VERSION: (
        BACKEND_DIR / "src" / "weekly_intel" / "universe.py",
        "0a2926449a26ceec2051e79d9eaabec169bf5e9e6635a5dd63377e12462e29a8",
    ),
}


@pytest.mark.parametrize("version", sorted(PINNED))
def test_versions_are_pinned_to_the_code_they_cover(version: str) -> None:
    path, expected = PINNED[version]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == expected, (
        f"{path.name} changed: bump {version} and update its pinned hash"
    )


def test_committed_lockfile_matches_the_working_copy() -> None:
    """In a clean checkout the runtime lockfile equals the one at HEAD (T-REPRO)."""
    committed = subprocess.run(  # noqa: S603
        ["git", "-C", str(REPO_DIR), "show", "HEAD:backend/uv.lock"],  # noqa: S607
        check=True,
        capture_output=True,
    ).stdout
    assert hashlib.sha256(committed).hexdigest() == lockfile_sha256(BACKEND_DIR / "uv.lock")


def test_container_paths_follow_the_image_layout() -> None:
    assert Path("/app/BUILD_INFO.json") == provenance.BUILD_INFO_PATH
    assert Path("/app/backend/uv.lock") == provenance.CONTAINER_LOCKFILE
