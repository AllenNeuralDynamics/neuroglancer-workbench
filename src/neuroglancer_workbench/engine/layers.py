"""Block renderers: each turns one recipe step into Neuroglancer layers, panels or settings."""

from __future__ import annotations

import statistics
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from neuroglancer_workbench.packs.models import GridRef

from . import colors, tables, zarr
from .context import EngineError, RenderContext
from .sources import SourceError

UM = [1e-6, "m"]
ANNOTATION_DIMS = {"x": UM, "y": UM, "z": UM}
IMAGE_SHADER = (
    '#uicontrol vec3 color color(default="{color}")\n'
    "#uicontrol invlerp normalized\n"
    "void main() {{\n  emitRGB(color * normalized());\n}}"
)
# Marker sizes need a float literal: GLSL ES won't convert an int, the shader then fails and
# Neuroglancer silently falls back to its default (one colour, default size).
POINT_SHADER = "void main() {{\n  setColor(defaultColor());\n  setPointMarkerSize({size:.1f});\n}}"
COLOR_SHADER = "void main() {{\n  setColor(prop_color());\n  setPointMarkerSize({size:.1f});\n}}"
TOOLS = {
    "point": "annotatePoint",
    "box": "annotateBoundingBox",
    "ellipsoid": "annotateSphere",
    "line": "annotateLine",
}
PROPERTY_TYPES = {"int": "int32", "float": "float32"}
UNSET = "unset"


@dataclass
class Panel:
    """One layer-group viewer of a multi-panel layout.

    Attributes
    ----------
    title : str or None
        Label (also used to name the panel's layers).
    layers : list[str]
        Names of the layers shown in the panel.
    view : dict[str, Any]
        Camera settings: ``center`` ([x, y, z] µm), ``zoom_um``, ``layout``.
    link : dict[str, str]
        ``zoom`` / ``position`` / ``orientation`` -> ``linked`` or ``unlinked``.
    """

    title: str | None = None
    layers: list[str] = field(default_factory=list)
    view: dict[str, Any] = field(default_factory=dict)
    link: dict[str, str] = field(default_factory=dict)


@dataclass
class Builder:
    """Accumulates the output of the blocks.

    Attributes
    ----------
    layers : list[dict]
        Neuroglancer layer JSON, in order.
    panels : list[Panel]
        Panels, if the recipe builds a multi-panel layout.
    view : dict[str, Any]
        Camera and chrome settings for a single-panel view.
    layout : dict[str, Any] or None
        Panel arrangement (``type``, ``max_cols``).
    reviews : list[dict]
        Review layers: ``layer`` name, ``schema`` id and the ``variables`` it was made with.
    default_center : list[float] or None
        Centre of the first image volume, used when nothing else sets the camera.
    focus : list[list[float]]
        Positions (x, y, z in µm) of selected cells, for ``view`` ``center: selection``.
    """

    layers: list[dict[str, Any]] = field(default_factory=list)
    panels: list[Panel] = field(default_factory=list)
    view: dict[str, Any] = field(default_factory=dict)
    layout: dict[str, Any] | None = None
    reviews: list[dict[str, Any]] = field(default_factory=list)
    default_center: list[float] | None = None
    focus: list[list[float]] = field(default_factory=list)

    def add(self, layer: dict[str, Any], panel: Panel | None) -> None:
        """Add a layer, keeping names unique, and attach it to a panel.

        Parameters
        ----------
        layer : dict[str, Any]
            Layer JSON with a ``name``.
        panel : Panel or None
            Panel to show it in.
        """
        names = {existing["name"] for existing in self.layers}
        base, n = layer["name"], 2
        while layer["name"] in names:
            layer["name"] = f"{base} ({n})"
            n += 1
        self.layers.append(layer)
        if panel is not None:
            panel.layers.append(layer["name"])


Renderer = Callable[[dict[str, Any], RenderContext, Builder, "Panel | None"], None]


def run_steps(
    steps: list[dict[str, Any]], ctx: RenderContext, builder: Builder, panel: Panel | None = None
) -> None:
    """Render build steps in order.

    Parameters
    ----------
    steps : list[dict]
        Steps, each ``{block: <name>, ...}``.
    ctx : RenderContext
        Current context.
    builder : Builder
        Output accumulator.
    panel : Panel or None
        Panel the steps belong to.
    """
    for step in steps:
        args = {k: v for k, v in step.items() if k not in ("block", "when")}
        if "when" in step and not _truthy(ctx.render(step["when"])):
            continue
        RENDERERS[step["block"]](args, ctx, builder, panel)


def _truthy(value: Any) -> bool:  # noqa: ANN401
    """Read a rendered ``when`` value: false, "false", "no", "0", "" and empty lists are false.

    Parameters
    ----------
    value : Any
        Rendered value.

    Returns
    -------
    bool
        Whether the step runs.
    """
    if isinstance(value, str):
        return value.strip().lower() not in ("", "false", "no", "0", "none")
    return bool(value)


def _column(ctx: RenderContext, table: str, name: str) -> str:
    """Resolve a column of a table, case-insensitively, listing the columns if missing.

    Parameters
    ----------
    ctx : RenderContext
        Current context.
    table : str
        Table name.
    name : str
        Column as written.

    Returns
    -------
    str
        The table's spelling.

    Raises
    ------
    EngineError
        If the table has no such column.
    """
    try:
        return tables.resolve(name, ctx.table_columns(table))
    except ValueError as err:
        raise EngineError(f"table '{table}': {err}") from None


def _conditions(ctx: RenderContext, args: dict[str, Any]) -> list[str]:
    """Render a block's ``where`` conditions.

    Parameters
    ----------
    ctx : RenderContext
        Current context.
    args : dict
        Block arguments.

    Returns
    -------
    list[str]
        Conditions such as ``"Sst >= 5"``.
    """
    where = ctx.render(args.get("where") or [])
    return [str(w) for w in (where if isinstance(where, list) else [where]) if str(w).strip()]


def _colorize(
    ctx: RenderContext,
    values: list[str],
    args: dict[str, Any],
    settings: dict[str, Any],
    label: str,
    population: list[str] | None = None,
) -> list[str]:
    """Colour values by ``color_by``: a colour map for numbers, named colours for categories.

    Parameters
    ----------
    ctx : RenderContext
        Current context (gets a legend note).
    values : list[str]
        The column's values, as text.
    args : dict
        Block arguments: ``color_by``, ``colormap``, ``color_range``.
    settings : dict
        Preset settings; ``colors`` names category colours.
    label : str
        Layer name, for the note.
    population : list[str] or None
        Values that set the automatic colour range, when ``values`` is only a sample of them
        (so sampled points match masks drawn from all rows).

    Returns
    -------
    list[str]
        One hex colour per value.

    Raises
    ------
    EngineError
        For an unknown colour map.
    """
    column = ctx.render(args["color_by"])
    if colors.is_numeric(values):
        cmap = str(ctx.render(args.get("colormap") or "viridis"))
        given = ctx.render(args.get("color_range"))
        auto = colors.numeric_range(population if population is not None else values)
        rng = [float(v) for v in given] if given else auto or [0.0, 1.0]
        try:
            out = colors.numeric_colors(values, cmap, rng)
        except ValueError as err:
            raise EngineError(str(err)) from None
        ctx.note(f"{label}: coloured by {column}, {cmap} from {rng[0]:g} to {rng[1]:g}")
        return out
    mapping = colors.category_colors(values, settings.get("colors"))
    shown = ", ".join(f"{k or '(blank)'} {v}" for k, v in list(mapping.items())[:12])
    more = f" and {len(mapping) - 12} more" if len(mapping) > 12 else ""
    ctx.note(f"{label}: coloured by {column}: {shown}{more}")
    return [mapping[v] for v in values]


def bare_array_transform(axes: list[str], voxel: dict[str, float]) -> dict[str, Any]:
    """Give a zarr array without OME metadata its axis names and physical voxel size.

    Neuroglancer names such an array's dimensions ``d0…dN`` with no units. Declaring them as
    ``inputDimensions`` with physical scales (checked in the browser on the HCR masks) maps
    voxels to space correctly; an ``outputDimensions``-only transform does not.

    Parameters
    ----------
    axes : list[str]
        Array axis order.
    voxel : dict[str, float]
        Space axis -> voxel size in µm.

    Returns
    -------
    dict[str, Any]
        ``{"inputDimensions": ..., "outputDimensions": ...}``.
    """
    scales = [axis_unit(a, voxel) for a in axes]
    return {
        "inputDimensions": {f"d{i}": s for i, s in enumerate(scales)},
        "outputDimensions": dict(zip(axes, scales)),
    }


def axis_unit(axis: str, voxel: dict[str, float]) -> list[Any]:
    """Neuroglancer ``[scale, unit]`` for one axis.

    Parameters
    ----------
    axis : str
        Axis name.
    voxel : dict[str, float]
        Space axis -> voxel size in µm.

    Returns
    -------
    list
        Metres for space axes, seconds (ms steps) for ``t``, unitless otherwise.
    """
    if axis in voxel:
        return [voxel[axis] * 1e-6, "m"]
    if axis == "t":
        return [0.001, "s"]
    return [1, ""]


def layer_source(ctx: RenderContext, asset: str) -> str | dict[str, Any]:
    """Neuroglancer source for an image or segmentation asset.

    An asset with a published ``prefer`` asset is served from that instead. Precomputed
    stores and OME-Zarr stores are given as plain URLs (Neuroglancer reads their scales).
    Bare arrays get an explicit transform with the asset's voxel size. An asset not declared
    ``ome_zarr`` is probed for OME metadata, since layouts can differ between datasets.

    Parameters
    ----------
    ctx : RenderContext
        Current context.
    asset : str
        Asset name.

    Returns
    -------
    str or dict
        The layer's ``source``.
    """
    asset = ctx.served_asset(asset)
    url = ctx.asset_url(asset)
    fmt = ctx.project.assets[asset].format
    if fmt == "precomputed":
        return f"precomputed://{url}"
    if fmt == "ome_zarr" or _has_ome(ctx, url):
        return f"zarr://{url}"
    transform = bare_array_transform(ctx.project.coordinates.axes, ctx.asset_voxel_size(asset))
    return {"url": f"zarr://{url}", "transform": transform}


def _has_ome(ctx: RenderContext, url: str) -> bool:
    """Whether a zarr store carries OME multiscales metadata.

    Parameters
    ----------
    ctx : RenderContext
        Current context.
    url : str
        Store URL.

    Returns
    -------
    bool
        True if ``.zattrs`` has ``multiscales``.
    """
    try:
        return "multiscales" in ctx.json(f"{url}/.zattrs")
    except SourceError:
        return False


def _round_ctx(args: dict[str, Any], ctx: RenderContext) -> RenderContext:
    """Apply a block's optional ``round`` argument.

    Parameters
    ----------
    args : dict
        Block arguments.
    ctx : RenderContext
        Current context.

    Returns
    -------
    RenderContext
        Context with ``round`` set if the block gives one.
    """
    return ctx.with_vars(round=ctx.render(args["round"])) if "round" in args else ctx


def _no_layer_transforms(args: dict[str, Any]) -> None:
    """Reject layer transforms until they are implemented.

    Parameters
    ----------
    args : dict
        Block arguments.

    Raises
    ------
    EngineError
        If the block asks for a transform.
    """
    if args.get("transform"):
        raise EngineError("layer transforms are not implemented yet")


def _contrast(ctx: RenderContext, url: str, spec: dict[str, Any]) -> list[float]:
    """Pick an intensity window for an image channel.

    Parameters
    ----------
    ctx : RenderContext
        Current context.
    url : str
        OME-Zarr store URL.
    spec : dict
        ``{method: fixed, range}`` or ``{method: percentile, low, high, from_level,
        fallback_range}``.

    Returns
    -------
    list[float]
        ``[min, max]``.

    Raises
    ------
    EngineError
        If a percentile can't be computed and there is no fallback.
    """
    if spec.get("method", "fixed") == "fixed":
        return list(spec["range"])
    try:
        level = spec.get("from_level", "coarsest")
        if level == "coarsest":
            level = zarr.coarsest_level(ctx.source, url)
        sample = ctx.memo(
            ("sample", url, level), lambda: zarr.central_chunk(ctx.source, url, level)
        )
        return zarr.percentile_range(sample, spec.get("low", 1), spec.get("high", 99.5))
    except SourceError as err:
        fallback = spec.get("fallback_range")
        if fallback is None:
            raise EngineError(f"auto-contrast failed for {url}: {err}") from err
        ctx.warn(f"auto-contrast unavailable ({err}); using fallback range {fallback}")
        return list(fallback)


def image_channels(
    args: dict[str, Any], ctx: RenderContext, b: Builder, panel: Panel | None
) -> None:
    """Add one image layer per channel of an asset, labelled and coloured by preset.

    Parameters
    ----------
    args : dict
        Block arguments.
    ctx : RenderContext
        Current context.
    b : Builder
        Output.
    panel : Panel or None
        Target panel.
    """
    _no_layer_transforms(args)
    c = _round_ctx(args, ctx)
    channel_var = args.get("channel_var", "wavelength")
    label_name = args.get("channel_label", "gene")
    settings = c.pack.resolve_preset(c.render(args.get("preset", "base.image")))
    channels = c.render(args.get("wavelengths")) or c.domain(channel_var)
    wanted = c.render(args.get("genes")) or []
    for channel in channels:
        w = c.with_vars(**{channel_var: str(channel)})
        label = w.label(label_name) if label_name in c.project.labels else None
        if wanted and label not in wanted:
            continue
        url = w.asset_url(args["asset"])
        named = w.with_vars(**{label_name: label if label is not None else "?"})
        visible = args.get("visible", str(channel) not in settings.get("hidden_channels", []))
        color = settings.get("colors", {}).get(str(channel), settings.get("color", "#ffffff"))
        contrast = settings.get("channel_contrast", {}).get(str(channel)) or settings.get(
            "contrast", {}
        )
        layer = {
            "type": "image",
            "name": str(
                named.render(args.get("label") or settings.get("label", f"{{{channel_var}}}"))
            ),
            "source": layer_source(w, args["asset"]),
            "shader": IMAGE_SHADER.format(color=color),
            "shaderControls": {"normalized": {"range": _contrast(w, url, contrast)}},
            "opacity": settings.get("opacity", 1.0),
            "blend": settings.get("blend", "additive"),
            "visible": bool(c.render(visible)),
        }
        b.add(layer, panel)
    if b.default_center is None and c.project.assets[args["asset"]].format == "ome_zarr":
        # Every channel shares the grid, so read it once (at the default channel).
        # Neuroglancer centres a fresh view on the volume, but a live viewer keeps a
        # (scrambled) earlier position, so states always carry their own.
        try:
            b.default_center = c.grid_center_um(GridRef(asset=args["asset"], level=0))
        except SourceError:
            pass


def segmentation(args: dict[str, Any], ctx: RenderContext, b: Builder, panel: Panel | None) -> None:
    """Add a segmentation layer, optionally showing only selected segments.

    Parameters
    ----------
    args : dict
        Block arguments.
    ctx : RenderContext
        Current context.
    b : Builder
        Output.
    panel : Panel or None
        Target panel.
    """
    _no_layer_transforms(args)
    c = _round_ctx(args, ctx)
    settings = c.pack.resolve_preset(c.render(args.get("preset", "base.segmentation")))
    selected = c.render(args.get("select"))
    if selected is None:
        selected = []
    segments = [str(s) for s in (selected if isinstance(selected, list) else [selected])]
    name = str(c.render(args.get("name") or settings.get("name") or args["asset"]))
    segment_colors: dict[str, str] = {}
    if args.get("select_table"):
        table = args["select_table"]
        where = c.render(args.get("select_where") or {})
        conditions = _conditions(c, args)
        id_column = str(c.render(args["select_column"]))
        color_by = c.render(args.get("color_by") or "")
        if color_by:
            fields = [_column(c, table, id_column), _column(c, table, str(color_by))]
            rows = c.table_rows(table, where, conditions, fields)
            first = dict(reversed([(r[fields[0]], r[fields[1]]) for r in rows]))
            found = list(dict.fromkeys(r[fields[0]] for r in rows))
            values = [first[i] for i in found]
            segment_colors = dict(zip(found, _colorize(c, values, args, settings, name)))
        else:
            found = c.table_values(table, id_column, where, conditions)
        if not found:
            criteria = {**where, **({"where": conditions} if conditions else {})}
            c.warn(f"{name}: no rows of table '{table}' match {criteria}")
        segments = list(dict.fromkeys([*segments, *found]))
        centroid = c.render(args.get("centroid") or [])
        if centroid and found:
            axes = c.render(args.get("centroid_axes", ["z", "y", "x"]))
            cols = [_column(c, table, str(x)) for x in centroid]
            fields = [_column(c, table, id_column), *cols]
            for row in c.table_rows(table, where, conditions, fields):
                if all(row[x] != "" for x in cols):
                    p = c.table_point_um(table, row, cols, axes)
                    b.focus.append([p["x"], p["y"], p["z"]])
    source: Any = layer_source(c, args["asset"])
    extra = c.render(args.get("properties") or [])
    extra = [str(a) for a in (extra if isinstance(extra, list) else [extra])]
    labels = []
    for asset in extra:
        if c.published(asset):
            labels.append(f"precomputed://{c.asset_url(asset)}")
        else:
            c.warn(
                f"labels '{asset}' aren't published for this dataset yet, so mask layers "
                f"lack them (`ngw project properties {c.pack.project.id} {asset} --key ...`)"
            )
    if labels:
        if isinstance(source, str) and source.startswith("precomputed://"):
            # Neuroglancer can't query two property maps with different ids, so the project
            # labels replace the volume's own (generic) ones in this layer.
            source = {"url": source, "subsources": {"properties": False}}
        source = [source, *labels]
    layer = {
        "type": "segmentation",
        "name": name,
        "source": source,
        "segments": segments,
        "selectedAlpha": settings.get("selected_alpha", 0.35),
        "notSelectedAlpha": settings.get("not_selected_alpha", 0.0),
        "hideSegmentZero": True,
        "visible": bool(c.render(args.get("visible", settings.get("visible", True)))),
    }
    key = c.render(args.get("color_key"))
    color = c.render(args.get("color")) or settings.get("colors", {}).get(str(key))
    if color:
        layer["segmentDefaultColor"] = color
    if segment_colors:
        layer["segmentColors"] = segment_colors
    limit = c.render(args.get("max_visible", settings.get("max_visible_segments")))
    if limit not in (None, "") and layer["visible"] and len(segments) > int(limit):
        layer["visible"] = False
        c.warn(
            f"{name}: {len(segments):,} masks selected (more than {int(limit):,}), so the layer "
            "starts hidden: drawing them loads slowly. Turn it on when zoomed in, show points, "
            "or narrow the selection."
        )
    b.add(layer, panel)


def _apply_view(
    spec: dict[str, Any],
    ctx: RenderContext,
    target: dict[str, Any],
    focus: list[list[float]] | None = None,
) -> None:
    """Merge a view preset and explicit view settings into ``target``.

    Parameters
    ----------
    spec : dict
        ``center``, ``zoom_um``, ``layout``, ``orientation``, ``preset``. ``center:
        selection`` centres on the median position of the selected cells.
    ctx : RenderContext
        Current context.
    target : dict
        Panel or builder view to update.
    focus : list or None
        Positions (x, y, z in µm) of what the blocks selected, for ``center: selection``.
    """
    settings = ctx.pack.resolve_preset(ctx.render(spec.get("preset", "base.view")))
    target.update({k: v for k, v in settings.items() if k not in ("center",)})
    if "orientation" in spec:
        target["layout"] = ctx.render(spec["orientation"])
    for key in ("center", "zoom_um", "layout"):
        if key in spec:
            target[key] = ctx.render(spec[key])
    if target.get("center") == "selection":
        if focus:
            target["center"] = [statistics.median(p[i] for p in focus) for i in range(3)]
        else:
            del target["center"]  # nothing selected with a position: the volume centre


def view(args: dict[str, Any], ctx: RenderContext, b: Builder, panel: Panel | None) -> None:
    """Set the camera (centre, field of view, layout) of the view or current panel.

    Parameters
    ----------
    args : dict
        Block arguments.
    ctx : RenderContext
        Current context.
    b : Builder
        Output.
    panel : Panel or None
        Target panel.
    """
    _apply_view(args, ctx, panel.view if panel is not None else b.view, b.focus)


def panel(args: dict[str, Any], ctx: RenderContext, b: Builder, current: Panel | None) -> None:
    """Add one panel (layer-group viewer) with its own layers and camera.

    Parameters
    ----------
    args : dict
        Block arguments.
    ctx : RenderContext
        Current context.
    b : Builder
        Output.
    current : Panel or None
        Enclosing panel (panels can't nest).

    Raises
    ------
    EngineError
        If panels are nested.
    """
    if current is not None:
        raise EngineError("panels can't be nested")
    p = Panel(title=ctx.render(args.get("title")), link=ctx.render(args.get("link") or {}))
    start = len(b.focus)
    run_steps(args["layers"], ctx, b, p)
    if "view" in args:
        _apply_view(args["view"], ctx, p.view, b.focus[start:])  # this panel's selection only
    b.panels.append(p)


def layout(args: dict[str, Any], ctx: RenderContext, b: Builder, panel: Panel | None) -> None:  # noqa: ARG001
    """Choose how panels are arranged.

    Parameters
    ----------
    args : dict
        ``type`` (``row``, ``column`` or ``grid``) and ``max_cols``.
    ctx : RenderContext
        Current context.
    b : Builder
        Output.
    panel : Panel or None
        Unused.
    """
    b.layout = {"type": ctx.render(args["type"]), "max_cols": ctx.render(args.get("max_cols", 3))}


def for_each(args: dict[str, Any], ctx: RenderContext, b: Builder, panel: Panel | None) -> None:
    """Repeat steps for each value; an empty list means every value in the variable's domain.

    Parameters
    ----------
    args : dict
        ``var``, ``in`` and ``do``.
    ctx : RenderContext
        Current context.
    b : Builder
        Output.
    panel : Panel or None
        Target panel.
    """
    values = ctx.render(args["in"]) or ctx.domain(args["var"])
    for value in values:
        run_steps(args["do"], ctx.with_vars(**{args["var"]: value}), b, panel)


def review_layer(args: dict[str, Any], ctx: RenderContext, b: Builder, panel: Panel | None) -> None:
    """Add an empty annotation layer whose properties come from a review schema.

    Parameters
    ----------
    args : dict
        ``schema`` and optional ``name``.
    ctx : RenderContext
        Current context.
    b : Builder
        Output.
    panel : Panel or None
        Target panel.
    """
    schema = ctx.pack.reviews[ctx.render(args["schema"])]
    properties = []
    for name, spec in schema.fields.items():
        # Neuroglancer gives new annotations property value 0, so 0 must mean "not labelled".
        if spec.type in ("enum", "bool"):
            labels = [UNSET, *(spec.values if spec.type == "enum" else ["no", "yes"])]
            properties.append({
                "id": name,
                "type": "uint8",
                "enum_values": list(range(len(labels))),
                "enum_labels": labels,
            })
        elif spec.type in PROPERTY_TYPES:
            properties.append({"id": name, "type": PROPERTY_TYPES[spec.type]})
    layer = {
        "type": "annotation",
        "name": str(ctx.render(args.get("name") or f"{schema.id} review")),
        "source": {
            "url": "local://annotations",
            "transform": {"outputDimensions": ANNOTATION_DIMS},
        },
        "tool": TOOLS[schema.geometry[0]],
        "tab": "annotations",
        "annotationProperties": properties,
        "annotations": [],
    }
    b.add(layer, panel)
    b.reviews.append({
        "layer": layer["name"],
        "schema": schema.id,
        "variables": dict(ctx.variables),
    })


def annotations_from_table(
    args: dict[str, Any], ctx: RenderContext, b: Builder, panel: Panel | None
) -> None:
    """Add a point annotation layer from table rows.

    Parameters
    ----------
    args : dict
        ``table``, ``name``, ``centroid`` and optional ``filter``, ``unique_by``,
        ``properties``, ``color``, ``color_by``, ``preset``.
    ctx : RenderContext
        Current context.
    b : Builder
        Output.
    panel : Panel or None
        Target panel.

    Raises
    ------
    EngineError
        If a property column is not numeric.
    """
    settings = ctx.pack.resolve_preset(ctx.render(args.get("preset", "base.annotation_points")))
    table = args["table"]
    name = str(ctx.render(args["name"]))
    filters = ctx.render(args.get("filter") or {})
    conditions = _conditions(ctx, args)
    limit = ctx.render(args.get("limit"))
    limit = int(limit) if limit not in (None, "") else None
    unique = ctx.render(args.get("unique_by") or [])
    if conditions or limit is not None:
        # With unique_by, several rows make one point, so the limit applies after de-duplication.
        pushed = None if limit is None or unique else limit + 1
        rows = ctx.table_rows(table, filters, conditions, limit=pushed)
    else:
        rows = ctx.table_rows(table, filters)
    for column, wanted in filters.items():
        # Against this column's filter alone, so another column's miss isn't blamed on it.
        found = {row.get(column) for row in ctx.table_rows(table, {column: wanted})}
        missing = [
            v for v in (wanted if isinstance(wanted, list) else [wanted]) if str(v) not in found
        ]
        if missing:
            ctx.warn(f"{name}: {column} {missing} not in table '{table}'")
    if unique:
        seen, kept = set(), []
        for row in rows:
            key = tuple(row[c] for c in unique)
            if key not in seen:
                seen.add(key)
                kept.append(row)
        rows = kept
    sampled = limit is not None and len(rows) > limit
    if sampled:
        rows = rows[:limit]
        ctx.note(f"{name}: showing a fixed sample of {limit} points; raise the limit for more")
    if conditions and not rows:
        ctx.warn(f"{name}: no rows of table '{table}' match {conditions}")
    columns = ctx.render(args["centroid"])
    axes = ctx.render(args.get("centroid_axes", ["z", "y", "x"]))
    props = ctx.render(args.get("properties") or [])
    color_by = ctx.render(args.get("color_by") or "")
    point_colors: list[str] = []
    if color_by:
        column = _column(ctx, table, str(color_by))
        population = None
        if sampled:
            every = ctx.table_rows(table, filters, conditions, fields=[column])
            population = [r.get(column, "") for r in every]
        values = [r.get(column, "") for r in rows]
        point_colors = _colorize(ctx, values, args, settings, name, population)
    annotations = []
    unplaced = 0
    for i, row in enumerate(rows):
        if any(row.get(c, "") == "" for c in columns):
            unplaced += 1  # e.g. a cell with no spots, so no centroid, in this round
            continue
        point = ctx.table_point_um(table, row, columns, axes)
        try:
            values: list[Any] = [float(row[p]) for p in props]
        except ValueError as err:
            raise EngineError(f"table '{table}': property columns must be numeric ({err})") from err
        if point_colors:
            values.append(point_colors[i])
        annotations.append({
            "type": "point",
            "id": "-".join(row[c] for c in unique) if unique else str(i),
            "point": [point["x"], point["y"], point["z"]],
            "props": values,
        })
    if unplaced:
        where = ", ".join(columns)
        ctx.note(f"{name}: {unplaced} row(s) have no position ({where}) and aren't shown")
    b.focus += [a["point"] for a in annotations]
    size = float(settings.get("point_size", 6))
    properties = [{"id": p, "type": "float32"} for p in props]
    if point_colors:
        properties.append({"id": "color", "type": "rgb"})
    layer = {
        "type": "annotation",
        "name": name,
        "source": {
            "url": "local://annotations",
            "transform": {"outputDimensions": ANNOTATION_DIMS},
        },
        "annotationColor": ctx.render(args.get("color") or settings.get("color", "#ffd400")),
        "shader": (COLOR_SHADER if point_colors else POINT_SHADER).format(size=size),
        "annotationProperties": properties,
        "annotations": annotations,
    }
    b.add(layer, panel)


RENDERERS: dict[str, Renderer] = {
    "image_channels": image_channels,
    "segmentation": segmentation,
    "annotations_from_table": annotations_from_table,
    "view": view,
    "panel": panel,
    "layout": layout,
    "for_each": for_each,
    "review_layer": review_layer,
}
