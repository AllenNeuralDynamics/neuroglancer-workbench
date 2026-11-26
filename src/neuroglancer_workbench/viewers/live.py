"""Live viewer: Neuroglancer's own Python server, driven from code, agents or the CLI.

The browser and Python share one state, so edits made in the browser (moving, selecting,
drawing review annotations) are visible here, and states pushed from here appear in the
browser at once. Needs the ``live`` extra (``pip install 'neuroglancer-workbench[live]'``).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from .summary import summarize

DEFAULT_BIND = "127.0.0.1"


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
    """

    def __init__(self, bind_address: str = DEFAULT_BIND, port: int = 0, viewer: Any = None) -> None:  # noqa: ANN401
        """Start (or wrap) the viewer."""
        self._ng = _neuroglancer()
        if viewer is None:
            self._ng.set_server_bind_address(bind_address, port)
            viewer = self._ng.Viewer()
        self._viewer = viewer
        self.history: list[dict[str, Any]] = []

    @property
    def url(self) -> str:
        """Address of the viewer page.

        Returns
        -------
        str
            ``http://<host>:<port>/v/<token>/``.
        """
        return self._viewer.get_viewer_url()

    @property
    def state(self) -> dict[str, Any]:
        """The current state, including edits made in the browser.

        Returns
        -------
        dict[str, Any]
            Neuroglancer state JSON.
        """
        return self._viewer.state.to_json()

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
        self._viewer.set_state(self._ng.ViewerState(json_data=state))

    def undo(self) -> bool:
        """Go back to the previous view.

        Returns
        -------
        bool
            False if there is nothing to undo.
        """
        if not self.history:
            return False
        self._viewer.set_state(self._ng.ViewerState(json_data=self.history.pop()))
        return True

    def summary(self) -> dict[str, Any]:
        """Describe the current view compactly (for agents).

        Returns
        -------
        dict[str, Any]
            See :func:`neuroglancer_workbench.viewers.summary.summarize`.
        """
        return summarize(self.state)

    def on_change(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """Call ``callback(state)`` whenever the state changes, including browser edits.

        Parameters
        ----------
        callback : Callable[[dict], None]
            Receives the new state. It runs on the server thread, so keep it short.
        """
        self._viewer.shared_state.add_changed_callback(lambda: callback(self.state))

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

        try:
            self._viewer.async_screenshot(handler)
            if not done.wait(timeout):
                raise ViewerError(
                    f"no browser is showing the viewer; open {self.url} and try again"
                )
        finally:
            if size is not None:
                with self._viewer.config_state.txn() as s:
                    s.show_ui_controls = True
                    s.show_panel_borders = True
                    s.viewer_size = None
        return reply[0].screenshot.image
