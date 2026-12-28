"""The real SDK against a server in memory: what is sent, and what a failure becomes.

No request leaves the machine, and no answer here was written by a model.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from weekly_intel.llm.gateway import (
    FALLBACK_BETA,
    ModelUnavailableError,
    anthropic_transport,
    has_credentials,
)
from weekly_intel.reason.synthesis import BRIEFING, REPORT

ASKED = BRIEFING.request("What moved?")


def events(text: str, stop: str) -> str:
    message: dict[str, Any] = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-6",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 7, "output_tokens": 1},
    }
    found: list[dict[str, Any]] = [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": {"output_tokens": 9},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in found)


def client(
    answer: Callable[[httpx2.Request], httpx2.Response], key: str | None = "test"
) -> anthropic.Anthropic:
    return anthropic.Anthropic(
        api_key=key,
        max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(answer)),
    )


def test_a_request_asks_the_configured_model_for_checked_json() -> None:
    sent: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=events('{"claims": []}', "end_turn"),
        )

    reply = anthropic_transport(client(answer))(ASKED)

    body = json.loads(sent[0].content)
    assert (reply.model, reply.stop_reason) == ("claude-opus-5-6", "end_turn")
    assert json.loads(reply.text) == {"claims": []}
    assert (reply.input_tokens, reply.output_tokens) == (7, 9)
    assert body["model"] == "claude-opus-5-6"
    assert body["stream"]
    assert body["fallbacks"] == "default"
    assert sent[0].headers["anthropic-beta"] == FALLBACK_BETA
    schema = body["output_config"]["format"]["schema"]
    assert schema["properties"]["claims"]["items"]["properties"]["section"]["enum"] == list(
        BRIEFING.sections
    )
    assert body["output_config"]["effort"] == "high"


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, "BadRequestError"),
        (401, "AuthenticationError"),
        (429, "RateLimitError"),
        (529, "OverloadedError"),
    ],
)
def test_an_error_of_the_api_is_named_without_its_body(status: int, kind: str) -> None:
    def answer(_: httpx2.Request) -> httpx2.Response:
        error = {"type": "error", "error": {"type": "x", "message": "SECRET"}}
        return httpx2.Response(status, json=error)

    with pytest.raises(ModelUnavailableError, match=str(status)) as caught:
        anthropic_transport(client(answer))(ASKED)
    assert kind in str(caught.value)
    assert "SECRET" not in str(caught.value)


def test_a_lost_connection_is_no_crash() -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    with pytest.raises(ModelUnavailableError, match="could not be used"):
        anthropic_transport(client(answer))(ASKED)


def test_without_credentials_nothing_is_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    sent: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(500)

    assert not has_credentials()
    with pytest.raises(ModelUnavailableError, match="no Anthropic credentials"):
        anthropic_transport(client(answer, key=None))(ASKED)
    assert not sent
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    assert has_credentials()


def test_both_readers_are_told_the_rules_the_validator_applies() -> None:
    for reader in (BRIEFING, REPORT):
        assert "Cite evidence" in reader.system
        assert "Give no investment advice" in reader.system
