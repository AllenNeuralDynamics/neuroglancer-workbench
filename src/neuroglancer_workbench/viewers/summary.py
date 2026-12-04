"""Compact descriptions of Neuroglancer states, small enough to hand to an agent."""

from __future__ import annotations

from typing import Any

from neuroglancer_workbench.engine.state import PANEL_PIXELS, SPACE

MAX_SEGMENTS = 10


def _source_url(source: Any) -> str | None:  # noqa: ANN401
    """Return a layer source's URL.

    Parameters
    ----------
    source : Any
        A string, a ``{url, ...}`` mapping, or a list of either.

    Returns
    -------
    str or None
        The (first) URL.
    """
    if isinstance(source, list):
        source = source[0] if source else None
    if isinstance(source, dict):
        source = source.get("url")
    return source if isinstance(source, str) else None


def _position_um(dims: dict[str, Any], position: list[float] | None) -> list[float] | None:
    """Pick the x, y, z of a position and convert it to µm.

    Parameters
    ----------
    dims : dict
        Global ``dimensions``.
    position : list[float] or None
        Position in global coordinates.

    Returns
    -------
    list[float] or None
        ``[x, y, z]`` µm, rounded; None if unknown.
    """
    if not position or not all(a in dims for a in SPACE):
        return None
    names = list(dims)
    out = []
    for axis in SPACE:
        scale, unit = dims[axis]
        value = position[names.index(axis)]
        out.append(round(value * scale * 1e6 if unit == "m" else value, 3))
    return out


def _layer(layer: dict[str, Any]) -> dict[str, Any]:
    """Summarize one layer.

    Parameters
    ----------
    layer : dict
        Layer JSON.

    Returns
    -------
    dict
        Name, type, visibility, source and type-specific counts.
    """
    out: dict[str, Any] = {
        "name": layer.get("name"),
        "type": layer.get("type"),
        "visible": layer.get("visible", True),
    }
    source = _source_url(layer.get("source"))
    if source:
        out["source"] = source
    if "segments" in layer:
        segments = [str(s) for s in layer["segments"]]
        out["segments"] = segments[:MAX_SEGMENTS]
        if len(segments) > MAX_SEGMENTS:
            out["segments_total"] = len(segments)
    if layer.get("type") == "annotation":
        out["annotations"] = len(layer.get("annotations", []))
    return out


def _panels(layout: Any, dims: dict[str, Any]) -> list[dict[str, Any]]:  # noqa: ANN401
    """Find the layer-group viewers in a layout.

    Parameters
    ----------
    layout : Any
        Neuroglancer ``layout``.
    dims : dict
        Global ``dimensions``.

    Returns
    -------
    list[dict]
        One entry per panel: its layers and, if it has its own position, that position.
    """
    if not isinstance(layout, dict):
        return []
    if layout.get("type") in ("row", "column"):
        return [p for child in layout.get("children", []) for p in _panels(child, dims)]
    panel: dict[str, Any] = {"layers": list(layout.get("layers", []))}
    position = layout.get("position")
    if isinstance(position, dict) and position.get("link") in ("unlinked", "relative"):
        panel["position_um"] = _position_um(dims, position.get("value"))
    return [panel]


def summarize(state: dict[str, Any]) -> dict[str, Any]:
    """Describe a state in a few hundred bytes: layers, position, zoom and panels.

    Parameters
    ----------
    state : dict
        Neuroglancer state.

    Returns
    -------
    dict[str, Any]
        Compact summary.
    """
    dims = state.get("dimensions", {})
    summary: dict[str, Any] = {
        "position_um": _position_um(dims, state.get("position")),
        "layers": [_layer(layer) for layer in state.get("layers", [])],
    }
    scale = state.get("crossSectionScale")
    if scale and dims.get("x", [None, ""])[1] == "m":
        summary["field_of_view_um"] = round(scale * dims["x"][0] * 1e6 * PANEL_PIXELS, 2)
    layout = state.get("layout")
    panels = _panels(layout, dims)
    if panels:
        summary["panels"] = panels
    else:
        summary["layout"] = layout if isinstance(layout, str) else None
    selected = state.get("selectedLayer", {})
    if isinstance(selected, dict) and selected.get("layer"):
        summary["selected_layer"] = selected["layer"]
    return summary
