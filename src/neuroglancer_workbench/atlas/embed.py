"""S4: turn feature blocks into 2D layouts, one per combination of blocks.

Categories are one-hot (or multi-hot) groups, kept as 0/1 and weighted per group, so that any
two different values of a group are the same distance apart however rare they are; values held
by fewer than ``MIN_COUNT`` datasets share an "other" column. Numbers are standardised, missing
values take the column mean, and each numeric block is divided by the square root of its width so
that wide blocks don't dominate. A layout reduces its weighted blocks to 2D with UMAP when
``umap-learn`` is installed (``[atlas]`` extra), else with PCA.

Datasets with identical rows (common in metadata: same project, driver and family) are reduced
once and then packed in a small disc around their shared point, within a fraction of the
distance to the nearest other point. Reducing thousands of exact duplicates instead scatters
them into hundreds of tiny islands with no global structure.

The ``scale`` layout is not a projection: x is log voxel size, spread slightly within each voxel
size by acquisition date, and y is log imaged volume, both on fixed axes (``SCALE_AXES``).
"""

from __future__ import annotations

import math
import warnings
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import numpy as np

from .catalog import genotype_class
from .features import SCALE_TIERS, scale_tier
from .links import views_of
from .store import ATLAS, loads, write_rows

Reducer = Callable[..., np.ndarray]
# Layout -> (block weights, UMAP settings). F is the family, A the rest of the metadata, B the
# scale numbers and D the image features. Content (CCF fingerprints, gene panels) was dropped:
# nearly every brain has the same dominant division, so it added a split, not clusters.
LAYOUTS: dict[str, tuple[dict[str, float], dict[str, float]]] = {
    "all": ({"F": 0.5, "A": 1.0, "B": 1.0, "D": 1.0}, {"n_neighbors": 100, "min_dist": 0.3}),
    "metadata": ({"F": 1.5, "A": 1.0}, {"n_neighbors": 100, "min_dist": 0.5}),
    "appearance": ({"D": 1.0}, {"n_neighbors": 15, "min_dist": 0.15}),
}
# Categorical groups of block A: field -> (weight, multi-valued).
GROUPS = {
    "project_name": (1.0, False),
    "labelled_class": (1.0, False),
    "cre_driver": (1.0, False),
    "injection_targets": (0.7, True),
}
MIN_COUNT = 15  # rarer values go to the group's "other" column
TOP = 30  # at most this many columns per group
PACK = 0.45  # duplicates fill this fraction of the distance to the nearest other point
SCALE_BAND = 0.02  # log10 units of x spread per sqrt(datasets) sharing a voxel size …
SCALE_BAND_MAX = 0.3  # … up to this width
# Fixed axes of the scale layout (log10), so it reads as the synapse -> whole-brain continuum and
# keeps its meaning as families are added: voxel size 1 nm – 300 µm, imaged volume 1e3 – 1e14 µm³.
SCALE_AXES = {"x": (-3.0, 2.5), "y": (3.0, 14.0)}
# Projects imaged in expanded tissue: project -> linear expansion factor. Their voxel sizes and
# extents are divided by it, so the map shows tissue scale (metadata doesn't record it yet).
EXPANSION = {"PLACE": 16.0}


def _top(values: Iterable[Any], n: int, min_count: int = 1) -> list[str]:
    """Return the ``n`` most common non-empty values held at least ``min_count`` times.

    Parameters
    ----------
    values : Iterable
        Values or lists of values.
    n : int
        How many.
    min_count : int
        Fewest occurrences kept.

    Returns
    -------
    list[str]
        Most common first.
    """
    counts: Counter[str] = Counter()
    for value in values:
        items = value if isinstance(value, list) else [value]
        counts.update(str(v) for v in items if v not in (None, ""))
    return [v for v, c in counts.most_common(n) if c >= min_count]


def _group(values: list[Any], weight: float, multi: bool = False, min_count: int = 1) -> np.ndarray:
    """Encode one categorical field as weighted 0/1 columns.

    Two datasets with different single values end up ``weight`` apart.

    Parameters
    ----------
    values : list
        One value (or, with ``multi``, a list of values) per row.
    weight : float
        Distance between different values.
    multi : bool
        Rows hold lists; each row is scaled to unit length.
    min_count : int
        Values held fewer times share the "other" column.

    Returns
    -------
    np.ndarray
        ``(rows, columns)``.
    """
    columns = _onehot(values, _top(values, TOP, min_count))
    if multi:
        lengths = np.sqrt(columns.sum(axis=1, keepdims=True))
        columns = columns / np.where(lengths > 0, lengths, 1.0)
    return columns * weight / math.sqrt(2)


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
    """Encode merged rows as feature blocks (categories weighted, numbers with NaN if unknown).

    Parameters
    ----------
    rows : list[dict]
        Merged asset, link and feature rows.

    Returns
    -------
    dict[str, np.ndarray]
        ``F`` family and ``A`` metadata groups (ready to use, unit weight); ``B`` scale and
        ``D`` image features (to standardise). Rows without image features are NaN in D.
    """
    f = _group([r["family"] for r in rows], 1.0)
    a = np.hstack([
        _group([r.get(field) for r in rows], weight, multi, MIN_COUNT)
        for field, (weight, multi) in GROUPS.items()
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
    width = max((len(r.get("image_features") or []) for r in rows), default=0)
    d = np.full((len(rows), max(width, 1)), np.nan)
    for i, row in enumerate(rows):
        features = row.get("image_features")
        if features:
            d[i, : len(features)] = features
    return {"F": f, "A": a, "B": b, "D": d}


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


def pca2(matrix: np.ndarray, **_settings: float) -> np.ndarray:
    """Project rows onto their first two principal components.

    Parameters
    ----------
    matrix : np.ndarray
        Rows x features.
    **_settings : float
        UMAP settings, ignored.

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

    def reduce(matrix: np.ndarray, n_neighbors: float = 15, min_dist: float = 0.15) -> np.ndarray:
        """Run UMAP (PCA for tiny inputs, where UMAP's neighbour graph fails).

        Parameters
        ----------
        matrix : np.ndarray
            Rows x features.
        n_neighbors : float
            Neighbourhood size (capped below the number of rows).
        min_dist : float
            How tightly points pack.

        Returns
        -------
        np.ndarray
            ``(rows, 2)``.
        """
        if matrix.shape[0] < 20:
            return pca2(matrix)
        model = umap.UMAP(
            n_neighbors=int(min(n_neighbors, matrix.shape[0] - 1)),
            min_dist=min_dist,
            random_state=0,
            n_jobs=1,
        )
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


def reduce_unique(matrix: np.ndarray, reducer: Reducer, **settings: float) -> np.ndarray:
    """Reduce distinct rows once, then pack duplicates in a disc around their point.

    Parameters
    ----------
    matrix : np.ndarray
        Rows x features.
    reducer : Reducer
        Matrix -> 2D points.
    **settings : float
        Passed to the reducer.

    Returns
    -------
    np.ndarray
        ``(rows, 2)``; duplicates sit on a sunflower spiral (deterministic) whose radius is
        ``PACK`` times the distance from their point to the nearest other one.
    """
    keys: dict[bytes, int] = {}
    index = np.array([keys.setdefault(np.round(row, 6).tobytes(), len(keys)) for row in matrix])
    first = np.unique(index, return_index=True)[1]
    unique = reducer(matrix[first], **settings).astype(float)
    points = unique[index]
    if len(unique) < 2:
        return points
    members: dict[int, list[int]] = defaultdict(list)
    for row, group in enumerate(index):
        members[group].append(row)
    for group, rows in members.items():
        if len(rows) > 1:
            gaps = np.sqrt(((unique - unique[group]) ** 2).sum(axis=1))
            gaps[group] = np.inf
            k = np.arange(len(rows))
            radius = PACK * float(gaps.min()) * np.sqrt((k + 0.5) / len(rows))
            angle = k * 2.39996  # the golden angle
            points[rows] += np.c_[radius * np.cos(angle), radius * np.sin(angle)]
    return points


def scale_points(rows: list[dict[str, Any]]) -> np.ndarray:
    """Place datasets by log voxel size (x) and log imaged volume (y).

    Many datasets share a voxel size (to 0.01 in log10), so within each size they spread in x by
    acquisition date, oldest left, over a band ``SCALE_BAND * sqrt(n)`` wide (at most
    ``SCALE_BAND_MAX``): large groups become visible bands, single datasets stay put.

    Parameters
    ----------
    rows : list[dict]
        Merged rows.

    Returns
    -------
    np.ndarray
        ``(rows, 2)``; NaN where either value is unknown.
    """
    points = np.array([[r.get("log_voxel"), r.get("log_extent")] for r in rows], dtype=float)
    columns: dict[float, list[int]] = defaultdict(list)
    for i, x in enumerate(points[:, 0]):
        if math.isfinite(x):
            columns[round(x, 2)].append(i)
    for members in columns.values():
        if len(members) > 1:
            members.sort(key=lambda i: (rows[i].get("acquired") or "", rows[i]["name"]))
            width = min(SCALE_BAND * math.sqrt(len(members)), SCALE_BAND_MAX)
            points[members, 0] += np.linspace(-0.5, 0.5, len(members)) * width
    return points


def scale_unit(points: np.ndarray) -> np.ndarray:
    """Map scale points onto the unit square of the fixed ``SCALE_AXES`` (clipped).

    Parameters
    ----------
    points : np.ndarray
        ``(rows, 2)`` log voxel size and log imaged volume.

    Returns
    -------
    np.ndarray
        Points in 0–1 (NaN rows stay NaN).
    """
    out = points.astype(float).copy()
    for axis, (low, high) in enumerate(SCALE_AXES.values()):
        out[:, axis] = np.clip((out[:, axis] - low) / (high - low), 0.0, 1.0)
    return out


def to_tissue(row: dict[str, Any]) -> None:
    """Convert an expanded sample's sizes to tissue space, in place (see ``EXPANSION``).

    Voxel size and extent are divided by the expansion factor; their logs and the scale tier
    are recomputed. Rows of other projects are left as they are.

    Parameters
    ----------
    row : dict
        Merged row.
    """
    factor = EXPANSION.get(row.get("project_name") or "")
    if not factor:
        return
    row["expansion"] = factor
    if row.get("voxel_um"):
        row["voxel_um"] = row["voxel_um"] / factor
    extent = loads(row.get("extent_um"), None)
    if extent:
        row["extent_um"] = [round(v / factor, 2) for v in extent]
    row["log_voxel"] = math.log10(row["voxel_um"]) if row.get("voxel_um") else None
    row["log_extent"] = math.log10(math.prod(row["extent_um"])) if extent else None
    row["scale_tier"] = scale_tier(row.get("voxel_um"), row.get("extent_um") or None)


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
        to_tissue(row)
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
    ready = {k: v if k in ("F", "A") else standardize(v) for k, v in encoded.items()}
    has_d = ~np.isnan(encoded["D"]).all(axis=1)
    for layout, (weights, settings) in LAYOUTS.items():
        points = np.full((len(rows), 2), np.nan)
        subset = has_d if list(weights) == ["D"] else np.ones(len(rows), dtype=bool)
        if subset.sum() >= 2:
            matrix = np.hstack([ready[k][subset] * w for k, w in weights.items()])
            points[subset] = reduce_unique(matrix, reducer, **settings)
        _store(rows, layout, _unit(points))
    _store(rows, "scale", scale_unit(scale_points(rows)))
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
    "thumb_space", "location", "spots_by_gene", "expansion",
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
