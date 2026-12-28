"""The only door to a language model: structured requests, recorded and reused.

Every usable response is a row of ``llm_call`` with the exact request, the model that was
asked for and the one that answered, the prompt version and the token counts. An identical
request is answered from that row, so a repeated stage costs nothing.

``simulated`` marks a test double. It is stored with the call and shown in every briefing
built on it, so invented text can never pass for a model's analysis.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import anthropic
from sqlalchemy import Engine, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import bindparam

logger = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ModelOutputError(RuntimeError):
    """The model did not return a complete answer in the required shape."""


class ModelUnavailableError(RuntimeError):
    """The model could not be asked: no credentials, no connection, or the API refused."""


@dataclass(frozen=True)
class ModelRequest:
    model: str
    system: str
    user: str
    schema: Mapping[str, Any]
    effort: str
    max_tokens: int

    def body(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "system": self.system,
            "messages": [{"role": "user", "content": self.user}],
            "max_tokens": self.max_tokens,
            "output_config": {
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": dict(self.schema)},
            },
        }


@dataclass(frozen=True)
class ModelReply:
    model: str
    stop_reason: str
    text: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class Answer:
    call_id: int
    model: str  # the one that answered, which a fallback can make another than was asked
    value: Any


Transport = Callable[[ModelRequest], ModelReply]


def anthropic_transport(client: anthropic.Anthropic | None = None) -> Transport:
    """Send with the official SDK. Credentials come from the environment, never from here."""

    def send(request: ModelRequest) -> ModelReply:
        try:
            return _send(client or anthropic.Anthropic(), request)
        except anthropic.APIStatusError as exc:
            # The kind of error and its status, never the body: it can repeat the request.
            raise ModelUnavailableError(
                f"the Anthropic API answered {exc.status_code} ({type(exc).__name__})"
            ) from exc
        except anthropic.AnthropicError as exc:
            raise ModelUnavailableError(
                f"the Anthropic API could not be used ({type(exc).__name__})"
            ) from exc
        except TypeError as exc:
            if "authentication method" not in str(exc):
                raise
            raise ModelUnavailableError(
                "no Anthropic credentials were found: sign in with ant auth login, or set "
                "ANTHROPIC_API_KEY"
            ) from exc

    return send


def has_credentials() -> bool:
    """Whether the SDK finds a key, a token or a sign-in. Nothing is sent and nothing is shown."""
    try:
        sdk = anthropic.Anthropic()
    except anthropic.AnthropicError:
        return False
    return any(found is not None for found in (sdk.api_key, sdk.auth_token, sdk.credentials))


def _send(sdk: anthropic.Anthropic, request: ModelRequest) -> ModelReply:
    body = request.body()
    with sdk.beta.messages.stream(
        model=body["model"],
        system=body["system"],
        messages=body["messages"],
        max_tokens=body["max_tokens"],
        output_config=body["output_config"],
        # A declined request is answered by the model Anthropic names for its category;
        # the model that answered is recorded either way.
        betas=[FALLBACK_BETA],
        fallbacks="default",
    ) as stream:
        message = stream.get_final_message()
    texts = [block.text for block in message.content if block.type == "text"]
    usage = message.usage
    return ModelReply(
        model=str(message.model),
        stop_reason=str(message.stop_reason),
        text=texts[-1] if texts else "",
        input_tokens=usage.input_tokens
        + (usage.cache_creation_input_tokens or 0)
        + (usage.cache_read_input_tokens or 0),
        output_tokens=usage.output_tokens,
    )


@dataclass(frozen=True)
class ModelGateway:
    engine: Engine
    transport: Transport
    simulated: bool = False

    def _reply(self, request: ModelRequest, purpose: str) -> ModelReply:
        reply = self.transport(request)
        logger.info(
            "%s: %s answered (%s), %d tokens in, %d out",
            purpose,
            reply.model,
            reply.stop_reason,
            reply.input_tokens,
            reply.output_tokens,
        )
        return reply

    def ask(
        self, request: ModelRequest, *, purpose: str, prompt_version: str, run_id: int
    ) -> Answer:
        """The parsed JSON answer, new or from an identical earlier request."""
        body = request.body()
        key = hashlib.sha256(
            json.dumps([prompt_version, self.simulated, body], sort_keys=True).encode()
        ).hexdigest()
        with self.engine.connect() as connection:
            known = connection.execute(
                text("SELECT id, model_returned, response FROM llm_call WHERE cache_key = :k"),
                {"k": key},
            ).one_or_none()
        if known is not None:
            return Answer(int(known[0]), known[1], known[2])
        reply = self._reply(request, purpose)
        if reply.stop_reason == "schema_enforcement_failed":
            reply = self._reply(request, purpose)  # the same request can succeed the second time
        if reply.stop_reason != "end_turn":  # refused, cut short, or the schema never matched
            raise ModelOutputError(f"{purpose}: no usable answer ({reply.stop_reason})")
        try:
            answer = json.loads(reply.text)
        except json.JSONDecodeError as exc:
            raise ModelOutputError(f"{purpose}: the answer is not JSON") from exc
        with self.engine.begin() as connection:
            call_id = connection.execute(
                text(
                    "INSERT INTO llm_call (run_id, cache_key, purpose, prompt_version, "
                    "model_requested, model_returned, request, response, stop_reason, "
                    "input_tokens, output_tokens, simulated) VALUES (:run, :key, :purpose, "
                    ":prompt, :asked, :model, :request, :response, :stop, :input, :output, "
                    ":simulated) RETURNING id"
                ).bindparams(bindparam("request", type_=JSONB), bindparam("response", type_=JSONB)),
                {
                    "run": run_id,
                    "key": key,
                    "purpose": purpose,
                    "prompt": prompt_version,
                    "asked": request.model,
                    "model": reply.model,
                    "request": body,
                    "response": answer,
                    "stop": reply.stop_reason,
                    "input": reply.input_tokens,
                    "output": reply.output_tokens,
                    "simulated": self.simulated,
                },
            ).scalar_one()
        return Answer(int(call_id), reply.model, answer)
