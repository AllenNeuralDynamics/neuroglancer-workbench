"""The workbench app: one local page with tabs for the live viewer and the link atlas.

``AppServer`` wraps a :class:`~neuroglancer_workbench.workbench.Workbench`, so it can run on its
own (``ngw app``) or inside the MCP server (``ngw mcp --app``). Either way the page, the agent
and Python share one live viewer: picking a dataset in the atlas opens it there, and views the
agent builds show up in the Viewer tab.

Routes:

- ``/``: the app shell (``app.html``).
- ``/atlas/…``: the atlas site built by ``ngw atlas build``.
- ``GET /api/status``: viewer address (or why it is unavailable), atlas availability, and
  a summary of the current view.
- ``POST /api/open`` ``{"url": …, "name": …}``: open a Neuroglancer link in the live viewer
  (also a bare ``s3://`` state pointer or the state JSON).
- ``GET /api/export``: a link to the current view (short when ``NGW_LINK_STORE`` is set), its
  length and the state JSON, for copying or downloading.
- ``GET /api/projects``: a card per project pack (recipes, example calls and prompts, authors).
- ``GET /api/projects/<id>/sources``: the pack's files and what the assistant is told about it.
- ``GET /api/chat``: transcript, usage and settings of the chat.
- ``POST /api/chat/send`` ``{"message": …, "context": {…}}``: run a chat turn; the reply
  streams back as server-sent events (see :mod:`neuroglancer_workbench.app.chat`).
- ``POST /api/chat/stop``, ``/api/chat/reset``, ``/api/chat/settings``.
"""

from __future__ import annotations

import json
import queue
import threading
import webbrowser
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from neuroglancer_workbench.app.atlas_page import DATA_FILE, render_page
from neuroglancer_workbench.app.chat import ChatAgent
from neuroglancer_workbench.atlas.query import AtlasError
from neuroglancer_workbench.engine.state import state_url
from neuroglancer_workbench.workbench import Workbench, WorkbenchError

MAX_BODY = 1_000_000  # bytes; inline Neuroglancer links can be long, but not this long


def as_link(text: str) -> str:
    """Turn pasted text into a Neuroglancer link.

    Parameters
    ----------
    text : str
        A Neuroglancer link, a bare ``s3://``/``gs://``/``https://…json`` pointer to a state
        file, or state JSON.

    Returns
    -------
    str
        A link ``open_link`` reads.

    Raises
    ------
    WorkbenchError
        If the text starts like JSON but doesn't parse.
    """
    text = text.strip()
    if text.startswith("{"):
        try:
            return state_url(json.loads(text))
        except ValueError as err:
            raise WorkbenchError(f"that isn't valid state JSON: {err}") from None
    pointer = text.startswith(("s3://", "gs://")) or (
        text.startswith(("http://", "https://")) and "#" not in text and text.endswith(".json")
    )
    if pointer:
        return state_url({}).split("#!", 1)[0] + "#!" + text
    return text


class AppServer:
    """Serve the app for one workbench session.

    Parameters
    ----------
    workbench : Workbench
        The session whose live viewer the page drives.
    atlas_site : Path or None
        Folder holding the atlas page (``<atlas dir>/site``); None or missing hides the tab.
    bind : str
        Address to listen on.
    port : int
        Port (0 picks a free one).
    chat : ChatAgent or None
        The chat agent; a default one (key from ``ANTHROPIC_API_KEY``) when None.
    """

    def __init__(
        self,
        workbench: Workbench,
        atlas_site: Path | None,
        bind: str = "127.0.0.1",
        port: int = 0,
        chat: ChatAgent | None = None,
    ) -> None:
        """Bind the HTTP server (requests are served once ``start`` or ``serve_forever`` runs)."""
        self.workbench = workbench
        self.atlas_site = Path(atlas_site) if atlas_site else None
        self.chat = chat or ChatAgent(workbench)
        self.current: dict[str, Any] | None = None  # what the app last opened
        self._page: tuple[int, bytes] | None = None  # rendered atlas page, by data mtime
        self.httpd = ThreadingHTTPServer((bind, port), _handler(self))
        self._thread: threading.Thread | None = None

    def chat_stop(self) -> dict[str, Any]:
        """Stop the running chat turn.

        Returns
        -------
        dict
            ``{"stopping": bool}``: whether a turn was running.
        """
        busy = self.chat.busy
        self.chat.stop()
        return {"stopping": busy}

    def chat_reset(self) -> dict[str, Any]:
        """Start a new conversation.

        Returns
        -------
        dict
            The chat state.
        """
        self.chat.reset()
        return self.chat.state()

    @property
    def url(self) -> str:
        """Address of the app.

        Returns
        -------
        str
            ``http://host:port/``.
        """
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/"

    def has_atlas(self) -> bool:
        """Return whether an atlas page has been built.

        Returns
        -------
        bool
            True when the site holds ``atlas.json`` or ``index.html``.
        """
        return self.atlas_site is not None and any(
            (self.atlas_site / f).is_file() for f in (DATA_FILE, "index.html")
        )

    def atlas_page(self) -> bytes | None:
        """Render the atlas page with the current template, from ``atlas.json``.

        Returns
        -------
        bytes or None
            The page; None when the site has no ``atlas.json`` (then its ``index.html`` is served
            as built).
        """
        data = self.atlas_site / DATA_FILE
        if not data.is_file():
            return None
        stamp = data.stat().st_mtime_ns
        if self._page is None or self._page[0] != stamp:
            self._page = (stamp, render_page(data.read_text("utf-8")).encode("utf-8"))
        return self._page[1]

    def status(self) -> dict[str, Any]:
        """Describe the app's state for the page.

        Returns
        -------
        dict
            ``viewer_url`` (or ``viewer_error``), ``atlas``, ``current`` (what the app opened)
            and ``view`` (summary of the current view, or None).
        """
        out: dict[str, Any] = {"atlas": self.has_atlas(), "current": self.current, "view": None}
        label = self.workbench.view_label()
        if label and (not self.current or self.current.get("name") != label):
            out["current"] = {"name": label}
        try:
            out["viewer_url"] = self.workbench.open_viewer()["viewer_url"]
        except WorkbenchError as err:
            out["viewer_error"] = str(err)
        try:
            out["view"] = self.workbench.get_view()
        except WorkbenchError:
            pass
        return out

    def open(self, url: str, name: str | None = None) -> dict[str, Any]:
        """Open a Neuroglancer link in the live viewer.

        Parameters
        ----------
        url : str
            Neuroglancer link (inline state or pointer), a bare ``s3://``/``gs://`` pointer to a
            state file, or the state JSON itself.
        name : str or None
            Dataset name, shown in the app's header.

        Returns
        -------
        dict
            ``viewer_url`` (or ``viewer_warning``) and the view ``summary``.
        """
        url = as_link(url)
        result = self.workbench.open_link(url)
        self.current = {"name": name, "url": url}
        out = {k: result[k] for k in ("viewer_url", "viewer_warning") if k in result}
        return {**out, "summary": result["summary"]}

    def export(self) -> dict[str, Any]:
        """Return a link to the current view (with the user's edits) and its state.

        Returns
        -------
        dict
            ``url`` (short when a link store is configured), ``short``, ``warnings``,
            ``chars`` (link length), ``name`` (for a file name) and ``state``.
        """
        shared = self.workbench.share()
        name = (self.current or {}).get("name") or self.workbench.view_label() or "view"
        return {
            **shared,
            "chars": len(shared["url"]),
            "name": name,
            "state": self.workbench.current_state(),
        }

    def open_dataset(self, name: str) -> dict[str, Any]:
        """Open an atlas dataset's best view in the live viewer.

        Parameters
        ----------
        name : str
            Dataset name (or a unique part).

        Returns
        -------
        dict
            The dataset, ``viewer_url`` (or ``viewer_warning``) and the view ``summary``.
        """
        result = self.workbench.open_dataset(name)
        self.current = {"name": result["dataset"]["name"], "url": result["url"]}
        keep = ("dataset", "viewer_url", "viewer_warning", "summary")
        return {k: result[k] for k in keep if k in result}

    def start(self) -> AppServer:
        """Serve in a background thread (for use inside another server, e.g. MCP).

        Returns
        -------
        AppServer
            This server.
        """
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def serve_forever(self, open_browser: bool = False) -> None:
        """Serve in this thread until interrupted.

        Parameters
        ----------
        open_browser : bool
            Open the app in the default browser first.
        """
        if open_browser:
            webbrowser.open(self.url)
        try:
            self.httpd.serve_forever()
        except KeyboardInterrupt:  # pragma: no cover - interactive stop
            pass
        finally:
            self.close()

    def close(self) -> None:
        """Stop serving, release the port and stop the chat's loop."""
        if self._thread is not None:
            self.httpd.shutdown()
            self._thread = None
        self.httpd.server_close()
        self.chat.close()


def _handler(app: AppServer) -> type[SimpleHTTPRequestHandler]:
    """Make a request handler class bound to one app.

    Parameters
    ----------
    app : AppServer
        The app.

    Returns
    -------
    type
        Handler class.
    """

    class Handler(SimpleHTTPRequestHandler):
        """Serve the shell, the atlas files and the JSON API."""

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002, ANN401
            """Drop request logs (stdout belongs to MCP when run inside it).

            Parameters
            ----------
            format : str
                Log format.
            *args : Any
                Values.
            """

        def _json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:  # noqa: ANN401
            """Send a JSON response.

            Parameters
            ----------
            payload : Any
                Body.
            status : HTTPStatus
                Status code.
            """
            body = json.dumps(payload, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _html(self, body: bytes) -> None:
            """Send an HTML page.

            Parameters
            ----------
            body : bytes
                Page.
            """
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - http.server naming
            """Serve the shell, the API status or an atlas file."""
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                page = resources.files("neuroglancer_workbench.app").joinpath("app.html")
                self._html(page.read_bytes())
            elif path == "/api/status":
                self._json(app.status())
            elif path == "/api/projects":
                self._json(app.workbench.project_cards())
            elif path.startswith("/api/projects/") and path.endswith("/sources"):
                project = unquote(path[len("/api/projects/") : -len("/sources")])
                try:
                    self._json(app.workbench.project_sources(project))
                except WorkbenchError as err:
                    self._json({"error": str(err)}, HTTPStatus.NOT_FOUND)
            elif path == "/api/export":
                try:
                    self._json(app.export())
                except WorkbenchError as err:
                    self._json({"error": str(err)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            elif path == "/api/chat":
                self._json(app.chat.state())
            elif path.startswith("/atlas/") and app.has_atlas():
                relative = unquote(path[len("/atlas/") :]) or "index.html"
                page = app.atlas_page() if relative == "index.html" else None
                if page is not None:
                    self._html(page)
                else:
                    self._atlas_file(relative)
            else:
                self._json({"error": f"not found: {path}"}, HTTPStatus.NOT_FOUND)

        def _atlas_file(self, relative: str) -> None:
            """Serve a file from the atlas site, refusing paths that leave it.

            Parameters
            ----------
            relative : str
                Path inside the site.
            """
            root = app.atlas_site.resolve()
            file = (root / relative).resolve()
            if not file.is_relative_to(root) or not file.is_file():
                self._json({"error": f"not found: /atlas/{relative}"}, HTTPStatus.NOT_FOUND)
                return
            kind = "text/html; charset=utf-8" if file.suffix == ".html" else self.guess_type(file)
            data = file.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict[str, Any] | None:
            """Read a JSON object body, answering 413/400 itself when it can't.

            Returns
            -------
            dict or None
                The body, or None after an error response.
            """
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self._json({"error": "request too large"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                return None
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError as err:
                self._json({"error": f"bad request: {err}"}, HTTPStatus.BAD_REQUEST)
                return None
            if not isinstance(body, dict):
                self._json({"error": "bad request: expected an object"}, HTTPStatus.BAD_REQUEST)
                return None
            return body

        def do_POST(self) -> None:  # noqa: N802 - http.server naming
            """Handle the API's POST routes."""
            path = urlparse(self.path).path
            routes = {
                "/api/open": self._open,
                "/api/dataset": self._dataset,
                "/api/chat/send": self._chat_send,
                "/api/chat/stop": lambda body: self._json(app.chat_stop()),
                "/api/chat/reset": lambda body: self._json(app.chat_reset()),
                "/api/chat/settings": self._chat_settings,
            }
            if path not in routes:
                self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            body = self._body()
            if body is not None:
                routes[path](body)

        def _open(self, body: dict[str, Any]) -> None:
            """Open a link in the live viewer.

            Parameters
            ----------
            body : dict
                ``url`` and optional ``name``.
            """
            url = body.get("url")
            if not isinstance(url, str):
                self._json({"error": "bad request: url must be text"}, HTTPStatus.BAD_REQUEST)
                return
            try:
                self._json(app.open(url, body.get("name")))
            except WorkbenchError as err:
                self._json({"error": str(err)}, HTTPStatus.UNPROCESSABLE_ENTITY)

        def _dataset(self, body: dict[str, Any]) -> None:
            """Open an atlas dataset by name in the live viewer.

            Parameters
            ----------
            body : dict
                ``name``.
            """
            name = body.get("name")
            if not isinstance(name, str) or not name:
                self._json({"error": "bad request: name must be text"}, HTTPStatus.BAD_REQUEST)
                return
            try:
                self._json(app.open_dataset(name))
            except (WorkbenchError, AtlasError) as err:
                self._json({"error": str(err)}, HTTPStatus.UNPROCESSABLE_ENTITY)

        def _chat_settings(self, body: dict[str, Any]) -> None:
            """Change chat settings.

            Parameters
            ----------
            body : dict
                ``model``, ``budget_usd``, ``api_key``, ``clear_key``.
            """
            try:
                self._json(
                    app.chat.configure(
                        body.get("model"),
                        body.get("budget_usd"),
                        body.get("api_key"),
                        bool(body.get("clear_key")),
                    )
                )
            except (ValueError, TypeError) as err:
                self._json({"error": str(err)}, HTTPStatus.BAD_REQUEST)

        def _chat_send(self, body: dict[str, Any]) -> None:
            """Run a chat turn, streaming its events as server-sent events.

            Parameters
            ----------
            body : dict
                ``message`` and optional ``context``.
            """
            text = body.get("message")
            if not isinstance(text, str) or not text.strip():
                self._json({"error": "bad request: message must be text"}, HTTPStatus.BAD_REQUEST)
                return
            context = body.get("context") if isinstance(body.get("context"), dict) else {}
            if app.current and app.current.get("name") and "dataset" not in context:
                context["dataset"] = app.current["name"]
            events: queue.Queue = queue.Queue()
            try:
                app.chat.submit(text.strip(), context, events.put)
            except RuntimeError as err:
                self._json({"error": str(err)}, HTTPStatus.CONFLICT)
                return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            while True:
                event = events.get()
                try:
                    self.wfile.write(f"data: {json.dumps(event, default=str)}\n\n".encode())
                    self.wfile.flush()
                except OSError:  # pragma: no cover - the page went away mid-reply (timing-bound)
                    app.chat.stop()
                    return
                if event["type"] == "end":
                    return

    return Handler
