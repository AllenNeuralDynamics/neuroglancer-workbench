"""Screenshots of the views eval runs ended with, so reports show what was tested."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from neuroglancer_workbench.viewers import ViewerError

from .runner import Result

INDEX = "index.json"


def shot_name(case: str) -> str:
    """File name of a case's screenshot.

    Parameters
    ----------
    case : str
        ``<pack>/<case id>``.

    Returns
    -------
    str
        E.g. ``hcr_ctl__cell_in_round.png``.
    """
    return case.replace("/", "__") + ".png"


def pick_runs(results: list[Result], prefer: str | None = None) -> dict[str, Result]:
    """Choose one passing run with a view per case, preferring a model.

    Parameters
    ----------
    results : list[Result]
        Results.
    prefer : str or None
        Substring of the preferred model's id (e.g. ``haiku``).

    Returns
    -------
    dict[str, Result]
        Case -> run, in case order.
    """
    picked: dict[str, Result] = {}
    for r in results:
        if not (r.passed and r.final_state):
            continue
        current = picked.get(r.case)
        if current is None or (prefer and prefer in r.model and prefer not in current.model):
            picked[r.case] = r
    return dict(sorted(picked.items()))


def take_screenshots(
    results: list[Result],
    out_dir: Path,
    viewer: Any,  # noqa: ANN401
    size: tuple[int, int] = (960, 600),
    prefer: str | None = None,
    settle: float = 2.0,
    timeout: float = 120.0,
    first_timeout: float = 600.0,
    on_shot: Callable[[str, str | None], None] | None = None,
    redo: bool = False,
    tries: int = 2,
) -> dict[str, dict[str, Any]]:
    """Show each picked run's final view in a live viewer and capture it.

    The viewer must be open in a browser; the first capture waits ``first_timeout``
    for one to connect. Neuroglancer captures once the visible data has loaded.
    Cases captured earlier are kept unless ``redo``.

    Parameters
    ----------
    results : list[Result]
        Results (with ``final_state``).
    out_dir : Path
        Run folder; images go to ``shots/``.
    viewer : Any
        A :class:`~neuroglancer_workbench.viewers.LiveViewer` (or stand-in).
    size : tuple[int, int]
        Image size in pixels.
    prefer : str or None
        Preferred model (substring).
    settle : float
        Seconds to wait after showing a view.
    timeout : float
        Seconds per capture.
    first_timeout : float
        Seconds for the first capture (time to open the browser).
    on_shot : Callable or None
        Called with the case and an error message (None on success).
    redo : bool
        Capture cases that already have a screenshot again.
    tries : int
        Attempts per case (captures can race the canvas resize).

    Returns
    -------
    dict[str, dict]
        The index written to ``shots/index.json``: case -> file, model and repeat.
    """
    folder = out_dir / "shots"
    folder.mkdir(parents=True, exist_ok=True)
    index = {} if redo else load_shots(out_dir)
    connected = False
    for case, run in pick_runs(results, prefer).items():
        if case in index:
            continue
        viewer.show(run.final_state)
        time.sleep(settle)
        error = None
        for _ in range(tries):
            try:
                png = viewer.screenshot(size, timeout=timeout if connected else first_timeout)
            except ViewerError as err:
                error = str(err)
                continue
            connected, error = True, None
            break
        if on_shot:
            on_shot(case, error)
        if error:
            continue
        (folder / shot_name(case)).write_bytes(png)
        index[case] = {"file": f"shots/{shot_name(case)}", "model": run.model, "repeat": run.repeat}
    index = dict(sorted(index.items()))
    (folder / INDEX).write_text(json.dumps(index, indent=1), encoding="utf-8")
    return index


def load_shots(out_dir: Path) -> dict[str, dict[str, Any]]:
    """Read a run folder's screenshot index, keeping entries whose image exists.

    Parameters
    ----------
    out_dir : Path
        Run folder.

    Returns
    -------
    dict[str, dict]
        Case -> file (relative to the folder), model and repeat; empty if none.
    """
    path = out_dir / "shots" / INDEX
    if not path.is_file():
        return {}
    index = json.loads(path.read_text(encoding="utf-8"))
    return {case: shot for case, shot in index.items() if (out_dir / shot["file"]).is_file()}
