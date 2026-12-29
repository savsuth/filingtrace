"""The public server: only the proxy is reachable, and the site opens only when told to."""

from __future__ import annotations

from typing import Any, cast

import yaml

from tests.conftest import REPO_DIR

DEPLOY = REPO_DIR / "deploy"


def services(name: str) -> dict[str, Any]:
    return cast("dict[str, Any]", yaml.safe_load((DEPLOY / name).read_text()))["services"]


def test_only_the_proxy_is_reachable_from_outside() -> None:
    for name in ("compose.yaml", "compose.server.yaml"):
        assert [key for key, service in services(name).items() if "ports" in service] == ["proxy"]


def test_the_server_is_given_no_sec_contact_and_no_api_key() -> None:
    sent = (DEPLOY / "send.sh").read_text() + (DEPLOY / "compose.server.yaml").read_text()
    assert "WI_SEC_USER_AGENT" not in sent
    assert "ANTHROPIC_API_KEY" not in sent
    assert "pipeline" not in services("compose.server.yaml")


def test_the_site_starts_behind_a_password() -> None:
    assert "echo WI_SITE_ACCESS=private;" in (DEPLOY / "send.sh").read_text()
    proxy = services("compose.server.yaml")["proxy"]["environment"]
    assert proxy["WI_SITE_ACCESS"].startswith("${WI_SITE_ACCESS:?")  # unset stops the stack
