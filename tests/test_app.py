"""Tests for the workbench app server (live viewer + atlas tabs)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from neuroglancer_workbench import cli
from neuroglancer_workbench.app import server as app_server
from neuroglancer_workbench.app.chat import ChatAgent
from neuroglancer_workbench.app.server import AppServer
from neuroglancer_workbench.atlas.page import DATA_FILE, build_page
from neuroglancer_workbench.cli import main
from neuroglancer_workbench.workbench import WorkbenchError


class FakeWorkbench:
    """Stands in for the workbench: a viewer that may be missing and links that may fail."""

    def __init__(self, viewer: bool = True) -> None:
        """Start with no view.

        Parameters
        ----------
        viewer : bool
            Whether the live viewer is available.
        """
        self.viewer = viewer
        self.opened: list[str] = []

    def open_viewer(self) -> dict[str, Any]:
        """Return the viewer address.

        Returns
        -------
        dict
            ``viewer_url``.

        Raises
        ------
        WorkbenchError
            Without a viewer.
        """
        if not self.viewer:
            raise WorkbenchError("neuroglancer is not installed")
        return {"viewer_url": "http://127.0.0.1:1/v/x/"}

    def get_view(self) -> dict[str, Any]:
        """Summarise the current view.

        Returns
        -------
        dict
            Summary.

        Raises
        ------
        WorkbenchError
            Before anything is opened.
        """
        if not self.opened:
            raise WorkbenchError("there is no view yet")
        return {"layers": [{"name": "a"}]}

    def view_label(self) -> str | None:
        """Name the current view.

        Returns
        -------
        str or None
            Always None here.
        """
        return None

    def open_link(self, url: str) -> dict[str, Any]:
        """Open a link.

        Parameters
        ----------
        url : str
            Link.

        Returns
        -------
        dict
            Summary and viewer address (or warning).

        Raises
        ------
        WorkbenchError
            For links containing "bad".
        """
        if "bad" in url:
            raise WorkbenchError("can't read the state")
        self.opened.append(url)
        where = {"viewer_url": "v"} if self.viewer else {"viewer_warning": "no viewer"}
        return {"summary": {"layers": []}, "pointer": None, **where}

    def current_state(self) -> dict[str, Any]:
        """Return the current state.

        Returns
        -------
        dict
            State.

        Raises
        ------
        WorkbenchError
            Before anything is opened.
        """
        if not self.opened:
            raise WorkbenchError("there is no view yet")
        return {"layers": [{"name": "a"}]}

    def share(self) -> dict[str, Any]:
        """Make a link to the current view.

        Returns
        -------
        dict
            ``url``, ``short`` and ``warnings``.
        """
        self.current_state()
        return {"url": "https://ng/#!{}", "short": False, "warnings": ["long"]}

    def project_cards(self) -> list[dict[str, Any]]:
        """List project cards.

        Returns
        -------
        list[dict]
            One card.
        """
        return [{"id": "p", "name": "P"}]

    def project_sources(self, project: str) -> list[dict[str, str]]:
        """Return a project's files.

        Parameters
        ----------
        project : str
            Pack id.

        Returns
        -------
        list[dict]
            One file.

        Raises
        ------
        WorkbenchError
            For unknown projects.
        """
        if project != "p":
            raise WorkbenchError(f"unknown project '{project}'")
        return [{"title": "project.yaml", "text": "id: p"}]


def call(app: AppServer, path: str, body: Any = None, raw: bytes | None = None) -> tuple[int, Any]:  # noqa: ANN401
    """Request a path from a running app.

    Parameters
    ----------
    app : AppServer
        Running app.
    path : str
        Path (without the leading slash).
    body : Any
        JSON body for a POST.
    raw : bytes or None
        Raw POST body.

    Returns
    -------
    tuple[int, Any]
        Status and parsed JSON (or text for HTML).
    """
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    request = urllib.request.Request(app.url + path, data=data)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            status, payload, kind = (
                response.status,
                response.read(),
                response.headers["Content-Type"],
            )
    except urllib.error.HTTPError as err:
        status, payload, kind = err.code, err.read(), err.headers["Content-Type"]
    if "json" in kind:
        return status, json.loads(payload)
    return status, payload.decode("utf-8") if kind.startswith("text/") else payload


@pytest.fixture
def site(tmp_path: Path) -> Path:
    """Build a one-point atlas site.

    Parameters
    ----------
    tmp_path : Path
        Temporary folder.

    Returns
    -------
    Path
        Site folder.
    """
    rows = [{"name": "A", "views": "[]", "ng_url": "https://ng/#!s3://b/a.json", "x_all": 0.5,
             "y_all": 0.5}]  # fmt: skip
    folder = tmp_path / "site"
    build_page(folder, rows, "pca")
    (folder / "thumbs").mkdir()
    (folder / "thumbs" / "a.png").write_bytes(b"\x89PNG")
    (tmp_path / "secret.txt").write_text("no")
    return folder


def test_app_routes(site: Path) -> None:
    """Shell, status, atlas page and files, opening links, and errors."""
    workbench = FakeWorkbench()
    app = AppServer(workbench, site).start()
    try:
        status, page = call(app, "")
        assert status == 200 and "Neuroglancer workbench" in page
        status, info = call(app, "api/status")
        assert info == {"atlas": True, "current": None, "view": None,
                        "viewer_url": "http://127.0.0.1:1/v/x/"}  # fmt: skip
        status, atlas = call(app, "atlas/")
        assert status == 200 and "const EMBEDDED" in atlas and '"name":"A"' in atlas
        assert call(app, "atlas/index.html")[1] == atlas  # rendered once, then cached
        assert call(app, "atlas/thumbs/a.png")[0] == 200
        assert call(app, "atlas/../secret.txt")[0] == 404
        assert call(app, "atlas/%2e%2e/secret.txt")[0] == 404
        assert call(app, "nowhere")[0] == 404
        status, out = call(app, "api/open", {"url": "https://ng/#!x", "name": "A"})
        assert status == 200 and out == {"viewer_url": "v", "summary": {"layers": []}}
        assert call(app, "api/status")[1]["current"] == {"name": "A", "url": "https://ng/#!x"}
        assert call(app, "api/status")[1]["view"] == {"layers": [{"name": "a"}]}
        status, out = call(app, "api/open", {"url": "bad"})
        assert status == 422 and "can't read" in out["error"]
        assert call(app, "api/open", raw=b"not json")[0] == 400
        assert call(app, "api/open", raw=b"")[0] == 400  # no url
        assert call(app, "api/open", {"url": 3})[0] == 400
        assert call(app, "api/other", {})[0] == 404
        assert call(app, "api/projects") == (200, [{"id": "p", "name": "P"}])
        assert call(app, "api/projects/p/sources")[1][0]["text"] == "id: p"
        status, out = call(app, "api/projects/q/sources")
        assert status == 404 and "unknown project" in out["error"]
    finally:
        app.close()


def test_bring_your_own_link(site: Path) -> None:
    """Pasted links, pointers and state JSON open; the current view exports as link and state."""
    assert app_server.as_link(" https://ng/#!s3://b/x.json ") == "https://ng/#!s3://b/x.json"
    assert app_server.as_link("s3://b/view.json").endswith("/#!s3://b/view.json")
    assert app_server.as_link("https://h/state.json").endswith("/#!https://h/state.json")
    assert app_server.as_link('{"layers": []}').split("#!", 1)[1].startswith("%7B")
    with pytest.raises(WorkbenchError, match="valid state JSON"):
        app_server.as_link("{nope")
    workbench = FakeWorkbench()
    app = AppServer(workbench, site).start()
    try:
        status, out = call(app, "api/export")
        assert status == 422 and "no view" in out["error"]
        status, _ = call(app, "api/open", {"url": '{"layers": [{"name": "a"}]}'})
        assert status == 200 and "#!" in workbench.opened[-1]
        assert call(app, "api/open", {"url": "{bad"})[0] == 422
        status, out = call(app, "api/export")
        assert status == 200 and out["url"] == "https://ng/#!{}" and out["chars"] == 15
        assert out["state"] == {"layers": [{"name": "a"}]} and out["name"] == "view"
    finally:
        app.close()


def test_app_limits_and_fallbacks(site: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Large bodies are refused; a site without atlas.json serves its page; no viewer, no atlas."""
    monkeypatch.setattr(app_server, "MAX_BODY", 10)
    (site / DATA_FILE).unlink()
    app = AppServer(FakeWorkbench(viewer=False), site).start()
    try:
        assert call(app, "api/open", {"url": "https://long/#!x"})[0] == 413
        assert "const EMBEDDED" in call(app, "atlas/index.html")[1]
        info = call(app, "api/status")[1]
        assert info["viewer_error"] == "neuroglancer is not installed"
        monkeypatch.setattr(app_server, "MAX_BODY", 10_000)
        assert call(app, "api/open", {"url": "x"})[1]["viewer_warning"] == "no viewer"
    finally:
        app.close()
    empty = AppServer(FakeWorkbench(), None)
    assert not empty.has_atlas()
    empty.close()


def visit(app: AppServer, path: str, body: Any = None, cookie: str = "") -> tuple[int, Any, str]:  # noqa: ANN401
    """Request a path as a browser with (or without) the login cookie.

    Parameters
    ----------
    app : AppServer
        Running app.
    path : str
        Path (without the leading slash).
    body : Any
        JSON body for a POST.
    cookie : str
        ``Cookie`` header.

    Returns
    -------
    tuple[int, Any, str]
        Status, parsed JSON (or page text) and the ``Set-Cookie`` header ("" when none).
    """
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(app.url + path, data=data, headers={"Cookie": cookie})
    try:
        response = urllib.request.urlopen(request, timeout=10)
    except urllib.error.HTTPError as err:
        response = err
    with response:
        payload, kind = response.read(), response.headers["Content-Type"]
        status, sets = response.getcode(), response.headers.get("Set-Cookie") or ""
    return status, json.loads(payload) if "json" in kind else payload.decode("utf-8"), sets


def test_login_sessions(site: Path) -> None:
    """With login, each name gets its own session; without the cookie, pages and API refuse."""
    made: list[FakeWorkbench] = []

    def new_session() -> tuple[FakeWorkbench, ChatAgent]:
        """Make a user's session.

        Returns
        -------
        tuple
            Workbench and chat.
        """
        made.append(FakeWorkbench())
        return made[-1], ChatAgent(made[-1])

    app = AppServer(FakeWorkbench(), site, new_session=new_session).start()
    try:
        status, page, _ = visit(app, "")  # redirected to the form
        assert status == 200 and "Enter your name" in page and not made
        assert visit(app, "api/status")[:2] == (401, {"error": "log in first", "login": True})
        assert visit(app, "api/chat/reset", {})[0] == 401
        assert visit(app, "api/status", cookie="ngw_user=Not Valid")[0] == 401
        assert visit(app, "api/projects")[0] == 200 and visit(app, "atlas/")[0] == 200
        assert visit(app, "api/login", {"name": "no spaces"})[0] == 400
        assert visit(app, "api/login", {"name": 3})[0] == 400
        status, out, sets = visit(app, "api/login", {"name": " @Jane.Doe "})
        assert out == {"user": "jane.doe"} and "ngw_user=jane.doe;" in sets and "HttpOnly" in sets
        jane, bob = "ngw_user=jane.doe", "ngw_user=bob"
        assert visit(app, "api/login", {"name": "bob"})[1] == {"user": "bob"} and len(made) == 2
        assert visit(app, "api/open", {"url": "https://ng/#!x", "name": "A"}, jane)[0] == 200
        assert visit(app, "api/status", cookie=jane)[1]["current"]["name"] == "A"
        mine = visit(app, "api/status", cookie=bob)[1]
        assert mine["current"] is None and mine["user"] == "bob"
        assert visit(app, "api/login", {"name": "jane.doe"})[0] == 200 and len(made) == 2
        assert "Neuroglancer workbench" in visit(app, "", cookie=jane)[1]
        assert visit(app, "api/chat", cookie=jane)[0] == 200
        assert visit(app, "api/export", cookie=bob)[0] == 422  # bob has no view
        assert "Max-Age=0" in visit(app, "api/logout", {}, jane)[2]
    finally:
        app.close()
    single = AppServer(FakeWorkbench(), site).start()
    try:
        assert visit(single, "login")[0] == 404 and visit(single, "api/login", {})[0] == 404
    finally:
        single.close()


def test_serve_forever(site: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``serve_forever`` opens the browser and closes the socket when serving ends."""
    opened: list[str] = []
    monkeypatch.setattr(app_server.webbrowser, "open", opened.append)
    app = AppServer(FakeWorkbench(), site)
    monkeypatch.setattr(app.httpd, "serve_forever", lambda: None)
    app.serve_forever(open_browser=True)
    assert opened == [app.url]


def test_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """``ngw app`` serves until stopped; ``ngw mcp --app`` serves the app beside MCP."""
    served: list[tuple] = []

    class App:
        """Stands in for AppServer."""

        url = "http://127.0.0.1:9/"

        def __init__(self, workbench: Any, site: Path, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
            """Record the arguments."""
            served.append((site, *args, *kwargs.values()))

        def serve_forever(self, open_browser: bool = False) -> None:
            """Return at once."""
            served.append(("forever", open_browser))

        def start(self) -> App:
            """Pretend to start.

            Returns
            -------
            App
                This app.
            """
            served.append("start")
            return self

        def close(self) -> None:
            """Pretend to stop."""
            served.append("close")

    monkeypatch.setattr(app_server, "AppServer", App)
    monkeypatch.setattr(ChatAgent, "warm", lambda self: served.append("warm"))
    monkeypatch.setenv("NGW_CACHE_DIR", str(tmp_path))
    assert main(["app", "--port", "0", "--open", "--key-env", "NGW_NO_KEY"]) == 0
    assert served[0] == "warm"
    assert served[1][:3] == (tmp_path / "ngw-atlas" / "site", "127.0.0.1", 0)
    assert isinstance(served[1][3], ChatAgent) and served[1][3].settings.key_source == "not set"
    assert served[2] == ("forever", True) and "workbench app:" in capsys.readouterr().out
    served.clear()
    assert main(["app", "--login", "--key-env", "NGW_NO_KEY"]) == 0
    maker = served[0][-1]  # new_session, passed by keyword
    workbench, agent = maker()
    assert isinstance(agent, ChatAgent) and agent.workbench is workbench

    import neuroglancer_workbench.server as mcp_server

    monkeypatch.setattr(mcp_server, "serve", lambda workbench, transport: served.append(transport))
    served.clear()
    assert main(["mcp", "--app", "--atlas", str(tmp_path / "a")]) == 0
    assert served[0] == "warm" and served[1][:2] == (tmp_path / "a" / "site", 8771)
    assert served[2:] == ["start", "stdio", "close"]
    assert "workbench app:" in capsys.readouterr().err
    served.clear()
    assert main(["mcp"]) == 0 and served == ["stdio"]
    monkeypatch.setenv("NGW_LINK_STORE", "not-a-store")
    assert main(["app"]) == 1
    assert main(["mcp"]) == 1
    assert cli._atlas_dir("x") == Path("x")


def test_session_viewer_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``--bind 0.0.0.0 --viewer-port N`` puts the live viewer where remote users reach it."""
    monkeypatch.setattr(cli, "LiveViewer", lambda bind, port, public_url: (bind, port, public_url))
    monkeypatch.delenv("NGW_VIEWER_PUBLIC_URL", raising=False)
    args = cli.build_parser().parse_args([
        "app",
        "--atlas",
        str(tmp_path),
        "--bind",
        "0.0.0.0",
        "--viewer-port",
        "8772",
    ])
    assert cli._session(args)._viewer_factory() == ("0.0.0.0", 8772, None)
    monkeypatch.setenv("NGW_VIEWER_PUBLIC_URL", "http://vm:8080")
    args = cli.build_parser().parse_args(["app", "--atlas", str(tmp_path)])
    assert cli._session(args)._viewer_factory() == ("127.0.0.1", 0, "http://vm:8080")
    mcp = cli.build_parser().parse_args(["mcp", "--atlas", str(tmp_path)])
    assert cli._session(mcp)._viewer_factory() == ("127.0.0.1", 0, None)


def test_static_export(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """``ngw app --export`` writes the static shell, a remote atlas page and the projects."""
    out = tmp_path / "site"
    packs = str(Path(__file__).parent / "packs" / "projects")
    assert (
        main([
            "app",
            "--export",
            str(out),
            "--packs",
            packs,
            "--atlas-url",
            "https://b.example/atlas",
        ])
        == 0
    )
    assert "2 projects" in capsys.readouterr().out
    shell = (out / "index.html").read_text("utf-8")
    assert '"atlas_url": "https://b.example/atlas"' in shell and "/*__NGW_STATIC__*/" not in shell
    atlas = (out / "atlas" / "index.html").read_text("utf-8")
    assert 'const REMOTE = "https://b.example/atlas/"' in atlas and "let DATA = null" in atlas
    cards = json.loads((out / "projects.json").read_text("utf-8"))
    assert [c["id"] for c in cards] == ["hcr_ctl", "p3"]
    assert json.loads((out / "projects" / "p3.json").read_text("utf-8"))[0]["group"] == "assistant"
    assert (out / ".nojekyll").exists()
