"""The in-app chat agent: Claude driving the workbench's MCP tools, streamed to the page.

One :class:`ChatAgent` per app holds the conversation, a persistent in-process MCP client
(the same server coding agents use) and an asyncio loop in a background thread. A turn
streams events to a callback as they happen: text deltas, tool calls and results, and the
token usage and cost of every model call. The system prompt and tool definitions are
prompt-cached, and the conversation's tail is a moving cache breakpoint, so each step only
pays full price for what is new.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from neuroglancer_workbench.evals.models import ALIASES, PRICES
from neuroglancer_workbench.server import build_server, instructions
from neuroglancer_workbench.workbench import Workbench, WorkbenchError

Emit = Callable[[dict[str, Any]], None]
ClientFactory = Callable[[str], Any]
KEY_ENV = "ANTHROPIC_API_KEY"
MODELS = ["haiku", "sonnet", "opus"]
DEFAULT_MODEL = "haiku"
DEFAULT_BUDGET_USD = 1.0
MAX_STEPS = 12
MAX_TOKENS = 2048
TOOL_TEXT_LIMIT = 8000  # characters of one tool result kept in the conversation
PREVIEW = 400  # characters of a tool result shown in the page
HISTORY_CHARS = 300_000  # past this, the oldest turns are dropped
CACHE = {"type": "ephemeral"}
STOPPED = "(stopped by the user)"
CHAT_CONTEXT = """
You are the assistant inside the Neuroglancer workbench app. The user sees the live viewer
next to this chat (and an atlas of datasets in another tab), so never send viewer_url; just
change the view. Each user message ends with <app_context>: what the viewer shows now and
what is selected in the atlas. Use it instead of calling get_view when it is enough.

Act, then answer briefly (one to three sentences, markdown allowed). Prefer one well-chosen
tool call over several. For display changes use set_layer / set_view / add_annotations; use
describe_layer before editing a shader. For questions about which data exist use
find_datasets (views) or find_assets (DocDB). Give exact names, counts and units.
"""


def read_key(env_file: Path | None = None, key_env: str = KEY_ENV) -> tuple[str | None, str]:
    """Find an Anthropic API key in the environment or a ``.env`` file.

    Parameters
    ----------
    env_file : Path or None
        ``.env`` file to read when the variable isn't set.
    key_env : str
        Variable holding the key.

    Returns
    -------
    tuple[str or None, str]
        The key (or None) and where it came from.
    """
    if os.environ.get(key_env):
        return os.environ[key_env], f"environment ({key_env})"
    if env_file is not None and Path(env_file).is_file():
        for line in Path(env_file).read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == key_env:
                return value.strip().strip("'\""), f"{Path(env_file).name} ({key_env})"
    return None, "not set"


def price(model: str, usage: dict[str, Any]) -> float:
    """Price one model call.

    Parameters
    ----------
    model : str
        Model id.
    usage : dict
        ``input``, ``output``, ``cache_read`` and ``cache_write`` tokens.

    Returns
    -------
    float
        USD (cache writes at 1.25x input); 0 for unknown models.
    """
    if model not in PRICES:
        return 0.0
    pin, pout, pcache = PRICES[model]
    total = (
        usage["input"] * pin
        + usage["cache_write"] * pin * 1.25
        + usage["cache_read"] * pcache
        + usage["output"] * pout
    )
    return total / 1e6


SUMMED = (
    "model_calls", "tool_calls", "tool_errors", "input", "output", "cache_read", "cache_write",
    "cost_usd", "model_seconds", "tool_seconds", "seconds",
)  # fmt: skip


@dataclass
class Usage:
    """Token and time totals for a turn or a session."""

    model_calls: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    cost_usd: float = 0.0
    model_seconds: float = 0.0
    tool_seconds: float = 0.0
    first_token_seconds: float | None = None
    seconds: float = 0.0

    def add_call(self, usage: dict[str, Any]) -> None:
        """Count one model call.

        Parameters
        ----------
        usage : dict
            Tokens, cost and seconds of the call.
        """
        self.model_calls += 1
        for key in ("input", "output", "cache_read", "cache_write"):
            setattr(self, key, getattr(self, key) + usage[key])
        self.cost_usd += usage["cost_usd"]
        self.model_seconds += usage["seconds"]

    def merge(self, other: Usage) -> None:
        """Add another total to this one (first-token time stays per turn).

        Parameters
        ----------
        other : Usage
            Totals to add.
        """
        for key in SUMMED:
            setattr(self, key, getattr(self, key) + getattr(other, key))

    def public(self) -> dict[str, Any]:
        """Return the totals for the page, rounded.

        Returns
        -------
        dict
            Fields of the dataclass.
        """
        out = asdict(self)
        for key, value in out.items():
            if isinstance(value, float):
                out[key] = round(value, 6 if key == "cost_usd" else 3)
        return out


@dataclass
class Settings:
    """What the user can change in the page."""

    model: str = DEFAULT_MODEL
    budget_usd: float = DEFAULT_BUDGET_USD
    api_key: str | None = field(default=None, repr=False)
    key_source: str = "not set"

    def public(self) -> dict[str, Any]:
        """Return the settings without the key.

        Returns
        -------
        dict
            Model, model choices with prices, budget and whether (and where) a key is set.
        """
        models = []
        for alias in MODELS:
            model_id = ALIASES[alias]
            pin, pout, _ = PRICES[model_id]
            models.append({"alias": alias, "id": model_id, "input": pin, "output": pout})
        return {
            "model": self.model,
            "models": models,
            "budget_usd": self.budget_usd,
            "key_set": bool(self.api_key),
            "key_source": self.key_source,
        }


def _tool_blocks(result: Any) -> tuple[list[dict[str, Any]], str, bool]:  # noqa: ANN401
    """Turn an MCP tool result into Anthropic ``tool_result`` content.

    Parameters
    ----------
    result : Any
        ``CallToolResult``.

    Returns
    -------
    tuple[list[dict], str, bool]
        Content blocks, the text (for the page) and whether it holds an image.
    """
    blocks, texts, image = [], [], False
    for item in result.content:
        if item.type == "image":
            source = {"type": "base64", "media_type": item.mime_type, "data": item.data}
            blocks.append({"type": "image", "source": source})
            image = True
        else:
            texts.append(item.text)
            blocks.append({"type": "text", "text": item.text[:TOOL_TEXT_LIMIT]})
    return blocks, "\n".join(texts), image


def _with_tail_cache(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copy the conversation with a cache breakpoint on its last block.

    Parameters
    ----------
    messages : list[dict]
        Conversation (not empty).

    Returns
    -------
    list[dict]
        Shallow copy; only the last message is rebuilt.
    """
    last = dict(messages[-1])
    content = last["content"]
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    last["content"] = [*content[:-1], {**content[-1], "cache_control": CACHE}]
    return [*messages[:-1], last]


class ChatAgent:
    """A chat over one workbench session.

    Parameters
    ----------
    workbench : Workbench
        The session the tools act on.
    client_factory : ClientFactory or None
        Makes an ``AsyncAnthropic``-like client from an API key (for tests).
    env_file : Path or None
        ``.env`` file to read the key from when the environment has none.
    key_env : str
        Variable holding the key.
    """

    def __init__(
        self,
        workbench: Workbench,
        client_factory: ClientFactory | None = None,
        env_file: Path | None = None,
        key_env: str = KEY_ENV,
    ) -> None:
        """Set up settings; the loop and MCP client start on first use."""
        self.workbench = workbench
        self.settings = Settings()
        self.settings.api_key, self.settings.key_source = read_key(env_file, key_env)
        self._client_factory = client_factory or _anthropic_client
        self._client: Any = None
        self._client_key: str | None = None
        self.messages: list[dict[str, Any]] = []
        self.transcript: list[dict[str, Any]] = []
        self.totals = Usage()
        self.turns: list[dict[str, Any]] = []
        self.busy = False
        self._cancel = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._host: asyncio.Task | None = None
        self._ready: asyncio.Future | None = None
        self._closing: asyncio.Event | None = None
        self._mcp: Any = None
        self._tools: list[dict[str, Any]] = []
        self._system: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    # --- settings ------------------------------------------------------------------------

    def configure(
        self,
        model: str | None = None,
        budget_usd: float | None = None,
        api_key: str | None = None,
        clear_key: bool = False,
    ) -> dict[str, Any]:
        """Change settings.

        Parameters
        ----------
        model : str or None
            Alias from ``MODELS``.
        budget_usd : float or None
            Session spending limit.
        api_key : str or None
            New Anthropic key (kept in memory only).
        clear_key : bool
            Forget the key.

        Returns
        -------
        dict
            Public settings.

        Raises
        ------
        ValueError
            For an unknown model or a negative budget.
        """
        if model is not None:
            if model not in MODELS:
                raise ValueError(f"unknown model '{model}'; choose from {MODELS}")
            self.settings.model = model
        if budget_usd is not None:
            if budget_usd < 0:
                raise ValueError("budget must be zero or more")
            self.settings.budget_usd = float(budget_usd)
        if clear_key:
            self.settings.api_key, self.settings.key_source = None, "not set"
        if api_key:
            self.settings.api_key, self.settings.key_source = api_key.strip(), "entered in the app"
        return self.settings.public()

    def state(self) -> dict[str, Any]:
        """Describe the chat for the page (e.g. after a reload).

        Returns
        -------
        dict
            Transcript, per-turn stats, session totals, settings and whether a turn runs.
        """
        return {
            "transcript": self.transcript,
            "turns": self.turns,
            "totals": self.totals.public(),
            "settings": self.settings.public(),
            "busy": self.busy,
        }

    def reset(self) -> None:
        """Start a new conversation (session totals are kept)."""
        self.messages.clear()
        self.transcript.clear()
        self.turns.clear()

    def stop(self) -> None:
        """Ask the running turn to stop at the next event."""
        self._cancel.set()

    def warm(self) -> None:
        """Get ready in the background, so the first reply is fast.

        Starts the loop, connects the MCP client and opens the API connection. Failures
        surface on the first turn instead.
        """

        async def connect() -> None:
            """Connect MCP, import and create the API client, and open its connection.

            Errors are ignored here; the first turn reports them. The client import is slow
            and synchronous, so it runs in a worker thread to keep the loop free.
            """
            try:
                await self._ensure_mcp()
                if self.settings.api_key:
                    client = await asyncio.to_thread(self._anthropic)
                    await client.models.list(limit=1)  # free; opens the connection
            except Exception:  # noqa: BLE001, S110 - reported again by the first turn
                pass

        asyncio.run_coroutine_threadsafe(connect(), self._ensure_loop())

    def close(self) -> None:
        """Disconnect the MCP client and stop the loop."""
        if self._loop is None:
            return
        if self._host is not None:
            self._loop.call_soon_threadsafe(self._closing.set)
            asyncio.run_coroutine_threadsafe(asyncio.wait([self._host]), self._loop).result(10)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._loop = None

    # --- running ------------------------------------------------------------------------

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        """Start the background event loop once.

        Returns
        -------
        asyncio.AbstractEventLoop
            The loop.
        """
        if self._loop is None:
            loop = asyncio.new_event_loop()
            threading.Thread(target=loop.run_forever, daemon=True, name="ngw-chat").start()
            self._loop = loop
        return self._loop

    def submit(self, text: str, context: dict[str, Any], emit: Emit) -> Future:
        """Run one user turn in the background.

        Parameters
        ----------
        text : str
            The user's message.
        context : dict
            What the page knows (``dataset`` open in the viewer, ``selected`` in the atlas).
        emit : Emit
            Receives events, from the loop thread; the last one is ``{"type": "end"}``.

        Returns
        -------
        Future
            Completes when the turn ends.

        Raises
        ------
        RuntimeError
            If a turn is already running.
        """
        with self._lock:
            if self.busy:
                raise RuntimeError("a reply is still running; stop it or wait")
            self.busy = True
        self._cancel.clear()
        return asyncio.run_coroutine_threadsafe(
            self._guarded(text, context, emit), self._ensure_loop()
        )

    async def _guarded(self, text: str, context: dict[str, Any], emit: Emit) -> None:
        """Run a turn, turning any failure into an ``error`` event.

        Parameters
        ----------
        text : str
            Message.
        context : dict
            Page context.
        emit : Emit
            Event sink.
        """
        try:
            await self._turn(text, context, emit)
        except Exception as err:  # noqa: BLE001 - the page must hear about every failure
            message = _error_text(err)
            self.transcript[-1]["error"] = message
            emit({"type": "error", "message": message})
        finally:
            self.busy = False
            emit({"type": "end"})

    async def _ensure_mcp(self) -> None:
        """Start the task that holds the in-process MCP client, and wait until it is ready.

        The client's task group must be entered and exited in one task, so a long-lived host
        task owns it; turns (other tasks) only send requests through it.
        """
        if self._mcp is not None:
            return
        if self._host is None or self._host.done():
            self._closing = asyncio.Event()
            ready: asyncio.Future = asyncio.get_running_loop().create_future()
            self._host = asyncio.create_task(self._hold_mcp(ready))
            self._ready = ready
        await self._ready

    async def _hold_mcp(self, ready: asyncio.Future) -> None:
        """Connect the MCP client, read the tools, and keep the connection until closing.

        Parameters
        ----------
        ready : asyncio.Future
            Resolved once the tools are known (or with the connection error).
        """
        from mcp import Client  # noqa: PLC0415 - optional dependency

        try:
            async with Client(build_server(self.workbench)) as client:
                listed = (await client.list_tools()).tools
                tools = [
                    {
                        "name": t.name,
                        "description": t.description or "",
                        "input_schema": t.input_schema,
                    }  # fmt: skip
                    for t in listed
                    if t.name != "open_viewer"  # the page already shows the viewer
                ]
                tools[-1] = {**tools[-1], "cache_control": CACHE}
                self._tools = tools
                prompt = instructions(self.workbench) + CHAT_CONTEXT
                self._system = [{"type": "text", "text": prompt, "cache_control": CACHE}]
                self._mcp = client
                ready.set_result(None)
                await self._closing.wait()
        except Exception as err:  # noqa: BLE001 - reported to the waiting turn
            if not ready.done():
                ready.set_exception(err)
        finally:
            self._mcp = None

    def _anthropic(self) -> Any:  # noqa: ANN401
        """Return a client for the current key.

        Returns
        -------
        Any
            ``AsyncAnthropic``-like client.

        Raises
        ------
        WorkbenchError
            Without a key.
        """
        key = self.settings.api_key
        if not key:
            raise WorkbenchError("no Anthropic API key: add one in the chat settings (⚙)")
        if self._client is None or self._client_key != key:
            self._client, self._client_key = self._client_factory(key), key
        return self._client

    def _context(self, context: dict[str, Any]) -> str:
        """Describe what the user sees, appended to their message.

        Parameters
        ----------
        context : dict
            Page context.

        Returns
        -------
        str
            ``<app_context>`` block.
        """
        lines = []
        try:
            view = self.workbench.get_view()
        except WorkbenchError:
            lines.append("viewer: empty (nothing opened yet)")
        else:
            layers = [
                f"{x['name']} ({x['type']}{'' if x.get('visible', True) else ', hidden'})"
                for x in view.get("layers", [])
            ]
            lines.append(f"viewer layers: {', '.join(layers) or 'none'}")
            for key in ("position_um", "field_of_view_um", "layout"):
                if view.get(key):
                    lines.append(f"{key}: {view[key]}")
        for key, label in (("dataset", "open dataset"), ("selected", "atlas selection")):
            if context.get(key):
                lines.append(f"{label}: {context[key]}")
        return "<app_context>\n" + "\n".join(lines) + "\n</app_context>"

    def _compact(self) -> None:
        """Drop the oldest turns while the conversation is too long (keeps turn boundaries)."""
        while len(json.dumps(self.messages)) > HISTORY_CHARS:
            starts = [
                i
                for i, m in enumerate(self.messages)
                if m["role"] == "user" and isinstance(m["content"], str)
            ]
            if len(starts) < 2:
                return
            del self.messages[: starts[1]]

    async def _turn(self, text: str, context: dict[str, Any], emit: Emit) -> None:
        """Run one user turn: model and tool calls until the model answers.

        Parameters
        ----------
        text : str
            Message.
        context : dict
            Page context.
        emit : Emit
            Event sink.

        Raises
        ------
        WorkbenchError
            If the budget is spent or the model keeps calling tools.
        """
        start = time.perf_counter()
        turn = Usage()
        model = ALIASES[self.settings.model]
        entry: dict[str, Any] = {"role": "assistant", "text": "", "tools": [], "model": model}
        self.transcript += [{"role": "user", "text": text}, entry]
        emit({"type": "start", "model": model})
        try:
            client = await asyncio.to_thread(self._anthropic)
            await self._ensure_mcp()
            self._compact()
            self.messages.append({"role": "user", "content": f"{text}\n\n{self._context(context)}"})
            for _ in range(MAX_STEPS):
                if self.totals.cost_usd + turn.cost_usd >= self.settings.budget_usd:
                    raise WorkbenchError(
                        f"budget of ${self.settings.budget_usd:.2f} reached; raise it in settings"
                    )
                content = await self._step(client, model, turn, entry, emit, start)
                uses = [b for b in content or [] if b.get("type") == "tool_use"]
                if uses:
                    await self._run_tools(uses, turn, entry, emit)
                if content is None or self._cancel.is_set():
                    self.messages.append({"role": "assistant", "content": STOPPED})
                    entry["stopped"] = True
                    emit({"type": "stopped"})
                    return
                if not uses:
                    return
            raise WorkbenchError(f"no answer after {MAX_STEPS} steps")
        finally:
            turn.seconds = time.perf_counter() - start
            self.totals.merge(turn)
            stats = turn.public()
            entry["stats"] = stats
            self.turns.append({"text": text[:120], "model": model, **stats})
            emit({"type": "done", "stats": stats, "totals": self.totals.public()})

    async def _step(  # noqa: PLR0913
        self,
        client: Any,  # noqa: ANN401
        model: str,
        turn: Usage,
        entry: dict[str, Any],
        emit: Emit,
        start: float,
    ) -> list[dict[str, Any]] | None:
        """Make one streamed model call and add the reply to the conversation.

        Parameters
        ----------
        client : Any
            Anthropic client.
        model : str
            Model id.
        turn : Usage
            Turn totals, updated.
        entry : dict
            Transcript entry, updated with text.
        emit : Emit
            Event sink.
        start : float
            Turn start (``perf_counter``), for the first-token time.

        Returns
        -------
        list[dict] or None
            The reply's content blocks, or None when the user stopped it mid-stream.
        """
        called = time.perf_counter()
        async with client.messages.stream(
            model=model,
            max_tokens=MAX_TOKENS,
            system=self._system,
            tools=self._tools,
            messages=_with_tail_cache(self.messages),
        ) as stream:
            async for event in stream:
                if self._cancel.is_set():
                    return None
                if event.type == "text":
                    if turn.first_token_seconds is None:
                        turn.first_token_seconds = time.perf_counter() - start
                    entry["text"] += event.text
                    emit({"type": "text", "text": event.text})
                elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                    emit({"type": "tool_pending", "name": event.content_block.name})
            message = await stream.get_final_message()
        content = [b.model_dump(mode="json", exclude_none=True) for b in message.content]
        self.messages.append({"role": "assistant", "content": content})
        raw = message.usage
        usage: dict[str, Any] = {
            "input": raw.input_tokens,
            "output": raw.output_tokens,
            "cache_read": raw.cache_read_input_tokens or 0,
            "cache_write": raw.cache_creation_input_tokens or 0,
            "seconds": round(time.perf_counter() - called, 3),
        }
        usage["cost_usd"] = round(price(model, usage), 6)
        turn.add_call(usage)
        if entry["text"] and not entry["text"].endswith("\n"):
            entry["text"] += "\n\n"
            emit({"type": "text", "text": "\n\n"})
        emit({"type": "model_call", **usage})
        return content

    async def _run_tools(
        self, uses: list[dict[str, Any]], turn: Usage, entry: dict[str, Any], emit: Emit
    ) -> None:
        """Call the tools a reply asked for, in order, and add their results.

        Parameters
        ----------
        uses : list[dict]
            ``tool_use`` blocks.
        turn : Usage
            Turn totals, updated.
        entry : dict
            Transcript entry, updated with tool records.
        emit : Emit
            Event sink.
        """
        results: list[dict[str, Any]] = []
        for use in uses:
            args = use.get("input") or {}
            if self._cancel.is_set():
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": use["id"],
                        "content": STOPPED,
                        "is_error": True,
                    }  # fmt: skip
                )
                continue
            emit({"type": "tool_call", "id": use["id"], "name": use["name"], "input": args})
            began = time.perf_counter()
            called = await self._mcp.call_tool(use["name"], args)
            seconds = time.perf_counter() - began
            blocks, text, image = _tool_blocks(called)
            ok = not called.is_error
            turn.tool_calls += 1
            turn.tool_errors += 0 if ok else 1
            turn.tool_seconds += seconds
            record = {
                "id": use["id"],
                "name": use["name"],
                "input": args,
                "ok": ok,
                "seconds": round(seconds, 3),
                "preview": text[:PREVIEW],
                "image": image,
            }
            entry["tools"].append(record)
            emit({"type": "tool_result", **record})
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": use["id"],
                    "content": blocks,
                    "is_error": not ok,
                }  # fmt: skip
            )
        self.messages.append({"role": "user", "content": results})


def _error_text(err: BaseException) -> str:
    """Describe a failure for the page, unwrapping task-group errors.

    Parameters
    ----------
    err : BaseException
        Failure.

    Returns
    -------
    str
        Message.
    """
    while isinstance(err, BaseExceptionGroup) and len(err.exceptions) == 1:
        err = err.exceptions[0]
    if isinstance(err, WorkbenchError):
        return str(err)
    name = type(err).__name__
    if name in ("AuthenticationError", "PermissionDeniedError"):
        return "the API key was rejected; check it in the chat settings"
    if "credit balance" in str(err):
        return "the Anthropic account is out of credit"
    return f"{name}: {err}"


def _anthropic_client(key: str) -> Any:  # noqa: ANN401
    """Create an ``AsyncAnthropic`` client (the default ``ClientFactory``).

    Parameters
    ----------
    key : str
        API key.

    Returns
    -------
    Any
        Client.
    """
    from anthropic import AsyncAnthropic  # noqa: PLC0415 - optional dependency

    return AsyncAnthropic(api_key=key, max_retries=2)
