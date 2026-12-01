"""S4: turn feature blocks into 2D layouts, one per combination of blocks.

Each block is encoded as columns (one-hot or multi-hot for categories, numbers as they are),
missing values are filled with the column mean, columns are standardised, and each block is
divided by the square root of its width so that wide blocks don't dominate. A layout reduces its
blocks to 2D with UMAP when ``umap-learn`` is installed (``[atlas]`` extra), else with PCA.

The ``scale`` layout is not a projection: x is log voxel size and y is log imaged volume.
"""

from __future__ import annotations

import math
import warnings
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import numpy as np

from .catalog import genotype_class
from .features import DIVISIONS, SCALE_TIERS
from .links import views_of
from .store import ATLAS, loads, write_rows

Reducer = Callable[[np.ndarray], np.ndarray]
LAYOUTS: dict[str, list[str]] = {
    "metadata": ["A"],
    "content": ["A", "B", "C"],
    "appearance": ["D"],
    "all": ["A", "B", "C", "D"],
}
TOP = {"project_name": 15, "cre_driver": 15, "injection_targets": 20, "genes": 40}


def _top(values: Iterable[Any], n: int) -> list[str]:
    """Return the ``n`` most common non-empty values.

    Parameters
    ----------
    values : Iterable
        Values or lists of values.
    n : int
        How many.

    Returns
    -------
    list[str]
        Most common first.
    """
    counts: Counter[str] = Counter()
    for value in values:
        items = value if isinstance(value, list) else [value]
        counts.update(str(v) for v in items if v not in (None, ""))
    return [v for v, _ in counts.most_common(n)]


def _onehot(values: list[Any], vocabulary: list[str], other: bool = True) -> np.ndarray:
    """Encode values (or lists of values) against a vocabulary.

    Parameters
    ----------
    values : list
        One value or list of values per row.
    vocabulary : list[str]
        Columns.
    other : bool
        Add a column for values outside the vocabulary.

    Returns
    -------
    np.ndarray
        ``(rows, len(vocabulary) [+1])`` of 0/1.
    """
    index = {v: i for i, v in enumerate(vocabulary)}
    out = np.zeros((len(values), len(vocabulary) + int(other)))
    for row, value in enumerate(values):
        for item in value if isinstance(value, list) else [value]:
            if item in (None, ""):
                continue
            if str(item) in index:
                out[row, index[str(item)]] = 1
            elif other:
                out[row, -1] = 1
    return out


def _numeric(rows: list[dict[str, Any]], fields: list[str]) -> np.ndarray:
    """Collect numeric fields, with NaN for missing values.

    Parameters
    ----------
    rows : list[dict]
        Merged rows.
    fields : list[str]
        Field names.

    Returns
    -------
    np.ndarray
        ``(rows, fields)``.
    """
    out = np.full((len(rows), len(fields)), np.nan)
    for i, row in enumerate(rows):
        for j, field in enumerate(fields):
            value = row.get(field)
            if isinstance(value, bool):
                value = float(value)
            if isinstance(value, (int, float)) and math.isfinite(value):
                out[i, j] = value
    return out


def blocks(rows: list[dict[str, Any]]) -> dict[str, np.ndarray]:
    """Encode merged rows as feature blocks A–D (with NaN where unknown).

    Parameters
    ----------
    rows : list[dict]
        Merged asset, link and feature rows.

    Returns
    -------
    dict[str, np.ndarray]
        Block letter -> matrix. Rows without image features are all NaN in block D.
    """
    get = {k: [r.get(k) for r in rows] for k in TOP}
    ages = [[math.log10(r["age_days"]) if (r.get("age_days") or 0) > 0 else None] for r in rows]
    a = np.hstack([
        _onehot([r["family"] for r in rows], sorted({r["family"] for r in rows}), other=False),
        _onehot(get["project_name"], _top(get["project_name"], TOP["project_name"])),
        _onehot(
            [r.get("labelled_class") for r in rows],
            sorted({str(r.get("labelled_class")) for r in rows}),
        ),
        _onehot(get["cre_driver"], _top(get["cre_driver"], TOP["cre_driver"])),
        _onehot(get["injection_targets"], _top(get["injection_targets"], TOP["injection_targets"])),
        _numeric([{"a": v[0]} for v in ages], ["a"]),
    ])
    for row in rows:
        for flag, count in (
            ("has_segmentation", "n_segmentation"),
            ("has_annotation", "n_annotation"),
        ):
            row[flag] = None if row.get(count) is None else row[count] > 0
        tier = row.get("scale_tier")
        row["tier_index"] = SCALE_TIERS.index(tier) if tier in SCALE_TIERS else None
    b = _numeric(
        rows,
        ["log_voxel", "log_extent", "n_channels", "log_cells", "log_spots", "has_segmentation",
         "has_annotation", "n_stages", "tier_index"],
    )  # fmt: skip
    ccf = [loads(r.get("ccf"), None) for r in rows]
    c_ccf = np.array([[(m or {}).get(d, 0.0) for d in [*DIVISIONS, "other"]] for m in ccf])
    c_ccf[[m is None for m in ccf]] = np.nan
    c = np.hstack([c_ccf, _onehot(get["genes"], _top(get["genes"], TOP["genes"]), other=False)])
    width = max((len(r.get("image_features") or []) for r in rows), default=0)
    d = np.full((len(rows), max(width, 1)), np.nan)
    for i, row in enumerate(rows):
        features = row.get("image_features")
        if features:
            d[i, : len(features)] = features
    return {"A": a, "B": b, "C": c, "D": d}


def standardize(block: np.ndarray) -> np.ndarray:
    """Fill NaN with column means, standardise columns, and scale by ``1/sqrt(width)``.

    Parameters
    ----------
    block : np.ndarray
        Feature block.

    Returns
    -------
    np.ndarray
        Block ready to concatenate (constant or empty columns become 0).
    """
    block = block.astype(float).copy()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN columns have no mean
        mean = np.nanmean(block, axis=0) if block.size else np.zeros(block.shape[1])
    mean = np.where(np.isnan(mean), 0.0, mean)
    rows, cols = np.where(np.isnan(block))
    block[rows, cols] = mean[cols]
    std = block.std(axis=0)
    block = (block - block.mean(axis=0)) / np.where(std > 0, std, 1.0)
    return block / math.sqrt(max(block.shape[1], 1))


def pca2(matrix: np.ndarray) -> np.ndarray:
    """Project rows onto their first two principal components.

    Parameters
    ----------
    matrix : np.ndarray
        Rows x features.

    Returns
    -------
    np.ndarray
        ``(rows, 2)``; zeros past the matrix's rank.
    """
    centered = matrix - matrix.mean(axis=0)
    out = np.zeros((matrix.shape[0], 2))
    if matrix.shape[0] < 2:
        return out
    u, s, _ = np.linalg.svd(centered, full_matrices=False)
    k = min(2, len(s))
    out[:, :k] = u[:, :k] * s[:k]
    return out


def default_reducer() -> tuple[Reducer, str]:
    """Return UMAP when available, else PCA.

    Returns
    -------
    tuple[Reducer, str]
        The reducer and its name.
    """
    try:
        import umap  # noqa: PLC0415 - optional dependency
    except ImportError:
        return pca2, "pca"

    def reduce(matrix: np.ndarray) -> np.ndarray:
        """Run UMAP (PCA for tiny inputs, where UMAP's neighbour graph fails).

        Parameters
        ----------
        matrix : np.ndarray
            Rows x features.

        Returns
        -------
        np.ndarray
            ``(rows, 2)``.
        """
        if matrix.shape[0] < 20:
            return pca2(matrix)
        model = umap.UMAP(n_neighbors=15, min_dist=0.15, random_state=0, n_jobs=1)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # sklearn deprecations raised inside umap
            return np.asarray(model.fit_transform(matrix))

    return reduce, "umap"


def _unit(points: np.ndarray) -> np.ndarray:
    """Scale finite points into the unit square (NaN rows stay NaN).

    Parameters
    ----------
    points : np.ndarray
        ``(rows, 2)``.

    Returns
    -------
    np.ndarray
        Scaled points.
    """
    out = points.astype(float).copy()
    finite = np.isfinite(out).all(axis=1)
    if finite.any():
        low, high = out[finite].min(axis=0), out[finite].max(axis=0)
        out[finite] = (out[finite] - low) / np.where(high > low, high - low, 1.0)
    return out


def merge(
    assets: list[dict[str, Any]], links: list[dict[str, Any]], features: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Join asset, link and feature rows by name (assets without a view are dropped).

    Parameters
    ----------
    assets, links, features : list[dict]
        Rows of the three tables.

    Returns
    -------
    list[dict]
        One merged row per asset that has at least one Neuroglancer view.
    """
    by_link = {r["name"]: r for r in links}
    by_feature = {r["name"]: r for r in features}
    rows = []
    for asset in assets:
        link = by_link.get(asset["name"]) or {}
        if not link.get("ng_url"):
            continue
        row = {**asset, **link, **(by_feature.get(asset["name"]) or {})}
        # Derived here, not stored with the features, so new rules apply on every embed.
        row["labelled_class"], row["cre_driver"] = genotype_class(asset.get("genotype"))
        # Pointer links are rebuilt from location + path on the page; only inline ones are kept.
        row["views"] = [
            {"kind": v["kind"], "path": v["path"]}
            | ({"url": v["url"]} if v["path"].startswith("synthesized:") else {})
            for v in views_of(link)
        ]
        row["image_features"] = loads(row.get("image_features"), None)
        rows.append(row)
    return rows


def embed(
    directory: Path,
    assets: list[dict[str, Any]],
    links: list[dict[str, Any]],
    features: list[dict[str, Any]],
    reducer: Reducer | None = None,
    reducer_name: str | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Compute every layout and write ``atlas.parquet``.

    Parameters
    ----------
    directory : Path
        Atlas directory.
    assets, links, features : list[dict]
        Rows of the three tables.
    reducer : Reducer or None
        Function from a matrix to 2D points; defaults to UMAP or PCA.
    reducer_name : str or None
        Name recorded for a custom reducer.

    Returns
    -------
    tuple[list[dict], str]
        Atlas rows (with ``x_<layout>``/``y_<layout>`` in 0–1, NaN when not placed) and the
        reducer's name.
    """
    if reducer is None:
        reducer, reducer_name = default_reducer()
    rows = merge(assets, links, features)
    if not rows:
        write_rows(directory / ATLAS, [])
        return [], reducer_name or "custom"
    encoded = blocks(rows)
    ready = {k: standardize(v) for k, v in encoded.items()}
    has_d = ~np.isnan(encoded["D"]).all(axis=1)
    for layout, letters in LAYOUTS.items():
        points = np.full((len(rows), 2), np.nan)
        subset = has_d if letters == ["D"] else np.ones(len(rows), dtype=bool)
        if subset.sum() >= 2:
            matrix = np.hstack([ready[k][subset] for k in letters])
            points[subset] = reducer(matrix)
        _store(rows, layout, _unit(points))
    scale = np.array([[r.get("log_voxel"), r.get("log_extent")] for r in rows], dtype=float)
    _store(rows, "scale", _unit(scale))
    public = [_public(r) for r in rows]
    write_rows(directory / ATLAS, public, json_columns=("views",))
    return public, reducer_name or "custom"


def _store(rows: list[dict[str, Any]], layout: str, points: np.ndarray) -> None:
    """Write one layout's coordinates into the rows.

    Parameters
    ----------
    rows : list[dict]
        Atlas rows.
    layout : str
        Layout name.
    points : np.ndarray
        ``(rows, 2)``.
    """
    for row, (x, y) in zip(rows, points):
        row[f"x_{layout}"] = round(float(x), 5) if math.isfinite(x) else None
        row[f"y_{layout}"] = round(float(y), 5) if math.isfinite(y) else None


PUBLIC = [
    "name", "family", "platform", "subject_id", "acquired", "processed", "latest",
    "project_name", "genotype", "labelled_class", "cre_driver", "species", "sex", "age_days",
    "injection_materials", "injection_targets", "kind", "ng_url", "views", "thumb",
    "voxel_um", "extent_um", "n_channels", "n_cells", "n_spots", "genes", "scale_tier",
    "thumb_space", "location", "spots_by_gene",
]  # fmt: skip


def _public(row: dict[str, Any]) -> dict[str, Any]:
    """Keep the fields the page shows, plus the layout coordinates.

    Parameters
    ----------
    row : dict
        Merged row.

    Returns
    -------
    dict
        Atlas row.
    """
    out = {k: row.get(k) for k in PUBLIC}
    out.update({k: v for k, v in row.items() if k.startswith(("x_", "y_"))})
    return out
