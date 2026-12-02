"""Live viewer: Neuroglancer's own Python server, driven from code, agents or the CLI.

The browser and Python share one state, so edits made in the browser (moving, selecting,
drawing review annotations) are visible here, and states pushed from here appear in the
browser at once. Needs the ``live`` extra (``pip install 'neuroglancer-workbench[live]'``).
"""

from __future__ import annotations

import copy
import logging
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from .summary import summarize

DEFAULT_BIND = "127.0.0.1"
SCREENSHOT_TRIES = 5
EDIT_TRIES = 5
NUDGE_DELAY_S = 0.15
NUDGE_KEY = "ngw-nudge"
log = logging.getLogger(__name__)


class ViewerError(Exception):
    """The live viewer can't do what was asked; the message says why."""


def _neuroglancer() -> Any:  # noqa: ANN401
    """Import the neuroglancer package.

    Returns
    -------
    module
        ``neuroglancer``.

    Raises
    ------
    ViewerError
        If the ``live`` extra is not installed.
    """
    try:
        import neuroglancer  # noqa: PLC0415 - optional dependency
    except ImportError:
        raise ViewerError(
            "the live viewer needs: pip install 'neuroglancer-workbench[live]'"
        ) from None
    return neuroglancer


class LiveViewer:
    """One Neuroglancer viewer served from this process.

    Parameters
    ----------
    bind_address : str
        Interface to serve on; ``0.0.0.0`` to reach it from another machine (e.g. through
        port forwarding from a Code Ocean cloud workstation).
    port : int
        Port; 0 picks a free one.
    viewer : Any or None
        An existing ``neuroglancer.Viewer`` (for tests).
    public_url : str or None
        Base URL browsers reach the viewer at when it sits behind a reverse proxy (e.g.
        ``http://vm:8080``); replaces the scheme, host and port of :attr:`url`.
    """

    def __init__(
        self,
        bind_address: str = DEFAULT_BIND,
        port: int = 0,
        viewer: Any = None,  # noqa: ANN401
        public_url: str | None = None,
    ) -> None:
        """Start (or wrap) the viewer."""
        self.public_url = public_url.rstrip("/") if public_url else None
        self._ng = _neuroglancer()
        if viewer is None:
            self._ng.set_server_bind_address(bind_address, port)
            viewer = self._ng.Viewer()
        self._viewer = viewer
        self.history: list[dict[str, Any]] = []
        self._callbacks: list[Callable[[dict[str, Any]], None]] = []
        self._changed = threading.Event()
        self._worker: threading.Thread | None = None

    @property
    def url(self) -> str:
        """Address of the viewer page.

        Returns
        -------
        str
            ``http://<host>:<port>/v/<token>/``, on :attr:`public_url` when set.
        """
        url = self._viewer.get_viewer_url()
        return self.public_url + urlsplit(url).path if self.public_url else url

    @property
    def state(self) -> dict[str, Any]:
        """A copy of the current state, including edits made in the browser.

        Returns
        -------
        dict[str, Any]
            Neuroglancer state JSON (safe to modify).
        """
        return copy.deepcopy(self._viewer.state.to_json())

    def _push(self, state: dict[str, Any], generation: str | None = None) -> None:
        """Send a state to the browser.

        Parameters
        ----------
        state : dict
            Neuroglancer state JSON.
        generation : str or None
            Only replace the state if it is still at this generation.
        """
        self._viewer.shared_state.set_state(
            self._ng.ViewerState(json_data=state), existing_generation=generation
        )
        self._nudge_later()

    def _nudge_later(self) -> None:
        """Send a harmless follow-up event shortly after a push.

        Some embedded browsers (e.g. VS Code's) hold back the most recent server-sent event
        until another arrives, which would leave the page one update behind. A tiny config
        change, sent separately, releases it.
        """
        timer = threading.Timer(NUDGE_DELAY_S, self._nudge)
        timer.daemon = True
        timer.start()

    def _nudge(self) -> None:
        """Bump an unused config counter (the browser ignores unknown source generations)."""
        with self._viewer.config_state.txn() as s:
            s.source_generations[NUDGE_KEY] = s.source_generations.get(NUDGE_KEY, 0) + 1

    def show(self, state: dict[str, Any]) -> None:
        """Replace the view, keeping the previous one for :meth:`undo`.

        Parameters
        ----------
        state : dict
            Neuroglancer state JSON.
        """
        current = self.state
        if current.get("layers"):
            self.history.append(current)
        self._push(state)

    def undo(self) -> bool:
        """Go back to the previous view.

        Returns
        -------
        bool
            False if there is nothing to undo.
        """
        if not self.history:
            return False
        self._push(self.history.pop())
        return True

    def summary(self) -> dict[str, Any]:
        """Describe the current view compactly (for agents).

        Returns
        -------
        dict[str, Any]
            See :func:`neuroglancer_workbench.viewers.summary.summarize`.
        """
        return summarize(self.state)

    def edit(self, change: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
        """Change the current state (not recorded for :meth:`undo`).

        The change is applied to a copy and committed only if the browser hasn't changed the
        state meanwhile; otherwise it is retried on the newer state.

        Parameters
        ----------
        change : Callable[[dict], dict]
            Receives the current state JSON and returns the new one.

        Returns
        -------
        dict[str, Any]
            The new state.

        Raises
        ------
        ViewerError
            If the browser keeps changing the state.
        """
        shared = self._viewer.shared_state
        for _ in range(EDIT_TRIES):
            raw, generation = shared.raw_state_and_generation
            state = change(copy.deepcopy(raw))
            try:
                self._push(state, generation)
            except self._ng.trackable_state.ConcurrentModificationError:
                continue
            return state
        raise ViewerError("the view kept changing; try again")

    def bind_key(self, key: str, action: str, handler: Callable[[dict[str, Any]], None]) -> None:
        """Run ``handler(action_json)`` when ``key`` is pressed in the viewer.

        The JSON has ``viewerState``, ``mousePosition`` and ``selectedValues`` (for annotation
        layers, the hovered ``annotationId``).

        Parameters
        ----------
        key : str
            Neuroglancer key name, e.g. ``alt+digit1``.
        action : str
            Action name (one handler per name is kept).
        handler : Callable[[dict], None]
            Runs on the server thread.
        """
        for old in list(self._viewer.actions._action_handlers.get(action, ())):
            self._viewer.actions.remove(action, old)
        self._viewer.actions.add(action, lambda s: handler(s.to_json()))
        with self._viewer.config_state.txn() as s:
            s.input_event_bindings.viewer[key] = action

    def set_status(self, key: str, text: str | None) -> None:
        """Show (or clear, with None) a status message at the bottom of the viewer.

        Parameters
        ----------
        key : str
            Message slot.
        text : str or None
            Message.
        """
        with self._viewer.config_state.txn() as s:
            if text is None:
                s.status_messages.pop(key, None)
            else:
                s.status_messages[key] = text

    def on_change(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """Call ``callback(state)`` after the state changes, including browser edits.

        Callbacks run on a separate worker thread, so they may change the view (Neuroglancer
        dispatches its own callbacks under a non-reentrant lock). Bursts of changes, such as
        dragging, are coalesced: callbacks see the latest state.

        Parameters
        ----------
        callback : Callable[[dict], None]
            Receives the new state.
        """
        self._callbacks.append(callback)
        if self._worker is None:
            self._viewer.shared_state.add_changed_callback(self._changed.set)
            self._worker = threading.Thread(target=self._dispatch, daemon=True)
            self._worker.start()

    def _dispatch(self) -> None:
        """Deliver changes to the callbacks, forever (daemon thread)."""
        while True:
            self._changed.wait()
            self._changed.clear()
            self._notify()

    def _notify(self) -> None:
        """Call every callback with the current state; a failing callback is logged."""
        state = self.state
        for callback in list(self._callbacks):
            try:
                callback(state)
            except Exception:  # noqa: BLE001 - one bad callback must not stop the others
                log.exception("live viewer change callback failed")

    def screenshot(self, size: tuple[int, int] | None = None, timeout: float = 30.0) -> bytes:
        """Capture the view as PNG. A browser must have the viewer open.

        Parameters
        ----------
        size : tuple[int, int] or None
            Canvas ``(width, height)`` in pixels; None keeps the browser's size.
        timeout : float
            Seconds to wait for the browser.

        Returns
        -------
        bytes
            PNG image.

        Raises
        ------
        ViewerError
            If no browser answers in time.
        """
        if size is not None:
            with self._viewer.config_state.txn() as s:
                s.show_ui_controls = False
                s.show_panel_borders = False
                s.viewer_size = list(size)
        deadline = time.monotonic() + timeout
        try:
            # The browser may capture before it applies a new size, so check and retry,
            # as neuroglancer's own (timeout-less) Viewer.screenshot does.
            for _ in range(SCREENSHOT_TRIES):
                shot = self._capture(deadline)
                if size is None or (shot.width, shot.height) == tuple(size):
                    return shot.image
        finally:
            if size is not None:
                with self._viewer.config_state.txn() as s:
                    s.show_ui_controls = True
                    s.show_panel_borders = True
                    s.viewer_size = None
        raise ViewerError(f"the browser kept returning {shot.width}x{shot.height}, not {size}")

    def _capture(self, deadline: float) -> Any:  # noqa: ANN401
        """Request one screenshot and wait for the browser's reply.

        Parameters
        ----------
        deadline : float
            ``time.monotonic()`` value to give up at.

        Returns
        -------
        Any
            The reply's ``screenshot`` (``image``, ``width``, ``height``).

        Raises
        ------
        ViewerError
            If no browser answers before the deadline.
        """
        done = threading.Event()
        reply: list[Any] = []

        def handler(result: Any) -> None:  # noqa: ANN401
            """Keep the browser's reply.

            Parameters
            ----------
            result : Any
                Screenshot reply.
            """
            reply.append(result)
            done.set()

        self._viewer.async_screenshot(handler)
        if not done.wait(max(0.0, deadline - time.monotonic())):
            raise ViewerError(f"no browser is showing the viewer; open {self.url} and try again")
        return reply[0].screenshot
