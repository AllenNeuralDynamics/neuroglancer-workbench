"""Registry of recipe building blocks and discovery adapters.

Rendering is implemented per block in ``neuroglancer_workbench.engine``; this registry is
what tier-1 validation checks recipes against, so the two must stay in sync (a test checks).
Every block also accepts ``when``: a template; the step is skipped when it renders false.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ADAPTERS = frozenset({"ophys_mfish_catalog", "aind_docdb", "static"})


@dataclass(frozen=True)
class BlockSpec:
    """Arguments accepted by one building block.

    Attributes
    ----------
    required : frozenset[str]
        Arguments that must be present.
    optional : frozenset[str]
        Arguments that may be present.
    refs : dict[str, str]
        Arguments whose literal value names a pack object: ``asset``, ``table``,
        ``transform``, ``preset``, ``review`` or ``segment_properties`` (an asset of that kind).
    steps : frozenset[str]
        Arguments holding nested lists of steps.
    preset_kind : str or None
        Kind of preset the block's ``preset`` argument must name.
    together : dict[str, frozenset[str]]
        Arguments that need others alongside them.
    """

    required: frozenset[str] = frozenset()
    optional: frozenset[str] = frozenset()
    refs: dict[str, str] = field(default_factory=dict)
    steps: frozenset[str] = frozenset()
    preset_kind: str | None = None
    together: dict[str, frozenset[str]] = field(default_factory=dict)

    @property
    def allowed(self) -> frozenset[str]:
        """All argument names the block accepts.

        Returns
        -------
        frozenset[str]
            Union of required and optional arguments.
        """
        return self.required | self.optional


BLOCKS: dict[str, BlockSpec] = {
    "image_channels": BlockSpec(
        required=frozenset({"asset"}),
        optional=frozenset({
            "round",
            "wavelengths",
            "genes",
            "preset",
            "visible",
            "label",
            "transform",
            "channel_var",
            "channel_label",
        }),
        refs={"asset": "asset", "preset": "preset", "transform": "transform"},
        preset_kind="image",
    ),
    "segmentation": BlockSpec(
        required=frozenset({"asset"}),
        optional=frozenset({
            "round",
            "select",
            "select_table",
            "select_column",
            "select_where",
            "where",
            "color_by",
            "colormap",
            "color_range",
            "color",
            "color_key",
            "preset",
            "visible",
            "name",
            "transform",
            "centroid",
            "centroid_axes",
            "max_visible",
            "properties",
        }),
        refs={
            "asset": "asset",
            "preset": "preset",
            "transform": "transform",
            "select_table": "table",
            "properties": "segment_properties",
        },
        preset_kind="segmentation",
        together={
            "select_table": frozenset({"select_column"}),
            "select_column": frozenset({"select_table"}),
            "select_where": frozenset({"select_table"}),
            "where": frozenset({"select_table"}),
            "centroid": frozenset({"select_table"}),
            "color_by": frozenset({"select_table"}),
        },
    ),
    "annotations_from_table": BlockSpec(
        required=frozenset({"table", "name", "centroid"}),
        optional=frozenset({
            "filter",
            "where",
            "limit",
            "unique_by",
            "centroid_axes",
            "color",
            "color_by",
            "colormap",
            "color_range",
            "properties",
            "preset",
        }),
        refs={"table": "table", "preset": "preset"},
        preset_kind="annotation",
    ),
    "view": BlockSpec(
        optional=frozenset({"center", "zoom_um", "layout", "orientation", "preset"}),
        refs={"preset": "preset"},
        preset_kind="view",
    ),
    "panel": BlockSpec(
        required=frozenset({"layers"}),
        optional=frozenset({"title", "view", "link"}),
        steps=frozenset({"layers"}),
    ),
    "layout": BlockSpec(required=frozenset({"type"}), optional=frozenset({"max_cols"})),
    "for_each": BlockSpec(required=frozenset({"var", "in", "do"}), steps=frozenset({"do"})),
    "review_layer": BlockSpec(
        required=frozenset({"schema"}),
        optional=frozenset({"name"}),
        refs={"schema": "review"},
    ),
}
