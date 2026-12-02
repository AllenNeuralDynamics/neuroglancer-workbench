"""The atlas page: an interactive map of datasets; clicking one opens its Neuroglancer view.

The page is one static HTML file with the atlas inlined (so it also works from ``file://``) and a
``thumbs/`` folder beside it. ``serve`` publishes the folder on localhost.
"""

from __future__ import annotations

import functools
import json
import math
import webbrowser
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any

from neuroglancer_workbench.atlas.embed import LAYOUTS, SCALE_AXES
from neuroglancer_workbench.atlas.store import loads

PLACEHOLDER = "/*__ATLAS_DATA__*/null"
REMOTE = "/*__ATLAS_REMOTE__*/null"
DATA_FILE = "atlas.json"
LAYOUT_ORDER = ["all", "metadata", "appearance", "scale"]
LIST_FIELDS = ("injection_materials", "injection_targets", "genes", "extent_um")


def _clean(value: Any) -> Any:  # noqa: ANN401
    """Make a value JSON-safe (NaN becomes null, JSON text in list fields is parsed).

    Parameters
    ----------
    value : Any
        Cell value.

    Returns
    -------
    Any
        Value for the page.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def page_data(rows: list[dict[str, Any]], reducer: str) -> dict[str, Any]:
    """Shape atlas rows for the page.

    Parameters
    ----------
    rows : list[dict]
        Rows of ``atlas.parquet``.
    reducer : str
        Name of the projection used (``umap`` or ``pca``).

    Returns
    -------
    dict
        ``generated``, ``reducer``, ``layouts``, ``axes`` (log10 ranges of the scale layout) and
        ``points`` (each with ``xy`` per layout).
    """
    layouts = [name for name in LAYOUT_ORDER if name in LAYOUTS or name == "scale"]
    points = []
    for row in rows:
        point = {
            k: _clean(v) for k, v in row.items() if not k.startswith(("x_", "y_")) and k != "views"
        }
        for field in LIST_FIELDS:
            point[field] = loads(point.get(field), None)
        point["views"] = loads(row.get("views"), [])
        point["xy"] = {
            name: [row.get(f"x_{name}"), row.get(f"y_{name}")]
            for name in layouts
            if row.get(f"x_{name}") is not None and row.get(f"y_{name}") is not None
        }
        points.append(point)
    return {
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "reducer": reducer,
        "layouts": layouts,
        "axes": {"scale": SCALE_AXES},
        "points": points,
    }


def render_page(data_json: str, remote: str | None = None) -> str:
    """Fill the atlas template with page data, or point it at published data.

    Parameters
    ----------
    data_json : str
        ``page_data`` as JSON text (``null`` with ``remote``).
    remote : str or None
        Base URL of a published atlas (``…/atlas/``); the page loads ``atlas.json`` and the
        thumbnails from there instead of inlining them.

    Returns
    -------
    str
        The page.
    """
    template = (
        resources.files("neuroglancer_workbench.app").joinpath("atlas.html").read_text("utf-8")
    )
    page = template.replace(PLACEHOLDER, data_json.replace("</", "<\\/"))  # no "</script>"
    if remote:
        page = page.replace(REMOTE, json.dumps(remote.rstrip("/") + "/"))
    return page


def build_page(site: Path, rows: list[dict[str, Any]], reducer: str) -> Path:
    """Write ``index.html`` with the atlas inlined, and the data alone as ``atlas.json``.

    The workbench app renders the current template with ``atlas.json``, so template changes
    don't need a rebuild there.

    Parameters
    ----------
    site : Path
        Site folder (thumbnails live in ``site/thumbs``).
    rows : list[dict]
        Rows of ``atlas.parquet``.
    reducer : str
        Projection name, shown on the page.

    Returns
    -------
    Path
        The page.
    """
    data = json.dumps(page_data(rows, reducer), separators=(",", ":"), default=str)
    site.mkdir(parents=True, exist_ok=True)
    (site / DATA_FILE).write_text(data, encoding="utf-8")
    page = site / "index.html"
    page.write_text(render_page(data), encoding="utf-8")
    return page


def serve(site: Path, port: int = 8770, open_browser: bool = False) -> ThreadingHTTPServer:
    """Serve the site folder on localhost (call ``serve_forever`` on the result).

    Parameters
    ----------
    site : Path
        Site folder.
    port : int
        Port (0 picks a free one).
    open_browser : bool
        Open the page in the default browser.

    Returns
    -------
    ThreadingHTTPServer
        The bound server.
    """
    handler = functools.partial(_QuietHandler, directory=str(site))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"atlas: {url}", flush=True)
    if open_browser:
        webbrowser.open(url)
    return server


class _QuietHandler(SimpleHTTPRequestHandler):
    """Static file handler that doesn't log every request."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002, ANN401
        """Drop request logs.

        Parameters
        ----------
        format : str
            Log format.
        *args : Any
            Values.
        """
