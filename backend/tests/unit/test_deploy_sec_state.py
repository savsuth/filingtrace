"""The containers' SEC ledger: mounted from the host, never made inside a container."""

from __future__ import annotations

import re
from typing import Any, cast

import yaml

from tests.conftest import REPO_DIR

DOCKERFILE = (REPO_DIR / "backend" / "Dockerfile").read_text()


def compose(name: str) -> dict[str, Any]:
    return cast("dict[str, Any]", yaml.safe_load((REPO_DIR / "deploy" / name).read_text()))


def test_the_image_points_at_data_sec_but_never_creates_it() -> None:
    assert re.search(r"^\s+WI_SEC_STATE_DIR=/data/sec\s*$", DOCKERFILE, re.MULTILINE)
    for line in DOCKERFILE.splitlines():
        if "mkdir" in line or "chown" in line:
            assert "/data/sec" not in line
            assert "/data/spike-a" not in line  # nor a root of real runs on its own layer
    assert "VOLUME" not in DOCKERFILE  # an anonymous volume would be a ledger of its own


def test_the_base_stack_mounts_no_ledger_of_its_own() -> None:
    services = compose("compose.yaml")["services"]
    assert services["pipeline"]["environment"]["WI_SEC_STATE_DIR"] == "/data/sec"
    for name, service in services.items():
        volumes = cast("list[dict[str, str] | str]", service.get("volumes", []))
        for volume in volumes:
            target = volume["target"] if isinstance(volume, dict) else volume.split(":")[1]
            assert not target.startswith(("/data/sec", "/data/spike-a")), name


def test_the_override_mounts_the_hosts_directory_and_never_creates_it() -> None:
    pipeline = compose("compose.sec.yaml")["services"]["pipeline"]
    assert pipeline["environment"]["WI_SEC_STATE_DIR"] == "/data/sec"
    assert pipeline["environment"]["WI_SPIKE_A_ROOT"] == "/data/spike-a"
    mounts = {mount["target"]: mount for mount in pipeline["volumes"]}
    assert set(mounts) == {"/data/sec", "/data/spike-a"}
    variables = {"/data/sec": "WI_SEC_STATE_HOST_DIR", "/data/spike-a": "WI_SPIKE_A_HOST_ROOT"}
    for target, variable in variables.items():
        mount = mounts[target]
        assert mount["type"] == "bind"
        assert mount["bind"]["create_host_path"] is False
        assert not mount.get("read_only", False)
        assert re.fullmatch(rf"\$\{{{variable}:\?[^}}]+\}}", mount["source"])
    assert pipeline["user"] == "${WI_SEC_USER:-app}"  # uid 10001 unless the host needs other
    assert list(compose("compose.sec.yaml")["services"]) == ["pipeline"]
