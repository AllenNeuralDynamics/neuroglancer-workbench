"""Small, dependency-light readers for OME-Zarr metadata and zarr v2 chunks."""

from __future__ import annotations

from typing import Any

import numcodecs
import numpy as np

from .sources import DataSource, SourceError, read_json

_UNIT_TO_UM = {
    None: 1.0,
    "": 1.0,
    "micrometer": 1.0,
    "um": 1.0,
    "nanometer": 1e-3,
    "nm": 1e-3,
    "millimeter": 1e3,
    "mm": 1e3,
}


def _multiscale(zattrs: dict[str, Any], url: str) -> dict[str, Any]:
    """Return the first multiscale entry of an OME-Zarr ``.zattrs``.

    Parameters
    ----------
    zattrs : dict
        Parsed ``.zattrs``.
    url : str
        Store URL, for messages.

    Returns
    -------
    dict
        The multiscale description.

    Raises
    ------
    SourceError
        If the store has no OME multiscales metadata.
    """
    try:
        return zattrs["multiscales"][0]
    except (KeyError, IndexError, TypeError):
        raise SourceError(f"{url} has no OME-Zarr multiscales metadata") from None


def voxel_size_um(source: DataSource, url: str, level: int) -> dict[str, float]:
    """Return the voxel size of each space axis at a pyramid level, in micrometres.

    Parameters
    ----------
    source : DataSource
        Where to read from.
    url : str
        OME-Zarr store URL.
    level : int
        Pyramid level (index into ``datasets``).

    Returns
    -------
    dict[str, float]
        Axis name -> voxel size in µm, for space axes only.

    Raises
    ------
    SourceError
        If the level or a unit is unknown.
    """
    ms = _multiscale(read_json(source, f"{url}/.zattrs"), url)
    try:
        dataset = ms["datasets"][level]
    except IndexError:
        raise SourceError(f"{url} has no pyramid level {level}") from None
    scale = next(t["scale"] for t in dataset["coordinateTransformations"] if t["type"] == "scale")
    sizes = {}
    for axis, value in zip(ms["axes"], scale):
        if axis.get("type") == "space":
            unit = axis.get("unit")
            if unit not in _UNIT_TO_UM:
                raise SourceError(f"{url}: unsupported unit {unit!r} on axis {axis['name']}")
            sizes[axis["name"]] = float(value) * _UNIT_TO_UM[unit]
    return sizes


def extent_um(source: DataSource, url: str, level: int = 0) -> dict[str, tuple[float, float]]:
    """Return the physical bounds of each space axis of an OME-Zarr store.

    Parameters
    ----------
    source : DataSource
        Where to read from.
    url : str
        OME-Zarr store URL.
    level : int
        Pyramid level to read the shape of.

    Returns
    -------
    dict[str, tuple[float, float]]
        Axis name -> (start, stop) in µm, from the level's shape, scale and translation.

    Raises
    ------
    SourceError
        If the metadata can't be read, isn't OME-Zarr 0.4 style, or a unit is unknown.
    """
    ms = _multiscale(read_json(source, f"{url}/.zattrs"), url)
    try:
        dataset = ms["datasets"][level]
    except IndexError:
        raise SourceError(f"{url} has no pyramid level {level}") from None
    try:
        scale, offset = _affine(dataset["coordinateTransformations"])
        # Multiscale-level transforms apply on top of the dataset's (OME 0.4).
        outer_scale, outer_offset = _affine(ms.get("coordinateTransformations", []), len(scale))
        shape = read_json(source, f"{url}/{dataset['path']}/.zarray")["shape"]
        bounds = {}
        for i, (axis, n) in enumerate(zip(ms["axes"], shape)):
            if axis.get("type") != "space":
                continue
            unit = axis.get("unit")
            if unit not in _UNIT_TO_UM:
                raise SourceError(f"{url}: unsupported unit {unit!r} on axis {axis['name']}")
            step, start = scale[i] * outer_scale[i], offset[i] * outer_scale[i] + outer_offset[i]
            factor = _UNIT_TO_UM[unit]
            bounds[axis["name"]] = (start * factor, (start + n * step) * factor)
    except (KeyError, TypeError, AttributeError, IndexError) as err:
        raise SourceError(f"{url}: can't read the volume's bounds ({err!r})") from None
    return bounds


def _affine(transforms: list[dict[str, Any]], ndim: int | None = None) -> tuple[list, list]:
    """Split OME ``coordinateTransformations`` into scale and translation.

    Parameters
    ----------
    transforms : list[dict]
        ``scale`` and optional ``translation`` entries.
    ndim : int or None
        Dimensions, for identity defaults when there is no ``scale``.

    Returns
    -------
    tuple[list, list]
        Scale and translation per axis; raises ``KeyError`` if a needed scale is missing.
    """
    by_type = {t["type"]: t for t in transforms}
    if "scale" in by_type or ndim is None:
        scale = by_type["scale"]["scale"]
    else:
        scale = [1.0] * ndim
    offset = by_type.get("translation", {}).get("translation", [0.0] * len(scale))
    return scale, offset


def coarsest_level(source: DataSource, url: str) -> int:
    """Return the index of the coarsest pyramid level.

    Parameters
    ----------
    source : DataSource
        Where to read from.
    url : str
        OME-Zarr store URL.

    Returns
    -------
    int
        Last level index.
    """
    return len(_multiscale(read_json(source, f"{url}/.zattrs"), url)["datasets"]) - 1


def central_chunk(source: DataSource, url: str, level: int) -> np.ndarray:
    """Decode the chunk at the centre of one pyramid level (a cheap intensity sample).

    Parameters
    ----------
    source : DataSource
        Where to read from.
    url : str
        OME-Zarr store URL.
    level : int
        Pyramid level.

    Returns
    -------
    np.ndarray
        The chunk's values, flattened.
    """
    ms = _multiscale(read_json(source, f"{url}/.zattrs"), url)
    array_url = f"{url}/{ms['datasets'][level]['path']}"
    meta = read_json(source, f"{array_url}/.zarray")
    index = [s // 2 // c for s, c in zip(meta["shape"], meta["chunks"])]
    return _decode(source.read_bytes(_chunk_url(array_url, meta, index)), meta)


def _chunk_url(array_url: str, meta: dict[str, Any], index: list[int]) -> str:
    """Return the URL of one chunk.

    Parameters
    ----------
    array_url : str
        Array URL.
    meta : dict
        Parsed ``.zarray``.
    index : list[int]
        Chunk index per axis.

    Returns
    -------
    str
        Chunk URL.
    """
    sep = meta.get("dimension_separator", ".")
    return f"{array_url}/{sep.join(map(str, index))}"


def _decode(raw: bytes, meta: dict[str, Any]) -> np.ndarray:
    """Decode one stored chunk to a flat array.

    Parameters
    ----------
    raw : bytes
        Stored chunk.
    meta : dict
        Parsed ``.zarray`` (compressor, filters, dtype).

    Returns
    -------
    np.ndarray
        Values, flattened.
    """
    data = numcodecs.get_codec(meta["compressor"]).decode(raw) if meta["compressor"] else raw
    for spec in reversed(meta.get("filters") or []):
        data = numcodecs.get_codec(spec).decode(data)
    return np.frombuffer(data, dtype=meta["dtype"])


def level_shape(source: DataSource, url: str, level: int) -> list[int]:
    """Return the array shape of one pyramid level.

    Parameters
    ----------
    source : DataSource
        Where to read from.
    url : str
        OME-Zarr store URL.
    level : int
        Pyramid level.

    Returns
    -------
    list[int]
        Shape, in the store's axis order.
    """
    ms = _multiscale(read_json(source, f"{url}/.zattrs"), url)
    return list(read_json(source, f"{url}/{ms['datasets'][level]['path']}/.zarray")["shape"])


def read_level(
    source: DataSource, url: str, level: int, max_chunks: int = 64, chunks: DataSource | None = None
) -> np.ndarray:
    """Read a whole (coarse) pyramid level into memory.

    Missing chunks are filled with the array's fill value, as zarr does.

    Parameters
    ----------
    source : DataSource
        Where to read metadata from.
    url : str
        OME-Zarr store URL.
    level : int
        Pyramid level.
    max_chunks : int
        Refuse levels stored in more chunks than this (pick a coarser level).
    chunks : DataSource or None
        Where to read chunks from (e.g. an uncached source); defaults to ``source``.

    Returns
    -------
    np.ndarray
        The level, in the store's axis order.

    Raises
    ------
    SourceError
        If the level has more than ``max_chunks`` chunks, or uses an unsupported layout.
    """
    ms = _multiscale(read_json(source, f"{url}/.zattrs"), url)
    array_url = f"{url}/{ms['datasets'][level]['path']}"
    meta = read_json(source, f"{array_url}/.zarray")
    shape, size = meta["shape"], meta["chunks"]
    if meta.get("order", "C") != "C":
        raise SourceError(f"{array_url}: only C-order chunks are supported")
    grid = [-(-s // c) for s, c in zip(shape, size)]
    if int(np.prod(grid)) > max_chunks:
        raise SourceError(f"{array_url} has {int(np.prod(grid))} chunks (> {max_chunks})")
    fill = meta.get("fill_value") or 0
    out = np.full(shape, fill, dtype=meta["dtype"])
    reader = chunks or source
    for index in np.ndindex(*grid):
        try:
            raw = reader.read_bytes(_chunk_url(array_url, meta, list(index)))
        except SourceError:
            continue  # zarr leaves chunks that hold only the fill value unwritten
        block = _decode(raw, meta).reshape(size)
        region = tuple(slice(i * c, min((i + 1) * c, s)) for i, c, s in zip(index, size, shape))
        out[region] = block[tuple(slice(0, r.stop - r.start) for r in region)]
    return out


def percentile_range(values: np.ndarray, low: float, high: float) -> list[float]:
    """Return a contrast window from the non-zero values of a sample.

    Parameters
    ----------
    values : np.ndarray
        Sample values.
    low : float
        Lower percentile.
    high : float
        Upper percentile.

    Returns
    -------
    list[float]
        ``[low_value, high_value]``.

    Raises
    ------
    SourceError
        If the sample has no non-zero values.
    """
    signal = values[values > 0]
    if signal.size == 0:
        raise SourceError("the sampled chunk is empty")
    lo, hi = np.percentile(signal, [low, high])
    return [round(float(lo), 2), round(float(hi), 2)]
