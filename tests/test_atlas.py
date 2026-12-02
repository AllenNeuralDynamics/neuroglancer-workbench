"""Tests for the link atlas: catalog, links, features, thumbnails, layouts, page and CLI."""

from __future__ import annotations

import gzip
import io
import json
import math
import struct
import sys
import threading
import types
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import numcodecs
import numpy as np
import pytest

from neuroglancer_workbench.atlas import catalog, embed, features, links, store, thumbs
from neuroglancer_workbench.atlas import cli as atlas_cli
from neuroglancer_workbench.atlas import page as atlas_page
from neuroglancer_workbench.cli import main
from neuroglancer_workbench.engine import docdb, nifti, zarr
from neuroglancer_workbench.engine.sources import SourceError

B = "s3://b"
HCR = "HCR_1_2025-01-01_00-00-00_processed_2025-01-02_00-00-00"
HCR_OLD = "HCR_1_2025-01-01_00-00-00_processed_2024-12-31_00-00-00"
SS = "SmartSPIM_2_2024-01-01_00-00-00_stitched_2024-01-02_00-00-00"
SS_EMPTY = "SmartSPIM_3_2024-01-01_00-00-00_stitched_2024-01-02_00-00-00"


class MemorySource:
    """A data source backed by a dict of URL -> bytes."""

    def __init__(self, files: dict[str, bytes]) -> None:
        """Store the files."""
        self.files = files

    def read_bytes(self, url: str) -> bytes:
        """Return a stored file.

        Parameters
        ----------
        url : str
            URL.

        Returns
        -------
        bytes
            Content.

        Raises
        ------
        SourceError
            If the URL isn't stored.
        """
        if url not in self.files:
            raise SourceError(f"missing {url}")
        return self.files[url]


def ome_store(
    files: dict[str, bytes], url: str, values: np.ndarray, chunks: tuple[int, ...]
) -> None:
    """Add a one-level OME-Zarr store (zlib chunks, ``/`` separator) to ``files``.

    Parameters
    ----------
    files : dict
        URL -> bytes, updated in place.
    url : str
        Store URL.
    values : np.ndarray
        5D (t, c, z, y, x) data.
    chunks : tuple[int, ...]
        Chunk shape.
    """
    axes = [{"name": "t", "type": "time"}, {"name": "c", "type": "channel"}]
    axes += [{"name": a, "type": "space", "unit": "micrometer"} for a in "zyx"]
    scale = {"type": "scale", "scale": [1, 1, 2.0, 0.5, 0.5]}
    zattrs = {
        "multiscales": [
            {"axes": axes, "datasets": [{"path": "0", "coordinateTransformations": [scale]}]}
        ]
    }
    files[f"{url}/.zattrs"] = json.dumps(zattrs).encode()
    meta = {
        "shape": list(values.shape),
        "chunks": list(chunks),
        "dtype": "<u2",
        "compressor": {"id": "zlib", "level": 1},
        "filters": None,
        "fill_value": 0,
        "order": "C",
        "dimension_separator": "/",
    }
    files[f"{url}/0/.zarray"] = json.dumps(meta).encode()
    codec = numcodecs.get_codec(meta["compressor"])
    grid = [-(-s // c) for s, c in zip(values.shape, chunks)]
    for index in np.ndindex(*grid):
        block = np.zeros(chunks, dtype="<u2")
        region = tuple(
            slice(i * c, min((i + 1) * c, s)) for i, c, s in zip(index, chunks, values.shape)
        )
        part = values[region]
        block[tuple(slice(0, n) for n in part.shape)] = part
        if block.any():  # all-fill chunks stay unwritten, as zarr does
            files[f"{url}/0/{'/'.join(map(str, index))}"] = codec.encode(block.tobytes())


def world() -> dict[str, bytes]:
    """Build a small S3 world: an HCR round, a SmartSPIM brain and an empty asset.

    Returns
    -------
    dict
        URL -> bytes.
    """
    files: dict[str, bytes] = {}
    rng = np.random.default_rng(0)
    hcr = f"{B}/{HCR}"
    files[f"{hcr}/processing_manifest.json"] = json.dumps({
        "gene_dict": {"488": {"gene": "Sst"}}
    }).encode()
    files[f"{hcr}/radially_corrected_neuroglancer.json"] = b"{}"
    files[f"{hcr}/cc_ng_CH_488_CH_561.json"] = b"{}"
    files[f"{hcr}/notes.json"] = b"{}"
    for nm in (405, 488):
        values = rng.integers(1, 1000, size=(1, 1, 4, 8, 8)).astype("<u2")
        ome_store(
            files, f"{hcr}/image_tile_fusing/fused/channel_{nm}.zarr", values, (1, 1, 4, 4, 4)
        )
    unmix = f"{hcr}/image_spot_spectral_unmixing"
    header = "min_dist,round,total_spots,kept_spots,reassigned_spots,gene,channel\n"
    files[f"{unmix}/round_1_summary_stats.csv"] = (
        header + "3,1,10,8,1,Sst,488\n3,1,5,4,0,Vip,561\n"
    ).encode()
    files[f"{unmix}/round_2_summary_stats.csv"] = (header + "3,2,x,bad,0,Sst,488\n").encode()
    files[f"{unmix}/round_-1_summary_stats.csv"] = (header + "3,-1,10,9,1,gene_0,488\n").encode()
    files[f"{unmix}/unmixed_cell_by_gene.csv"] = b",cell_id,gene\n0,1,Sst\n1,42,Vip\n"
    files[f"{hcr}/cell_body_segmentation/qc.txt"] = b""
    ss = f"{B}/{SS}"
    fused = f"{ss}/image_tile_fusing/OMEZarr/Ex_488_Em_525.zarr"
    state = {
        "dimensions": {"x": [1.8e-6, "m"], "y": [1.8e-6, "m"], "z": [2e-6, "m"], "t": [0.001, "s"]},
        "layers": [
            {"type": "image", "name": "Ex_488_Em_525.zarr", "source": fused},
            {"type": "segmentation", "name": "CCF", "source": "precomputed://s3://b/ccf"},
        ],
    }
    files[f"{ss}/neuroglancer_config.json"] = json.dumps(state).encode()
    files[f"{ss}/image_atlas_alignment/neuroglancer_config.json"] = json.dumps(state).encode()
    # Fine chunks: the fused store has too many to read, so the CCF pyramid is used.
    ome_store(files, fused, rng.integers(1, 9, size=(1, 1, 4, 9, 9)).astype("<u2"), (1, 1, 1, 1, 1))
    ccf = f"{ss}/image_atlas_alignment/Ex_639_Em_667/OMEZarr/image.zarr"
    ome_store(files, ccf, rng.integers(1, 99, size=(1, 1, 3, 6, 4)).astype("<u2"), (1, 1, 3, 6, 4))
    quant = f"{ss}/image_cell_quantification"
    files[f"{quant}/Ex_488_Em_525/cell_count_by_region.csv"] = (
        b",Id,Structure,Total\n0,1,A,30\n1,2,B,10\n2,99,C,10\n3,x,D,5\n"
    )
    files[f"{quant}/Ex_561_Em_600/other.txt"] = b""
    files[f"{B}/{SS_EMPTY}/data_description.json"] = b"{}"
    files[features.ONTOLOGY_URL] = json.dumps({
        "msg": [
            {"id": 997, "acronym": "root", "children": [
                {"id": 315, "acronym": "Isocortex", "children": [{"id": 1, "acronym": "A"}]},
                {"id": 549, "acronym": "TH", "children": [{"id": 2, "acronym": "B"}]},
            ]}
        ]
    }).encode()  # fmt: skip
    return files


def s3_fetch(files: dict[str, bytes], page: int = 3, namespace: bool = True) -> links.Fetch:
    """Return a fake ``ListObjectsV2`` endpoint over ``files`` (paged).

    Parameters
    ----------
    files : dict
        URL -> bytes.
    page : int
        Entries per response.
    namespace : bool
        Use S3's XML namespace.

    Returns
    -------
    Fetch
        Function URL -> XML bytes.
    """

    def fetch(url: str) -> bytes:
        """List one page.

        Parameters
        ----------
        url : str
            Listing URL.

        Returns
        -------
        bytes
            XML.

        Raises
        ------
        OSError
            For buckets that don't exist.
        """
        parsed = urlparse(url)
        bucket = parsed.netloc.split(".")[0]
        if bucket != "b":
            raise OSError("no such bucket")
        query = parse_qs(parsed.query)
        prefix = query["prefix"][0]
        start = int(query.get("continuation-token", ["0"])[0])
        keys = sorted(k[len(f"s3://{bucket}/") :] for k in files if k.startswith(f"s3://{bucket}/"))
        flat = "delimiter" not in query
        entries: list[tuple[str, str]] = []
        for key in keys:
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix) :]
            folder = "/" in rest and not flat
            entry = ("Prefix", prefix + rest.split("/")[0] + "/") if folder else ("Key", key)
            if entry not in entries:
                entries.append(entry)
        chunk = entries[start : start + page]
        more = start + page < len(entries)
        xmlns = ' xmlns="http://s3.amazonaws.com/doc/2006-03-01/"' if namespace else ""
        body = "".join(
            f"<Contents><Key>{v}</Key><Size>{len(files[f's3://{bucket}/{v}'])}</Size></Contents>"
            if k == "Key"
            else f"<CommonPrefixes><Prefix>{v}</Prefix></CommonPrefixes>"
            for k, v in chunk
        )
        body += f"<Contents><Key>{prefix}</Key></Contents>"  # S3 lists the folder marker itself
        tail = f"<IsTruncated>{'true' if more else 'false'}</IsTruncated>"
        if more:
            tail += f"<NextContinuationToken>{start + page}</NextContinuationToken>"
        return f"<ListBucketResult{xmlns}>{body}{tail}</ListBucketResult>".encode()

    return fetch


def tail_of(files: dict[str, bytes]) -> features.RangeFetch:
    """Return a byte-range reader over ``files``.

    Parameters
    ----------
    files : dict
        URL -> bytes.

    Returns
    -------
    RangeFetch
        ``(url, n) -> last n bytes``.
    """
    return lambda url, n: files[url][-n:]


def docdb_records() -> list[dict[str, Any]]:
    """Return projected DocDB records for the world's assets.

    Returns
    -------
    list[dict]
        Records.
    """
    procedures = [
        {
            "procedures": [
                {
                    "injection_materials": [{"name": "AAV-X"}, {"nope": 1}, "odd"],
                    "targeted_structure": {"acronym": "VISp"},
                },
                {"injection_materials": None, "targeted_structure": "MOp"},
            ]
        }
    ]
    return [
        {
            "name": HCR,
            "location": f"{B}/{HCR}/",
            "last_modified": "2026-11-01T00:00:00.000Z",
            "subject_id": "1",
            "genotype": "Slc32a1-IRES-Cre/wt;Oi1(TIT2L-jGCaMP8s)/wt",
            "date_of_birth": "2024-10-01",
            "project_name": "P",
            "modalities": ["SPIM", None],
        },
        {
            "name": HCR_OLD,
            "location": f"{B}/{HCR_OLD}",
            "last_modified": "2026-10-01T00:00:00.000Z",
        },
        {"name": "odd name", "location": f"{B}/odd"},
        {"name": SS, "location": None},
    ], [
        {
            "name": SS,
            "location": f"{B}/{SS}",
            "last_modified": "2026-11-02T00:00:00.000Z",
            "genotype": "Rorb-IRES2-Cre/wt",
            "date_of_birth": "bad",
            "project_name": "Q",
            "subject_procedures": procedures,
        },
        {"name": SS_EMPTY, "location": f"{B}/{SS_EMPTY}", "genotype": "wt/wt"},
    ]


def fake_post(calls: list[list[dict[str, Any]]]) -> docdb.Poster:
    """Return a DocDB transport answering family queries from ``docdb_records``.

    Parameters
    ----------
    calls : list
        Pipelines received, appended in place.

    Returns
    -------
    Poster
        Fake POST.
    """
    hcr, ss = docdb_records()

    def post(url: str, body: bytes) -> bytes:
        """Answer one aggregate request.

        Parameters
        ----------
        url : str
            Endpoint.
        body : bytes
            Pipeline JSON.

        Returns
        -------
        bytes
            Records JSON.
        """
        pipeline = json.loads(body)
        calls.append(pipeline)
        match = pipeline[0]["$match"]
        records = hcr if "HCR" in match["name"]["$regex"] else ss
        if "_last_modified" in match:
            records = [
                r
                for r in records
                if (r.get("last_modified") or "") > match["_last_modified"]["$gt"]
            ]
        skip = next((s["$skip"] for s in pipeline if "$skip" in s), 0)
        limit = min((s["$limit"] for s in pipeline if "$limit" in s), default=10**6)
        return json.dumps(records[skip : skip + limit]).encode()

    return post


@pytest.fixture
def built(tmp_path: Path) -> dict[str, Any]:
    """Run catalog, links and features over the fake world.

    Parameters
    ----------
    tmp_path : Path
        Atlas directory.

    Returns
    -------
    dict
        ``dir``, ``files``, ``source``, ``fetch``, ``assets``, ``links``, ``features``.
    """
    files = world()
    source = MemorySource(files)
    fetch = s3_fetch(files)
    assets, _ = catalog.update_catalog(tmp_path, ["hcr", "smartspim"], post=fake_post([]))
    link_rows = links.update_links(tmp_path, assets, source, fetch, workers=2)
    feats = features.update_features(
        tmp_path, assets, link_rows, source, fetch, tail_of(files), workers=1
    )
    return {"dir": tmp_path, "files": files, "source": source, "fetch": fetch,
            "assets": assets, "links": link_rows, "features": feats}  # fmt: skip


def by_name(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Index rows by name.

    Parameters
    ----------
    rows : list[dict]
        Rows.

    Returns
    -------
    dict
        Name -> row.
    """
    return {r["name"]: r for r in rows}


def test_store_round_trip(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """Rows keep types; nested values become JSON text; times stay text; empty files read."""
    path = tmp_path / "t.parquet"
    store.write_rows(
        path,
        [
            {
                "a": 1,
                "nested": {"k": [1]},
                "views": [],
                "when": "2026-11-01T00:00:00.000Z",
                "t": (1, 2),
            },
            {"a": 2, "nested": None, "views": [{"x": 1}], "day": "2026-01-02"},
        ],
        json_columns=("views",),
    )
    rows = store.read_rows(path)
    assert rows[0]["nested"] == '{"k": [1]}' and store.loads(rows[0]["nested"]) == {"k": [1]}
    assert store.loads(rows[0]["views"]) == [] and store.loads(rows[1]["views"]) == [{"x": 1}]
    assert rows[0]["when"] == "2026-11-01T00:00:00.000Z" and rows[1]["day"] == "2026-01-02"
    assert rows[0]["t"] == [1, 2] and rows[1]["t"] is None
    assert store.loads(None, 5) == 5 and store.loads([1]) == [1]
    store.write_rows(path, [])
    assert store.read_rows(path) == [] and store.read_rows(tmp_path / "none.parquet") == []
    assert list(store.parallel(lambda x: x * 2, range(500), 1, "p"))[-1] == 998
    assert list(store.parallel(lambda x: x + 1, [1, 2], 2)) == [2, 3]
    assert "p: 500/500" in capsys.readouterr().out
    assert store.atlas_dir(tmp_path / "a").is_dir()
    held = {"old": {"name": "old", "v": 1}}
    rows = store.collect(
        path, held, ({"name": f"n{i}"} for i in range(store.CHECKPOINT)), {"n1", "old"}
    )
    assert [r["name"] for r in rows] == ["n1", "old"]


def test_atlas_dir_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The default atlas folder is under the workspace cache."""
    monkeypatch.setenv("NGW_CACHE_DIR", str(tmp_path))
    assert store.atlas_dir() == tmp_path / "ngw-atlas"


def test_docdb_aggregate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pages until a short page; a single run without paging; errors become SourceError."""
    calls: list = []
    rows = [{"i": i} for i in range(5)]

    def post(url: str, body: bytes) -> bytes:
        """Return a slice of rows.

        Parameters
        ----------
        url : str
            Endpoint.
        body : bytes
            Pipeline JSON.

        Returns
        -------
        bytes
            The requested page.
        """
        stages = json.loads(body)
        calls.append(stages)
        skip = next((s["$skip"] for s in stages if "$skip" in s), 0)
        limit = next((s["$limit"] for s in stages if "$limit" in s), 99)
        return json.dumps(rows[skip : skip + limit]).encode()

    assert docdb.aggregate([{"$match": {}}], post=post, page=2) == rows
    assert len(calls) == 3
    assert docdb.aggregate([], post=post, page=None) == rows
    with pytest.raises(SourceError, match="not a list"):
        docdb.aggregate([], post=lambda u, b: b'{"a": 1}')
    with pytest.raises(SourceError, match="aggregate failed"):
        docdb.aggregate([], post=lambda u, b: b"not json")

    seen = []
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout: seen.append(req) or io.BytesIO(b"[]")
    )
    assert docdb.aggregate([], page=None) == []
    assert seen[0].get_method() == "POST"
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: io.BytesIO(b"<x/>"))
    assert links._get("https://x") == b"<x/>"
    assert features._tail("s3://b/k.csv", 10) == b"<x/>"


def test_read_level() -> None:
    """Whole levels assemble from chunks; missing chunks are fill; limits and order are checked."""
    files: dict[str, bytes] = {}
    values = np.zeros((1, 1, 2, 5, 3), dtype="<u2")
    values[0, 0, :, :2, :2] = 7
    ome_store(files, "s", values, (1, 1, 2, 2, 2))
    source = MemorySource(files)
    assert zarr.level_shape(source, "s", 0) == [1, 1, 2, 5, 3]
    assert np.array_equal(zarr.read_level(source, "s", 0), values)
    with pytest.raises(SourceError, match="chunks"):
        zarr.read_level(source, "s", 0, max_chunks=2)
    meta = json.loads(files["s/0/.zarray"])
    files["s/0/.zarray"] = json.dumps({**meta, "order": "F"}).encode()
    with pytest.raises(SourceError, match="C-order"):
        zarr.read_level(source, "s", 0)


def test_genotype_class() -> None:
    """Driver lines map to labelled classes."""
    assert catalog.genotype_class("Slc32a1-IRES-Cre/wt;Oi1(TIT2L)/wt") == ("inhibitory", "Slc32a1")
    assert catalog.genotype_class("Ai14(RCL-tdT)/wt;Rorb-IRES2-Cre/wt") == ("excitatory", "Rorb")
    assert catalog.genotype_class("Dbh-CreERT2/wt") == ("neuromodulatory", "Dbh")
    assert catalog.genotype_class("Calb2-IRES-Cre/wt") == ("other", "Calb2")
    assert catalog.genotype_class("Slc6a3-IRES-Cre_Bkmn/wt") == ("neuromodulatory", "Slc6a3")
    assert catalog.genotype_class("Fos2A-iCreER/wt;Ai75(RCL-nT)/wt") == ("activity-tagged", "Fos2A")
    assert catalog.genotype_class("VGAT-ChR2-YFP/wt") == ("inhibitory", "VGAT")
    assert catalog.genotype_class("wt/wt") == ("wild-type", None)
    assert catalog.genotype_class("Ai14(RCL-tdT)/wt ") == ("reporter-only", None)
    assert catalog.genotype_class("Foo-Bar/wt") == ("other", None)
    assert catalog.genotype_class(" ") == ("unknown", None)


def test_catalog(tmp_path: Path) -> None:
    """Records flatten; reruns fetch only newer records; limits replace a family; bad names skip."""
    calls: list = []
    rows, fetched = catalog.update_catalog(tmp_path, ["hcr", "smartspim"], post=fake_post(calls))
    assert fetched == 4 and [r["name"] for r in rows] == sorted([HCR, HCR_OLD, SS, SS_EMPTY])
    row = by_name(rows)[HCR]
    assert (
        row["location"] == f"{B}/{HCR}" and row["age_days"] == 92 and row["modalities"] == ["SPIM"]
    )
    assert row["latest"] and not by_name(rows)[HCR_OLD]["latest"]
    ss = by_name(rows)[SS]
    assert ss["injection_materials"] == ["AAV-X"] and ss["injection_targets"] == ["MOp", "VISp"]
    assert ss["age_days"] is None
    _, fetched = catalog.update_catalog(tmp_path, ["hcr"], post=fake_post(calls))
    assert fetched == 0 and calls[-1][0]["$match"]["_last_modified"] == {
        "$gt": "2026-11-01T00:00:00.000Z"
    }
    rows, fetched = catalog.update_catalog(tmp_path, ["hcr"], post=fake_post(calls), limit=1)
    assert fetched == 1 and {r["name"] for r in rows} == {HCR, SS, SS_EMPTY}
    assert {"$limit": 1} in calls[-1]
    rows, fetched = catalog.update_catalog(tmp_path, ["hcr"], post=fake_post(calls), full=True)
    assert fetched == 2 and len(rows) == 4  # a full refresh of one family keeps the others
    with pytest.raises(KeyError, match="unknown families"):
        catalog.update_catalog(tmp_path, ["nope"], post=fake_post(calls))


def test_links_helpers() -> None:
    """Classification, wavelengths, sources and state summaries."""
    assert links.classify("fused_ng.json") == ("fused", 0)
    assert links.classify("x/y.json") == links.OTHER
    assert links.wavelength("Ex_639_Em_667") == 639 and links.wavelength("CH_1000") is None
    assert links.channel_color("nothing") == "#9e9e9e"
    assert links.channel_color("Ex_647_Em_690") == links.PALETTE[639]
    assert links.layer_url([{"url": "zarr://s3://b/x.zarr"}]) == "s3://b/x.zarr"
    assert links.layer_url([]) is None and links.layer_url({"x": 1}) is None
    assert links.layer_url("s3://b/y") == "s3://b/y"
    assert links.layer_url("zarr://s3://b/y.zarr/") == "s3://b/y.zarr"
    summary = links.summarize_state({
        "dimensions": {"x": [0.5, "um"], "c": [1, ""], "z": [1, "furlong"]},
        "layers": {"img": {"type": "image", "source": "zarr://s3://b/a.zarr"},
                   "local": {"type": "image", "source": "/allen/scratch/a.zarr"},
                   "pts": {"type": "annotation", "source": "local://annotations"}},
    })  # fmt: skip
    assert summary == {"n_image": 2, "n_segmentation": 0, "n_annotation": 1,
                       "image_sources": [["img", "s3://b/a.zarr"]], "voxel_um": 0.5}  # fmt: skip
    assert links.summarize_state({})["voxel_um"] is None


def test_list_prefix() -> None:
    """Listings page, drop the folder marker, and work without the XML namespace."""
    files = world()
    names, folders = links.list_prefix(f"{B}/{HCR}", s3_fetch(files, page=2, namespace=False))
    assert "processing_manifest.json" in names and "image_tile_fusing/" in folders
    with pytest.raises(SourceError, match="can't list"):
        links.list_prefix("s3://nope/x", s3_fetch(files))


def test_discover(built: dict[str, Any]) -> None:
    """Best views: atlas for SmartSPIM, a synthesized fused view for HCR, tiles otherwise."""
    rows = by_name(built["links"])
    ss = rows[SS]
    assert ss["kind"] == "atlas" and ss["ng_url"].endswith(
        f"#!{B}/{SS}/image_atlas_alignment/neuroglancer_config.json"
    )
    assert ss["n_image"] == 1 and ss["n_segmentation"] == 1 and ss["voxel_um"] == pytest.approx(1.8)
    hcr = rows[HCR]
    assert hcr["kind"] == "fused" and hcr["best_path"] == "synthesized:fused"
    assert [v["kind"] for v in links.views_of(hcr)] == ["fused", "tiles", "crosstalk"]
    assert store.loads(hcr["image_sources"])[1][0] == "CH_488 Sst"
    assert rows[HCR_OLD]["ng_url"] is None and rows[SS_EMPTY]["ng_url"] is None
    # The fused state hides 405 and has contrast from the data.
    state = json.loads(urllib.parse.unquote(hcr["ng_url"].split("#!", 1)[1]))
    assert [layer["visible"] for layer in state["layers"]] == [False, True]
    assert state["layers"][1]["shaderControls"]["normalized"]["range"][1] > 1
    assert list(state["dimensions"])[:3] == ["x", "y", "z"]
    assert state["position"] == [2.0, 2.0, 4.0, 0.5, 0.5] and state["crossSectionScale"] == 4 / 800
    assert hcr["voxel_um"] == 0.5  # from the store, as the state has no global dimensions


def test_discover_edges(tmp_path: Path) -> None:
    """Single channels stay visible; unreadable stores fall back; errors are kept and retried."""
    files = world()
    source = MemorySource(files)
    state = links.synthesize_fused(f"{B}/{HCR}", ["channel_405.zarr"], {}, source)
    assert state["layers"][0]["visible"] and state["layers"][0]["name"] == "CH_405"
    assert "dimensions" not in links.synthesize_fused(f"{B}/x", ["channel_488.zarr"], {}, source)
    assert links._contrast(source, "s3://b/missing.zarr") is None
    ome_store(files, "s3://b/zero.zarr", np.zeros((1, 1, 1, 2, 2), dtype="<u2"), (1, 1, 1, 2, 2))
    files["s3://b/zero.zarr/0/0/0/0/0/0"] = numcodecs.get_codec({"id": "zlib", "level": 1}).encode(
        np.zeros(4, dtype="<u2").tobytes()
    )
    assert links._contrast(source, "s3://b/zero.zarr") is None
    assert links.thumb_level(source, "s3://b/zero.zarr", side=2) == 0
    assert links._genes("s3://b/none", source) == {}
    bad = {"name": "x", "family": "hcr", "location": "s3://nope/x"}
    assert "can't list" in links.discover(bad, source, s3_fetch(files))["error"]
    assets = [{"name": HCR, "family": "hcr", "location": f"{B}/{HCR}"}, bad]
    rows = links.update_links(tmp_path, assets, source, s3_fetch(files), workers=1)
    assert by_name(rows)["x"]["error"]
    calls = []
    counting = lambda url: calls.append(url) or s3_fetch(files)(url)  # noqa: E731
    links.update_links(tmp_path, assets, source, counting, workers=1)
    assert all("nope" in c for c in calls)  # only the failed asset is listed again
    assert [
        r["name"] for r in links.update_links(tmp_path, [bad], source, counting, full=True)
    ] == ["x"]
    assert {r["name"] for r in store.read_rows(tmp_path / store.LINKS)} == {HCR, "x"}  # others kept
    # A fused view without global dimensions whose store can't be read: no voxel size.
    files[f"{B}/H2/fused_ng.json"] = json.dumps({
        "layers": [{"type": "image", "name": "CH_488", "source": "zarr://s3://b/missing.zarr"}]
    }).encode()
    row = links.discover(
        {"name": "H2", "family": "hcr", "location": f"{B}/H2"}, source, s3_fetch(files)
    )
    assert row["kind"] == "fused" and row["voxel_um"] is None and not row["error"]


def test_features(built: dict[str, Any]) -> None:
    """Scale, content and thumbnail features per family."""
    rows = by_name(built["features"])
    ss = rows[SS]
    assert ss["n_cells"] == 50
    assert store.loads(ss["ccf"]) == {"Isocortex": 0.6, "TH": 0.2, "other": 0.2}
    assert ss["quantified_channels"] == ["Ex_488_Em_525"]
    assert ss["extent_um"] == [8.0, 4.5, 4.5] and ss["scale_tier"] == "cell"
    assert ss["thumb_space"] == "ccf" and ss["thumb"].startswith("thumbs/") and not ss["errors"]
    assert len(ss["image_features"]) == thumbs.N_FEATURES
    assert (built["dir"] / "site" / ss["thumb"]).read_bytes().startswith(b"\x89PNG")
    hcr = rows[HCR]
    assert hcr["genes"] == ["Sst"] and hcr["n_spots"] == 12 and hcr["n_cells"] == 42
    assert store.loads(hcr["spots_by_gene"]) == {"Sst": 8, "Vip": 4}
    assert hcr["thumb"] and hcr.get("thumb_space") is None
    assert rows[HCR_OLD]["n_cells"] is None and "labelled_class" not in rows[SS_EMPTY]


def test_feature_helpers(built: dict[str, Any]) -> None:
    """Scale tiers, logs, divisions and content readers handle gaps."""
    assert [features.scale_tier(v, e) for v, e in [
        (0.01, None), (1, None), (1, [7000]), (1, [2000]), (1, [200]), (1, [20])
    ]] == ["synapse", None, "whole brain", "region", "circuit", "cell"]  # fmt: skip
    assert features._log10(0) is None and features._log10(100) == 2
    source, fetch = built["source"], built["fetch"]
    assert features.load_divisions(MemorySource({})) == {}
    assert features.smartspim_content(f"{B}/{SS}", [], source, fetch, {}) == {}
    files = built["files"]
    files[f"{B}/{SS}/image_cell_quantification/Ex_488_Em_525/cell_count_by_region.csv"] = (
        b",Id,Total\n0,1,0\n"
    )
    assert (
        features.smartspim_content(f"{B}/{SS}", ["image_cell_quantification"], source, fetch, {})[
            "ccf"
        ]
        == {}
    )
    del files[f"{B}/{SS}/image_cell_quantification/Ex_488_Em_525/cell_count_by_region.csv"]
    assert (
        features.smartspim_content(f"{B}/{SS}", ["image_cell_quantification"], source, fetch, {})
        == {}
    )
    assert features.hcr_content(f"{B}/{SS}", [], source, fetch, tail_of(files)) == {}

    def broken(url: str, n: int) -> bytes:
        """Fail to read.

        Parameters
        ----------
        url : str
            URL.
        n : int
            Bytes.

        Raises
        ------
        OSError
            Always.
        """
        raise OSError("range")

    folders = ["image_spot_spectral_unmixing"]
    assert "n_cells" not in features.hcr_content(f"{B}/{HCR}", folders, source, fetch, broken)


def test_extract_errors(built: dict[str, Any], tmp_path: Path) -> None:
    """Failures are recorded per block and the row is still produced."""
    source, fetch = built["source"], built["fetch"]
    asset = {"name": HCR, "family": "hcr", "location": "s3://nope/x", "genotype": None}
    link = {"folders": ["image_spot_spectral_unmixing"], "kind": "fused",
            "image_sources": [["CH_488", "s3://b/missing.zarr"]]}  # fmt: skip
    row = features.extract(asset, link, source, fetch, thumb_dir=tmp_path)
    assert [e.split(":")[0] for e in row["errors"]] == ["extent", "content", "thumbnail"]
    ss = {"name": SS, "family": "smartspim", "location": "s3://nope/y"}
    link = {**link, "folders": ["image_atlas_alignment"]}
    assert features._atlas_sources(ss, link["folders"], fetch) == []
    files = built["files"]
    ccf = f"{B}/{SS}/image_atlas_alignment/Ex_639_Em_667/OMEZarr/image.zarr/.zattrs"
    del files[ccf]
    ss["location"] = f"{B}/{SS}"
    row = features.extract(ss, link, source, fetch, thumb_dir=tmp_path)
    assert row["errors"][-1].startswith("thumbnail: missing") and "thumb" not in row


def test_update_features_incremental(built: dict[str, Any]) -> None:
    """Current rows are reused; thumbnails are kept when a run skips them; versions recompute."""
    directory, assets, link_rows = built["dir"], built["assets"], built["links"]
    source, fetch, files = built["source"], built["fetch"], built["files"]
    calls = []
    counting = lambda url: calls.append(url) or fetch(url)  # noqa: E731
    rows = features.update_features(
        directory, assets, link_rows, source, counting, tail_of(files), workers=1
    )
    assert calls == [] and by_name(rows)[SS]["thumb"]
    rows = features.update_features(
        directory,
        assets,
        link_rows,
        source,
        fetch,
        tail_of(files),
        with_thumbs=False,
        full=True,
        workers=1,
    )
    assert by_name(rows)[SS]["thumb"]  # a full run without thumbnails keeps the held ones
    held = by_name(store.read_rows(directory / store.FEATURES))
    held[SS].update(thumb="thumbs/kept.png", version=0)
    store.write_rows(directory / store.FEATURES, list(held.values()))
    rows = features.update_features(
        directory, assets, link_rows, source, fetch, tail_of(files), with_thumbs=False, workers=1
    )
    assert (
        by_name(rows)[SS]["thumb"] == "thumbs/kept.png"
        and by_name(rows)[SS]["version"] == features.VERSION
    )


def test_thumb_helpers() -> None:
    """PNG encoding, normalisation, channel choice, compositing and image features."""
    png = thumbs.png_bytes(np.zeros((2, 3, 3), dtype=np.uint8))
    assert png.startswith(b"\x89PNG") and b"IEND" in png
    assert not thumbs.normalize(np.zeros((2, 2))).any()
    assert thumbs.pick_channels([["CH_405", "a"]]) == [["CH_405", "a"]]
    assert thumbs.pick_channels([["CH_405", "a"], ["CH_488", "b"]]) == [["CH_488", "b"]]
    assert not thumbs.composite([np.zeros((2, 2))], ["#ffffff"]).any()
    feats = thumbs.image_features(np.eye(8, dtype=np.float32))
    assert len(feats) == thumbs.N_FEATURES
    assert thumbs.safe_name("a/b c") == "a_b_c"


def test_thumb_errors(tmp_path: Path) -> None:
    """Channels of different shapes or without signal give no thumbnail."""
    files: dict[str, bytes] = {}
    ome_store(files, "a", np.ones((1, 1, 1, 2, 2), dtype="<u2"), (1, 1, 1, 2, 2))
    ome_store(files, "b", np.ones((1, 1, 1, 3, 2), dtype="<u2"), (1, 1, 1, 3, 2))
    ome_store(files, "z", np.zeros((1, 1, 1, 2, 2), dtype="<u2"), (1, 1, 1, 2, 2))
    source = MemorySource(files)
    with pytest.raises(ValueError, match="differ in shape"):
        thumbs.make("x", [["CH_488", "a"], ["CH_561", "b"]], tmp_path, source)
    with pytest.raises(ValueError, match="no signal"):
        thumbs.make("x", [["CH_488", "z"]], tmp_path, source)


def nifti_file(
    values: np.ndarray,
    datatype: int = 512,
    *,
    form: str = "sform",
    slope: float = 0.0,
    big: bool = False,
    gz: bool = True,
    units: int = 2,
) -> bytes:
    """Encode a small NIfTI-1 volume: 50 µm voxels, x and y flipped, offset (1, 2, 3) mm.

    Parameters
    ----------
    values : np.ndarray
        3D data, indexed (z, y, x).
    datatype : int
        NIfTI datatype code.
    form : str
        Placement: ``sform``, ``qform`` (the same transform as a quaternion) or ``none``.
    slope : float
        ``scl_slope`` (``scl_inter`` is 1 when set).
    big : bool
        Big-endian.
    gz : bool
        Gzip the file.
    units : int
        ``xyzt_units``.

    Returns
    -------
    bytes
        File content.
    """
    order = ">" if big else "<"
    header = bytearray(352)
    struct.pack_into(f"{order}i", header, 0, 348)
    z, y, x = values.shape
    struct.pack_into(f"{order}8h", header, 40, 3, x, y, z, 1, 1, 1, 1)
    struct.pack_into(f"{order}h", header, 70, datatype)
    struct.pack_into(f"{order}8f", header, 76, 1.0, 0.05, 0.05, 0.05, 0, 0, 0, 0)
    struct.pack_into(f"{order}3f", header, 108, 352.0, slope, 1.0 if slope else 0.0)
    header[123] = units
    struct.pack_into(
        f"{order}2h", header, 252, *{"sform": (1, 2), "qform": (1, 0)}.get(form, (0, 0))
    )
    struct.pack_into(f"{order}6f", header, 256, 0, 0, 1, 1.0, 2.0, 3.0)  # 180° about z
    affine = [-0.05, 0, 0, 1, 0, -0.05, 0, 2, 0, 0, 0.05, 3]
    struct.pack_into(f"{order}12f", header, 280, *affine)
    data = bytes(header) + values.astype(order + nifti.DTYPES[datatype]).tobytes()
    return gzip.compress(data) if gz else data


def test_nifti() -> None:
    """Headers, placement (sform, qform or none), scaling and malformed files."""
    values = np.arange(24, dtype=np.uint16).reshape(2, 3, 4)
    header = nifti.parse_header(nifti_file(values))
    assert header["shape"] == [4, 3, 2] and header["unit_um"] == 1e3
    assert nifti.world_box_um(header) == ([900.0, 1925.0, 3050.0], [200.0, 150.0, 100.0])
    assert nifti.voxel_um(header) == 50.0
    qform = nifti.parse_header(nifti_file(values, form="qform", big=True, gz=False))
    assert nifti.world_box_um(qform) == nifti.world_box_um(header)
    plain = nifti.parse_header(nifti_file(values, form="none", units=3))
    assert nifti.world_box_um(plain) == ([0.1, 0.075, 0.05], [0.2, 0.15, 0.1])
    assert nifti._quaternion_affine((0, 0, 0, 0, 0, 0), -1, [1, 1, 2])[2, 2] == -2
    source = MemorySource({
        "s3://b/v.nii.gz": nifti_file(values, slope=2.0),
        "s3://b/short.nii": nifti_file(values, gz=False)[:399],
    })
    volume, _ = nifti.read_volume(source, "s3://b/v.nii.gz")
    assert volume.shape == (2, 3, 4) and volume[1, 2, 3] == 23 * 2 + 1
    with pytest.raises(nifti.NiftiError, match="truncated data"):
        nifti.read_volume(source, "s3://b/short.nii")
    unknown = bytearray(nifti_file(values, gz=False))
    struct.pack_into("<h", unknown, 70, 3)
    for data, problem in [
        (b"\x1f\x8bjunk", "bad gzip"),
        (b"abc", "truncated header"),
        (bytes(352), "not a NIfTI-1"),
        (bytes(unknown), "unknown datatype"),
    ]:
        with pytest.raises(nifti.NiftiError, match=problem):
            nifti.parse_header(data)


def test_name_parts() -> None:
    """Names without a platform (processed MRI) or subject (templates) still parse."""
    mri = "837229_2026-05-19_09-21-41_processed_2026-06-02_23-51-41"
    assert catalog.name_parts(mri, ["MRI"]) == {
        "platform": "MRI", "subject": "837229", "acquired": "2026-05-19_09-21-41",
        "processed": "2026-06-02_23-51-41",
    }  # fmt: skip
    assert catalog.name_parts("836934_2026-02-04_09-20-46", [])["platform"] == ""
    assert catalog.name_parts("KimLab-DevCCF-v1_2024-04-21_00-00-00", ["MRI"]) == {
        "platform": "KimLab-DevCCF-v1", "subject": "", "acquired": "2024-04-21_00-00-00",
        "processed": "",
    }  # fmt: skip
    assert catalog.name_parts("odd name", []) is None
    record = {"name": "KimLab-DevCCF-v1_2024-04-21_00-00-00", "location": "s3://b/k"}
    assert catalog.flatten(record, "template")["subject_id"] is None
    match = catalog.query("mri")[0]["$match"]
    assert match["data_description.modalities.abbreviation"] == "MRI"


MRI = "836656_2026-03-25_09-44-54_processed_2026-04-04_15-26-26"
TEMPLATE = "KimLab-DevCCF-v9_2024-01-01_00-00-00"
LABELS = "KimLab-Labels_2024-01-01_00-00-00"
EXA = "exaSPIM_7_2024-06-30_15-49-32_fusion_2025-02-06_17-40-49"


def volume_world() -> dict[str, bytes]:
    """Build an S3 world of MRI, template and exaSPIM assets.

    Returns
    -------
    dict
        URL -> bytes.
    """
    rng = np.random.default_rng(1)
    image = rng.integers(1, 500, size=(4, 6, 5)).astype(np.uint16)
    mri, tpl = f"{B}/{MRI}", f"{B}/{TEMPLATE}"
    files = {
        f"{mri}/NIfTI/m/m_7/m_7.nii.gz": nifti_file(image, 4),
        f"{mri}/NIfTI/m/m_2/m_2.nii.gz": nifti_file(image[:1], 4),
        f"{mri}/NIfTI/m/m_1/m_1_subvol_0.nii.gz": nifti_file(image[:1]),
        f"{mri}/skull-strip/m_7_skull_strip_mask.nrrd": b"",
        f"{tpl}/50um/MRI-T2_50um.nii.gz": nifti_file(image[:2], 16),
        f"{tpl}/50um/Big_50um.nii.gz": nifti_file(image),
        f"{tpl}/50um/Annotations_50um.nii.gz": nifti_file(image % 3),
        f"{tpl}/50um/Labels_float_50um.nii.gz": nifti_file(image, 16),
        f"{tpl}/50um/Ids_int64_50um.nii.gz": nifti_file(image, 1024),
        f"{tpl}/50um/Corrupt_50um.nii.gz": b"junk",
        f"{tpl}/10um/MRI-T2_10um.nii.gz": nifti_file(image),
        f"{B}/{LABELS}/Annotations.nii": nifti_file(image % 3, gz=False),
    }
    exa = f"{B}/{EXA}"
    ome_store(
        files, f"{exa}/fused.zarr", rng.integers(1, 9, size=(1, 1, 2, 70, 3)), (1, 1, 2, 70, 3)
    )
    files[f"{exa}/soma_detection/merged_soma_locations.csv"] = b'xyz\n"(1, 2, 3)"\n"(4, 5, 6)"\n\n'
    return files


def test_volume_families(tmp_path: Path) -> None:
    """MRI scans and templates get NIfTI views, exaSPIM a fused one; each is measured."""
    files = volume_world()
    source, fetch = MemorySource(files), s3_fetch(files)
    assets = [
        {"name": MRI, "family": "mri", "location": f"{B}/{MRI}"},
        {"name": TEMPLATE, "family": "template", "location": f"{B}/{TEMPLATE}"},
        {"name": LABELS, "family": "template", "location": f"{B}/{LABELS}"},
        {"name": EXA, "family": "exaspim", "location": f"{B}/{EXA}"},
        {"name": "MRI_none", "family": "mri", "location": f"{B}/none"},
        {"name": "exa_none", "family": "exaspim", "location": f"{B}/none"},
    ]
    rows = by_name(links.update_links(tmp_path, assets, source, fetch, workers=1))
    mri = rows[MRI]
    assert mri["kind"] == "volume" and mri["best_path"] == "synthesized:volume"
    assert [s[0] for s in store.loads(mri["image_sources"])] == ["m_7", "m_2"]
    assert mri["voxel_um"] == 50.0
    state = json.loads(urllib.parse.unquote(mri["ng_url"].split("#!", 1)[1]))
    assert state["layout"] == "4panel" and state["layers"][0]["source"].startswith("nifti://s3://")
    assert [layer["visible"] for layer in state["layers"]] == [True, False]
    assert state["position"] == [875.0, 1850.0, 3100.0] and state["crossSectionScale"] == 0.375
    tpl = rows[TEMPLATE]
    names = [s[0] for s in store.loads(tpl["image_sources"])]
    assert names == ["MRI-T2_50um", "Big_50um"] and tpl["n_segmentation"] == 1
    state = json.loads(urllib.parse.unquote(tpl["ng_url"].split("#!", 1)[1]))
    assert state["layers"][-1]["type"] == "segmentation"
    labels = json.loads(urllib.parse.unquote(rows[LABELS]["ng_url"].split("#!", 1)[1]))
    assert "position" not in labels and labels["layers"][0]["type"] == "segmentation"
    exa = rows[EXA]
    assert exa["kind"] == "fused" and store.loads(exa["image_sources"]) == [
        ["fused", f"{B}/{EXA}/fused.zarr"]
    ]
    state = json.loads(urllib.parse.unquote(exa["ng_url"].split("#!", 1)[1]))
    assert 'default="#ffffff"' in state["layers"][0]["shader"]
    assert rows["MRI_none"]["ng_url"] is None and rows["exa_none"]["ng_url"] is None
    feats = by_name(
        features.update_features(
            tmp_path, assets, list(rows.values()), source, fetch, tail_of(files), workers=1
        )
    )
    assert feats[MRI]["extent_um"] == [250.0, 300.0, 200.0] and feats[MRI]["thumb"]
    assert feats[MRI]["scale_tier"] == "circuit" and not feats[MRI]["errors"]
    assert feats[EXA]["n_cells"] == 2 and feats[EXA]["thumb"]


def test_volume_helpers() -> None:
    """NIfTI choice, flat contrast, soma tables and NIfTI thumbnail channels."""
    sizes = {
        "a/scan.nii.gz": 10, "a/huge.nii.gz": links.NIFTI_MAX_BYTES + 1, "a/x_subvol_0.nii": 1,
        "t/T_10um.nii.gz": 5, "t/T_50um.nii.gz": 5, "t/readme.md": 1,
    }  # fmt: skip
    assert links.pick_nifti(sizes) == ["a/scan.nii.gz", "t/T_50um.nii.gz"]
    assert links.pick_nifti({"a.nii": 1}) == ["a.nii"]
    assert links._percentiles(np.full(4, 5.0)) == [5.0, 5.05]
    assert links.synthesize_nifti(f"{B}/x", ["missing.nii.gz"], MemorySource({})) is None
    files = {f"{B}/e/soma_detection/somas_locations_raw.csv": b"xyz\n1\n"}
    source = MemorySource(files)
    assert features.exaspim_content(f"{B}/e", ["soma_detection"], source) == {"n_cells": 1}
    assert features.exaspim_content(f"{B}/x", ["soma_detection"], source) == {}
    assert features.exaspim_content(f"{B}/e", [], source) == {}
    pairs = [["T2", "s3://b/a.nii.gz"], ["adc", "s3://b/b.nii.gz"]]
    assert thumbs.pick_channels(pairs) == pairs[:1]


def test_embed(built: dict[str, Any]) -> None:
    """Layouts place viewable assets; appearance needs two thumbnails; scale is explicit."""
    rows, name = embed.embed(
        built["dir"], built["assets"], built["links"], built["features"], embed.pca2, "pca"
    )
    assert name == "pca" and {r["name"] for r in rows} == {HCR, SS}
    assert (
        by_name(rows)[SS]["labelled_class"] == "excitatory"
        and by_name(rows)[HCR]["cre_driver"] == "Slc32a1"
    )
    for layout in [*embed.LAYOUTS, "scale"]:
        points = [(r[f"x_{layout}"], r[f"y_{layout}"]) for r in rows]
        assert all(0 <= v <= 1 for p in points for v in p), layout
    saved = store.read_rows(built["dir"] / store.ATLAS)
    assert set(saved[0]) >= {"ng_url", "x_all", "thumb_space"}
    features_without = [{**f, "image_features": None} for f in built["features"]]
    rows, _ = embed.embed(
        built["dir"], built["assets"], built["links"], features_without, embed.pca2
    )
    assert all(r["x_appearance"] is None for r in rows)
    assert embed.embed(built["dir"], [], [], [], embed.pca2) == ([], "custom")


def test_embed_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Encoders, standardisation, PCA and the UMAP/PCA choice."""
    assert embed._top([["a", "b"], "a", None, ""], 1) == ["a"]
    assert embed._onehot([["a", "z"], None], ["a"]).tolist() == [[1, 1], [0, 0]]
    numbers = embed._numeric([{"x": True}, {"x": float("inf")}], ["x"])
    assert numbers[0, 0] == 1.0 and np.isnan(numbers[1, 0])
    assert embed.standardize(np.full((3, 1), np.nan)).tolist() == [[0.0]] * 3
    assert embed.standardize(np.zeros((2, 0))).shape == (2, 0)
    assert embed.pca2(np.ones((1, 3))).tolist() == [[0.0, 0.0]]
    assert embed._unit(np.array([[np.nan, 1.0], [2.0, 2.0]]))[1].tolist() == [0.0, 0.0]
    monkeypatch.setitem(sys.modules, "umap", None)
    assert embed.default_reducer()[1] == "pca"

    class UMAP:
        """Stand-in for ``umap.UMAP``."""

        def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401
            """Accept options."""

        def fit_transform(self, matrix: np.ndarray) -> np.ndarray:
            """Return the first two columns.

            Parameters
            ----------
            matrix : np.ndarray
                Rows x features.

            Returns
            -------
            np.ndarray
                ``(rows, 2)``.
            """
            return matrix[:, :2]

    monkeypatch.setitem(sys.modules, "umap", types.SimpleNamespace(UMAP=UMAP))
    reduce, name = embed.default_reducer()
    assert name == "umap"
    assert reduce(np.arange(60.0).reshape(20, 3)).shape == (20, 2)
    assert reduce(np.arange(6.0).reshape(2, 3)).shape == (2, 2)


def test_layout_shaping() -> None:
    """Weighted groups, duplicate packing, and voxel-size bands in the scale layout."""
    group = embed._group(["a", "a", "b", None], 2.0, min_count=2)
    assert np.allclose(np.linalg.norm(group[0] - group[2]), 2.0)  # "b" pooled into "other"
    multi = embed._group([["x", "y"], ["x"], []], 1.0, multi=True)
    assert np.allclose(np.linalg.norm(multi, axis=1), [1 / math.sqrt(2), 1 / math.sqrt(2), 0])
    # Five copies of one row and one other row: copies ring their shared point, inside the gap.
    matrix = np.array([[0.0, 0.0]] * 5 + [[10.0, 0.0]])
    calls = []

    def reducer(m: np.ndarray, **settings: float) -> np.ndarray:
        """Record the rows reduced and return them as points.

        Parameters
        ----------
        m : np.ndarray
            Rows.
        **settings : float
            UMAP settings.

        Returns
        -------
        np.ndarray
            The rows.
        """
        calls.append((len(m), settings))
        return m

    points = embed.reduce_unique(matrix, reducer, n_neighbors=7)
    assert calls == [(2, {"n_neighbors": 7})]
    radii = np.linalg.norm(points[:5], axis=1)
    assert len({tuple(p) for p in points[:5].round(6)}) == 5 and radii.max() < embed.PACK * 10
    assert points[5].tolist() == [10.0, 0.0]
    assert embed.reduce_unique(np.ones((3, 2)), reducer).tolist() == [[1.0, 1.0]] * 3
    rows = [
        {"name": n, "acquired": a, "log_voxel": v, "log_extent": 1.0}
        for n, a, v in [("b", "2024", 0.255), ("a", "2023", 0.2551), ("c", None, 2.0),
                        ("d", "2025", None)]
    ]  # fmt: skip
    points = embed.scale_points(rows)
    width = embed.SCALE_BAND * math.sqrt(2)
    assert points[1, 0] == pytest.approx(0.2551 - width / 2)  # oldest left
    assert points[0, 0] == pytest.approx(0.255 + width / 2)
    assert points[2, 0] == 2.0 and np.isnan(points[3, 0])
    place = {"project_name": "PLACE", "voxel_um": 0.16, "extent_um": [1600.0, 3200.0, 800.0]}
    embed.to_tissue(place)
    assert place["voxel_um"] == pytest.approx(0.01) and place["extent_um"] == [100.0, 200.0, 50.0]
    assert place["scale_tier"] == "synapse" and place["expansion"] == 16.0
    assert place["log_extent"] == pytest.approx(math.log10(1e6))
    bare = {"project_name": "PLACE"}
    embed.to_tissue(bare)
    assert bare["log_voxel"] is None and bare["log_extent"] is None and bare["scale_tier"] is None
    other = {"project_name": "Q", "voxel_um": 1.0}
    embed.to_tissue(other)
    assert other == {"project_name": "Q", "voxel_um": 1.0}


def test_page(built: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """The page inlines the atlas safely and the server serves it."""
    rows, _ = embed.embed(
        built["dir"], built["assets"], built["links"], built["features"], embed.pca2
    )
    rows = store.read_rows(built["dir"] / store.ATLAS)
    rows[0]["genotype"] = "</script><b>"
    rows[0]["voxel_um"] = float("nan")
    site = built["dir"] / "site"
    page = atlas_page.build_page(site, rows, "pca")
    html = page.read_text(encoding="utf-8")
    assert "</script><b>" not in html and "<\\/script>" in html
    data = atlas_page.page_data(rows, "pca")
    point = by_name(data["points"])[rows[0]["name"]]
    assert point["voxel_um"] is None and set(point["xy"]) >= {"all", "scale"}
    assert isinstance(point["views"], list)
    opened: list[str] = []
    monkeypatch.setattr(atlas_page.webbrowser, "open", opened.append)
    server = atlas_page.serve(site, 0, open_browser=False)
    try:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/index.html", timeout=10) as response:
            assert b"Neuroglancer atlas" in response.read()
    finally:
        server.shutdown()
        server.server_close()
    atlas_page.serve(site, 0, open_browser=True).server_close()
    assert opened and opened[0].startswith("http://127.0.0.1:")


def test_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """``ngw atlas build`` runs every stage; ``serve`` needs a page; DocDB failures exit 1."""
    files = world()
    monkeypatch.setattr(atlas_cli, "HttpSource", lambda *a, **k: MemorySource(files))
    monkeypatch.setattr(docdb, "_post", fake_post([]))
    monkeypatch.setattr(links, "_get", s3_fetch(files))
    monkeypatch.setattr(features, "_tail", tail_of(files))
    monkeypatch.setattr(embed, "default_reducer", lambda: (embed.pca2, "pca"))
    out = str(tmp_path / "atlas")
    assert main(["atlas", "serve", "--out", out]) == 1
    assert main(["atlas", "build", "--out", out, "--workers", "1"]) == 0
    text = capsys.readouterr().out
    assert "links: 2 of 4 assets have a view" in text and "2 points (pca)" in text
    assert (tmp_path / "atlas" / "site" / "index.html").is_file()
    assert main(["atlas", "embed", "--out", out, "--families", "hcr"]) == 0
    assert "1 points" in capsys.readouterr().out

    class Server:
        """A server that stops at once."""

        def serve_forever(self) -> None:
            """Return immediately."""

        def server_close(self) -> None:
            """Nothing to close."""

    monkeypatch.setattr(atlas_cli, "serve", lambda site, port, open_browser: Server())
    assert main(["atlas", "serve", "--out", out]) == 0
    monkeypatch.setattr(docdb, "_post", lambda u, b: b"oops")
    assert main(["atlas", "index", "--out", out]) == 1
    with pytest.raises(SystemExit):
        main(["atlas", "build", "--families", "nope"])
