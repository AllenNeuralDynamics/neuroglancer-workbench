"""Direct view edits for the workbench session (mixed into :class:`Workbench`).

Recipes build whole views; these tools adjust the view the user is looking at: where it is
centred and how far it is zoomed, how each layer is drawn (contrast, colour, opacity), which
segments are selected, annotations, adding or removing layers, and a JSON escape hatch for
anything else Neuroglancer's state can express. Coordinates are in Âµm throughout.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from collections.abc import Callable
from typing import Any

from neuroglancer_workbench.engine.layers import ANNOTATION_DIMS
from neuroglancer_workbench.engine.state import PANEL_PIXELS, SPACE

LAYOUTS = ("xy", "xz", "yz", "3d", "4panel", "xy-3d", "xz-3d", "yz-3d")
LAYER_JSON_LIMIT = 4000  # characters of a layer's JSON returned by describe_layer
COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
COLOR_SHADER = (
    '#uicontrol vec3 color color(default="{color}")\n'
    "#uicontrol invlerp normalized\n"
    "void main() {{ emitRGB(color * normalized()); }}"
)
POINT_SHADER = "void main() { setColor(defaultColor()); setPointMarkerSize(8.0); }"


class ViewError(Exception):
    """A view edit can't be made; the message says why."""


def _layers(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the state's layer list (converting the older name -> layer mapping in place).

    Parameters
    ----------
    state : dict
        Neuroglancer state.

    Returns
    -------
    list[dict]
        Layers.
    """
    layers = state.get("layers")
    if isinstance(layers, dict):
        layers = [{"name": name, **layer} for name, layer in layers.items()]
    if not isinstance(layers, list):
        layers = []
    state["layers"] = layers
    return layers


def find_layer(state: dict[str, Any], name: str) -> dict[str, Any]:
    """Find a layer by name: exact, then case-insensitive, then a unique substring.

    Parameters
    ----------
    state : dict
        Neuroglancer state.
    name : str
        Layer name or part of it (e.g. ``488`` for ``CH_488 Sst``).

    Returns
    -------
    dict
        The layer (part of ``state``, so edits apply to it).

    Raises
    ------
    ViewError
        If no layer, or several, match.
    """
    layers = _layers(state)
    names = [str(layer.get("name", "")) for layer in layers]
    for test in (
        lambda n: n == name,
        lambda n: n.lower() == name.lower(),
        lambda n: name.lower() in n.lower(),
    ):
        hits = [layer for layer, n in zip(layers, names) if test(n)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise ViewError(f"'{name}' matches several layers: {[h['name'] for h in hits]}")
    raise ViewError(f"no layer '{name}'; layers: {names}")


def um_to_position(state: dict[str, Any], xyz: list[float]) -> list[float]:
    """Convert an ``[x, y, z]`` Âµm point to a position in the state's global coordinates.

    Parameters
    ----------
    state : dict
        Neuroglancer state (its ``dimensions`` and current ``position``).
    xyz : list[float]
        Point in Âµm.

    Returns
    -------
    list[float]
        Position; non-space axes keep their current value (or 0.5).

    Raises
    ------
    ViewError
        If the point isn't three numbers or the state has no x, y, z dimensions.
    """
    if not isinstance(xyz, (list, tuple)) or len(xyz) != 3:
        raise ViewError(f"a point must be [x, y, z] in Âµm, not {xyz!r}")
    dims = state.get("dimensions") or {}
    if not all(a in dims for a in SPACE):
        raise ViewError("the view has no x, y, z dimensions to place a point in")
    names = list(dims)
    current = list(state.get("position") or [])
    position = [current[i] if i < len(current) else 0.5 for i in range(len(names))]
    for axis, value in zip(SPACE, xyz):
        scale, unit = dims[axis]
        position[names.index(axis)] = float(value) / (scale * 1e6) if unit == "m" else float(value)
    return position


def um_per_unit(state: dict[str, Any]) -> float:
    """Return Âµm per global unit of the x axis.

    Parameters
    ----------
    state : dict
        Neuroglancer state.

    Returns
    -------
    float
        Âµm per unit (1 when the state has no metric x dimension).
    """
    scale, unit = (state.get("dimensions") or {}).get("x", [1.0, ""])
    return scale * 1e6 if unit == "m" else 1.0


def _color(color: str) -> str:
    """Check a ``#rrggbb`` colour.

    Parameters
    ----------
    color : str
        Colour.

    Returns
    -------
    str
        The colour.

    Raises
    ------
    ViewError
        If it isn't ``#rrggbb``.
    """
    if not isinstance(color, str) or not COLOR.match(color):
        raise ViewError(f"colours are '#rrggbb', not {color!r}")
    return color


def _brief(layer: dict[str, Any]) -> dict[str, Any]:
    """Describe a layer's display settings in a few fields.

    Parameters
    ----------
    layer : dict
        Layer JSON.

    Returns
    -------
    dict
        Name, type, visibility and whichever of opacity, contrast, colour and counts apply.
    """
    controls = layer.get("shaderControls") or {}
    normalized = controls.get("normalized")
    out: dict[str, Any] = {
        "name": layer.get("name"),
        "type": layer.get("type"),
        "visible": layer.get("visible", True),
    }
    for key, value in (
        ("opacity", layer.get("opacity")),
        ("contrast", normalized.get("range") if isinstance(normalized, dict) else None),
        ("color", controls.get("color") or layer.get("annotationColor")),
        ("segments", len(layer["segments"]) if "segments" in layer else None),
        ("annotations", len(layer["annotations"]) if "annotations" in layer else None),
    ):
        if value is not None:
            out[key] = value
    return out


def _path_step(node: Any, key: str) -> tuple[Any, Any]:  # noqa: ANN401
    """Resolve one step of an ``edit_state`` path.

    Parameters
    ----------
    node : Any
        Current container.
    key : str
        Dict key, list index, or (under ``layers``) a layer name.

    Returns
    -------
    tuple[Any, Any]
        The container and the key (or index) to use in it.

    Raises
    ------
    ViewError
        If the step doesn't exist.
    """
    if isinstance(node, list):
        if re.fullmatch(r"-?\d+", key):
            return node, int(key)
        for i, item in enumerate(node):
            if isinstance(item, dict) and item.get("name") == key:
                return node, i
        raise ViewError(f"no item '{key}' in list")
    if isinstance(node, dict):
        return node, key
    raise ViewError(f"can't step into {type(node).__name__} with '{key}'")


class ViewTools:
    """View-editing operations; expects the attributes and helpers of :class:`Workbench`."""

    _lock: Any
    _live_current: bool
    _viewer: Any
    _view: Any

    def _edit_view(self, change: Callable[[dict[str, Any]], Any]) -> Any:  # noqa: ANN401
        """Change the current view (live, or the last render when nothing is shown).

        Parameters
        ----------
        change : Callable
            ``change(state)`` edits the state in place and returns a result.

        Returns
        -------
        Any
            What ``change`` returned.

        Raises
        ------
        ViewError
            If there is no view yet.
        """
        result: list[Any] = []

        def apply(state: dict[str, Any]) -> dict[str, Any]:
            """Apply the change.

            Parameters
            ----------
            state : dict
                Current state (a copy).

            Returns
            -------
            dict
                Changed state.
            """
            result.append(change(state))
            return state

        with self._lock:
            if self._live_current and self._viewer is not None:
                self._viewer.edit(apply)
            elif self._view is not None:
                self._view.state = apply(copy.deepcopy(self._view.state))
            else:
                raise ViewError("there is no view yet; open a dataset, link or recipe first")
        return result[0]

    def set_view(
        self,
        center_um: list[float] | None = None,
        field_of_view_um: float | None = None,
        layout: str | None = None,
    ) -> dict[str, Any]:
        """Move the view: centre, zoom (field of view across a panel) and layout.

        Parameters
        ----------
        center_um : list[float] or None
            ``[x, y, z]`` Âµm to centre on.
        field_of_view_um : float or None
            Width shown across a 2D panel, in Âµm (also sets the 3D zoom).
        layout : str or None
            One of ``LAYOUTS``.

        Returns
        -------
        dict
            The new ``position_um``, ``field_of_view_um`` and ``layout``.

        Raises
        ------
        ViewError
            For bad values.
        """
        if layout is not None and layout not in LAYOUTS:
            raise ViewError(f"layout must be one of {list(LAYOUTS)}")
        if field_of_view_um is not None and field_of_view_um <= 0:
            raise ViewError("field_of_view_um must be positive")

        def change(state: dict[str, Any]) -> dict[str, Any]:
            """Apply the move.

            Parameters
            ----------
            state : dict
                State.

            Returns
            -------
            dict
                What changed.
            """
            out: dict[str, Any] = {}
            if center_um is not None:
                state["position"] = um_to_position(state, center_um)
                out["position_um"] = [round(float(v), 3) for v in center_um]
            if field_of_view_um is not None:
                units = field_of_view_um / um_per_unit(state)
                state["crossSectionScale"] = units / PANEL_PIXELS
                state["projectionScale"] = units * 1.5
                out["field_of_view_um"] = field_of_view_um
            if layout is not None:
                state["layout"] = layout
                out["layout"] = layout
            return out

        return self._edit_view(change)

    def describe_layer(self, layer: str) -> dict[str, Any]:
        """Return one layer's full JSON (shader, controls, source), trimmed if very long.

        Parameters
        ----------
        layer : str
            Layer name (or a unique part of it).

        Returns
        -------
        dict
            ``layer`` JSON text and whether it was trimmed.
        """

        def read(state: dict[str, Any]) -> dict[str, Any]:
            """Read the layer without changing anything.

            Parameters
            ----------
            state : dict
                State.

            Returns
            -------
            dict
                The layer JSON.
            """
            found = dict(find_layer(state, layer))
            if "annotations" in found:
                found["annotations"] = f"<{len(found['annotations'])} annotations>"
            text = json.dumps(found)
            return {"layer": text[:LAYER_JSON_LIMIT], "trimmed": len(text) > LAYER_JSON_LIMIT}

        return self._edit_view(read)

    def set_layer(
        self,
        layer: str,
        visible: bool | None = None,
        opacity: float | None = None,
        contrast: list[float] | None = None,
        color: str | None = None,
        shader: str | None = None,
        blend: str | None = None,
    ) -> dict[str, Any]:
        """Change how a layer is drawn.

        Parameters
        ----------
        layer : str
            Layer name (or a unique part of it).
        visible : bool or None
            Show or hide.
        opacity : float or None
            0â€“1 (segmentation layers: the selected segments' opacity).
        contrast : list[float] or None
            Image display range ``[low, high]`` (the LUT window).
        color : str or None
            ``#rrggbb`` for an image channel or an annotation layer.
        shader : str or None
            Replacement GLSL shader for an image layer.
        blend : str or None
            ``additive`` or ``default``.

        Returns
        -------
        dict
            The layer's display settings afterwards.

        Raises
        ------
        ViewError
            For bad values.
        """
        if opacity is not None and not 0 <= opacity <= 1:
            raise ViewError("opacity must be between 0 and 1")
        if contrast is not None and (len(contrast) != 2 or contrast[0] >= contrast[1]):
            raise ViewError("contrast must be [low, high] with low < high")
        if blend is not None and blend not in ("additive", "default"):
            raise ViewError("blend must be 'additive' or 'default'")
        if color is not None:
            _color(color)

        def change(state: dict[str, Any]) -> dict[str, Any]:
            """Apply the settings.

            Parameters
            ----------
            state : dict
                State.

            Returns
            -------
            dict
                The layer's settings.

            Raises
            ------
            ViewError
                If the edit can't be made.
            """
            found = find_layer(state, layer)
            kind = found.get("type")
            if visible is not None:
                found["visible"] = bool(visible)
            if opacity is not None:
                found["selectedAlpha" if kind == "segmentation" else "opacity"] = float(opacity)
            if blend is not None:
                found["blend"] = blend
            if kind == "annotation":
                if color is not None:
                    found["annotationColor"] = color
                if contrast is not None or shader is not None:
                    raise ViewError("contrast and shader apply to image layers")
                return _brief(found)
            if (
                contrast is not None or color is not None or shader is not None
            ) and kind != "image":
                raise ViewError(f"contrast, color and shader apply to image layers, not {kind}")
            if shader is not None:
                found["shader"] = shader
            text = str(found.get("shader") or "")
            if color is not None and "vec3 color" not in text:
                found["shader"] = COLOR_SHADER.format(color=color)
            elif contrast is not None and "invlerp normalized" not in text:
                found["shader"] = COLOR_SHADER.format(color=color or "#ffffff")
            controls = found.setdefault("shaderControls", {})
            if color is not None:
                controls["color"] = color
            if contrast is not None:
                normalized = controls.get("normalized")
                normalized = normalized if isinstance(normalized, dict) else {}
                low, high = (float(v) for v in contrast)
                width = high - low
                normalized["range"] = [low, high]
                normalized["window"] = [min(low, low - width), high + width]
                controls["normalized"] = normalized
            return _brief(found)

        return self._edit_view(change)

    def add_annotations(
        self,
        points: list[list[float]] | None = None,
        boxes: list[list[list[float]]] | None = None,
        lines: list[list[list[float]]] | None = None,
        ellipsoids: list[dict[str, Any]] | None = None,
        layer: str = "annotations",
        color: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        """Add annotations (in Âµm) to a local annotation layer, creating it if needed.

        Parameters
        ----------
        points : list or None
            ``[x, y, z]`` points.
        boxes : list or None
            ``[[x0, y0, z0], [x1, y1, z1]]`` corners.
        lines : list or None
            ``[[x0, y0, z0], [x1, y1, z1]]`` end points.
        ellipsoids : list or None
            ``{"center": [x, y, z], "radii": [rx, ry, rz]}``.
        layer : str
            Annotation layer name.
        color : str or None
            ``#rrggbb`` for the layer.
        description : str or None
            Text shown with each new annotation.

        Returns
        -------
        dict
            The layer and how many annotations it holds.

        Raises
        ------
        ViewError
            For malformed shapes or when the name belongs to a non-annotation layer.
        """
        new: list[dict[str, Any]] = []
        for point in points or []:
            new.append({"type": "point", "point": _xyz(point)})
        for kind, pairs in (("axis_aligned_bounding_box", boxes), ("line", lines)):
            for pair in pairs or []:
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    raise ViewError(f"{kind} needs two corners [[x, y, z], [x, y, z]]")
                new.append({"type": kind, "pointA": _xyz(pair[0]), "pointB": _xyz(pair[1])})
        for shape in ellipsoids or []:
            if not isinstance(shape, dict) or "center" not in shape or "radii" not in shape:
                raise ViewError('ellipsoids are {"center": [x, y, z], "radii": [rx, ry, rz]}')
            center, radii = _xyz(shape["center"]), _xyz(shape["radii"])
            new.append({"type": "ellipsoid", "center": center, "radii": radii})
        if not new:
            raise ViewError("give points, boxes, lines or ellipsoids")
        if color is not None:
            _color(color)
        for item in new:
            item["id"] = uuid.uuid4().hex[:16]
            if description:
                item["description"] = description

        def change(state: dict[str, Any]) -> dict[str, Any]:
            """Append to (or create) the layer.

            Parameters
            ----------
            state : dict
                State.

            Returns
            -------
            dict
                The layer's settings.

            Raises
            ------
            ViewError
                If the edit can't be made.
            """
            layers = _layers(state)
            found = next((x for x in layers if x.get("name") == layer), None)
            if found is None:
                found = {
                    "type": "annotation",
                    "name": layer,
                    "source": {
                        "url": "local://annotations",
                        "transform": {"outputDimensions": ANNOTATION_DIMS},
                    },
                    "annotationColor": color or "#ffd400",
                    "shader": POINT_SHADER,
                    "annotations": [],
                }
                layers.append(found)
            elif found.get("type") != "annotation":
                raise ViewError(f"layer '{layer}' is a {found.get('type')} layer")
            elif color is not None:
                found["annotationColor"] = color
            found.setdefault("annotations", []).extend(new)
            return {**_brief(found), "added": len(new)}

        return self._edit_view(change)

    def select_segments(
        self, layer: str, ids: list[int | str], mode: str = "replace"
    ) -> dict[str, Any]:
        """Select segments (e.g. cells) in a segmentation layer.

        Parameters
        ----------
        layer : str
            Segmentation layer name (or a unique part of it).
        ids : list
            Segment ids.
        mode : str
            ``replace``, ``add`` or ``remove``.

        Returns
        -------
        dict
            The layer's settings, with the number of selected segments.

        Raises
        ------
        ViewError
            For other layer types or modes.
        """
        if mode not in ("replace", "add", "remove"):
            raise ViewError("mode must be 'replace', 'add' or 'remove'")
        wanted = [str(int(i)) for i in ids]

        def change(state: dict[str, Any]) -> dict[str, Any]:
            """Apply the selection.

            Parameters
            ----------
            state : dict
                State.

            Returns
            -------
            dict
                The layer's settings.

            Raises
            ------
            ViewError
                If the edit can't be made.
            """
            found = find_layer(state, layer)
            if found.get("type") != "segmentation":
                raise ViewError(f"'{found.get('name')}' is not a segmentation layer")
            current = [str(s) for s in found.get("segments", [])]
            if mode == "replace":
                current = wanted
            elif mode == "add":
                current += [s for s in wanted if s not in current]
            else:
                drop = set(wanted) | {f"!{s}" for s in wanted}
                current = [s for s in current if s not in drop]
            found["segments"] = current
            return _brief(found)

        return self._edit_view(change)

    def add_layer(
        self,
        url: str,
        name: str | None = None,
        kind: str = "image",
        color: str | None = None,
        contrast: list[float] | None = None,
    ) -> dict[str, Any]:
        """Add a data layer from a URL (OME-Zarr, precomputed, N5 or NIfTI).

        Parameters
        ----------
        url : str
            ``s3://â€¦``/``https://â€¦`` store, optionally with a ``zarr://``-style prefix.
        name : str or None
            Layer name; defaults to the store's last path part.
        kind : str
            ``image`` or ``segmentation``.
        color : str or None
            ``#rrggbb`` for an image.
        contrast : list[float] or None
            ``[low, high]`` for an image.

        Returns
        -------
        dict
            The new layer's settings.

        Raises
        ------
        ViewError
            For bad arguments or an existing layer of that name.
        """
        if kind not in ("image", "segmentation"):
            raise ViewError("kind must be 'image' or 'segmentation'")
        if url.startswith(_PREFIXES):
            source = url
        elif ".nii" in url:
            source = "nifti://" + url
        else:
            source = ("zarr://" if ".zarr" in url else "precomputed://") + url
        name = name or url.rstrip("/").split("/")[-1]
        layer: dict[str, Any] = {"type": kind, "name": name, "source": source}
        if kind == "image":
            layer["blend"] = "additive"
            layer["shader"] = COLOR_SHADER.format(color=_color(color) if color else "#ffffff")
            if contrast is not None:
                layer["shaderControls"] = {"normalized": {"range": [float(v) for v in contrast]}}

        def change(state: dict[str, Any]) -> dict[str, Any]:
            """Append the layer.

            Parameters
            ----------
            state : dict
                State.

            Returns
            -------
            dict
                The layer's settings.

            Raises
            ------
            ViewError
                If the edit can't be made.
            """
            layers = _layers(state)
            if any(x.get("name") == name for x in layers):
                raise ViewError(f"a layer named '{name}' already exists")
            layers.append(layer)
            return _brief(layer)

        return self._edit_view(change)

    def remove_layer(self, layer: str) -> dict[str, Any]:
        """Remove a layer.

        Parameters
        ----------
        layer : str
            Layer name (or a unique part of it).

        Returns
        -------
        dict
            ``removed`` name and the remaining layer names.
        """

        def change(state: dict[str, Any]) -> dict[str, Any]:
            """Drop the layer.

            Parameters
            ----------
            state : dict
                State.

            Returns
            -------
            dict
                What was removed.
            """
            found = find_layer(state, layer)
            layers = [x for x in _layers(state) if x is not found]
            state["layers"] = layers
            return {"removed": found.get("name"), "layers": [x.get("name") for x in layers]}

        return self._edit_view(change)

    def edit_state(self, ops: list[dict[str, Any]]) -> dict[str, Any]:
        """Apply raw edits to the Neuroglancer state (an escape hatch for anything else).

        Parameters
        ----------
        ops : list[dict]
            ``{"op": "set" | "delete" | "append", "path": "a/b/0", "value": â€¦}``. Under
            ``layers`` a step may be a layer name, e.g. ``layers/CH_488/opacity``.

        Returns
        -------
        dict
            How many ops were applied.

        Raises
        ------
        ViewError
            For malformed ops or paths (no op is applied then).
        """
        if not ops:
            raise ViewError("give at least one op")

        def change(state: dict[str, Any]) -> dict[str, Any]:
            """Apply every op, or none.

            Parameters
            ----------
            state : dict
                State.

            Returns
            -------
            dict
                Count of applied ops.

            Raises
            ------
            ViewError
                If the edit can't be made.
            """
            work = copy.deepcopy(state)
            _layers(work)
            for op in ops:
                kind, path = op.get("op"), str(op.get("path", "")).strip("/")
                if kind not in ("set", "delete", "append") or not path:
                    raise ViewError(f"bad op {op!r}: op is set/delete/append with a path")
                steps = path.split("/")
                node: Any = work
                for step in steps[:-1]:
                    container, key = _path_step(node, step)
                    try:
                        node = container[key]
                    except (KeyError, IndexError):
                        raise ViewError(f"path '{path}': no '{step}'") from None
                container, key = _path_step(node, steps[-1])
                try:
                    if kind == "set":
                        container[key] = op.get("value")
                    elif kind == "delete":
                        del container[key]
                    else:
                        if isinstance(container, dict):
                            target = container.setdefault(key, [])
                        else:
                            target = container[key]
                        if not isinstance(target, list):
                            raise ViewError(f"path '{path}' is not a list")
                        target.append(op.get("value"))
                except (KeyError, IndexError):
                    raise ViewError(f"path '{path}' doesn't exist") from None
            state.clear()
            state.update(work)
            return {"applied": len(ops)}

        return self._edit_view(change)


_PREFIXES = ("zarr://", "zarr2://", "zarr3://", "precomputed://", "n5://", "nifti://")


def _xyz(point: Any) -> list[float]:  # noqa: ANN401
    """Check an ``[x, y, z]`` Âµm triple.

    Parameters
    ----------
    point : Any
        Candidate.

    Returns
    -------
    list[float]
        Floats.

    Raises
    ------
    ViewError
        If it isn't three numbers.
    """
    try:
        values = [float(v) for v in point]
    except (TypeError, ValueError):
        raise ViewError(f"expected [x, y, z] in Âµm, not {point!r}") from None
    if len(values) != 3:
        raise ViewError(f"expected [x, y, z] in Âµm, not {point!r}")
    return values
