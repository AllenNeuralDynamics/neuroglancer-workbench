"""Tests for links, view summaries and the live viewer."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, urlsplit

import pytest

from neuroglancer_workbench import cli
from neuroglancer_workbench.cli import main
from neuroglancer_workbench.engine import DirSource, render_recipe
from neuroglancer_workbench.packs import load_pack
from neuroglancer_workbench.viewers import (
    LinkError,
    LiveViewer,
    S3LinkStore,
    ViewerError,
    expand_link,
    headless,
    share_link,
    store_from_env,
    summarize,
)
from neuroglancer_workbench.viewers import links as links_module
from neuroglancer_workbench.viewers.live import NUDGE_DELAY_S, NUDGE_KEY
from tests.test_engine import MemorySource

HCR = Path(__file__).parent / "packs" / "projects" / "hcr_ctl"


class FakeS3:
    """Records ``put_object`` calls, or fails like S3 does without permission."""

    def __init__(self, fail: bool = False) -> None:
        """Start with no uploads."""
        self.puts: list[dict[str, Any]] = []
        self.fail = fail

    def put_object(self, **kwargs: Any) -> None:  # noqa: ANN401
        """Record an upload.

        Parameters
        ----------
        **kwargs : Any
            ``put_object`` arguments.

        Raises
        ------
        PermissionError
            When built with ``fail=True``.
        """
        if self.fail:
            raise PermissionError("AccessDenied")
        self.puts.append(kwargs)


@pytest.fixture(scope="module")
def passport() -> dict[str, Any]:
    """Render the hcr_ctl passport example from fixtures.

    Returns
    -------
    dict[str, Any]
        Neuroglancer state.
    """
    pack = load_pack(HCR)
    params = {"mouse": "800792", "cell_id": 4, "rounds": ["R1", "R2"]}
    return render_recipe(pack, "cell_passport", params, DirSource(HCR / "fixtures" / "data")).state


# --- links ---------------------------------------------------------------------------------


def test_short_links_are_content_addressed(passport: dict[str, Any]) -> None:
    """The same state gets the same key; provenance travels as S3 metadata."""
    s3 = FakeS3()
    store = S3LinkStore("s3://bucket/ngw/", client=s3)
    first = share_link(passport, store, "https://ng/", {"recipe": "cell_passport"})
    second = share_link(passport, store, "https://ng/")
    assert first.url == second.url
    assert first.url.startswith("https://ng/#!s3://bucket/ngw/") and first.url.endswith(".json")
    assert first.pointer == first.url.split("#!")[1]
    put = s3.puts[0]
    assert (put["Bucket"], put["ContentType"]) == ("bucket", "application/json")
    assert json.loads(put["Body"]) == passport
    assert list(json.loads(put["Body"])["dimensions"]) == list(passport["dimensions"])
    assert "cell_passport" in put["Metadata"]["ngw-ran-with"]
    assert s3.puts[1]["Metadata"] == {}
    assert S3LinkStore("s3://bucket", client=s3).put("a.json", b"{}", {}) == "s3://bucket/a.json"


def test_share_link_falls_back_to_inline(passport: dict[str, Any]) -> None:
    """Without a store, or when saving fails, the link carries the state."""
    failed = share_link(passport, S3LinkStore("s3://b/p/", client=FakeS3(fail=True)), "https://ng/")
    assert failed.pointer is None and failed.url.startswith("https://ng/#!%7B")
    assert "AccessDenied" in failed.warnings[0] and "inline" in failed.warnings[0]
    small = share_link({"layers": []}, None, "https://ng/")
    assert small.warnings == []
    big = share_link({"layers": [{"name": "x" * 9000}]}, None, "https://ng/")
    assert "NGW_LINK_STORE" in big.warnings[0]


def test_s3_store_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prefixes must be s3:// URLs; boto3 is needed only when uploading."""
    with pytest.raises(LinkError, match="s3://bucket/prefix/"):
        S3LinkStore("https://bucket/x")
    monkeypatch.setitem(sys.modules, "boto3", None)
    with pytest.raises(LinkError, match=r"\[s3\]"):
        S3LinkStore("s3://b/p").put("a.json", b"{}", {})
    fake = FakeS3()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda service: fake))
    assert S3LinkStore("s3://b/p").put("a.json", b"{}", {}) == "s3://b/p/a.json"
    assert fake.puts[0]["Key"] == "p/a.json"
    monkeypatch.delenv("NGW_LINK_STORE", raising=False)
    assert store_from_env() is None
    monkeypatch.setenv("NGW_LINK_STORE", "s3://b/p/")
    assert store_from_env().bucket == "b"


def test_expand_link() -> None:
    """Inline states and s3/gs/https pointers expand; anything else is reported."""
    state = {"layers": [{"name": "a"}]}
    inline = "https://ng/#!" + quote(json.dumps(state))
    assert expand_link(inline, MemorySource({})) == (state, None)
    files = {
        "s3://b/v.json": json.dumps(state).encode(),
        "https://storage.googleapis.com/g/v.json": b"{}",
        "s3://b/list.json": b"[1]",
        "s3://b/bad.json": b"{",
    }
    src = MemorySource(files)
    assert expand_link("https://ng/#!s3://b/v.json", src) == (state, "s3://b/v.json")
    assert expand_link("gs://g/v.json", src) == ({}, "gs://g/v.json")
    for link, message in [
        ("https://ng/#!nonsense", "no Neuroglancer state"),
        ("https://ng/#!s3://b/missing.json", "can't read"),
        ("https://ng/#!s3://b/bad.json", "can't read"),
        ("https://ng/#!%7B", "can't read"),
        ("https://ng/#!s3://b/list.json", "not a JSON object"),
    ]:
        with pytest.raises(LinkError, match=message):
            expand_link(link, src)


# --- summaries -----------------------------------------------------------------------------


def test_summarize_passport(passport: dict[str, Any]) -> None:
    """Multi-panel views list each panel's layers and own position."""
    summary = summarize(passport)
    assert summary["position_um"] == pytest.approx(summary["panels"][0]["position_um"])
    assert [len(p["layers"]) for p in summary["panels"]] == [5, 7]
    masks = [layer for layer in summary["layers"] if layer["type"] == "segmentation"]
    assert [m["segments"] for m in masks] == [["4"], ["4"]]
    assert summary["field_of_view_um"] == pytest.approx(40.0)
    assert len(json.dumps(summary)) < len(json.dumps(passport)) / 2


def test_summarize_edge_cases() -> None:
    """Sources in any form, long segment lists, annotations and missing fields."""
    state = {
        "dimensions": {"x": [1e-9, "m"], "y": [1e-9, "m"], "z": [1, ""]},
        "position": [1000, 2000, 3],
        "layers": [
            {"name": "a", "type": "image", "source": [{"url": "zarr://x"}]},
            {"name": "b", "type": "segmentation", "source": [], "segments": list(range(12))},
            {
                "name": "c",
                "type": "annotation",
                "source": {"url": "local://annotations"},
                "annotations": [{}],
            },
        ],
        "layout": "4panel",
        "selectedLayer": {"layer": "c"},
    }
    summary = summarize(state)
    assert summary["position_um"] == [1.0, 2.0, 3]
    assert summary["layers"][0]["source"] == "zarr://x"
    assert "source" not in summary["layers"][1]
    assert (
        summary["layers"][1]["segments_total"] == 12 and len(summary["layers"][1]["segments"]) == 10
    )
    assert summary["layers"][2]["annotations"] == 1
    assert (summary["layout"], summary["selected_layer"]) == ("4panel", "c")
    assert summarize({}) == {"position_um": None, "layers": [], "layout": None}
    nested = {"layout": {"type": "column", "children": [{"type": "viewer", "layers": ["a"]}]}}
    assert summarize(nested)["panels"] == [{"layers": ["a"]}]


# --- live viewer ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def live() -> LiveViewer:
    """Start one live viewer for the module (no browser attached).

    Returns
    -------
    LiveViewer
        The viewer.
    """
    return LiveViewer()


def test_live_viewer_show_undo_and_changes(live: LiveViewer, passport: dict[str, Any]) -> None:
    """States round-trip unchanged; undo restores the previous view; changes are reported."""
    live.show({"layers": [], "layout": "xy"})
    assert live.history == []
    live.show(passport)
    assert live.state == passport
    assert live.summary()["panels"][1]["layers"][-1] == "R2 cells"
    live.show({"layers": [{"type": "annotation", "name": "x", "source": "local://annotations"}]})
    assert live.undo() is True
    assert live.state == passport
    assert live.undo() is False
    assert live.url.startswith("http://127.0.0.1:")
    proxied = LiveViewer(viewer=live._viewer, public_url="http://vm:8080/")
    assert proxied.url == "http://vm:8080" + urlsplit(live.url).path


def test_change_callbacks_may_change_the_view(live: LiveViewer) -> None:
    """Callbacks run off Neuroglancer's dispatch lock, so they can push views; errors are logged."""
    reacted = threading.Event()

    def react(state: dict[str, Any]) -> None:
        """Answer a change by showing another view, once.

        Parameters
        ----------
        state : dict
            New state.
        """
        if state.get("layout") == "xz":
            live.show({"layers": [], "layout": "yz"})
            reacted.set()

    def broken(_: dict[str, Any]) -> None:
        """Fail on every change.

        Raises
        ------
        RuntimeError
            Always.
        """
        raise RuntimeError("callback bug")

    live.on_change(broken)
    live.on_change(react)
    live.show({"layers": [], "layout": "xz"})
    assert reacted.wait(5)
    deadline = time.monotonic() + 5
    while live.state.get("layout") != "yz" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert live.state["layout"] == "yz"


def test_live_viewer_screenshot(live: LiveViewer, monkeypatch: pytest.MonkeyPatch) -> None:
    """Screenshots retry until the browser applies the size; with no browser they time out."""
    sizes = iter([(800, 600), (64, 32)])

    def reply(width: int, height: int) -> SimpleNamespace:
        """Build a fake browser reply.

        Parameters
        ----------
        width : int
            Pixels.
        height : int
            Pixels.

        Returns
        -------
        SimpleNamespace
            Reply with a ``screenshot``.
        """
        return SimpleNamespace(screenshot=SimpleNamespace(image=b"PNG", width=width, height=height))

    monkeypatch.setattr(
        live._viewer, "async_screenshot", lambda handler: handler(reply(*next(sizes)))
    )
    assert live.screenshot(size=(64, 32)) == b"PNG"
    assert live._viewer.config_state.state.viewer_size is None
    monkeypatch.setattr(live._viewer, "async_screenshot", lambda handler: handler(reply(10, 10)))
    assert live.screenshot() == b"PNG"
    with pytest.raises(ViewerError, match="kept returning 10x10"):
        live.screenshot(size=(64, 32))
    monkeypatch.setattr(live._viewer, "async_screenshot", lambda handler: None)
    with pytest.raises(ViewerError, match="no browser is showing the viewer"):
        live.screenshot(timeout=0.01)


def test_live_viewer_needs_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    """A clear message when neuroglancer is not installed."""
    monkeypatch.setitem(sys.modules, "neuroglancer", None)
    with pytest.raises(ViewerError, match=r"\[live\]"):
        LiveViewer()


# --- CLI -----------------------------------------------------------------------------------


def test_cli_link_expand(capsys: pytest.CaptureFixture[str]) -> None:
    """``ngw link expand`` prints a summary or the full state."""
    link = "https://ng/#!" + quote(json.dumps({"layers": [{"name": "a", "type": "image"}]}))
    assert main(["link", "expand", link]) == 0
    assert json.loads(capsys.readouterr().out)["layers"][0]["name"] == "a"
    assert main(["link", "expand", link, "--json"]) == 0
    assert "pointer" not in json.loads(capsys.readouterr().out)
    assert main(["link", "expand", "https://ng/#!x"]) == 1


def test_cli_render_share(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--share`` uses the configured store, says when none is set, and rejects bad prefixes."""
    args = [
        "recipe",
        "render",
        str(HCR),
        "cell",
        "-p",
        "mouse=800792",
        "-p",
        "cell_id=4",
        "-p",
        "round=R2",
        "--offline",
        "--share",
    ]
    monkeypatch.delenv("NGW_LINK_STORE", raising=False)
    assert main(args) == 0
    assert "NGW_LINK_STORE is not set" in capsys.readouterr().err
    s3 = FakeS3()
    monkeypatch.setattr(cli, "store_from_env", lambda: S3LinkStore("s3://b/p/", client=s3))
    assert main([*args, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["url"].endswith(s3.puts[0]["Key"])
    monkeypatch.setattr(cli, "store_from_env", links_module.store_from_env)
    monkeypatch.setenv("NGW_LINK_STORE", "bucket/no-scheme")
    assert main(args) == 1
    assert "must look like s3://" in capsys.readouterr().err


def test_cli_view(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """``ngw view`` serves a recipe or a link, and reports bad input without starting."""
    shown: list[dict[str, Any]] = []
    opened: list[str] = []

    class FakeViewer:
        """Stands in for the live viewer."""

        url = "http://127.0.0.1:1/v/x/"

        def __init__(self, bind: str, port: int) -> None:
            """Check the serving options."""
            assert (bind, port) == ("0.0.0.0", 9000)  # noqa: S104

        def show(self, state: dict[str, Any]) -> None:
            """Record the state.

            Parameters
            ----------
            state : dict
                State shown.
            """
            shown.append(state)

    monkeypatch.setattr(cli, "LiveViewer", FakeViewer)
    monkeypatch.setattr(cli, "_wait_forever", lambda: None)
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    serve = ["--bind", "0.0.0.0", "--port", "9000"]  # noqa: S104
    recipe = [
        "view",
        str(HCR),
        "cell",
        "-p",
        "mouse=800792",
        "-p",
        "cell_id=999999",
        "-p",
        "round=R2",
        "--offline",
    ]
    assert main([*recipe, *serve, "--open"]) == 0
    out = capsys.readouterr()
    assert "viewer: http://127.0.0.1:1/v/x/" in out.out and "warning:" in out.err
    assert opened == [FakeViewer.url] and shown[0]["layers"]
    link = "https://ng/#!" + quote(json.dumps({"layers": []}))
    assert main(["view", "--link", link, *serve]) == 0
    assert shown[1] == {"layers": []}
    assert main(["view", "--link", "https://ng/#!x"]) == 1
    assert main(["view"]) == 2
    assert main(["view", str(HCR), "cell", "-p", "oops"]) == 2

    def no_live(*_: object) -> None:
        """Simulate a missing extra.

        Raises
        ------
        ViewerError
            Always.
        """
        raise ViewerError("needs the live extra")

    monkeypatch.setattr(cli, "LiveViewer", no_live)
    assert main(["view", "--link", link]) == 1
    assert "needs the live extra" in capsys.readouterr().err


def test_wait_forever_stops_on_ctrl_c(monkeypatch: pytest.MonkeyPatch) -> None:
    """The serve loop ends cleanly on Ctrl+C."""

    def interrupt(_: float) -> None:
        """Simulate Ctrl+C.

        Raises
        ------
        KeyboardInterrupt
            Always.
        """
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.time, "sleep", interrupt)
    cli._wait_forever()


def test_live_viewer_edit_keys_and_status(live: LiveViewer) -> None:
    """Edits are atomic and retried; key bindings and status messages reach the config."""
    live.show({"layers": [], "layout": "xy"})
    assert live.edit(lambda s: {**s, "layout": "yz"})["layout"] == "yz"
    copy_ = live.state
    copy_["layout"] = "changed"
    assert live.state["layout"] == "yz"  # callers get copies

    attempts: list[int] = []

    def racing(state: dict[str, Any]) -> dict[str, Any]:
        """Lose the first race against a browser edit.

        Parameters
        ----------
        state : dict
            State to change.

        Returns
        -------
        dict
            New state.
        """
        attempts.append(1)
        if len(attempts) == 1:
            live._viewer.set_state(live._ng.ViewerState(json_data={**live.state, "layout": "xz"}))
        return {**state, "layout": "3d"}

    live.edit(racing)
    assert len(attempts) == 2 and live.state["layout"] == "3d"

    def always_racing(state: dict[str, Any]) -> dict[str, Any]:
        """Lose every race.

        Parameters
        ----------
        state : dict
            State to change.

        Returns
        -------
        dict
            The state unchanged.
        """
        attempts.append(1)
        layout = f"xy-{len(attempts)}"
        live._viewer.set_state(live._ng.ViewerState(json_data={**live.state, "layout": layout}))
        return state

    with pytest.raises(ViewerError, match="kept changing"):
        live.edit(always_racing)

    got: list[int] = []
    live.bind_key("alt+digit1", "ngw-test", lambda action: got.append(1))
    live.bind_key("alt+digit1", "ngw-test", lambda action: got.append(2))
    live._viewer.actions.invoke("ngw-test", {"viewerState": {}})
    assert got == [2]
    assert live._viewer.config_state.state.input_event_bindings.viewer["alt+digit1"] == "ngw-test"
    live.set_status("k", "hello")
    assert live._viewer.config_state.state.status_messages["k"] == "hello"
    live.set_status("k", None)
    assert "k" not in live._viewer.config_state.state.status_messages
    time.sleep(3 * NUDGE_DELAY_S)  # let the edits' own nudges finish
    before = live._viewer.config_state.state.source_generations.get(NUDGE_KEY, 0)
    live._nudge()
    assert live._viewer.config_state.state.source_generations[NUDGE_KEY] == before + 1


# --- headless screenshots ------------------------------------------------------------------


class FakePage:
    """A browser page whose viewer reports the given states, then the last one forever."""

    def __init__(self, infos: list[dict[str, Any] | None], pause: float = 0.0) -> None:
        """Store the states to report."""
        self.infos = infos
        self.pause = pause
        self.waits: list[float] = []

    def set_default_timeout(self, ms: float) -> None:
        """Accept a timeout."""

    def goto(self, url: str) -> None:
        """Accept a URL."""

    def evaluate(self, _: str) -> dict[str, Any] | None:
        """Report the next state.

        Returns
        -------
        dict or None
            Viewer info.
        """
        return self.infos.pop(0) if len(self.infos) > 1 else self.infos[0]

    def wait_for_timeout(self, ms: float) -> None:
        """Record a wait."""
        self.waits.append(ms)
        time.sleep(self.pause)

    def screenshot(self, path: str, timeout: float) -> None:  # noqa: ARG002
        """Write a stand-in PNG."""
        Path(path).write_bytes(b"png")


def fake_launch(page: FakePage, closed: list[str]) -> Any:  # noqa: ANN401
    """Build a launcher handing out one page and recording shutdown.

    Parameters
    ----------
    page : FakePage
        The page.
    closed : list[str]
        Gets "browser" and "driver" as they stop.

    Returns
    -------
    Any
        A ``launch(channel)`` function.
    """
    browser = SimpleNamespace(
        new_page=lambda viewport: page, close=lambda: closed.append("browser")
    )
    driver = SimpleNamespace(stop=lambda: closed.append("driver"))
    return lambda channel: (driver, browser)


def test_capture_waits_for_ready(tmp_path: Path) -> None:
    """A view is captured once ready; a slow one when time is up; a blank page is an error."""
    layers = [{"name": "a", "visible": True}]
    closed: list[str] = []
    page = FakePage([None, {"ready": False, "layers": []}, {"ready": True, "layers": layers}])
    info = headless.capture("u", tmp_path / "s" / "a.png", launch=fake_launch(page, closed))
    assert (info["ready"], info["layers"], page.waits) == (True, layers, [500, 500, 1000])
    assert (tmp_path / "s" / "a.png").read_bytes() == b"png"
    assert closed == ["browser", "driver"]
    slow = FakePage([{"ready": False, "layers": []}], pause=0.02)
    info = headless.capture("u", tmp_path / "b.png", timeout=0.05, launch=fake_launch(slow, []))
    assert info["ready"] is False
    with pytest.raises(ViewerError, match="no Neuroglancer viewer"):
        headless.capture("u", tmp_path / "c.png", timeout=0, launch=fake_launch(page, closed))
    assert closed[-2:] == ["browser", "driver"]


def test_launch_reports_missing_or_broken_browsers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing Playwright and a browser that won't start are explained."""
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(ViewerError, match="pip install playwright"):
        headless._launch("chrome")
    stopped: list[bool] = []

    def launch(channel: str, headless: bool, args: list[str]) -> str:
        """Start a browser, except Edge.

        Parameters
        ----------
        channel : str
            Browser.
        headless : bool
            Headless flag.
        args : list[str]
            Browser arguments.

        Returns
        -------
        str
            A stand-in browser.

        Raises
        ------
        RuntimeError
            For Edge.
        """
        assert headless and args == headless_args
        if channel == "msedge":
            raise RuntimeError("not installed")
        return "browser"

    headless_args = headless.CHROME_ARGS
    driver = SimpleNamespace(
        chromium=SimpleNamespace(launch=launch), stop=lambda: stopped.append(True)
    )
    fake = SimpleNamespace(sync_playwright=lambda: SimpleNamespace(start=lambda: driver))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake)
    assert headless._launch("chrome") == (driver, "browser")
    with pytest.raises(ViewerError, match="can't start headless msedge: not installed"):
        headless._launch("msedge")
    assert stopped == [True]


def test_capture_isolated(tmp_path: Path) -> None:
    """The capture runs in a child process; failures and overruns become errors."""
    calls: list[list[str]] = []

    def run(cmd: list[str], **kw: Any) -> SimpleNamespace:  # noqa: ANN401
        """Pretend to run the child.

        Parameters
        ----------
        cmd : list[str]
            Command.
        **kw : Any
            ``subprocess.run`` options.

        Returns
        -------
        SimpleNamespace
            Result.

        Raises
        ------
        subprocess.TimeoutExpired
            For the URL "hang".
        """
        calls.append(cmd)
        url = cmd[3]
        if url == "hang":
            raise headless.subprocess.TimeoutExpired(cmd, kw["timeout"])
        if url == "fail":
            return SimpleNamespace(returncode=1, stderr="trace\nerror: boom\n", stdout="")
        if url == "silent":
            return SimpleNamespace(returncode=3, stderr="", stdout="")
        return SimpleNamespace(returncode=0, stdout='{"ready": true}', stderr="")

    out = tmp_path / "a.png"
    assert headless.capture_isolated("ok", out, (10, 20), 5, run=run) == {"ready": True}
    assert calls[0][-3:] == ["10x20", "5", "chrome"]
    with pytest.raises(ViewerError, match="killed after 65 s"):
        headless.capture_isolated("hang", out, timeout=5, run=run)
    with pytest.raises(ViewerError, match="error: boom"):
        headless.capture_isolated("fail", out, run=run)
    with pytest.raises(ViewerError, match=r"failed \(3\)"):
        headless.capture_isolated("silent", out, run=run)


def test_headless_main(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The child process prints the capture as JSON, or the error."""
    seen: list[tuple[Any, ...]] = []

    def capture(url: str, out: Path, size: tuple[int, int], timeout: float, channel: str) -> dict:
        """Record the call.

        Parameters
        ----------
        url : str
            URL.
        out : Path
            PNG.
        size : tuple[int, int]
            Window.
        timeout : float
            Seconds.
        channel : str
            Browser.

        Returns
        -------
        dict
            Info.

        Raises
        ------
        ViewerError
            For the URL "bad".
        """
        if url == "bad":
            raise ViewerError("nothing there")
        seen.append((url, out, size, timeout, channel))
        return {"ready": True}

    monkeypatch.setattr(headless, "capture", capture)
    png = str(tmp_path / "a.png")
    assert headless.main(["u", png, "30x40", "7", "msedge"]) == 0
    assert seen == [("u", Path(png), (30, 40), 7.0, "msedge")]
    assert json.loads(capsys.readouterr().out) == {"ready": True}
    assert headless.main(["bad", png, "30x40", "7", "chrome"]) == 1
    assert "error: nothing there" in capsys.readouterr().err


def test_cli_shot(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """``ngw shot`` serves the view, captures it headless and reports timeouts and failures."""
    shown: list[dict[str, Any]] = []
    results: list[dict[str, Any] | Exception] = [
        {"ready": True},
        {"ready": False},
        ViewerError("browser gone"),
    ]

    class FakeViewer:
        """Stands in for the live viewer."""

        url = "http://127.0.0.1:1/v/x/"

        def __init__(self, bind: str, port: int) -> None:
            """Accept serving options."""

        def show(self, state: dict[str, Any]) -> None:
            """Record the state.

            Parameters
            ----------
            state : dict
                State shown.
            """
            shown.append(state)

    def capture(url: str, out: Path, size: tuple[int, int], timeout: float, channel: str) -> dict:
        """Return the next result.

        Parameters
        ----------
        url : str
            URL.
        out : Path
            PNG.
        size : tuple[int, int]
            Window.
        timeout : float
            Seconds.
        channel : str
            Browser.

        Returns
        -------
        dict
            Info; raises the next result instead when it's an error.
        """
        assert (url, size, timeout, channel) == (FakeViewer.url, (300, 200), 9.0, "msedge")
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(cli, "LiveViewer", FakeViewer)
    monkeypatch.setattr(headless, "capture_isolated", capture)
    link = "https://ng/#!" + quote(json.dumps({"layers": []}))
    args = ["shot", "--link", link, "--out", str(tmp_path / "a.png")]
    args += ["--size", "300X200", "--timeout", "9", "--browser", "msedge"]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == {"ready": True, "warnings": []}
    assert shown == [{"layers": []}]
    assert main(args) == 4
    assert main(args) == 1
    assert "browser gone" in capsys.readouterr().err
    assert main(["shot"]) == 2
