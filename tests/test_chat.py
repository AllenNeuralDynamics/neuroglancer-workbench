"""Tests for the in-app chat agent and its HTTP routes."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from neuroglancer_workbench.app import chat as chat_module
from neuroglancer_workbench.app.chat import (
    STOPPED,
    ChatAgent,
    Settings,
    Usage,
    _anthropic_client,
    _error_text,
    _with_tail_cache,
    price,
    read_key,
)
from neuroglancer_workbench.app.server import AppServer
from neuroglancer_workbench.workbench import Workbench, WorkbenchError
from tests.test_viewtools import make_atlas, make_files, make_wb, open_inline, state


def text(value: str) -> dict[str, Any]:
    """Return a text block.

    Parameters
    ----------
    value : str
        Text.

    Returns
    -------
    dict
        Block.
    """
    return {"type": "text", "text": value}


def use(name: str, args: dict[str, Any], ident: str = "t1") -> dict[str, Any]:
    """Return a tool_use block.

    Parameters
    ----------
    name : str
        Tool.
    args : dict
        Input.
    ident : str
        Block id.

    Returns
    -------
    dict
        Block.
    """
    return {"type": "tool_use", "id": ident, "name": name, "input": args}


class Block:
    """A content block as the SDK returns it."""

    def __init__(self, data: dict[str, Any]) -> None:
        """Keep the data."""
        self.data = data

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ANN401, ARG002
        """Return the block as a dict.

        Parameters
        ----------
        **kwargs : Any
            Ignored dump options.

        Returns
        -------
        dict
            Block.
        """
        return dict(self.data)


class Stream:
    """A streamed reply: events for each block, then the final message."""

    def __init__(self, blocks: list[dict[str, Any]]) -> None:
        """Keep the blocks."""
        self.blocks = blocks

    async def __aenter__(self) -> Stream:
        """Open.

        Returns
        -------
        Stream
            Itself.
        """
        return self

    async def __aexit__(self, *args: object) -> None:
        """Close."""

    async def _events(self) -> Any:  # noqa: ANN401
        """Yield SDK-like events.

        Yields
        ------
        SimpleNamespace
            Events.
        """
        yield SimpleNamespace(type="message_start")
        for block in self.blocks:
            if block["type"] == "text":
                for word in block["text"].split(" "):
                    yield SimpleNamespace(type="text", text=word + " ")
            else:
                yield SimpleNamespace(
                    type="content_block_start",
                    content_block=SimpleNamespace(type=block["type"], name=block.get("name")),
                )

    def __aiter__(self) -> Any:  # noqa: ANN401
        """Iterate the events.

        Returns
        -------
        Any
            Async iterator.
        """
        return self._events()

    async def get_final_message(self) -> SimpleNamespace:
        """Return the whole reply with usage.

        Returns
        -------
        SimpleNamespace
            Message.
        """
        usage = SimpleNamespace(
            input_tokens=10,
            output_tokens=5,
            cache_read_input_tokens=1000,
            cache_creation_input_tokens=None,
        )
        return SimpleNamespace(content=[Block(b) for b in self.blocks], usage=usage)


class FakeClient:
    """Answers each model call from a script of replies."""

    def __init__(self, script: list[list[dict[str, Any]]]) -> None:
        """Keep the script."""
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []
        self.messages = self
        self.models = SimpleNamespace(list=self._models)
        self.listed = 0

    async def _models(self, limit: int) -> list:  # noqa: ARG002
        """Pretend to list models.

        Parameters
        ----------
        limit : int
            Ignored.

        Returns
        -------
        list
            Nothing.
        """
        self.listed += 1
        return []

    def stream(self, **kwargs: Any) -> Stream:  # noqa: ANN401
        """Start the next scripted reply.

        Parameters
        ----------
        **kwargs : Any
            Request.

        Returns
        -------
        Stream
            The reply.
        """
        self.calls.append(kwargs)
        return Stream(self.script.pop(0) if self.script else [use("get_view", {}, "loop")])


def make_agent(
    wb: Workbench, script: list[list[dict[str, Any]]], key: str | None = "k"
) -> tuple[ChatAgent, FakeClient]:
    """Make an agent with a scripted client.

    Parameters
    ----------
    wb : Workbench
        Session.
    script : list
        Replies.
    key : str or None
        API key.

    Returns
    -------
    tuple[ChatAgent, FakeClient]
        Agent and client.
    """
    client = FakeClient(script)
    agent = ChatAgent(wb, client_factory=lambda k: client)
    agent.configure(api_key=key) if key else agent.configure(clear_key=True)
    return agent, client


def run(agent: ChatAgent, message: str, context: dict | None = None, emit: Any = None) -> list:  # noqa: ANN401
    """Run one turn and collect its events.

    Parameters
    ----------
    agent : ChatAgent
        Agent.
    message : str
        User message.
    context : dict or None
        Page context.
    emit : Callable or None
        Extra callback per event.

    Returns
    -------
    list
        Events.
    """
    events: list = []

    def sink(event: dict[str, Any]) -> None:
        """Collect an event.

        Parameters
        ----------
        event : dict
            Event.
        """
        events.append(event)
        if emit:
            emit(event)

    agent.submit(message, context or {}, sink).result(30)
    return events


@pytest.fixture
def atlas(tmp_path: Path) -> Path:
    """Write the atlas table.

    Parameters
    ----------
    tmp_path : Path
        Folder.

    Returns
    -------
    Path
        Atlas folder.
    """
    return make_atlas(tmp_path)


@pytest.fixture
def wb(atlas: Path, monkeypatch: pytest.MonkeyPatch) -> Workbench:
    """Return a session over fake S3, the atlas and a fake viewer.

    Parameters
    ----------
    atlas : Path
        Atlas folder.
    monkeypatch : pytest.MonkeyPatch
        Environment.

    Returns
    -------
    Workbench
        Session.
    """
    return make_wb(make_files(), atlas, monkeypatch)


def test_helpers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keys from the environment or a .env file, prices, usage totals, settings, errors."""
    monkeypatch.delenv("NGW_TEST_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("OTHER=1\nNGW_TEST_KEY='abc'\n", encoding="utf-8")
    assert read_key(env, "NGW_TEST_KEY") == ("abc", ".env (NGW_TEST_KEY)")
    assert read_key(tmp_path / "none", "NGW_TEST_KEY") == (None, "not set")
    monkeypatch.setenv("NGW_TEST_KEY", "xyz")
    assert read_key(None, "NGW_TEST_KEY")[0] == "xyz"
    usage = {"input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 0}
    assert price("claude-haiku-5-5", usage) == pytest.approx(0.10) and price("other", usage) == 0
    total = Usage(first_token_seconds=1.0)
    total.merge(Usage(model_calls=2, cost_usd=0.5))
    assert total.public()["model_calls"] == 2 and total.public()["first_token_seconds"] == 1.0
    public = Settings(api_key="secret").public()
    assert public["key_set"] and "secret" not in json.dumps(public)
    assert [m["alias"] for m in public["models"]] == ["haiku", "sonnet", "opus"]
    assert _with_tail_cache([{"role": "user", "content": "hi"}])[0]["content"][0]["cache_control"]

    class AuthenticationError(Exception):
        """Named like the SDK's."""

    assert "rejected" in _error_text(AuthenticationError("401"))
    assert "out of credit" in _error_text(ValueError("credit balance is too low"))
    assert _error_text(ExceptionGroup("g", [WorkbenchError("inner")])) == "inner"
    assert _error_text(RuntimeError("x")) == "RuntimeError: x"
    assert type(_anthropic_client("k")).__name__ == "AsyncAnthropic"


def test_turn_with_tools(wb: Workbench) -> None:
    """A turn streams text, runs tools through MCP, caches the prompt and counts usage."""
    open_inline(wb, state())
    agent, client = make_agent(
        wb,
        [
            [text("Moving there."), use("set_view", {"field_of_view_um": 80})],
            [use("screenshot", {"width": 10, "height": 10}, "t2")],
            [text("Done.")],
            [text("Again.")],
        ],
    )
    events = run(agent, "zoom in", {"dataset": "HCR_1", "selected": "SmartSPIM_2"})
    kinds = [e["type"] for e in events]
    assert kinds[0] == "start" and kinds[-2:] == ["done", "end"]
    assert "tool_pending" in kinds and "tool_call" in kinds and kinds.count("model_call") == 3
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["ok"] and '"field_of_view_um": 80' in result["preview"]
    entry = agent.transcript[-1]
    assert entry["text"].startswith("Moving there.") and "\n\n" in entry["text"]
    assert entry["stats"]["tool_calls"] == 2 and entry["stats"]["cache_read"] == 3000
    shot = [e for e in events if e["type"] == "tool_result"][1]
    assert shot["image"] and shot["name"] == "screenshot"
    first = client.calls[0]
    assert first["system"][0]["cache_control"] and first["tools"][-1]["cache_control"]
    assert "open_viewer" not in [t["name"] for t in first["tools"]]
    sent = first["messages"][-1]["content"][-1]
    assert sent["cache_control"] and "<app_context>" in sent["text"]
    assert "open dataset: HCR_1" in sent["text"] and "atlas selection: SmartSPIM_2" in sent["text"]
    assert "CH_405 (image)" in sent["text"] and "position_um" in sent["text"]
    assert agent.totals.model_calls == 3 and agent.turns[0]["text"] == "zoom in"
    state_out = agent.state()
    assert (
        state_out["transcript"][0] == {"role": "user", "text": "zoom in"} and not state_out["busy"]
    )
    wb.set_layer("405", visible=False)
    run(agent, "again")
    assert "CH_405 (image, hidden)" in client.calls[3]["messages"][-1]["content"][-1]["text"]
    agent.reset()
    assert agent.messages == [] and agent.transcript == [] and agent.totals.model_calls == 4
    agent.close()
    agent.close()  # closing twice is fine


def test_turn_failures(wb: Workbench, monkeypatch: pytest.MonkeyPatch) -> None:
    """No key, spent budget, endless tool calls, a busy agent and a broken MCP server."""
    agent, _ = make_agent(wb, [], key=None)
    events = run(agent, "hi")
    assert "no Anthropic API key" in next(e for e in events if e["type"] == "error")["message"]
    assert agent.transcript[-1]["error"]
    agent, _ = make_agent(wb, [])
    agent.configure(budget_usd=0)
    assert "budget" in next(e for e in run(agent, "hi") if e["type"] == "error")["message"]
    agent.configure(budget_usd=1)
    monkeypatch.setattr(chat_module, "MAX_STEPS", 2)
    events = run(agent, "loop")  # the script is empty, so every reply calls get_view
    assert "no answer after 2" in next(e for e in events if e["type"] == "error")["message"]
    agent.busy = True
    with pytest.raises(RuntimeError, match="still running"):
        agent.submit("x", {}, print)
    agent.busy = False
    with pytest.raises(ValueError, match="unknown model"):
        agent.configure(model="gpt")
    with pytest.raises(ValueError, match="budget"):
        agent.configure(budget_usd=-1)
    assert agent.configure(model="sonnet")["model"] == "sonnet"
    agent.close()

    def broken(workbench: Any) -> Any:  # noqa: ANN401
        """Fail to build the server.

        Parameters
        ----------
        workbench : Any
            Ignored.

        Raises
        ------
        RuntimeError
            Always.
        """
        raise RuntimeError("no server")

    monkeypatch.setattr(chat_module, "build_server", broken)
    agent, _ = make_agent(wb, [[text("hi")]])
    assert "no server" in next(e for e in run(agent, "hi") if e["type"] == "error")["message"]
    agent.close()


def test_stop(wb: Workbench) -> None:
    """Stopping mid-stream or between tools ends the turn cleanly."""
    open_inline(wb, state())
    agent, _ = make_agent(wb, [[text("one two three four")]])
    events = run(agent, "talk", emit=lambda e: e["type"] == "text" and agent.stop())
    assert "stopped" in [e["type"] for e in events] and agent.transcript[-1]["stopped"]
    assert agent.messages[-1] == {"role": "assistant", "content": STOPPED}
    script = [[use("get_view", {}, "a"), use("get_view", {}, "b")]]
    agent, _ = make_agent(wb, script)
    events = run(agent, "look", emit=lambda e: e["type"] == "tool_result" and agent.stop())
    assert [e["type"] for e in events].count("tool_result") == 1
    results = agent.messages[-2]["content"]
    assert results[1]["content"] == STOPPED and results[1]["is_error"]
    agent.close()


def test_compact_and_warm(wb: Workbench, monkeypatch: pytest.MonkeyPatch) -> None:
    """Long conversations drop their oldest turns; warming connects ahead of the first turn."""
    agent, client = make_agent(wb, [[text("a")], [text("b")], [text("c")]])
    agent.warm()
    deadline = time.time() + 20
    while client.listed == 0 and time.time() < deadline:
        time.sleep(0.05)
    assert client.listed == 1 and agent._mcp is not None
    run(agent, "first " + "x" * 400)
    run(agent, "second")
    monkeypatch.setattr(chat_module, "HISTORY_CHARS", 300)
    run(agent, "third")
    starts = [m for m in agent.messages if m["role"] == "user" and isinstance(m["content"], str)]
    assert len(starts) == 2 and starts[0]["content"].startswith("second")
    agent._compact()  # one turn left: nothing more to drop
    monkeypatch.setattr(chat_module, "HISTORY_CHARS", 10)
    agent._compact()
    assert len(agent.messages) == 2
    agent.close()
    keyless, _ = make_agent(wb, [], key=None)
    keyless.warm()  # no key: connects MCP only
    monkeypatch.setattr(chat_module, "build_server", lambda w: 1 / 0)
    failing, _ = make_agent(wb, [])
    failing.warm()  # errors wait for the first turn
    time.sleep(0.5)
    keyless.close()
    failing.close()


def call(app: AppServer, path: str, body: Any = None) -> tuple[int, Any]:  # noqa: ANN401
    """Request an app path.

    Parameters
    ----------
    app : AppServer
        Running app.
    path : str
        Path.
    body : Any
        JSON body for a POST.

    Returns
    -------
    tuple[int, Any]
        Status and body (JSON, or SSE events as a list).
    """
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(
            urllib.request.Request(app.url + path, data=data), timeout=30
        ) as r:
            status, payload, kind = r.status, r.read().decode(), r.headers["Content-Type"]
    except urllib.error.HTTPError as err:
        status, payload, kind = err.code, err.read().decode(), err.headers["Content-Type"]
    if kind == "text/event-stream":
        return status, [json.loads(x[6:]) for x in payload.split("\n\n") if x.startswith("data: ")]
    return status, json.loads(payload)


def test_chat_routes(wb: Workbench, atlas: Path) -> None:
    """The page reads chat state, streams turns, stops, resets, sets settings, opens datasets."""
    agent, _ = make_agent(wb, [[text("Hello there.")], [text("It is HCR_1.")]])
    app = AppServer(wb, atlas / "site", chat=agent).start()
    try:
        assert call(app, "api/chat")[1]["settings"]["key_set"]
        status, events = call(app, "api/chat/send", {"message": " hi ", "context": "junk"})
        assert status == 200 and events[-1]["type"] == "end"
        assert [e for e in events if e["type"] == "text"]
        assert call(app, "api/chat/send", {"message": " "})[0] == 400
        agent.busy = True
        assert call(app, "api/chat/send", {"message": "x"})[0] == 409
        assert call(app, "api/chat/stop", {})[1] == {"stopping": True}
        agent.busy = False
        assert call(app, "api/chat/reset", {})[1]["transcript"] == []
        assert call(app, "api/chat/settings", {"budget_usd": 2})[1]["budget_usd"] == 2
        assert call(app, "api/chat/settings", {"model": "x"})[0] == 400
        status, out = call(app, "api/dataset", {"name": "HCR_1"})
        assert status == 200 and out["dataset"]["subject_id"] == "1"
        assert call(app, "api/status")[1]["current"]["name"].startswith("HCR_1")
        assert call(app, "api/dataset", {"name": ""})[0] == 400
        assert call(app, "api/dataset", {"name": "nothing"})[0] == 422
        assert call(app, "api/open", {"url": 3})[0] == 400
        assert call(app, "api/open", [1])[0] == 400
        open_inline(wb, state())  # a link opened elsewhere keeps the app's last name...
        wb._view.ran_with["recipe"] = "round_view"  # ...unless the view names itself
        assert call(app, "api/status")[1]["current"] == {"name": "round_view"}
        status, events = call(app, "api/chat/send", {"message": "dataset?"})
        sent = agent.messages[-2]["content"]
        assert "open dataset:" in sent  # the app fills in what it opened
    finally:
        app.close()
