"""CI provenance (ADR 0001 revision 8, section 3.1).

GitHub Actions is not available locally, so these tests check the workflow file itself
and execute its build-source step with bash for each kind of event. They do not show that
GitHub ran the workflow, and nothing here is a signed attestation.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from tests.conftest import REPO_DIR

WORKFLOW = REPO_DIR / ".github" / "workflows" / "ci.yml"


def images_steps() -> list[dict[str, Any]]:
    document = cast(dict[str, Any], yaml.safe_load(WORKFLOW.read_text(encoding="utf-8")))
    return cast(list[dict[str, Any]], document["jobs"]["images"]["steps"])


def index_of(predicate_text: str) -> int:
    for index, step in enumerate(images_steps()):
        if predicate_text in str(step.get("run", "")) or predicate_text in str(
            step.get("name", "")
        ):
            return index
    raise AssertionError(f"no images step mentions {predicate_text!r}")


def source_step() -> dict[str, Any]:
    matches = [step for step in images_steps() if step.get("id") == "source"]
    assert len(matches) == 1, "exactly one step must choose the build source"
    return matches[0]


def test_dirty_checkout_is_refused_before_any_image_is_built() -> None:
    dirty = index_of("git status --porcelain")
    assert dirty < index_of("docker build -f backend/Dockerfile")
    assert dirty < index_of("docker build -t weekly-intel-frontend")


def test_build_source_is_never_hard_coded() -> None:
    commands = [str(step.get("run", "")) for step in images_steps()]
    assert not any("BUILD_SOURCE=ci" in command for command in commands)
    build = images_steps()[index_of("docker build -f backend/Dockerfile")]
    assert "BUILD_SOURCE=${{ steps.source.outputs.build_source }}" in str(build["run"])
    verify = images_steps()[index_of("deploy/verify-image.sh")]
    assert "${{ steps.source.outputs.build_source }}" in str(verify["run"])


def test_source_step_reads_event_and_ref_from_the_github_context() -> None:
    env = cast(dict[str, str], source_step()["env"])
    assert env == {"EVENT_NAME": "${{ github.event_name }}", "REF": "${{ github.ref }}"}


@pytest.mark.parametrize(
    ("event", "ref", "expected"),
    [
        ("push", "refs/heads/main", "ci"),
        ("push", "refs/heads/feature", "local"),
        ("pull_request", "refs/pull/7/merge", "local"),
        ("pull_request", "refs/heads/main", "local"),
        ("workflow_dispatch", "refs/heads/main", "local"),
    ],
)
def test_only_pushes_to_main_get_build_source_ci(
    tmp_path: Path, event: str, ref: str, expected: str
) -> None:
    output = tmp_path / "github_output"
    output.write_text("", encoding="utf-8")
    subprocess.run(  # noqa: S603 - the repository's own step script
        ["bash", "-euo", "pipefail", "-c", str(source_step()["run"])],  # noqa: S607
        check=True,
        env={**os.environ, "EVENT_NAME": event, "REF": ref, "GITHUB_OUTPUT": str(output)},
    )
    assert output.read_text(encoding="utf-8").strip() == f"build_source={expected}"
