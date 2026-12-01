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
- ``POST /api/open`` ``{"url": …, "name": …}``: open a Neuroglancer link in the live viewer.
"""

from __future__ import annotations

import json
import threading
import webbrowser
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from neuroglancer_workbench.app.atlas_page import DATA_FILE, render_page
from neuroglancer_workbench.workbench import Workbench, WorkbenchError

MAX_BODY = 1_000_000  # bytes; inline Neuroglancer links can be long, but not this long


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
    """

    def __init__(
        self, workbench: Workbench, atlas_site: Path | None, bind: str = "127.0.0.1", port: int = 0
    ) -> None:
        """Bind the HTTP server (requests are served once ``start`` or ``serve_forever`` runs)."""
        self.workbench = workbench
        self.atlas_site = Path(atlas_site) if atlas_site else None
        self.current: dict[str, Any] | None = None  # what the app last opened
        self._page: tuple[int, bytes] | None = None  # rendered atlas page, by data mtime
        self.httpd = ThreadingHTTPServer((bind, port), _handler(self))
        self._thread: threading.Thread | None = None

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
            Neuroglancer link (inline state or pointer).
        name : str or None
            Dataset name, shown in the app's header.

        Returns
        -------
        dict
            ``viewer_url`` (or ``viewer_warning``) and the view ``summary``.
        """
        result = self.workbench.open_link(url)
        self.current = {"name": name, "url": url}
        out = {k: result[k] for k in ("viewer_url", "viewer_warning") if k in result}
        return {**out, "summary": result["summary"]}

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
        """Stop serving and release the port."""
        if self._thread is not None:
            self.httpd.shutdown()
            self._thread = None
        self.httpd.server_close()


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

        def do_POST(self) -> None:  # noqa: N802 - http.server naming
            """Handle ``/api/open``."""
            if urlparse(self.path).path != "/api/open":
                self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                self._json({"error": "request too large"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                url = body["url"]
            except (ValueError, KeyError, TypeError) as err:
                self._json({"error": f"bad request: {err!r}"}, HTTPStatus.BAD_REQUEST)
                return
            if not isinstance(url, str):
                self._json({"error": "bad request: url must be text"}, HTTPStatus.BAD_REQUEST)
                return
            try:
                self._json(app.open(url, body.get("name")))
            except WorkbenchError as err:
                self._json({"error": str(err)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    return Handler
