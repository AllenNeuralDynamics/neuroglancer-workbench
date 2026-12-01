"""S3: per-asset features, from metadata, the best view and small pipeline outputs.

Blocks (see ``docs/atlas.md``):

- **A, identity**: family, project, genotype class and driver, injections, age (from the catalog).
- **B, scale**: voxel size, imaged extent, channels, layer kinds, labelled cells and spots.
- **C, content**: SmartSPIM cell counts per CCF division; HCR genes probed; exaSPIM somas.
- **D, appearance**: thumbnails and image features (``thumbs``), when requested.

Everything read here is small: a few KB per asset, plus one byte range for HCR cell counts.
"""

from __future__ import annotations

import csv
import io
import math
import urllib.request
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from neuroglancer_workbench.engine import nifti
from neuroglancer_workbench.engine.sources import DataSource, SourceError, read_json
from neuroglancer_workbench.engine.zarr import extent_um

from . import thumbs
from .links import FULL_VIEWS, Fetch, _genes, list_prefix
from .store import FEATURES, collect, loads, parallel, read_rows

VERSION = 1  # bump to recompute every asset's features
RangeFetch = Callable[[str, int], bytes]
ONTOLOGY_URL = "http://api.brain-map.org/api/v2/structure_graph_download/1.json"
# exaSPIM soma tables, one row per detected soma; preferred first.
SOMA_TABLES = ("soma_locations_ccf.csv", "merged_soma_locations.csv", "somas_locations_raw.csv")
# CCF major divisions used for the SmartSPIM fingerprint, in display order.
DIVISIONS = [
    "Isocortex", "OLF", "HPF", "CTXsp", "STR", "PAL", "TH", "HY",
    "MB", "P", "MY", "CB", "fiber tracts", "VS",
]  # fmt: skip
SCALE_TIERS = ["synapse", "cell", "circuit", "region", "whole brain"]


def _tail(url: str, nbytes: int) -> bytes:
    """Fetch the last bytes of an S3 object (the default ``RangeFetch``).

    Parameters
    ----------
    url : str
        ``s3://`` URL.
    nbytes : int
        Bytes from the end.

    Returns
    -------
    bytes
        The tail.
    """
    bucket, key = url[len("s3://") :].split("/", 1)
    request = urllib.request.Request(  # noqa: S310 - fixed S3 host
        f"https://{bucket}.s3.amazonaws.com/{key}", headers={"Range": f"bytes=-{nbytes}"}
    )
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
        return response.read()


def division_map(ontology: dict[str, Any]) -> dict[int, str]:
    """Map every CCF structure id to its major division.

    Parameters
    ----------
    ontology : dict
        Allen structure graph (``msg`` holds the root).

    Returns
    -------
    dict[int, str]
        Structure id -> division acronym, for structures under one of ``DIVISIONS``.
    """
    out: dict[int, str] = {}
    stack = [(node, None) for node in ontology.get("msg", [])]
    while stack:
        node, division = stack.pop()
        if node.get("acronym") in DIVISIONS:
            division = node["acronym"]
        if division:
            out[int(node["id"])] = division
        stack.extend((child, division) for child in node.get("children", []))
    return out


def scale_tier(voxel_um: float | None, extent: list[float] | None) -> str | None:
    """Place a dataset on the synapse -> whole-brain scale.

    Parameters
    ----------
    voxel_um : float or None
        Smallest voxel step in µm.
    extent : list[float] or None
        Physical size per space axis in µm.

    Returns
    -------
    str or None
        One of ``SCALE_TIERS``, or None when neither is known.
    """
    if voxel_um is not None and voxel_um < 0.02:
        return "synapse"
    if not extent:
        return None
    side = max(extent)
    if side >= 6000:
        return "whole brain"
    if side >= 1000:
        return "region"
    if side >= 100:
        return "circuit"
    return "cell"


def _log10(value: float | None) -> float | None:
    """Return ``log10(value)``, or None for missing or non-positive values.

    Parameters
    ----------
    value : float or None
        Value.

    Returns
    -------
    float or None
        Logarithm.
    """
    return math.log10(value) if value and value > 0 else None


def smartspim_content(
    location: str,
    folders: list[str],
    source: DataSource,
    fetch: Fetch | None,
    divisions: dict[int, str],
) -> dict[str, Any]:
    """Count SmartSPIM cells per CCF division, over the quantified channels.

    Parameters
    ----------
    location : str
        Asset prefix.
    folders : list[str]
        Top-level folders of the asset.
    source : DataSource
        Reads the count tables.
    fetch : Fetch or None
        Lists the quantification folder.
    divisions : dict[int, str]
        CCF id -> division.

    Returns
    -------
    dict
        ``n_cells``, ``quantified_channels`` and ``ccf`` (division -> fraction of cells), or
        an empty dict when the asset has no quantification.
    """
    if "image_cell_quantification" not in folders:
        return {}
    _, channels = list_prefix(f"{location}/image_cell_quantification", fetch)
    counts: dict[str, float] = defaultdict(float)
    total, used = 0.0, []
    for channel in channels:
        url = f"{location}/image_cell_quantification/{channel}cell_count_by_region.csv"
        try:
            text = source.read_bytes(url).decode("utf-8")
        except SourceError:
            continue
        used.append(channel.rstrip("/"))
        for row in csv.DictReader(io.StringIO(text)):
            try:
                n = float(row.get("Total") or 0)
                region = divisions.get(int(row["Id"]), "other")
            except (KeyError, ValueError):
                continue
            counts[region] += n
            total += n
    if not used:
        return {}
    ccf = {k: round(v / total, 4) for k, v in counts.items()} if total else {}
    return {"n_cells": int(total), "quantified_channels": used, "ccf": ccf}


def hcr_content(
    location: str, folders: list[str], source: DataSource, fetch: Fetch | None, tail: RangeFetch
) -> dict[str, Any]:
    """Read an HCR round's genes, spot totals and cell count.

    Parameters
    ----------
    location : str
        Asset prefix.
    folders : list[str]
        Top-level folders of the asset.
    source : DataSource
        Reads the manifest and summary tables.
    fetch : Fetch or None
        Lists the unmixing folder.
    tail : RangeFetch
        Reads the end of the cell-by-gene table.

    Returns
    -------
    dict
        ``genes``, ``n_spots`` (kept spots over genes), ``spots_by_gene`` and ``n_cells``
        (highest cell id with spots), each when available.
    """
    out: dict[str, Any] = {}
    genes = _genes(location, source)
    if genes:
        out["genes"] = sorted(set(genes.values()))
    if "image_spot_spectral_unmixing" not in folders:
        return out
    unmixing = f"{location}/image_spot_spectral_unmixing"
    files, _ = list_prefix(unmixing, fetch)
    spots: dict[str, int] = {}
    for name in files:
        if not name.endswith("_summary_stats.csv") or name.startswith("round_-1"):
            continue
        try:
            rows = csv.DictReader(io.StringIO(source.read_bytes(f"{unmixing}/{name}").decode()))
            for row in rows:
                spots[row["gene"]] = spots.get(row["gene"], 0) + int(float(row["kept_spots"]))
        except (SourceError, KeyError, ValueError):
            continue
    if spots:
        out["spots_by_gene"] = spots
        out["n_spots"] = sum(spots.values())
    if "unmixed_cell_by_gene.csv" in files:
        try:
            last = tail(f"{unmixing}/unmixed_cell_by_gene.csv", 2048).decode(errors="replace")
            line = [ln for ln in last.strip().splitlines() if ln][-1]
            out["n_cells"] = int(line.split(",")[1])
        except (OSError, SourceError, ValueError, IndexError):
            pass
    return out


def exaspim_content(location: str, folders: list[str], source: DataSource) -> dict[str, Any]:
    """Count an exaSPIM brain's detected somas.

    Parameters
    ----------
    location : str
        Asset prefix.
    folders : list[str]
        Top-level folders of the asset.
    source : DataSource
        Reads the soma table (about 0.5 MB).

    Returns
    -------
    dict
        ``n_cells``, or an empty dict without soma detection.
    """
    if "soma_detection" not in folders:
        return {}
    for table in SOMA_TABLES:
        try:
            text = source.read_bytes(f"{location}/soma_detection/{table}").decode(errors="replace")
        except SourceError:
            continue
        return {"n_cells": max(sum(1 for line in text.splitlines() if line.strip()) - 1, 0)}
    return {}


def _extent(source: DataSource, url: str) -> list[float]:
    """Return a store's or volume's physical size per space axis, in µm.

    Parameters
    ----------
    source : DataSource
        Reader.
    url : str
        OME-Zarr store or NIfTI volume.

    Returns
    -------
    list[float]
        Sizes.
    """
    if nifti.NIFTI.search(url):
        return [round(v, 2) for v in nifti.world_box_um(nifti.read_header(source, url))[1]]
    return [round(abs(b - a), 2) for a, b in extent_um(source, url).values()]


def extract(
    asset: dict[str, Any],
    link: dict[str, Any] | None,
    source: DataSource,
    fetch: Fetch | None = None,
    tail: RangeFetch | None = None,
    divisions: dict[int, str] | None = None,
    thumb_dir: Path | None = None,
    chunks: DataSource | None = None,
) -> dict[str, Any]:
    """Compute one asset's features.

    Parameters
    ----------
    asset : dict
        Row of ``assets.parquet``.
    link : dict or None
        Row of ``links.parquet``.
    source : DataSource
        Cached reader for metadata and small tables.
    fetch : Fetch or None
        S3 listings (for tests).
    tail : RangeFetch or None
        Byte-range reader (for tests).
    divisions : dict[int, str] or None
        CCF id -> division, for SmartSPIM.
    thumb_dir : Path or None
        Where to write thumbnails; None skips block D.
    chunks : DataSource or None
        Uncached reader for zarr chunks (thumbnails).

    Returns
    -------
    dict
        Feature row (``name``, ``version`` and the block fields; ``errors`` lists failures).
    """
    row: dict[str, Any] = {"name": asset["name"], "version": VERSION, "errors": []}
    link = link or {}
    folders = list(loads(link.get("folders"), []))
    voxel = link.get("voxel_um")
    # Saved states may end store URLs with "/" (PLACE); links indexed before that was handled kept it.
    sources = [[n, u.rstrip("/")] for n, u in loads(link.get("image_sources"), []) or []]
    extent = None
    if sources:
        try:
            extent = _extent(source, sources[0][1])
        except (SourceError, KeyError, ValueError, TypeError) as err:
            row["errors"].append(f"extent: {err}")
    row.update(
        voxel_um=voxel,
        extent_um=extent,
        log_voxel=_log10(voxel),
        log_extent=_log10(math.prod(extent)) if extent else None,
        n_channels=link.get("n_image"),
        n_segmentation=link.get("n_segmentation"),
        n_annotation=link.get("n_annotation"),
        n_stages=len(folders),
        scale_tier=scale_tier(voxel, extent),
    )
    try:
        if asset["family"] == "smartspim":
            row.update(
                smartspim_content(asset["location"], folders, source, fetch, divisions or {})
            )
        elif asset["family"] == "hcr":
            row.update(hcr_content(asset["location"], folders, source, fetch, tail or _tail))
        elif asset["family"] == "exaspim":
            row.update(exaspim_content(asset["location"], folders, source))
    except SourceError as err:
        row["errors"].append(f"content: {err}")
    row["log_cells"] = _log10(row.get("n_cells"))
    row["log_spots"] = _log10(row.get("n_spots"))
    if thumb_dir is not None and sources and link.get("kind") in FULL_VIEWS:
        made: dict[str, Any] | None = None
        try:
            made = thumbs.make(asset["name"], sources, thumb_dir, source, chunks)
        except (SourceError, ValueError, KeyError) as err:
            problem: Exception = err
            fallback = _atlas_sources(asset, folders, fetch)
            if fallback:
                try:
                    made = thumbs.make(asset["name"], fallback, thumb_dir, source, chunks, side=128)
                    made["thumb_space"] = "ccf"
                except (SourceError, ValueError, KeyError) as again:
                    problem = again
            if made is None:
                row["errors"].append(f"thumbnail: {problem}")
        row.update(made or {})
    return row


def _atlas_sources(
    asset: dict[str, Any], folders: list[str], fetch: Fetch | None
) -> list[list[str]]:
    """Return SmartSPIM's CCF-registered pyramids, a fallback for thumbnails.

    Older SmartSPIM fused stores stop at a fine level (hundreds of chunks); the registration
    output has coarse levels.

    Parameters
    ----------
    asset : dict
        Asset row.
    folders : list[str]
        Top-level folders of the asset.
    fetch : Fetch or None
        S3 listings.

    Returns
    -------
    list[list[str]]
        (channel, store URL) pairs; empty when there is no registration output.
    """
    if asset["family"] != "smartspim" or "image_atlas_alignment" not in folders:
        return []
    base = f"{asset['location']}/image_atlas_alignment"
    try:
        _, channels = list_prefix(base, fetch)
    except SourceError:
        return []
    return [
        [c.rstrip("/"), f"{base}/{c}OMEZarr/image.zarr"] for c in channels if c.startswith("Ex_")
    ]


def load_divisions(source: DataSource) -> dict[int, str]:
    """Read the CCF ontology and map structures to divisions.

    Parameters
    ----------
    source : DataSource
        Reader (the ontology is cached like any other file).

    Returns
    -------
    dict[int, str]
        Structure id -> division; empty if the ontology can't be read.
    """
    try:
        return division_map(read_json(source, ONTOLOGY_URL))
    except SourceError:
        return {}


def update_features(
    directory: Path,
    assets: list[dict[str, Any]],
    links: list[dict[str, Any]],
    source: DataSource,
    fetch: Fetch | None = None,
    tail: RangeFetch | None = None,
    with_thumbs: bool = True,
    chunks: DataSource | None = None,
    workers: int = 16,
    full: bool = False,
) -> list[dict[str, Any]]:
    """Compute features for assets that don't have current ones yet.

    An asset is recomputed when its row is missing, from an older ``VERSION``, had errors, or
    lacks a thumbnail that was asked for.

    Parameters
    ----------
    directory : Path
        Atlas directory (thumbnails go to ``site/thumbs``).
    assets : list[dict]
        Asset rows.
    links : list[dict]
        Link rows.
    source : DataSource
        Cached reader.
    fetch : Fetch or None
        S3 listings (for tests).
    tail : RangeFetch or None
        Byte-range reader (for tests).
    with_thumbs : bool
        Make thumbnails and image features (block D).
    chunks : DataSource or None
        Uncached reader for zarr chunks.
    workers : int
        Threads.
    full : bool
        Recompute every given asset (held thumbnails are kept when ``with_thumbs`` is off).

    Returns
    -------
    list[dict]
        Feature rows for the given assets.
    """
    by_link = {r["name"]: r for r in links}
    held = {r["name"]: r for r in read_rows(directory / FEATURES)}

    def stale(asset: dict[str, Any]) -> bool:
        """Return whether an asset's features need computing.

        Parameters
        ----------
        asset : dict
            Asset row.

        Returns
        -------
        bool
            True when missing, outdated, failed, or missing a requested thumbnail.
        """
        row = held.get(asset["name"])
        if row is None or row.get("version") != VERSION or list(row.get("errors") or []):
            return True
        link = by_link.get(asset["name"]) or {}
        wants_thumb = with_thumbs and link.get("kind") in FULL_VIEWS and link.get("image_sources")
        return bool(wants_thumb and not row.get("thumb"))

    divisions = load_divisions(source) if any(a["family"] == "smartspim" for a in assets) else {}
    thumb_dir = directory / "site" / "thumbs" if with_thumbs else None
    todo = [a for a in assets if full or stale(a)]

    def one(asset: dict[str, Any]) -> dict[str, Any]:
        """Compute one asset's features, keeping a held thumbnail when not making new ones.

        Parameters
        ----------
        asset : dict
            Asset row.

        Returns
        -------
        dict
            Feature row.
        """
        row = extract(
            asset, by_link.get(asset["name"]), source, fetch, tail, divisions, thumb_dir, chunks
        )
        old = held.get(asset["name"]) or {}
        if thumb_dir is None and old.get("thumb"):
            row.update({k: v for k, v in old.items() if k in ("thumb", "image_features")})
        return row

    results = parallel(one, todo, workers, "features")
    given = {a["name"] for a in assets}
    rows = collect(directory / FEATURES, held, results, set(held) | given, ("ccf", "spots_by_gene"))
    return [r for r in rows if r["name"] in given]
