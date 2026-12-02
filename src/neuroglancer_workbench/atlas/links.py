"""S1–S2: find each asset's Neuroglancer views on S3, pick the best, and summarise it.

Pipelines write Neuroglancer states as JSON next to the data (``fused_ng.json``,
``neuroglancer_config.json``, …). One anonymous ``ListObjectsV2`` call per asset finds them.
Views are ranked (fused or atlas views first, tile and QC views last), and the best is read for
its layers and voxel size. Assets without a full saved view get a synthesized one: HCR rounds
and exaSPIM brains from their fused OME-Zarr stores, MRI scans and templates from their NIfTI
volumes.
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

from neuroglancer_workbench.engine import nifti
from neuroglancer_workbench.engine.nifti import NIFTI, NiftiError
from neuroglancer_workbench.engine.sources import DataSource, SourceError, read_json
from neuroglancer_workbench.engine.state import PANEL_PIXELS, SPACE, dimensions, state_url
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
    (r"^synthesized:volume$", "volume", 1),
    (r"^neuroglancer_config\.json$", "fused", 1),
    (r"^radially_corrected_neuroglancer\.json$", "tiles", 3),
    (r"^camera_aligned_neuroglancer\.json$", "tiles", 4),
    (r"stitch.*neuroglancer\.json$", "tiles", 5),
    (r"corrected_ng\.json$", "tiles", 6),
    (r"spot.*ng_link\.json$", "spots", 7),
    (r"^cc_ng_.*\.json$", "crosstalk", 8),
]
OTHER = ("other", 9)
# Kinds that show the whole dataset: summarised, measured and thumbnailed.
FULL_VIEWS = ("fused", "atlas", "volume")
# exaSPIM fusion outputs, preferred first.
EXASPIM_STORES = ("fused.zarr", "fused-denoised.zarr")
NIFTI_MAX_BYTES = 50_000_000  # Neuroglancer reads a NIfTI file whole
_RESOLUTION = re.compile(r"_(\d+)um\b")
_LABELS = re.compile(r"annotation|label|mask", re.IGNORECASE)
_PRIMARY = re.compile(r"average_template|MRI-T2", re.IGNORECASE)
# Contrast percentiles for volumes with bright background or tissue (exaSPIM, MRI, templates).
WIDE_SPREAD = (10, 99.9)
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


def _listing(
    location: str, fetch: Fetch | None, recursive: bool
) -> tuple[dict[str, int], list[str]]:
    """List an S3 prefix anonymously, one level or recursively.

    Parameters
    ----------
    location : str
        ``s3://bucket/prefix`` (a trailing slash is added).
    fetch : Fetch or None
        Function returning the body at a URL (for tests).
    recursive : bool
        List every key below the prefix instead of one level.

    Returns
    -------
    tuple[dict[str, int], list[str]]
        File name -> size in bytes, and sub-folder names (with a trailing ``/``; none when
        recursive), relative to the prefix.

    Raises
    ------
    SourceError
        If the bucket can't be listed.
    """
    fetch = fetch or _get
    parsed = urlparse(location)
    prefix = parsed.path.lstrip("/").rstrip("/") + "/"
    files: dict[str, int] = {}
    folders: list[str] = []
    token = None
    while True:
        url = (
            f"https://{parsed.netloc}.s3.amazonaws.com/?list-type=2"
            + ("" if recursive else "&delimiter=%2F")
            + f"&prefix={quote(prefix, safe='')}"
            + (f"&continuation-token={quote(token, safe='')}" if token else "")
        )
        try:
            root = ET.fromstring(fetch(url))  # noqa: S314 - S3's own XML
        except Exception as err:  # noqa: BLE001 - network and parse errors alike
            raise SourceError(f"can't list {location}: {err}") from err
        ns = {"s": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {}
        tag = (lambda name: f"s:{name}") if ns else (lambda name: name)
        for entry in root.findall(tag("Contents"), ns):
            key = entry.findtext(tag("Key"), None, ns)
            if key and key != prefix:
                files[key[len(prefix) :]] = int(entry.findtext(tag("Size"), "0", ns) or 0)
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
    """
    files, folders = _listing(location, fetch, recursive=False)
    return list(files), folders


def list_tree(location: str, fetch: Fetch | None = None) -> dict[str, int]:
    """List every file below an S3 prefix, with sizes (for small assets only).

    Parameters
    ----------
    location : str
        ``s3://bucket/prefix``.
    fetch : Fetch or None
        Function returning the body at a URL (for tests).

    Returns
    -------
    dict[str, int]
        Path relative to the prefix -> size in bytes.
    """
    return _listing(location, fetch, recursive=True)[0]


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
            return source[len(prefix) :].rstrip("/")
    return source.rstrip("/")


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
        if kind == "image" and remote and (".zarr" in url or NIFTI.search(url)):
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


def _contrast(
    source: DataSource, url: str, spread: tuple[float, float] = (1, 99.5)
) -> list[float] | None:
    """Return a display range from the central chunk of the thumbnail level.

    Parameters
    ----------
    source : DataSource
        Where to read from.
    url : str
        OME-Zarr store URL.
    spread : tuple[float, float]
        Low and high percentiles of the non-zero values.

    Returns
    -------
    list[float] or None
        ``[low, high]``, or None if unreadable.
    """
    try:
        values = central_chunk(source, url, thumb_level(source, url))
    except (SourceError, KeyError, ValueError, TypeError):
        return None
    return _percentiles(values, spread)


def _shader(color: str) -> str:
    """Return an image shader with a colour picker and contrast control.

    Parameters
    ----------
    color : str
        Default hex colour.

    Returns
    -------
    str
        GLSL.
    """
    return (
        f'#uicontrol vec3 color color(default="{color}")\n'
        "#uicontrol invlerp normalized\n"
        "void main() { emitRGB(color * normalized()); }"
    )


def _percentiles(values: np.ndarray, spread: tuple[float, float] = (1, 99.5)) -> list[float] | None:
    """Return a display range from an array's non-zero values.

    Parameters
    ----------
    values : np.ndarray
        Data.
    spread : tuple[float, float]
        Low and high percentiles.

    Returns
    -------
    list[float] or None
        ``[low, high]`` to 4 significant digits, or None without signal.
    """
    signal = values[values > 0]
    if signal.size == 0:
        return None
    low, high = (float(f"{v:.4g}") for v in np.percentile(signal, spread))
    return [low, high if high > low else float(f"{low * 1.01 + 1e-6:.4g}")]


def synthesize_zarr(
    stores: list[tuple[str, str]],
    source: DataSource,
    spread: tuple[float, float] = (1, 99.5),
) -> dict[str, Any]:
    """Build a Neuroglancer state with one additive image layer per OME-Zarr store.

    Parameters
    ----------
    stores : list[tuple[str, str]]
        (layer name, store URL) pairs, in display order.
    source : DataSource
        Reads store metadata for contrast and placement.
    spread : tuple[float, float]
        Percentiles of the non-zero values that set each layer's contrast.

    Returns
    -------
    dict
        Neuroglancer state; a 405 nm (nuclear) layer is hidden when others exist.
    """
    layers = []
    for name, url in stores:
        nm = wavelength(name) or wavelength(url.rsplit("/", 1)[-1])
        color = channel_color(str(nm)) if nm else "#ffffff"
        layers.append({
            "type": "image",
            "source": f"zarr://{url}",
            "name": name,
            "blend": "additive",
            "shader": _shader(color),
            "shaderControls": {
                "normalized": {"range": _contrast(source, url, spread) or [0, 2000]}
            },
            "visible": nm != 405 or len(stores) == 1,
        })
    state: dict[str, Any] = {"layers": layers, "layout": "xy", "showScaleBar": True}
    # Global dimensions in µm, centred on the volume; without them Neuroglancer slices the
    # store's leading axes (t, c).
    first = stores[0][1]
    try:
        axes = [a["name"] for a in read_json(source, f"{first}/.zattrs")["multiscales"][0]["axes"]]
        bounds = extent_um(source, first)
        state["dimensions"] = dimensions(axes)
        center = [(bounds[a][0] + bounds[a][1]) / 2 for a in SPACE]
        state["position"] = [*center, *([0.5] * (len(state["dimensions"]) - 3))]
        state["crossSectionScale"] = (bounds["x"][1] - bounds["x"][0]) / PANEL_PIXELS
    except (SourceError, KeyError, IndexError, TypeError):
        pass
    return state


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
        Neuroglancer state, a layer per channel named by wavelength and gene.
    """
    stores = []
    for store in sorted(channels, key=lambda c: wavelength(c) or 0):
        nm = wavelength(store)
        name = f"CH_{nm}" + (f" {genes[str(nm)]}" if str(nm) in genes else "")
        stores.append((name, f"{location}/image_tile_fusing/fused/{store}"))
    return synthesize_zarr(stores, source)


def pick_nifti(sizes: dict[str, int]) -> list[str]:
    """Choose an asset's NIfTI volumes worth a layer.

    Files over ``NIFTI_MAX_BYTES`` and scout slices (``subvol``) are skipped. Templates come at
    several resolutions (``_10um``, ``_50um``, …); only the coarsest is kept.

    Parameters
    ----------
    sizes : dict[str, int]
        Path -> size, from :func:`list_tree`.

    Returns
    -------
    list[str]
        Paths, sorted.
    """
    paths = [
        p for p, n in sizes.items()
        if NIFTI.search(p) and n <= NIFTI_MAX_BYTES and "subvol" not in p
    ]  # fmt: skip
    tags = {p: int(m.group(1)) for p in paths for m in [_RESOLUTION.search(p)] if m}
    if tags:
        coarsest = max(tags.values())
        paths = [p for p in paths if tags.get(p, coarsest) == coarsest]
    return sorted(paths)


def _stem(path: str) -> str:
    """Return a file's name without folders or NIfTI extensions.

    Parameters
    ----------
    path : str
        Path inside the asset.

    Returns
    -------
    str
        Layer name.
    """
    return NIFTI.sub("", path.rsplit("/", 1)[-1])


def synthesize_nifti(location: str, paths: list[str], source: DataSource) -> dict[str, Any] | None:
    """Build a Neuroglancer state over an asset's NIfTI volumes (MRI scans, templates).

    The main image (a T2 scan or average template, else the image with the most voxels) is
    shown first; integer label volumes are segmentation layers; other images are hidden.

    Parameters
    ----------
    location : str
        Asset ``s3://`` prefix.
    paths : list[str]
        Volumes inside the asset (from :func:`pick_nifti`).
    source : DataSource
        Reads the volumes (whole files, cached) for headers and contrast.

    Returns
    -------
    dict or None
        Neuroglancer state, or None when no volume can be shown.
    """
    images: list[tuple[str, dict[str, Any], list[float] | None]] = []
    labels: list[str] = []
    for path in paths:
        url = f"{location}/{path}"
        try:
            volume, header = nifti.read_volume(source, url)
        except (SourceError, NiftiError):
            continue
        if header["datatype"] not in nifti.VIEWABLE:
            continue
        if _LABELS.search(path) and header["datatype"] in nifti.INTEGER:
            labels.append(path)
        elif not _LABELS.search(path):
            images.append((path, header, _percentiles(volume, WIDE_SPREAD)))
    if not images and not labels:
        return None
    images.sort(key=lambda i: (not _PRIMARY.search(i[0]), -int(np.prod(i[1]["shape"]))))
    layers: list[dict[str, Any]] = [
        {
            "type": "image",
            "source": f"nifti://{location}/{path}",
            "name": _stem(path),
            "shader": _shader("#ffffff"),
            "shaderControls": {"normalized": {"range": rng or [0, 1]}},
            "visible": n == 0,
        }
        for n, (path, _, rng) in enumerate(images)
    ]
    layers += [
        {
            "type": "segmentation",
            "source": f"nifti://{location}/{path}",
            "name": _stem(path),
            "selectedAlpha": 0.3,
        }
        for path in labels
    ]
    state: dict[str, Any] = {
        "dimensions": dimensions(list(SPACE)),
        "layers": layers,
        "layout": "4panel",
        "showScaleBar": True,
    }
    if images:
        center, extent = nifti.world_box_um(images[0][1])
        state["position"] = center
        state["crossSectionScale"] = max(extent) / PANEL_PIXELS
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


def store_voxel_um(source: DataSource, url: str) -> float:
    """Return the smallest voxel step of an OME-Zarr store or NIfTI volume, in µm.

    Parameters
    ----------
    source : DataSource
        Reader.
    url : str
        Store or volume URL.

    Returns
    -------
    float
        Step.
    """
    if NIFTI.search(url):
        return nifti.voxel_um(nifti.read_header(source, url))
    return min(voxel_size_um(source, url, 0).values())


def _synthesize(
    asset: dict[str, Any],
    files: list[str],
    folders: list[str],
    source: DataSource,
    fetch: Fetch | None,
) -> tuple[dict[str, Any] | None, str]:
    """Build a view for assets whose pipelines save none (or no full one).

    Parameters
    ----------
    asset : dict
        Asset row.
    files : list[str]
        Top-level files.
    folders : list[str]
        Top-level folders (with a trailing ``/``).
    source : DataSource
        Reads store metadata and volumes.
    fetch : Fetch or None
        S3 listings.

    Returns
    -------
    tuple[dict or None, str]
        State and its ``synthesized:<kind>`` path, or None when nothing can be shown.
    """
    location, family = asset["location"], asset["family"]
    if family == "hcr" and "fused_ng.json" not in files and "image_tile_fusing/" in folders:
        _, stores = list_prefix(f"{location}/image_tile_fusing/fused", fetch)
        channels = [s.rstrip("/") for s in stores if s.rstrip("/").endswith(".zarr")]
        if channels:
            return synthesize_fused(location, channels, _genes(location, source), source), (
                "synthesized:fused"
            )
    elif family == "exaspim":
        stores = [s for s in EXASPIM_STORES if f"{s}/" in folders]
        if stores:
            layer = (stores[0].removesuffix(".zarr"), f"{location}/{stores[0]}")
            return synthesize_zarr([layer], source, WIDE_SPREAD), "synthesized:fused"
    elif family in ("mri", "template"):
        state = synthesize_nifti(location, pick_nifti(list_tree(location, fetch)), source)
        if state:
            return state, "synthesized:volume"
    return None, ""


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
        state, synthesized_path = _synthesize(asset, files, folders, source, fetch)
        if state is not None:
            kind, rank = classify(synthesized_path)
            views.append({
                "path": synthesized_path,
                "kind": kind,
                "rank": rank,
                "url": state_url(state),
            })
        views.sort(key=lambda v: (v["rank"], v["path"]))
        row["views"] = views
        if not views:
            return row
        best = views[0]
        row.update(kind=best["kind"], ng_url=best["url"], best_path=best["path"])
        if best["kind"] in FULL_VIEWS:
            synthesized = best["path"].startswith("synthesized:")
            if state is None or not synthesized:
                state = read_json(source, f"{location}/{best['path']}")
            row.update(summarize_state(state))
            if (row["voxel_um"] is None or synthesized) and row["image_sources"]:
                # Synthesized states use 1 µm global units, and some saved states have no
                # global dimensions: take the voxel size from the first store instead.
                try:
                    row["voxel_um"] = store_voxel_um(source, row["image_sources"][0][1])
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
