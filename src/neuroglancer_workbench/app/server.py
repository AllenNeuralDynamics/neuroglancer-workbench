"""The workbench app: one page with tabs for the live viewer, the link atlas and the projects.

``AppServer`` wraps a :class:`~neuroglancer_workbench.workbench.Workbench`, so it can run on its
own (``ngw app``) or inside the MCP server (``ngw mcp --app``). Either way the page, the agent
and Python share one live viewer: picking a dataset in the atlas opens it there, and views the
agent builds show up in the Viewer tab.

On a shared server (``ngw app --login``) each visitor gives a name, with no password, and gets
their own :class:`Session`: a workbench with its own live viewer, a chat (conversation, key,
budget) and the dataset they opened. Packs, the atlas and the data cache stay shared. The name
is kept in a cookie; anyone can type any name, so this separates colleagues, it doesn't
authenticate them.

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
- With login: ``GET /login`` (the name form), ``POST /api/login`` ``{"name": ?}`` and
  ``POST /api/logout``. Other routes then need the cookie (the page redirects to the form, the
  API answers 401), except the atlas files and the project cards.
"""

from __future__ import annotations

import json
import queue
import re
import threading
import webbrowser
from collections.abc import Callable
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

from neuroglancer_workbench.app.chat import ChatAgent
from neuroglancer_workbench.atlas.page import DATA_FILE, render_page
from neuroglancer_workbench.atlas.query import AtlasError
from neuroglancer_workbench.engine.state import state_url
from neuroglancer_workbench.workbench import Workbench, WorkbenchError

MAX_BODY = 1_000_000  # bytes; inline Neuroglancer links can be long, but not this long
USER_COOKIE = "ngw_user"
COOKIE_DAYS = 30
_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")


def clean_name(text: Any) -> str | None:  # noqa: ANN401
    """Normalise a login name.

    Parameters
    ----------
    text : Any
        What was typed, e.g. ``"Matt.Davis"`` or ``"@mattjdavis"``.

    Returns
    -------
    str or None
        Lowercase name of 1-40 letters, digits, ``.``, ``_`` or ``-`` (a leading ``@`` is
        dropped); None when it isn't one.
    """
    if not isinstance(text, str):
        return None
    name = text.strip().lower().removeprefix("@")
    return name if _NAME.match(name) else None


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


class Session:
    """One user's workbench (live viewer and view), chat and last opened dataset.

    Parameters
    ----------
    workbench : Workbench
        The session's workbench.
    chat : ChatAgent
        The session's chat agent.
    user : str or None
        Login name; None when the app has no login.
    """

    def __init__(self, workbench: Workbench, chat: ChatAgent, user: str | None = None) -> None:
        """Keep the session's parts."""
        self.workbench = workbench
        self.chat = chat
        self.user = user
        self.current: dict[str, Any] | None = None  # what the app last opened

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

    def status(self, atlas: bool) -> dict[str, Any]:
        """Describe the session's state for the page.

        Parameters
        ----------
        atlas : bool
            Whether the app has an atlas.

        Returns
        -------
        dict
            ``viewer_url`` (or ``viewer_error``), ``atlas``, ``current`` (what the app opened),
            ``view`` (summary of the current view, or None) and, with login, ``user``.
        """
        out: dict[str, Any] = {"atlas": atlas, "current": self.current, "view": None}
        if self.user is not None:
            out["user"] = self.user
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

    def close(self) -> None:
        """Stop the session's chat loop."""
        self.chat.close()


class AppServer:
    """Serve the app: one session, or one per user with ``new_session`` (login).

    Parameters
    ----------
    workbench : Workbench
        Reads the project packs, and is the only session's workbench without login.
    atlas_site : Path or None
        Folder holding the atlas page (``<atlas dir>/site``); None or missing hides the tab.
    bind : str
        Address to listen on.
    port : int
        Port (0 picks a free one).
    chat : ChatAgent or None
        The only session's chat agent; a default one (key from ``ANTHROPIC_API_KEY``) when None.
        Unused with login.
    new_session : Callable or None
        Makes a ``(workbench, chat)`` pair for each user who logs in; turns login on.
    """

    def __init__(
        self,
        workbench: Workbench,
        atlas_site: Path | None,
        bind: str = "127.0.0.1",
        port: int = 0,
        chat: ChatAgent | None = None,
        new_session: Callable[[], tuple[Workbench, ChatAgent]] | None = None,
    ) -> None:
        """Bind the HTTP server (requests are served once ``start`` or ``serve_forever`` runs)."""
        self.workbench = workbench
        self.atlas_site = Path(atlas_site) if atlas_site else None
        self.login = new_session is not None
        self._new_session = new_session
        self.sessions: dict[str, Session] = {}
        self._lock = threading.Lock()
        self.session = None if self.login else Session(workbench, chat or ChatAgent(workbench))
        self._page: tuple[int, bytes] | None = None  # rendered atlas page, by data mtime
        self.httpd = ThreadingHTTPServer((bind, port), _handler(self))
        self._thread: threading.Thread | None = None

    def session_for(self, user: str | None) -> Session | None:
        """Find (or start) a user's session.

        Parameters
        ----------
        user : str or None
            Login name from the cookie.

        Returns
        -------
        Session or None
            The only session without login; with login, the user's (None when not logged in).
        """
        if not self.login:
            return self.session
        if user is None:
            return None
        with self._lock:
            if user not in self.sessions:
                workbench, chat = self._new_session()
                self.sessions[user] = Session(workbench, chat, user)
            return self.sessions[user]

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
        for session in [self.session, *self.sessions.values()]:
            if session is not None:
                session.close()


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

        def _user(self) -> str | None:
            """Read the login name from the request's cookie.

            Returns
            -------
            str or None
                The name, or None without a valid cookie.
            """
            morsel = SimpleCookie(self.headers.get("Cookie") or "").get(USER_COOKIE)
            return clean_name(unquote(morsel.value)) if morsel else None

        def _session(self, page: bool = False) -> Session | None:
            """Find the caller's session, answering for itself when they must log in first.

            Parameters
            ----------
            page : bool
                Redirect to the login form (for pages) instead of answering 401 (for the API).

            Returns
            -------
            Session or None
                The session, or None after the response was sent.
            """
            session = app.session_for(self._user())
            if session is None:
                if page:
                    self.send_response(HTTPStatus.FOUND)
                    self.send_header("Location", "login")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._json({"error": "log in first", "login": True}, HTTPStatus.UNAUTHORIZED)
            return session

        def _cookie(self, payload: dict[str, Any], value: str, days: int) -> None:
            """Answer with JSON while setting (or, with ``days=0``, clearing) the login cookie.

            Parameters
            ----------
            payload : dict
                Body.
            value : str
                Cookie value.
            days : int
                Lifetime in days.
            """
            body = json.dumps(payload).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header(
                "Set-Cookie",
                f"{USER_COOKIE}={quote(value)}; Path=/; Max-Age={days * 86400}; HttpOnly; "
                "SameSite=Lax",
            )
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - http.server naming
            """Serve the shell, the login form, the API's reads or an atlas file."""
            path = urlparse(self.path).path
            files = resources.files("neuroglancer_workbench.app")
            if path in ("/", "/index.html"):
                if self._session(page=True):
                    self._html(files.joinpath("app.html").read_bytes())
            elif path == "/login" and app.login:
                self._html(files.joinpath("login.html").read_bytes())
            elif path == "/api/status":
                if session := self._session():
                    self._json(session.status(app.has_atlas()))
            elif path == "/api/projects":
                self._json(app.workbench.project_cards())
            elif path.startswith("/api/projects/") and path.endswith("/sources"):
                project = unquote(path[len("/api/projects/") : -len("/sources")])
                try:
                    self._json(app.workbench.project_sources(project))
                except WorkbenchError as err:
                    self._json({"error": str(err)}, HTTPStatus.NOT_FOUND)
            elif path == "/api/export":
                if session := self._session():
                    try:
                        self._json(session.export())
                    except WorkbenchError as err:
                        self._json({"error": str(err)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            elif path == "/api/chat":
                if session := self._session():
                    self._json(session.chat.state())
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
            if app.login and path in ("/api/login", "/api/logout"):
                body = self._body()
                if body is not None:
                    (self._login if path == "/api/login" else self._logout)(body)
                return
            routes = {
                "/api/open": self._open,
                "/api/dataset": self._dataset,
                "/api/chat/send": self._chat_send,
                "/api/chat/stop": lambda s, body: self._json(s.chat_stop()),
                "/api/chat/reset": lambda s, body: self._json(s.chat_reset()),
                "/api/chat/settings": self._chat_settings,
            }
            if path not in routes:
                self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                return
            session = self._session()
            body = self._body() if session else None
            if body is not None:
                routes[path](session, body)

        def _login(self, body: dict[str, Any]) -> None:
            """Log in by name (no password) and start the user's session.

            Parameters
            ----------
            body : dict
                ``name``.
            """
            name = clean_name(body.get("name"))
            if name is None:
                self._json(
                    {"error": "use 1-40 letters, digits, '.', '_' or '-', e.g. jane.doe"},
                    HTTPStatus.BAD_REQUEST,
                )
                return
            app.session_for(name)
            self._cookie({"user": name}, name, COOKIE_DAYS)

        def _logout(self, body: dict[str, Any]) -> None:
            """Forget the login in this browser (the session stays for the next login).

            Parameters
            ----------
            body : dict
                Unused.
            """
            self._cookie({"user": None}, "", 0)

        def _open(self, session: Session, body: dict[str, Any]) -> None:
            """Open a link in the live viewer.

            Parameters
            ----------
            session : Session
                The caller's session.
            body : dict
                ``url`` and optional ``name``.
            """
            url = body.get("url")
            if not isinstance(url, str):
                self._json({"error": "bad request: url must be text"}, HTTPStatus.BAD_REQUEST)
                return
            try:
                self._json(session.open(url, body.get("name")))
            except WorkbenchError as err:
                self._json({"error": str(err)}, HTTPStatus.UNPROCESSABLE_ENTITY)

        def _dataset(self, session: Session, body: dict[str, Any]) -> None:
            """Open an atlas dataset by name in the live viewer.

            Parameters
            ----------
            session : Session
                The caller's session.
            body : dict
                ``name``.
            """
            name = body.get("name")
            if not isinstance(name, str) or not name:
                self._json({"error": "bad request: name must be text"}, HTTPStatus.BAD_REQUEST)
                return
            try:
                self._json(session.open_dataset(name))
            except (WorkbenchError, AtlasError) as err:
                self._json({"error": str(err)}, HTTPStatus.UNPROCESSABLE_ENTITY)

        def _chat_settings(self, session: Session, body: dict[str, Any]) -> None:
            """Change chat settings.

            Parameters
            ----------
            session : Session
                The caller's session.
            body : dict
                ``model``, ``budget_usd``, ``api_key``, ``clear_key``.
            """
            try:
                self._json(
                    session.chat.configure(
                        body.get("model"),
                        body.get("budget_usd"),
                        body.get("api_key"),
                        bool(body.get("clear_key")),
                    )
                )
            except (ValueError, TypeError) as err:
                self._json({"error": str(err)}, HTTPStatus.BAD_REQUEST)

        def _chat_send(self, session: Session, body: dict[str, Any]) -> None:
            """Run a chat turn, streaming its events as server-sent events.

            Parameters
            ----------
            session : Session
                The caller's session.
            body : dict
                ``message`` and optional ``context``.
            """
            text = body.get("message")
            if not isinstance(text, str) or not text.strip():
                self._json({"error": "bad request: message must be text"}, HTTPStatus.BAD_REQUEST)
                return
            context = body.get("context") if isinstance(body.get("context"), dict) else {}
            if session.current and session.current.get("name") and "dataset" not in context:
                context["dataset"] = session.current["name"]
            events: queue.Queue = queue.Queue()
            try:
                session.chat.submit(text.strip(), context, events.put)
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
                    session.chat.stop()
                    return
                if event["type"] == "end":
                    return

    return Handler
