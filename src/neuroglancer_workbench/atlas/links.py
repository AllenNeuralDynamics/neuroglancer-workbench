"""S1–S2: find each asset's Neuroglancer views on S3, pick the best, and summarise it.

Pipelines write Neuroglancer states as JSON next to the data (``fused_ng.json``,
``neuroglancer_config.json``, …). One anonymous ``ListObjectsV2`` call per asset finds them.
Views are ranked (fused or atlas views first, tile and QC views last), and the best is read for
its layers and voxel size. HCR rounds that have fused volumes but no fused view get a
synthesized one: a state with a layer per channel, named by gene.
"""

from __future__ import annotations

import re
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import numpy as np

from neuroglancer_workbench.engine.sources import DataSource, SourceError, read_json
from neuroglancer_workbench.engine.state import PANEL_PIXELS, dimensions, state_url
from neuroglancer_workbench.engine.zarr import (
    central_chunk,
    coarsest_level,
    extent_um,
    level_shape,
    voxel_size_um,
)

from .store import LINKS, collect, loads, parallel, read_rows

Fetch = Callable[[str], bytes]
NG_FILE = re.compile(r"(neuroglancer|_ng\.json$|ng_link|^cc_ng_)", re.IGNORECASE)
# (pattern on the path inside the asset, kind, rank): lower ranks are better views.
RANKS: list[tuple[str, str, int]] = [
    (r"^image_atlas_alignment/neuroglancer_config\.json$", "atlas", 0),
    (r"^fused_ng(_link)?\.json$", "fused", 0),
    (r"^synthesized:fused$", "fused", 1),
    (r"^neuroglancer_config\.json$", "fused", 1),
    (r"^radially_corrected_neuroglancer\.json$", "tiles", 3),
    (r"^camera_aligned_neuroglancer\.json$", "tiles", 4),
    (r"stitch.*neuroglancer\.json$", "tiles", 5),
    (r"corrected_ng\.json$", "tiles", 6),
    (r"spot.*ng_link\.json$", "spots", 7),
    (r"^cc_ng_.*\.json$", "crosstalk", 8),
]
OTHER = ("other", 9)
# Channels by excitation wavelength (nm) -> display colour; the workspace's standard palette.
PALETTE = {
    405: "#9e9e9e",
    445: "#6a8fd8",
    488: "#2E8B57",
    514: "#D95F5F",
    561: "#3F78BF",
    594: "#33B5C5",
    639: "#8A63B8",
}
THUMB_SIDE = 64  # the coarsest level whose longer side is at least this many pixels


def _get(url: str) -> bytes:
    """Fetch a URL (the default ``Fetch``).

    Parameters
    ----------
    url : str
        HTTPS URL.

    Returns
    -------
    bytes
        Body.
    """
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed S3 host
        return response.read()


def list_prefix(location: str, fetch: Fetch | None = None) -> tuple[list[str], list[str]]:
    """List one level of an S3 prefix anonymously.

    Parameters
    ----------
    location : str
        ``s3://bucket/prefix`` (a trailing slash is added).
    fetch : Fetch or None
        Function returning the body at a URL (for tests).

    Returns
    -------
    tuple[list[str], list[str]]
        File names and sub-folder names (with a trailing ``/``), relative to the prefix.

    Raises
    ------
    SourceError
        If the bucket can't be listed.
    """
    fetch = fetch or _get
    parsed = urlparse(location)
    prefix = parsed.path.lstrip("/").rstrip("/") + "/"
    files: list[str] = []
    folders: list[str] = []
    token = None
    while True:
        url = (
            f"https://{parsed.netloc}.s3.amazonaws.com/?list-type=2&delimiter=%2F"
            f"&prefix={quote(prefix, safe='')}"
            + (f"&continuation-token={quote(token, safe='')}" if token else "")
        )
        try:
            root = ET.fromstring(fetch(url))  # noqa: S314 - S3's own XML
        except Exception as err:  # noqa: BLE001 - network and parse errors alike
            raise SourceError(f"can't list {location}: {err}") from err
        ns = {"s": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {}
        tag = (lambda name: f"s:{name}") if ns else (lambda name: name)
        files += [
            e.text[len(prefix) :]
            for e in root.findall(f"{tag('Contents')}/{tag('Key')}", ns)
            if e.text and e.text != prefix
        ]
        folders += [
            e.text[len(prefix) :]
            for e in root.findall(f"{tag('CommonPrefixes')}/{tag('Prefix')}", ns)
            if e.text
        ]
        truncated = root.find(tag("IsTruncated"), ns)
        next_token = root.find(tag("NextContinuationToken"), ns)
        if truncated is None or truncated.text != "true" or next_token is None:
            return files, folders
        token = next_token.text


def classify(path: str) -> tuple[str, int]:
    """Return the kind and rank of a state file.

    Parameters
    ----------
    path : str
        Path inside the asset, or ``synthesized:<kind>``.

    Returns
    -------
    tuple[str, int]
        Kind (``atlas``, ``fused``, ``tiles``, ``spots``, ``crosstalk``, ``other``) and rank.
    """
    for pattern, kind, rank in RANKS:
        if re.search(pattern, path):
            return kind, rank
    return OTHER


def wavelength(name: str) -> int | None:
    """Return the excitation wavelength in a channel or layer name.

    Parameters
    ----------
    name : str
        E.g. ``channel_488.zarr``, ``CH_561:gene_2``, ``Ex_639_Em_667.zarr``.

    Returns
    -------
    int or None
        Wavelength in nm, if the name has a 3-digit number in the visible range.
    """
    for match in re.findall(r"(?<!\d)(\d{3})(?!\d)", name):
        if 350 <= int(match) <= 800:
            return int(match)
    return None


def channel_color(name: str) -> str:
    """Return the palette colour nearest to a channel's wavelength.

    Parameters
    ----------
    name : str
        Channel or layer name.

    Returns
    -------
    str
        Hex colour (grey when the name has no wavelength).
    """
    nm = wavelength(name)
    if nm is None:
        return "#9e9e9e"
    return PALETTE[min(PALETTE, key=lambda w: abs(w - nm))]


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
            return source[len(prefix) :]
    return source


def summarize_state(state: dict[str, Any]) -> dict[str, Any]:
    """Summarise a Neuroglancer state: layer counts, image sources, voxel size.

    Parameters
    ----------
    state : dict
        Neuroglancer state (layers as a list or a name -> layer mapping).

    Returns
    -------
    dict
        ``n_image``, ``n_segmentation``, ``n_annotation``, ``image_sources`` (name, url) and
        ``voxel_um`` (smallest x/y/z step in µm, or None).
    """
    layers = state.get("layers") or []
    if isinstance(layers, dict):
        layers = [{"name": k, **v} for k, v in layers.items()]
    counts = {"image": 0, "segmentation": 0, "annotation": 0}
    sources = []
    for layer in layers:
        kind = layer.get("type")
        if kind in counts:
            counts[kind] += 1
        url = layer_url(layer.get("source"))
        remote = bool(url) and url.startswith(("s3://", "gs://", "http://", "https://"))
        if kind == "image" and remote and ".zarr" in url:
            sources.append([str(layer.get("name", "")), url])
    steps = []
    for axis, value in (state.get("dimensions") or {}).items():
        if axis in ("x", "y", "z") and isinstance(value, list) and len(value) == 2:
            scale = {"m": 1e6, "um": 1.0, "nm": 1e-3, "mm": 1e3}.get(value[1])
            if scale:
                steps.append(float(value[0]) * scale)
    return {
        "n_image": counts["image"],
        "n_segmentation": counts["segmentation"],
        "n_annotation": counts["annotation"],
        "image_sources": sources,
        "voxel_um": min(steps) if steps else None,
    }


def thumb_level(source: DataSource, url: str, side: int = THUMB_SIDE) -> int:
    """Pick the coarsest pyramid level whose longer y/x side is at least ``side`` pixels.

    Parameters
    ----------
    source : DataSource
        Where to read metadata from.
    url : str
        OME-Zarr store URL.
    side : int
        Minimum longer side in pixels.

    Returns
    -------
    int
        Level index; 0 when no level is that large.
    """
    for level in range(coarsest_level(source, url), -1, -1):
        if max(level_shape(source, url, level)[-2:]) >= side:
            return level
    return 0


def _contrast(source: DataSource, url: str) -> list[float] | None:
    """Return a display range from the central chunk of the thumbnail level.

    Parameters
    ----------
    source : DataSource
        Where to read from.
    url : str
        OME-Zarr store URL.

    Returns
    -------
    list[float] or None
        ``[low, high]`` (1st and 99.5th percentiles of non-zero values), or None if unreadable.
    """
    try:
        values = central_chunk(source, url, thumb_level(source, url))
    except (SourceError, KeyError, ValueError, TypeError):
        return None
    signal = values[values > 0]
    if signal.size == 0:
        return None
    low, high = (float(v) for v in np.percentile(signal, [1, 99.5]))
    return [round(low, 1), round(max(high, low + 1), 1)]


def synthesize_fused(
    location: str, channels: list[str], genes: dict[str, str], source: DataSource
) -> dict[str, Any]:
    """Build a Neuroglancer state for an HCR round's fused channels.

    Parameters
    ----------
    location : str
        Asset ``s3://`` prefix.
    channels : list[str]
        Store names under ``image_tile_fusing/fused/`` (``channel_488.zarr``, …).
    genes : dict[str, str]
        Wavelength text -> gene (from ``processing_manifest.json``).
    source : DataSource
        Reads store metadata for contrast.

    Returns
    -------
    dict
        Neuroglancer state; the 405 nm (nuclear) channel is hidden when others exist.
    """
    layers = []
    for store in sorted(channels, key=lambda c: wavelength(c) or 0):
        nm = wavelength(store)
        url = f"{location}/image_tile_fusing/fused/{store}"
        name = f"CH_{nm}" + (f" {genes[str(nm)]}" if str(nm) in genes else "")
        rng = _contrast(source, url) or [0, 2000]
        shader = (
            f'#uicontrol vec3 color color(default="{channel_color(store)}")\n'
            "#uicontrol invlerp normalized\n"
            "void main() { emitRGB(color * normalized()); }"
        )
        layers.append({
            "type": "image",
            "source": f"zarr://{url}",
            "name": name,
            "blend": "additive",
            "shader": shader,
            "shaderControls": {"normalized": {"range": rng}},
            "visible": nm != 405 or len(channels) == 1,
        })
    state: dict[str, Any] = {"layers": layers, "layout": "xy", "showScaleBar": True}
    # Global dimensions in µm, centred on the volume; without them Neuroglancer slices the
    # store's leading axes (t, c).
    first = f"{location}/image_tile_fusing/fused/{channels[0]}"
    try:
        axes = [a["name"] for a in read_json(source, f"{first}/.zattrs")["multiscales"][0]["axes"]]
        bounds = extent_um(source, first)
        state["dimensions"] = dimensions(axes)
        center = [(bounds[a][0] + bounds[a][1]) / 2 for a in ("x", "y", "z")]
        state["position"] = [*center, *([0.5] * (len(state["dimensions"]) - 3))]
        state["crossSectionScale"] = (bounds["x"][1] - bounds["x"][0]) / PANEL_PIXELS
    except (SourceError, KeyError, IndexError, TypeError):
        pass
    return state


def pointer_link(location: str, path: str) -> str:
    """Return a Neuroglancer link that loads a state file from S3 by pointer.

    Parameters
    ----------
    location : str
        Asset ``s3://`` prefix.
    path : str
        State file inside the asset.

    Returns
    -------
    str
        ``<viewer>#!s3://bucket/asset/path``.
    """
    return state_url({}).split("#!", 1)[0] + f"#!{location}/{path}"


def _genes(location: str, source: DataSource) -> dict[str, str]:
    """Read wavelength -> gene from an HCR round's ``processing_manifest.json``.

    Parameters
    ----------
    location : str
        Asset prefix.
    source : DataSource
        Where to read from.

    Returns
    -------
    dict[str, str]
        Mapping; empty when the manifest is missing or has no ``gene_dict``.
    """
    try:
        manifest = read_json(source, f"{location}/processing_manifest.json")
        return {str(k): str(v["gene"]) for k, v in (manifest.get("gene_dict") or {}).items()}
    except (SourceError, AttributeError, KeyError, TypeError):
        return {}


def discover(
    asset: dict[str, Any], source: DataSource, fetch: Fetch | None = None
) -> dict[str, Any]:
    """Find, rank and summarise one asset's Neuroglancer views.

    Parameters
    ----------
    asset : dict
        Row of ``assets.parquet`` (``name``, ``family``, ``location``).
    source : DataSource
        Reads state files and store metadata (cached).
    fetch : Fetch or None
        Fetches S3 listings (for tests).

    Returns
    -------
    dict
        Row of ``links.parquet``: ``views`` (kind, rank, path, url), the best view's ``kind``
        and ``ng_url``, its summary, the asset's top-level ``folders`` and any ``error``.
    """
    location = asset["location"]
    row: dict[str, Any] = {"name": asset["name"], "views": [], "folders": [], "error": None}
    try:
        files, folders = list_prefix(location, fetch)
        row["folders"] = sorted(f.rstrip("/") for f in folders)
        paths = [f for f in files if NG_FILE.search(f) and f.endswith(".json")]
        if "image_atlas_alignment/" in folders:
            inner, _ = list_prefix(f"{location}/image_atlas_alignment", fetch)
            paths += [
                f"image_atlas_alignment/{f}" for f in inner if f == "neuroglancer_config.json"
            ]
        views = [
            {"path": p, "kind": kind, "rank": rank, "url": pointer_link(location, p)}
            for p in paths
            for kind, rank in [classify(p)]
        ]
        state = None
        fusable = "fused_ng.json" not in files and "image_tile_fusing/" in folders
        if asset["family"] == "hcr" and fusable:
            _, stores = list_prefix(f"{location}/image_tile_fusing/fused", fetch)
            channels = [s.rstrip("/") for s in stores if s.rstrip("/").endswith(".zarr")]
            if channels:
                state = synthesize_fused(location, channels, _genes(location, source), source)
                views.append({
                    "path": "synthesized:fused",
                    "kind": "fused",
                    "rank": classify("synthesized:fused")[1],
                    "url": state_url(state),
                })
        views.sort(key=lambda v: (v["rank"], v["path"]))
        row["views"] = views
        if not views:
            return row
        best = views[0]
        row.update(kind=best["kind"], ng_url=best["url"], best_path=best["path"])
        if best["kind"] in ("fused", "atlas"):
            if state is None or best["path"] != "synthesized:fused":
                state = read_json(source, f"{location}/{best['path']}")
            row.update(summarize_state(state))
            synthesized = best["path"].startswith("synthesized:")
            if (row["voxel_um"] is None or synthesized) and row["image_sources"]:
                # Synthesized states use 1 µm global units, and some saved states have no
                # global dimensions: take the voxel size from the first store instead.
                try:
                    sizes = voxel_size_um(source, row["image_sources"][0][1], 0)
                    row["voxel_um"] = min(sizes.values())
                except (SourceError, ValueError):
                    pass
    except SourceError as err:
        row["error"] = str(err)
    return row


def views_of(row: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a link row's views as dicts (they are stored as JSON text).

    Parameters
    ----------
    row : dict
        Row of ``links.parquet``.

    Returns
    -------
    list[dict]
        Views, best first.
    """
    return list(loads(row.get("views"), []))


def update_links(
    directory: Path,
    assets: list[dict[str, Any]],
    source: DataSource,
    fetch: Fetch | None = None,
    workers: int = 16,
    full: bool = False,
) -> list[dict[str, Any]]:
    """Refresh ``links.parquet`` for given assets not yet indexed (all of them with ``full``).

    Rows with an ``error`` are retried on the next run. Rows of other assets are kept.

    Parameters
    ----------
    directory : Path
        Atlas directory.
    assets : list[dict]
        Asset rows.
    source : DataSource
        Reads state files and store metadata.
    fetch : Fetch or None
        Fetches S3 listings (for tests).
    workers : int
        Threads.
    full : bool
        Re-index every given asset.

    Returns
    -------
    list[dict]
        Link rows for the given assets.
    """
    given = {a["name"] for a in assets}
    held = {r["name"]: r for r in read_rows(directory / LINKS)}
    todo = [a for a in assets if full or a["name"] not in held or held[a["name"]].get("error")]
    results = parallel(lambda a: discover(a, source, fetch), todo, workers, "links")
    rows = collect(directory / LINKS, held, results, set(held) | given, ("views", "image_sources"))
    return [r for r in rows if r["name"] in given]
