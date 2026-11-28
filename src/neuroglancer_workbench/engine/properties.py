"""Build Neuroglancer segment properties (labels, tags, numbers) from a pack table.

A ``segment_properties`` asset with a ``build`` spec is published as a precomputed
``neuroglancer_segment_properties`` source. A segmentation block's ``properties`` adds it to
the layer, so a plain link can search (``#Sst``), filter (``Sst>=10``) and sort cells.
"""

from __future__ import annotations

import math
from typing import Any

from neuroglancer_workbench.packs import Pack
from neuroglancer_workbench.packs.templates import TemplateError

from .context import EngineError, RenderContext
from .discovery import discover
from .sources import DataSource, SourceError


def build_for(pack: Pack, asset: str, key: str, source: DataSource) -> tuple[str, dict[str, Any]]:
    """Build a pack's ``segment_properties`` asset for one dataset.

    Parameters
    ----------
    pack : Pack
        The project pack.
    asset : str
        Asset name.
    key : str
        Discovery key (e.g. the mouse id).
    source : DataSource
        Where tables are read from.

    Returns
    -------
    tuple[str, dict]
        The asset's URL for that dataset and its ``info``.

    Raises
    ------
    EngineError
        If the asset isn't a buildable ``segment_properties`` asset or its data can't be read.
    """
    spec = pack.project.assets.get(asset)
    if spec is None or spec.kind != "segment_properties":
        raise EngineError(f"'{asset}' is not a segment_properties asset of '{pack.project.id}'")
    try:
        record = discover(source, pack.project.discovery, key)
        ctx = RenderContext(
            pack, source, record, {**pack.project.defaults, pack.project.discovery.key: key}
        )
        if spec.build:
            ctx = ctx.with_vars(**spec.build.variables)
        return ctx.asset_url(asset), build_info(ctx, asset)
    except (SourceError, TemplateError) as err:
        raise EngineError(f"{asset}: {err}") from err


def _number(text: str) -> float:
    """Parse a table cell as a number; blanks and non-numbers are 0.

    Parameters
    ----------
    text : str
        Cell text.

    Returns
    -------
    float
        The value (0 when blank, unparseable or not finite).
    """
    try:
        value = float(text)
    except (TypeError, ValueError):
        return 0.0
    return value if math.isfinite(value) else 0.0


def _tag(prefix: str, value: str) -> str:
    """Tag text for a value: the prefix plus the value, with spaces as underscores.

    Parameters
    ----------
    prefix : str
        Column prefix, e.g. ``ophys_``.
    value : str
        Cell text.

    Returns
    -------
    str
        The tag.
    """
    return prefix + "_".join(value.split())


def build_info(ctx: RenderContext, asset: str) -> dict[str, Any]:
    """Build the ``info`` of an inline segment-properties source from the asset's table.

    Parameters
    ----------
    ctx : RenderContext
        Context for the dataset (its discovery record and default variables).
    asset : str
        Name of a ``segment_properties`` asset with a ``build`` spec.

    Returns
    -------
    dict
        ``neuroglancer_segment_properties`` JSON: one entry per distinct id (first row wins),
        sorted numerically.

    Raises
    ------
    EngineError
        If the asset has no ``build`` spec or the table yields no ids.
    """
    spec = ctx.project.assets[asset].build
    if spec is None:
        raise EngineError(f"asset '{asset}' has no 'build' spec")
    c = ctx.with_vars(**spec.variables)
    fields = list(
        dict.fromkeys([
            spec.id_column,
            *([spec.label] if spec.label else []),
            *spec.tags,
            *spec.numbers,
        ])
    )
    rows: dict[int, dict[str, str]] = {}
    for row in c.table_rows(spec.table, {}, (), fields):
        text = str(row[spec.id_column]).strip()
        if not text:
            continue
        try:
            key = int(float(text))
        except ValueError:
            raise EngineError(f"'{spec.id_column}' value {text!r} is not a segment id") from None
        if key < 0:
            raise EngineError(f"'{spec.id_column}' value {text!r} is not a segment id")
        rows.setdefault(key, row)
    if not rows:
        raise EngineError(f"table '{spec.table}' has no ids in column '{spec.id_column}'")
    ids = sorted(rows)
    ordered = [rows[k] for k in ids]

    props: list[dict[str, Any]] = []
    if spec.label:
        props.append({
            "id": "label",
            "type": "label",
            "values": [r[spec.label] or "" for r in ordered],
        })
    if spec.tags:
        per_row = [
            [_tag(prefix, r[col]) for col, prefix in spec.tags.items() if (r[col] or "").strip()]
            for r in ordered
        ]
        tags = sorted({t for row in per_row for t in row})
        index = {t: i for i, t in enumerate(tags)}
        props.append({
            "id": "tags",
            "type": "tags",
            "tags": tags,
            "values": [sorted({index[t] for t in row}) for row in per_row],
        })
    for col in spec.numbers:
        values = [_number(r[col]) for r in ordered]
        integer = all(v.is_integer() for v in values)
        props.append({
            "id": col,
            "type": "number",
            "data_type": "int32" if integer else "float32",
            "values": [int(v) for v in values] if integer else values,
        })
    return {
        "@type": "neuroglancer_segment_properties",
        "inline": {"ids": [str(k) for k in ids], "properties": props},
    }
