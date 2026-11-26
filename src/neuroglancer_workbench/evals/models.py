"""Models an eval can drive: Claude through the Anthropic API, or a case's scripted ideal run."""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .cases import Case

ALIASES = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
    "fable": "claude-fable-5-2",
}
# USD per million tokens: input, output, cache read (platform.claude.com pricing, 2026-11-25).
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-fable-5-2": (8.0, 40.0, 0.20),
}
KEY_ENV = "ANTHROPIC_API_KEY"


class FatalModelError(Exception):
    """The model can't be used at all (bad key, no credit): stop the whole eval."""


@dataclass
class Reply:
    """One model response.

    Attributes
    ----------
    content : list[dict]
        Anthropic-style content blocks (``text``, ``thinking``, ``tool_use``).
    input_tokens : int
        Prompt tokens billed at the input price.
    output_tokens : int
        Generated tokens.
    cache_read_tokens : int
        Prompt tokens read from the cache.
    seconds : float
        Wall time of the call.
    """

    content: list[dict[str, Any]]
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    seconds: float = 0.0


class Model(Protocol):
    """Anything that answers a conversation, possibly by calling tools."""

    name: str

    async def reply(
        self, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]
    ) -> Reply:
        """Produce the next assistant message.

        Parameters
        ----------
        system : str
            System prompt.
        tools : list[dict]
            Tool definitions (``name``, ``description``, ``input_schema``).
        messages : list[dict]
            Conversation so far.
        """


def cost_usd(
    model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int
) -> float | None:
    """Price a run.

    Parameters
    ----------
    model : str
        Model id.
    input_tokens : int
        Input tokens.
    output_tokens : int
        Output tokens.
    cache_read_tokens : int
        Cache-read tokens.

    Returns
    -------
    float or None
        USD, or None for models without a known price.
    """
    if model not in PRICES:
        return None
    pin, pout, pcache = PRICES[model]
    return (input_tokens * pin + output_tokens * pout + cache_read_tokens * pcache) / 1e6


def load_env_key(env_file: Path | None, key_env: str) -> None:
    """Put an API key into ``ANTHROPIC_API_KEY`` from the environment or a ``.env`` file.

    Parameters
    ----------
    env_file : Path or None
        ``.env`` file to read when the variable isn't set.
    key_env : str
        Name of the variable holding the key (in the environment or the file).
    """
    if os.environ.get(key_env):
        os.environ[KEY_ENV] = os.environ[key_env]
        return
    if env_file is None or not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() == key_env:
            os.environ[KEY_ENV] = value.strip().strip("'\"")


class AnthropicModel:
    """Claude through the Anthropic Messages API.

    Parameters
    ----------
    model : str
        Model id or alias (``haiku``, ``sonnet``, ``opus``, ``fable``).
    client : Any or None
        An ``anthropic.AsyncAnthropic`` client; created from ``ANTHROPIC_API_KEY`` when None.
    max_tokens : int
        Output limit per call.
    """

    def __init__(self, model: str, client: Any = None, max_tokens: int = 4096) -> None:  # noqa: ANN401
        """Resolve the model and create the client."""
        self.name = ALIASES.get(model, model)
        if client is None:
            from anthropic import AsyncAnthropic  # noqa: PLC0415 - optional dependency

            client = AsyncAnthropic()
        self._client = client
        self.max_tokens = max_tokens

    async def reply(
        self, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]
    ) -> Reply:
        """Call the API once.

        Parameters
        ----------
        system : str
            System prompt.
        tools : list[dict]
            Tool definitions.
        messages : list[dict]
            Conversation.

        Returns
        -------
        Reply
            Content blocks (passed back unchanged, thinking signatures included) and usage.

        Raises
        ------
        FatalModelError
            If the key is rejected or the account has no credit.
        anthropic.BadRequestError
            For other invalid requests.
        """
        import anthropic  # noqa: PLC0415 - optional dependency

        start = time.perf_counter()
        try:
            response = await self._client.messages.create(
                model=self.name,
                max_tokens=self.max_tokens,
                system=system,
                tools=tools,
                messages=messages,
            )
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as err:
            raise FatalModelError(f"{self.name}: {err}") from err
        except anthropic.BadRequestError as err:
            if "credit balance" in str(err):
                raise FatalModelError(f"{self.name}: out of API credit") from err
            raise
        usage = response.usage
        return Reply(
            [b.model_dump(mode="json", exclude_none=True) for b in response.content],
            input_tokens=usage.input_tokens + (usage.cache_creation_input_tokens or 0),
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_input_tokens or 0,
            seconds=time.perf_counter() - start,
        )


class ScriptedModel:
    """Replays a case's scripted ideal run (for CI and for checking the cases themselves).

    Parameters
    ----------
    case : Case
        The case whose script to replay.
    """

    name = "scripted"

    def __init__(self, case: Case) -> None:
        """Keep the case."""
        self.case = case

    async def reply(
        self,
        system: str,
        tools: list[dict[str, Any]],
        messages: list[dict[str, Any]],  # noqa: ARG002
    ) -> Reply:
        """Return the next scripted step, found from the conversation's shape.

        Parameters
        ----------
        system : str
            Unused.
        tools : list[dict]
            Unused.
        messages : list[dict]
            Conversation; user messages with plain-text content start a turn.

        Returns
        -------
        Reply
            A ``tool_use`` block or the turn's final answer.
        """
        starts = [
            i
            for i, m in enumerate(messages)
            if m["role"] == "user" and isinstance(m["content"], str)
        ]
        turn = self.case.turns[len(starts) - 1]
        step_index = sum(1 for m in messages[starts[-1] :] if m["role"] == "assistant")
        step = turn.script[min(step_index, len(turn.script) - 1)]
        if step.answer is not None:
            return Reply([{"type": "text", "text": step.answer}])
        block = {
            "type": "tool_use",
            "id": f"toolu_{uuid.uuid4().hex[:12]}",
            "name": step.tool,
            "input": step.args,
        }
        return Reply([block])
