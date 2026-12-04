"""Assemble rendered layers and panels into a Neuroglancer state and link."""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import quote

from .layers import UM, Builder, Panel

DEFAULT_VIEWER = "https://neuroglancer-demo.appspot.com/"
# Approximate on-screen width of a cross-section panel, used to turn a field of view (µm)
# into Neuroglancer's crossSectionScale (global units per screen pixel).
PANEL_PIXELS = 800
SPACE = ("x", "y", "z")
_CHROME = {
    "show_scale_bar": "showScaleBar",
    "show_axis_lines": "showAxisLines",
    "show_default_annotations": "showDefaultAnnotations",
}
# Neuroglancer's chunk-cache budgets (defaults: 1 GB GPU, 2 GB system), set in GB by view presets.
_MEMORY = {
    "gpu_memory_limit_gb": "gpuMemoryLimit",
    "system_memory_limit_gb": "systemMemoryLimit",
}


def dimensions(axes: list[str]) -> dict[str, list[Any]]:
    """Global dimensions: x, y, z in µm, then the stores' other axes (e.g. ``c``, ``t``).

    Parameters
    ----------
    axes : list[str]
        Store axis order from ``project.yaml``.

    Returns
    -------
    dict[str, list]
        Neuroglancer ``dimensions``.
    """
    dims: dict[str, list[Any]] = {a: UM for a in SPACE}
    for axis in reversed(axes):
        if axis not in SPACE:
            dims[axis] = [0.001, "s"] if axis == "t" else [1, ""]
    return dims


def _position(center: list[float], extra: int) -> list[float]:
    """Pad an ``[x, y, z]`` µm centre with the middle of the first index of other axes.

    Parameters
    ----------
    center : list[float]
        Centre in µm.
    extra : int
        Number of non-space global dimensions.

    Returns
    -------
    list[float]
        Position in global coordinates.
    """
    return [*center, *([0.5] * extra)]


def _group(p: Panel, extra: int) -> dict[str, Any]:
    """Build one layer-group viewer from a panel.

    Parameters
    ----------
    p : Panel
        The panel.
    extra : int
        Number of non-space global dimensions.

    Returns
    -------
    dict[str, Any]
        Neuroglancer layout JSON for the panel.
    """
    group: dict[str, Any] = {
        "type": "viewer",
        "layers": p.layers,
        "layout": p.view.get("layout", "xy"),
    }
    if p.link.get("position") == "unlinked" and p.view.get("center"):
        # Encoded as "relative": Neuroglancer overwrites the unlinked positions of all but the
        # last panel with the global one while layers load (fresh links and live updates
        # alike), while a relative link restores each panel's own value. Panels still pan
        # independently.
        group["position"] = {"link": "relative", "value": _position(p.view["center"], extra)}
    if p.link.get("zoom") == "unlinked" and p.view.get("zoom_um"):
        scale = p.view["zoom_um"] / PANEL_PIXELS
        group["crossSectionScale"] = {"link": "unlinked", "value": scale}
    return group


def panel_layout(b: Builder, extra: int) -> dict[str, Any]:
    """Arrange panels as a row, a column or a grid of rows.

    Parameters
    ----------
    b : Builder
        Rendered panels and layout choice.
    extra : int
        Number of non-space global dimensions.

    Returns
    -------
    dict[str, Any]
        Neuroglancer layout JSON.
    """
    groups = [_group(p, extra) for p in b.panels]
    spec = b.layout or {"type": "row"}
    if spec["type"] in ("row", "column"):
        return {"type": spec["type"], "children": groups}
    cols = max(1, int(spec.get("max_cols") or 3))
    rows = [groups[i : i + cols] for i in range(0, len(groups), cols)]
    if len(rows) == 1:
        return {"type": "row", "children": rows[0]}
    return {"type": "column", "children": [{"type": "row", "children": r} for r in rows]}


def _first_annotation(layers: list[dict[str, Any]]) -> list[float] | None:
    """Return the first annotation point, so views without a camera open on the data.

    Parameters
    ----------
    layers : list[dict]
        Layer JSON.

    Returns
    -------
    list[float] or None
        ``[x, y, z]`` µm, or None if no layer has annotations.
    """
    for layer in layers:
        for annotation in layer.get("annotations", []):
            return annotation["point"]
    return None


def assemble(b: Builder, axes: list[str]) -> dict[str, Any]:
    """Assemble the full Neuroglancer state.

    Parameters
    ----------
    b : Builder
        Rendered layers, panels and view.
    axes : list[str]
        Store axis order from ``project.yaml``.

    Returns
    -------
    dict[str, Any]
        Neuroglancer state JSON.
    """
    dims = dimensions(axes)
    if all(layer.get("type") == "annotation" for layer in b.layers):
        # Neuroglancer drops global dimensions no layer uses, which would invalidate the position.
        dims = {a: dims[a] for a in SPACE}
    extra = len(dims) - len(SPACE)
    centred = [p.view for p in b.panels if p.view.get("center")]
    main = (centred[0] if centred else b.panels[0].view) if b.panels else b.view
    state: dict[str, Any] = {"dimensions": dims}
    # An image volume's centre beats the first annotation point, which may sit at an edge.
    center = main.get("center") or b.default_center or _first_annotation(b.layers)
    if center:
        state["position"] = _position(center, extra)
    if main.get("zoom_um"):
        state["crossSectionScale"] = main["zoom_um"] / PANEL_PIXELS
        state["projectionScale"] = main["zoom_um"] * 4
    state["layers"] = b.layers
    state["layout"] = panel_layout(b, extra) if b.panels else b.view.get("layout", "xy")
    for key, ng_key in _CHROME.items():
        if key in b.view:
            state[ng_key] = bool(b.view[key])
    for key, ng_key in _MEMORY.items():
        if b.view.get(key):
            state[ng_key] = int(float(b.view[key]) * 1e9)
    return state


def state_url(state: dict[str, Any], base: str | None = None) -> str:
    """Encode a state as a Neuroglancer link.

    Parameters
    ----------
    state : dict
        Neuroglancer state.
    base : str or None
        Viewer URL; defaults to ``NGW_NEUROGLANCER_URL`` or the public demo viewer.

    Returns
    -------
    str
        ``<viewer>#!<percent-encoded JSON>``.
    """
    viewer = base or os.environ.get("NGW_NEUROGLANCER_URL") or DEFAULT_VIEWER
    return f"{viewer}#!{quote(json.dumps(state, separators=(',', ':')), safe='')}"


def layer_url(source: Any) -> str | None:  # noqa: ANN401
    """Return the data URL of a layer source, without the format prefix.

    Parameters
    ----------
    source : Any
        A layer's ``source``: text, ``{"url": …}`` or a list of either.

    Returns
    -------
    str or None
        ``s3://…`` or ``https://…`` URL, or None.
    """
    if isinstance(source, list):
        source = source[0] if source else None
    if isinstance(source, dict):
        source = source.get("url")
    if not isinstance(source, str):
        return None
    for prefix in ("zarr://", "zarr2://", "zarr3://", "n5://", "precomputed://", "nifti://"):
        if source.startswith(prefix):
            return source[len(prefix) :].rstrip("/")
    return source.rstrip("/")
