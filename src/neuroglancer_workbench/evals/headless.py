"""A live-viewer stand-in for evals: holds state like the real one, without a browser."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

from neuroglancer_workbench.viewers import ViewerError, summarize


class HeadlessViewer:
    """Behaves like :class:`~neuroglancer_workbench.viewers.LiveViewer` minus the browser."""

    url = "headless://viewer"

    def __init__(self) -> None:
        """Start with an empty view."""
        self._state: dict[str, Any] = {}
        self.history: list[dict[str, Any]] = []
        self.status: dict[str, str | None] = {}

    @property
    def state(self) -> dict[str, Any]:
        """A copy of the current state.

        Returns
        -------
        dict[str, Any]
            Neuroglancer state JSON.
        """
        return copy.deepcopy(self._state)

    def show(self, state: dict[str, Any]) -> None:
        """Replace the view, keeping the previous one for undo.

        Parameters
        ----------
        state : dict
            Neuroglancer state JSON.
        """
        if self._state.get("layers"):
            self.history.append(self._state)
        self._state = copy.deepcopy(state)

    def undo(self) -> bool:
        """Go back to the previous view.

        Returns
        -------
        bool
            False if there is nothing to undo.
        """
        if not self.history:
            return False
        self._state = self.history.pop()
        return True

    def edit(self, change: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
        """Change the current state.

        Parameters
        ----------
        change : Callable[[dict], dict]
            State -> new state.

        Returns
        -------
        dict[str, Any]
            The new state.
        """
        self._state = change(self.state)
        return self.state

    def summary(self) -> dict[str, Any]:
        """Describe the current view compactly.

        Returns
        -------
        dict[str, Any]
            Summary.
        """
        return summarize(self._state)

    def bind_key(self, key: str, action: str, handler: Callable[[dict[str, Any]], None]) -> None:
        """Accept key bindings (there are no keys to press).

        Parameters
        ----------
        key : str
            Key.
        action : str
            Action name.
        handler : Callable
            Handler.
        """

    def on_change(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """Accept change callbacks (there is no browser to change anything).

        Parameters
        ----------
        callback : Callable
            Callback.
        """

    def set_status(self, key: str, text: str | None) -> None:
        """Record a status message.

        Parameters
        ----------
        key : str
            Slot.
        text : str or None
            Message.
        """
        self.status[key] = text

    def screenshot(self, size: tuple[int, int] | None = None, timeout: float = 30.0) -> bytes:  # noqa: ARG002
        """Fail: evals have no browser.

        Parameters
        ----------
        size : tuple[int, int] or None
            Ignored.
        timeout : float
            Ignored.

        Raises
        ------
        ViewerError
            Always.
        """
        raise ViewerError("no browser is showing the viewer (this is an eval run)")
