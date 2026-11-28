"""Tests for the recipe engine, rendering a synthetic pack from an in-memory data source."""

from __future__ import annotations

import io
import json
import tempfile
from pathlib import Path
from typing import Any

import duckdb
import numcodecs
import numpy as np
import pytest

from neuroglancer_workbench.engine import (
    EngineError,
    colors,
    discovery,
    render_recipe,
    sources,
    tables,
    zarr,
)
from neuroglancer_workbench.engine.context import RenderContext, _Namespace
from neuroglancer_workbench.engine.layers import Builder, Panel, run_steps
from neuroglancer_workbench.engine.render import coerce_params
from neuroglancer_workbench.engine.sources import (
    DirSource,
    HttpSource,
    SourceError,
    default_cache_dir,
    find_asset_file,
    local_file,
    local_path,
    read_json,
)
from neuroglancer_workbench.engine.state import assemble, panel_layout, state_url
from neuroglancer_workbench.packs import Pack, load_pack
from neuroglancer_workbench.packs.models import DiscoverySpec, RecipeSpec
from neuroglancer_workbench.packs.templates import TemplateError, lookup, render
from tests.conftest import write_files

GENES = {"r1": {"405": "Rn28s", "488": "GFP", "561": "Slc"}, "r2": {"405": "Rn28s", "594": "Tac"}}
CELLS = {
    "r1": "cell_id,z,y,x,n,tag\n1,2,4,6,3,a\n1,2,4,6,5,a\n2,0,0,0,1,b\n",
    "r2": "cell_id,z,y,x,n,tag\n1,4,8,12,2,a\n",
}


def _parquet(sql: str) -> bytes:
    """Write a query's result as Parquet bytes.

    Parameters
    ----------
    sql : str
        DuckDB query.

    Returns
    -------
    bytes
        Parquet file content.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "t.parquet"
        with duckdb.connect() as con:
            con.execute(f"COPY ({sql}) TO '{path.as_posix()}' (FORMAT parquet)")
        return path.read_bytes()


FEATS = _parquet(
    "SELECT * FROM (VALUES (1, 0.5, 'a'), (2, 2.5, NULL), (3, 3.0, 'b')) t(cell_id, score, tag)"
)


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


def ome(levels: int = 2, unit: str = "micrometer") -> dict[str, Any]:
    """Return OME-Zarr ``.zattrs`` with z = 2, y = x = 0.5 (doubling in XY per level).

    Parameters
    ----------
    levels : int
        Number of pyramid levels.
    unit : str
        Space unit.

    Returns
    -------
    dict[str, Any]
        Parsed ``.zattrs``.
    """
    axes = [{"name": "t", "type": "time"}, {"name": "c", "type": "channel"}]
    axes += [{"name": a, "type": "space", "unit": unit} for a in "zyx"]
    datasets = [
        {
            "path": str(i),
            "coordinateTransformations": [
                {"type": "scale", "scale": [1, 1, 2.0, 0.5 * 2**i, 0.5 * 2**i]}
            ],
        }
        for i in range(levels)
    ]
    return {"multiscales": [{"axes": axes, "datasets": datasets}]}


def chunk_files(
    array_url: str, values: np.ndarray, compressor: dict | None, filters: list | None
) -> dict:
    """Encode one zarr v2 chunk (the whole array) and its ``.zarray``.

    Parameters
    ----------
    array_url : str
        Array URL.
    values : np.ndarray
        Data, shape (1, 1, 4, 4, 4).
    compressor : dict or None
        numcodecs compressor config.
    filters : list or None
        numcodecs filter configs.

    Returns
    -------
    dict
        URL -> bytes.
    """
    data = values.tobytes()
    for spec in filters or []:
        data = numcodecs.get_codec(spec).encode(data)
    if compressor:
        data = numcodecs.get_codec(compressor).encode(data)
    meta = {
        "shape": list(values.shape),
        "chunks": list(values.shape),
        "dtype": "<u2",
        "compressor": compressor,
        "filters": filters,
        "dimension_separator": "/",
    }
    return {
        f"{array_url}/.zarray": json.dumps(meta).encode(),
        f"{array_url}/0/0/0/0/0": bytes(data),
    }


def data_files() -> dict[str, bytes]:
    """Return the synthetic dataset: two rounds, manifests, stores, a chunk and tables.

    Returns
    -------
    dict[str, bytes]
        URL -> bytes.
    """
    files: dict[str, bytes] = {}
    for r, genes in GENES.items():
        root = f"s3://b/{r}"
        files[f"{root}/manifest.json"] = json.dumps({"genes": genes}).encode()
        files[f"{root}/cells.csv"] = CELLS[r].encode()
        for w in genes:
            files[f"{root}/ch_{w}.zarr/.zattrs"] = json.dumps(ome()).encode()
    files["s3://b/r1/probe.zarr/.zattrs"] = json.dumps(ome()).encode()
    files["s3://b/r1/f.parquet"] = FEATS
    # A precomputed copy and published labels exist for r1 only.
    files["s3://b/r1/pre/info"] = json.dumps({"type": "segmentation"}).encode()
    files["s3://b/r1/labels/info"] = json.dumps({
        "@type": "neuroglancer_segment_properties"
    }).encode()
    files["s3://b/r1/props.csv"] = (
        b"cell_id,v,n,kind\n7.0,1.5,2,big cell\n,2,1,x\n3,inf,4,\n7,9,1,z\n"
    )
    files["s3://b/r1/props_text.csv"] = b"cell_id\nabc\n"
    files["s3://b/r1/props_neg.csv"] = b"cell_id\n-4\n"
    files["s3://b/r1/props_empty.csv"] = b"cell_id\n\n"
    values = np.arange(64, dtype="<u2").reshape(1, 1, 4, 4, 4)
    files.update(chunk_files("s3://b/r1/ch_488.zarr/1", values, {"id": "zlib", "level": 1}, None))
    return files


def eng_pack_files() -> dict[str, Any]:
    """Return the files of the engine test pack.

    Returns
    -------
    dict[str, Any]
        Relative path -> content.
    """
    return {
        "project.yaml": {
            "schema_version": "0.1",
            "id": "eng",
            "name": "Engine",
            "description": "Engine tests.",
            "variables": ["round", "wavelength"],
            "defaults": {"wavelength": "405"},
            "discovery": {
                "adapter": "static",
                "key": "dataset",
                "fields": ["rounds"],
                "options": {
                    "records": {"d1": {"rounds": {"R1": "r1", "R2": "r2"}}, "bad": {"rounds": 5}}
                },
            },
            "domains": {
                "round": {"discovery": "rounds"},
                "wavelength": {"asset": "manifest", "json_path": "genes"},
            },
            "assets": {
                "root": "s3://b/{rounds[round]}",
                "manifest": {"path": "{root}/manifest.json", "kind": "json"},
                "fused": {
                    "path": "{root}/ch_{wavelength}.zarr",
                    "kind": "image",
                    "format": "ome_zarr",
                },
                "mask": {
                    "path": "{root}/mask.zarr/0",
                    "kind": "segmentation",
                    "format": "zarr",
                    "grid": {"asset": "fused", "level": 0},
                },
                "probe": {"path": "{root}/probe.zarr", "kind": "segmentation", "format": "zarr"},
                "vox": {
                    "path": "{root}/vox.zarr",
                    "kind": "segmentation",
                    "format": "zarr",
                    "voxel_size": {"x": 2.0, "y": 2.0, "z": 3.0},
                },
                "pre": {"path": "{root}/pre", "kind": "segmentation", "format": "precomputed"},
                "lowres": {
                    "path": "{root}/low.zarr",
                    "kind": "segmentation",
                    "format": "zarr",
                    "voxel_size": {"x": 2.0, "y": 2.0, "z": 3.0},
                    "prefer": "pre",
                },
                "labels": {
                    "path": "{root}/labels",
                    "kind": "segment_properties",
                    "format": "precomputed",
                    "build": {
                        "table": "props",
                        "id_column": "cell_id",
                        "variables": {"round": "R1"},
                        "label": "kind",
                        "tags": {"kind": "k_"},
                        "numbers": ["v", "n"],
                    },
                },
                **{
                    f"labels_{name}": {
                        "path": f"{{root}}/labels_{name}",
                        "kind": "segment_properties",
                        "format": "precomputed",
                        "build": {"table": f"props_{name}", "id_column": "cell_id"},
                    }
                    for name in ("text", "neg", "empty")
                },
            },
            "labels": {"gene": {"asset": "manifest", "json_path": "genes.{wavelength}"}},
            "coordinates": {
                "units": "um",
                "axes": ["t", "c", "z", "y", "x"],
                "voxel_size_from": "ome_zarr",
            },
            "entities": {
                "cell": {
                    "key": ["cell_id"],
                    "table": "cells",
                    "label_asset": "mask",
                    "centroid": ["z", "y", "x"],
                }
            },
            "tables": {
                "cells": {
                    "path": "{root}/cells.csv",
                    "format": "csv",
                    "columns": ["cell_id", "z", "y", "x", "n", "tag"],
                    "coordinates": {"units": "voxel", "grid": {"asset": "fused", "level": 0}},
                },
                "cells_um": {"path": "{root}/cells.csv", "format": "csv"},
                "cells_sql": {
                    "path": "{root}/cells.csv",
                    "format": "csv",
                    "computed": {"many": "CASE WHEN n >= 3 THEN 'yes' ELSE 'no' END"},
                },
                "feats": {
                    "path": "{root}/f.parquet",
                    "format": "parquet",
                    "computed": {"big": "CASE WHEN score > 1 THEN 'yes' ELSE 'no' END"},
                },
                "broken": {
                    "path": "{root}/f.parquet",
                    "format": "parquet",
                    "computed": {"oops": "nope + 1"},
                },
                "gone": {"path": "{root}/gone.parquet", "format": "parquet"},
                "later": {"pending": True, "format": "csv"},
                "cells_max": {
                    "sql": "SELECT cell_id, max(n) AS n, min(tag) AS tag, min(z) AS z, "
                    "min(y) AS y, min(x) AS x FROM cells GROUP BY cell_id",
                    "computed": {"double": "n * 2"},
                },
                "bad_sql": {"sql": "SELECT nope FROM cells"},
                "props": {
                    "path": "{root}/props.csv",
                    "format": "csv",
                    "columns": ["cell_id", "v", "n", "kind"],
                },
                **{
                    f"props_{name}": {"path": f"{{root}}/props_{name}.csv", "format": "csv"}
                    for name in ("text", "neg", "empty")
                },
            },
        },
        "presets/eng.image.yaml": {
            "id": "eng.image",
            "kind": "image",
            "extends": "base.image",
            "settings": {
                "colors": {"488": "#00ff00"},
                "channel_contrast": {"561": {"method": "fixed", "range": [5, 6]}},
                "hidden_channels": ["405"],
                "label": "{round} {gene}",
                "contrast": {
                    "method": "percentile",
                    "low": 0,
                    "high": 100,
                    "fallback_range": [0, 10],
                },
            },
        },
        "presets/eng.fixed.yaml": {
            "id": "eng.fixed",
            "kind": "image",
            "extends": "base.image",
            "settings": {"contrast": {"method": "fixed", "range": [1, 2]}},
        },
        "presets/eng.view.yaml": {
            "id": "eng.view",
            "kind": "view",
            "extends": "base.view",
            "settings": {"show_axis_lines": True},
        },
        "reviews/quality.yaml": {
            "id": "quality",
            "description": "Quality.",
            "geometry": ["box"],
            "fields": {
                "ok": {"type": "enum", "values": ["yes", "no"]},
                "flag": {"type": "bool"},
                "score": {"type": "float"},
                "count": {"type": "int"},
                "note": {"type": "str"},
            },
        },
        "recipes/passport.yaml": {
            "id": "passport",
            "description": "A cell across rounds.",
            "requires": ["entities.cell"],
            "params": {
                "dataset": {"type": "str"},
                "cell_id": {"type": "int"},
                "rounds": {"type": "list[str]", "default": []},
                "genes": {"type": "list[str]", "default": []},
            },
            "build": [
                {
                    "block": "for_each",
                    "var": "round",
                    "in": "{rounds}",
                    "do": [
                        {
                            "block": "panel",
                            "title": "{round}",
                            "layers": [
                                {
                                    "block": "image_channels",
                                    "asset": "fused",
                                    "genes": "{genes}",
                                    "preset": "eng.image",
                                },
                                {"block": "segmentation", "asset": "mask", "select": "{cell_id}"},
                            ],
                            "view": {"center": "{entity.cell.centroid}", "zoom_um": 40},
                            "link": {"zoom": "linked", "position": "unlinked"},
                        }
                    ],
                },
                {"block": "layout", "type": "grid", "max_cols": 1},
            ],
            "examples": [{"dataset": "d1", "cell_id": 1}],
        },
        "recipes/overview.yaml": {
            "id": "overview",
            "description": "One round.",
            "status": "draft",
            "params": {
                "dataset": {"type": "str"},
                "round": {"type": "str", "default": "R1"},
                "wavelengths": {"type": "list[str]", "default": ["488"]},
                "preset": {
                    "type": "str",
                    "default": "eng.fixed",
                    "choices": ["eng.fixed", "eng.image"],
                },
            },
            "build": [
                {
                    "block": "image_channels",
                    "asset": "fused",
                    "round": "{round}",
                    "wavelengths": "{wavelengths}",
                    "preset": "{preset}",
                },
                {
                    "block": "segmentation",
                    "asset": "mask",
                    "round": "{round}",
                    "visible": False,
                    "name": "cells",
                },
                {"block": "segmentation", "asset": "probe"},
                {"block": "segmentation", "asset": "vox"},
                {"block": "review_layer", "schema": "quality"},
                {
                    "block": "annotations_from_table",
                    "table": "cells",
                    "name": "pts",
                    "centroid": ["z", "y", "x"],
                    "unique_by": ["cell_id"],
                    "properties": ["n"],
                },
                {
                    "block": "view",
                    "preset": "eng.view",
                    "center": [1.0, 2.0, 3.0],
                    "zoom_um": 100,
                    "orientation": "xy-3d",
                },
            ],
        },
    }


@pytest.fixture
def pack(tmp_path: Path) -> Pack:
    """Load the engine test pack.

    Parameters
    ----------
    tmp_path : Path
        Pytest temporary directory.

    Returns
    -------
    Pack
        The pack.
    """
    return load_pack(write_files(tmp_path / "eng", eng_pack_files()))


@pytest.fixture
def source() -> MemorySource:
    """Return the synthetic dataset.

    Returns
    -------
    MemorySource
        In-memory source.
    """
    return MemorySource(data_files())


@pytest.fixture
def ctx(pack: Pack, source: MemorySource) -> RenderContext:
    """Return a context for round R1 of dataset d1.

    Parameters
    ----------
    pack : Pack
        Engine pack.
    source : MemorySource
        Dataset.

    Returns
    -------
    RenderContext
        The context.
    """
    record = {"rounds": {"R1": "r1", "R2": "r2"}}
    return RenderContext(
        pack, source, record, {"dataset": "d1", "round": "R1", "wavelength": "405"}
    )


# --- rendering whole recipes ---------------------------------------------------------------


def test_passport_renders_one_panel_per_round(pack: Pack, source: MemorySource) -> None:
    """Each round gets a panel centred on the cell there; layer names stay unique."""
    view = render_recipe(pack, "passport", {"dataset": "d1", "cell_id": "1"}, source, "https://ng/")
    names = [layer["name"] for layer in view.state["layers"]]
    assert names == ["R1 Rn28s", "R1 GFP", "R1 Slc", "mask", "R2 Rn28s", "R2 Tac", "mask (2)"]
    r1 = view.state["layers"][1]
    assert r1["source"] == "zarr://s3://b/r1/ch_488.zarr"
    assert r1["shaderControls"]["normalized"]["range"] == [1.0, 63.0]
    assert view.state["layers"][2]["shaderControls"]["normalized"]["range"] == [5, 6]
    assert '"#00ff00"' in r1["shader"]
    assert view.state["layers"][0]["visible"] is False
    mask = view.state["layers"][3]
    assert mask["segments"] == ["1"]
    assert mask["source"]["transform"]["inputDimensions"]["d4"] == [0.5e-6, "m"]
    # R1 centroid: level-0 voxel (z2, y4, x6) -> (v + 0.5) * (2, 0.5, 0.5) µm, as x, y, z.
    assert view.state["position"] == [3.25, 2.25, 5.0, 0.5, 0.5]
    assert list(view.state["dimensions"]) == ["x", "y", "z", "c", "t"]
    rows = view.state["layout"]["children"]
    assert [row["children"][0]["position"]["value"][:3] for row in rows] == [
        [3.25, 2.25, 5.0],
        [6.25, 4.25, 9.0],
    ]
    assert view.url.startswith("https://ng/#!%7B")
    assert view.ran_with["params"]["rounds"] == []
    assert any("fallback range [0, 10]" in w for w in view.warnings)


def test_passport_filters_genes_and_warns_for_absent_cells(
    pack: Pack, source: MemorySource
) -> None:
    """A cell missing from a round leaves that panel uncentred; genes filter channels."""
    params = {"dataset": "d1", "cell_id": 2, "rounds": "R2,R1", "genes": ["GFP"]}
    view = render_recipe(pack, "passport", params, source)
    assert [layer["name"] for layer in view.state["layers"]] == ["mask", "R1 GFP", "mask (2)"]
    assert view.state["position"][:3] == [0.25, 0.25, 1.0]
    assert any("{'cell_id': 2} not found" in w for w in view.warnings)


def test_overview_renders_single_view(pack: Pack, source: MemorySource) -> None:
    """Sources, review and annotation layers, camera and chrome of a single-panel view."""
    view = render_recipe(pack, "overview", {"dataset": "d1"}, source)
    layers = {layer["name"]: layer for layer in view.state["layers"]}
    assert list(layers) == ["488", "cells", "probe", "vox", "quality review", "pts"]
    assert layers["488"]["shaderControls"]["normalized"]["range"] == [1, 2]
    assert layers["cells"]["visible"] is False
    assert layers["probe"]["source"] == "zarr://s3://b/r1/probe.zarr"
    assert layers["vox"]["source"]["transform"]["outputDimensions"]["z"] == [3e-6, "m"]
    review = layers["quality review"]
    assert review["tool"] == "annotateBoundingBox"
    assert [p["type"] for p in review["annotationProperties"]] == [
        "uint8",
        "uint8",
        "float32",
        "int32",
    ]
    pts = layers["pts"]
    assert [a["id"] for a in pts["annotations"]] == ["1", "2"]
    assert pts["annotations"][0]["props"] == [3.0]
    state = view.state
    assert state["position"] == [1.0, 2.0, 3.0, 0.5, 0.5]
    assert state["crossSectionScale"] == 0.125
    assert state["projectionScale"] == 400
    assert state["layout"] == "xy-3d"
    assert (state["showScaleBar"], state["showAxisLines"], state["showDefaultAnnotations"]) == (
        True,
        True,
        False,
    )
    assert "recipe 'overview' has status 'draft'" in view.warnings
    assert not any("is text" in w for w in view.warnings)


def test_render_errors(pack: Pack, source: MemorySource) -> None:
    """Unknown recipes and unreadable datasets raise EngineError naming the recipe."""
    with pytest.raises(EngineError, match="unknown recipe 'nope'"):
        render_recipe(pack, "nope", {}, source)
    with pytest.raises(EngineError, match="overview: no record 'zz'"):
        render_recipe(pack, "overview", {"dataset": "zz"}, source)


# --- parameters ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "value", "expected"),
    [
        ("bool", "Yes", True),
        ("bool", "0", False),
        ("bool", True, True),
        ("int", "3", 3),
        ("int", "9007199254740993", 9007199254740993),
        ("int", "4.0", 4),
        ("int", 7, 7),
        ("float", "2.5", 2.5),
        ("str", 5, "5"),
        ("list[int]", "1, 2,", [1, 2]),
        ("list[float]", [1, "2"], [1.0, 2.0]),
    ],
)
def test_params_are_coerced(kind: str, value: object, expected: object) -> None:
    """Command-line strings become typed values; lists may be comma-separated."""
    recipe = RecipeSpec.model_validate({
        "id": "r",
        "description": "d",
        "build": [{}],
        "params": {"p": {"type": kind}},
    })
    assert coerce_params(recipe, {"p": value}) == {"p": expected}


@pytest.mark.parametrize(
    ("kind", "value", "message"),
    [
        ("bool", "maybe", "expected true/false"),
        ("int", True, "expected int"),
        ("int", "2.5", "expected int"),
        ("float", None, "expected float"),
        ("list[str]", 5, "expected a list"),
    ],
)
def test_bad_params_are_rejected(kind: str, value: object, message: str) -> None:
    """Values that can't be read as the declared type are rejected."""
    recipe = RecipeSpec.model_validate({
        "id": "r",
        "description": "d",
        "build": [{}],
        "params": {"p": {"type": kind}},
    })
    with pytest.raises(EngineError, match=message):
        coerce_params(recipe, {"p": value})


def test_param_presence_and_choices() -> None:
    """Unknown, missing and out-of-choice parameters are rejected; defaults fill in."""
    params = {"a": {"type": "str"}, "b": {"type": "str", "default": "x", "choices": ["x", "y"]}}
    recipe = RecipeSpec.model_validate({
        "id": "r",
        "description": "d",
        "build": [{}],
        "params": params,
    })
    assert coerce_params(recipe, {"a": "1"}) == {"a": "1", "b": "x"}
    with pytest.raises(EngineError, match="unknown parameter"):
        coerce_params(recipe, {"a": "1", "c": 2})
    with pytest.raises(EngineError, match="missing required parameter 'a'"):
        coerce_params(recipe, {})
    with pytest.raises(EngineError, match="not one of"):
        coerce_params(recipe, {"a": "1", "b": "z"})


# --- context -------------------------------------------------------------------------------


def test_context_voxel_sizes(ctx: RenderContext) -> None:
    """Voxel size comes from a grid, an explicit size, OME metadata or the project."""
    assert ctx.asset_voxel_size("mask") == {"z": 2.0, "y": 0.5, "x": 0.5}
    assert ctx.asset_voxel_size("vox") == {"x": 2.0, "y": 2.0, "z": 3.0}
    assert ctx.asset_voxel_size("fused") == {"z": 2.0, "y": 0.5, "x": 0.5}
    with pytest.raises(EngineError, match="'probe': no voxel size"):
        ctx.asset_voxel_size("probe")
    coords = ctx.project.coordinates.model_copy(
        update={"voxel_size": {"x": 1.0, "y": 1.0, "z": 1.0}}
    )
    ctx.project = ctx.project.model_copy(update={"coordinates": coords})
    assert ctx.asset_voxel_size("probe") == {"x": 1.0, "y": 1.0, "z": 1.0}


def test_context_domains_and_labels(ctx: RenderContext) -> None:
    """Domains list a variable's values; missing labels are None."""
    assert ctx.domain("round") == ["R1", "R2"]
    assert ctx.domain("wavelength") == ["405", "488", "561"]
    assert ctx.with_vars(wavelength="999").label("gene") is None
    with pytest.raises(EngineError, match="no domain for variable 'gene'"):
        ctx.domain("gene")
    ctx.record = {"rounds": 5}
    with pytest.raises(EngineError, match="not a mapping or list"):
        ctx.domain("round")


def test_context_tables(ctx: RenderContext) -> None:
    """Tables are filtered, converted to µm, and unsupported ones are explained."""
    assert len(ctx.table_rows("cells", {"cell_id": [1, 2]})) == 3
    assert len(ctx.table_rows("cells", {"cell_id": []})) == 3
    assert ctx.table_rows("cells", {"cell_id": 2})[0]["tag"] == "b"
    row = {"z": "1", "y": "2", "x": "3"}
    assert ctx.table_point_um("cells_um", row, ["z", "y", "x"], ["z", "y", "x"]) == {
        "z": 1.0,
        "y": 2.0,
        "x": 3.0,
    }
    with pytest.raises(EngineError, match="has no column 'q'"):
        ctx.table_point_um("cells", row, ["q", "y", "x"], ["z", "y", "x"])
    with pytest.raises(EngineError, match="'later' is pending"):
        ctx.table_rows("later", {})


def test_duckdb_tables(ctx: RenderContext) -> None:
    """Parquet tables and computed columns are queried with DuckDB; values come back as text."""
    rows = ctx.table_rows("feats", {"big": "yes"})
    assert rows == [
        {"cell_id": "2", "score": "2.5", "tag": "", "big": "yes"},
        {"cell_id": "3", "score": "3.0", "tag": "b", "big": "yes"},
    ]
    assert ctx.table_values("feats", "cell_id", {"big": ["no"], "tag": []}) == ["1"]
    assert ctx.table_values("cells_sql", "cell_id", {"many": "yes"}) == ["1"]
    assert ctx.table_values("cells", "cell_id", {"tag": "a"}) == ["1"]
    assert ctx.table_values("cells", "cell_id", {"tag": "zz"}) == []
    with pytest.raises(EngineError, match="has no column 'q'"):
        ctx.table_values("cells", "q", {})
    with pytest.raises(EngineError, match="table 'broken': "):
        ctx.table_rows("broken", {"big": "yes"})  # same file and filters as 'feats' above
    with pytest.raises(EngineError, match="table 'gone': .*gone.parquet"):
        ctx.table_rows("gone", {})


def test_segments_from_tables(ctx: RenderContext) -> None:
    """A mask layer can select the ids a table query returns, coloured by key or directly."""
    b = Builder()
    step = {
        "block": "segmentation",
        "asset": "mask",
        "select": 9,
        "select_table": "feats",
        "select_column": "cell_id",
        "select_where": {"big": "yes"},
    }
    run_steps([{**step, "color": "#123456"}, {**step, "select_where": {"big": "nah"}}], ctx, b)
    assert b.layers[0]["segments"] == ["9", "2", "3"]
    assert b.layers[0]["segmentDefaultColor"] == "#123456"
    assert b.layers[1]["segments"] == ["9"] and "segmentDefaultColor" not in b.layers[1]
    assert ctx.warnings == ["mask: no rows of table 'feats' match {'big': 'nah'}"]
    ctx.pack.presets["eng.seg"] = ctx.pack.presets["eng.view"].model_copy(
        update={"id": "eng.seg", "kind": "segmentation", "settings": {"colors": {"x": "#00ff00"}}}
    )
    run_steps(
        [{"block": "segmentation", "asset": "mask", "preset": "eng.seg", "color_key": "x"}], ctx, b
    )
    assert b.layers[-1]["segmentDefaultColor"] == "#00ff00"


def test_precomputed_masks_and_labels(ctx: RenderContext) -> None:
    """A published precomputed copy replaces the zarr; published labels join the layer's sources."""
    b = Builder()
    step = {"block": "segmentation", "asset": "lowres", "properties": ["labels"]}
    run_steps([step], ctx, b)
    assert b.layers[0]["source"] == [
        {"url": "precomputed://s3://b/r1/pre", "subsources": {"properties": False}},
        "precomputed://s3://b/r1/labels",
    ]
    run_steps([{**step, "round": "R2"}], ctx, b)  # neither is published for r2
    assert b.layers[1]["source"]["url"] == "zarr://s3://b/r2/low.zarr"
    assert ctx.warnings == [
        "labels 'labels' aren't published for this dataset yet, so mask layers lack them "
        "(`ngw project properties eng labels --key ...`)"
    ]
    run_steps(
        [{**step, "asset": "vox", "properties": "labels"}], ctx, b
    )  # zarr volume: no subsources
    assert b.layers[2]["source"][1] == "precomputed://s3://b/r1/labels"
    assert b.layers[2]["source"][0]["url"] == "zarr://s3://b/r1/vox.zarr"


def test_build_segment_properties(ctx: RenderContext, pack: Pack, source: MemorySource) -> None:
    """Labels, tags and numbers come from the first row per id, ids sorted; bad ids are errors."""
    from neuroglancer_workbench.engine.properties import build_for, build_info

    info = build_info(ctx, "labels")
    assert info["@type"] == "neuroglancer_segment_properties"
    assert info["inline"]["ids"] == ["3", "7"]
    assert info["inline"]["properties"] == [
        {"id": "label", "type": "label", "values": ["", "big cell"]},
        {"id": "tags", "type": "tags", "tags": ["k_big_cell"], "values": [[], [0]]},
        {"id": "v", "type": "number", "data_type": "float32", "values": [0.0, 1.5]},
        {"id": "n", "type": "number", "data_type": "int32", "values": [4, 2]},
    ]
    for name, message in (
        ("labels_text", "'abc' is not a segment id"),
        ("labels_neg", "'-4' is not a segment id"),
        ("labels_empty", "no ids in column 'cell_id'"),
        ("pre", "has no 'build' spec"),
    ):
        with pytest.raises(EngineError, match=message):
            build_info(ctx, name)
    url, built = build_for(pack, "labels", "d1", source)
    assert url == "s3://b/r1/labels" and built == info
    with pytest.raises(EngineError, match="not a segment_properties asset"):
        build_for(pack, "pre", "d1", source)
    with pytest.raises(EngineError, match="labels:"):
        build_for(pack, "labels", "nope", source)


def test_context_templates(ctx: RenderContext) -> None:
    """Templates resolve variables, entities, record fields and assets."""
    c = ctx.with_vars(cell_id=1)
    assert c.render("{root}") == "s3://b/r1"
    assert c.render("{rounds[R2]}") == "r2"
    assert c.render("{entity.cell.cell_id}") == 1
    assert c.render("{entity.cell.centroid}") == [3.25, 2.25, 5.0]
    for bad in ("{nope}", "{entity.nope.x}", "{entity.cell.nope}"):
        with pytest.raises(TemplateError):
            c.render(bad)
    namespace = _Namespace(c, {"a": 1})
    assert (list(namespace), len(namespace)) == (["a"], 1)


def test_lookup_falls_back_to_attributes() -> None:
    """Template steps read attributes when indexing fails."""
    assert lookup("x.real", {"x": 3}, {}) == 3
    with pytest.raises(TemplateError, match="no 'nope' in int"):
        lookup("x.nope", {"x": 3}, {})
    with pytest.raises(TemplateError, match="'y' is not defined"):
        lookup("y", {}, {})


def test_render_applies_format_specs() -> None:
    """Format specs and conversions work as in str.format; a lone field keeps its type."""
    ns = {"w": "405", "z": 7.123456}
    assert render("ch_{w:>5}_{z:.1f}_{w!r}", ns, {}) == "ch_  405_7.1_'405'"
    assert render("{z:.0f}", ns, {}) == "7"
    assert render("{z}", ns, {}) == 7.123456
    with pytest.raises(TemplateError, match="can't format '405' with 'd'"):
        render("{w:d}", ns, {})


# --- block errors and edge cases -----------------------------------------------------------


def test_block_errors(ctx: RenderContext) -> None:
    """Layer transforms, nested panels and text properties are rejected clearly."""
    b = Builder()
    with pytest.raises(EngineError, match="layer transforms"):
        run_steps([{"block": "segmentation", "asset": "mask", "transform": "t"}], ctx, b)
    with pytest.raises(EngineError, match="can't be nested"):
        run_steps([{"block": "panel", "layers": []}], ctx, b, Panel())
    text_props = {
        "block": "annotations_from_table",
        "table": "cells",
        "name": "p",
        "centroid": ["z", "y", "x"],
    }
    with pytest.raises(EngineError, match="must be numeric"):
        run_steps([{**text_props, "properties": ["tag"]}], ctx, b)
    run_steps([{**text_props, "color": "#123456"}], ctx, b)
    assert b.layers[-1]["annotationColor"] == "#123456"


# --- conditions, derived tables and colouring ----------------------------------------------


def test_parse_condition() -> None:
    """Conditions read operators, lists and quotes; anything else is explained."""
    assert tables.parse_condition("Sst >= 5") == tables.Condition("Sst", ">=", ("5",))
    assert tables.parse_condition("class == 'good'") == tables.Condition("class", "=", ("good",))
    assert tables.parse_condition("class NOT  IN good, bad|ok") == tables.Condition(
        "class", "not in", ("good", "bad", "ok")
    )
    with pytest.raises(ValueError, match="can't read condition 'Sst'"):
        tables.parse_condition("Sst")


def test_table_conditions(ctx: RenderContext) -> None:
    """Conditions compare numbers numerically and text as text; columns match case-insensitively."""
    assert [r["n"] for r in ctx.table_rows("cells", {}, ["n >= 3"])] == ["3", "5"]
    assert [r["n"] for r in ctx.table_rows("cells", {}, ["tag in a|b", "n != 5"])] == ["3", "1"]
    assert ctx.table_rows("cells", {}, ["tag not in a"], fields=["CELL_ID"]) == [{"cell_id": "2"}]
    assert ctx.table_values("cells", "cell_id", {"tag": ["a", "b"]}, ["n > 0"]) == ["1", "2"]
    sample = ctx.table_rows("cells", {}, [], limit=2)
    assert len(sample) == 2 and sample == ctx.table_rows("cells", {}, [], limit=2)
    with pytest.raises(EngineError, match="no column 'q'; columns are: cell_id, z"):
        ctx.table_rows("cells", {}, ["q > 1"])
    with pytest.raises(EngineError, match="can't read condition"):
        ctx.table_rows("cells", {}, ["n"])
    with pytest.raises(EngineError, match="table 'cells': no column 'q'"):
        run_steps([{"block": "segmentation", "asset": "mask", "select_table": "cells",
                    "select_column": "cell_id", "color_by": "q"}], ctx, Builder())  # fmt: skip
    with pytest.raises(EngineError, match="table 'broken': .*nope"):
        ctx.table_columns("broken")


def test_derived_tables(ctx: RenderContext, tmp_path: Path) -> None:
    """A derived table is computed once from its inputs, cached as Parquet and queried."""
    ctx.source.cache_dir = tmp_path  # type: ignore[attr-defined]
    rows = ctx.table_rows("cells_max", {}, ["double >= 4"])
    assert [(r["cell_id"], r["n"], r["double"]) for r in rows] == [("1", "5", "10")]
    cached = list((tmp_path / "ngw-derived").glob("cells_max-*.parquet"))
    assert len(cached) == 1
    assert tables.materialize({}, "not sql", cached[0]) == cached[0]  # reused, not rerun
    with pytest.raises(EngineError, match="table 'bad_sql': .*nope"):
        ctx.table_rows("bad_sql", {})
    assert not list((tmp_path / "ngw-derived").glob("bad_sql-*"))


def test_when_skips_steps(ctx: RenderContext) -> None:
    """Steps whose ``when`` renders false-like are skipped."""
    b = Builder()
    steps = [
        {"block": "segmentation", "asset": "mask", "name": str(i), "when": when}
        for i, when in enumerate(["no", False, "", [], "0", "None", "yes", True])
    ]
    run_steps(steps, ctx, b)
    assert [layer["name"] for layer in b.layers] == ["6", "7"]


def test_masks_coloured_by_column(ctx: RenderContext) -> None:
    """Selected masks get per-cell colours from a numeric or category column, with a legend."""
    b = Builder()
    step = {
        "block": "segmentation",
        "asset": "mask",
        "select_table": "cells",
        "select_column": "cell_id",
        "where": "n >= 1",
    }
    run_steps([{**step, "color_by": "n", "name": "num"}], ctx, b)
    colors_by_id = b.layers[0]["segmentColors"]
    assert b.layers[0]["segments"] == ["1", "2"] and colors_by_id["1"] != colors_by_id["2"]
    assert ctx.notes[0] == "num: coloured by n, viridis from 1.04 to 2.96"
    run_steps([{**step, "color_by": "tag", "name": "cat"}], ctx, b)
    assert b.layers[1]["segmentColors"] == {"1": colors.CATEGORICAL[0], "2": colors.CATEGORICAL[1]}
    assert ctx.notes[1].startswith("cat: coloured by tag: a #")
    fixed = {**step, "color_by": "n", "colormap": "magma", "color_range": [0, 10], "name": "f"}
    run_steps([fixed], ctx, b)
    assert ctx.notes[2] == "f: coloured by n, magma from 0 to 10"
    with pytest.raises(EngineError, match="unknown colour map 'nope'"):
        run_steps([{**step, "color_by": "n", "colormap": "nope"}], ctx, b)
    run_steps([{**step, "where": ["n > 99"], "name": "none"}], ctx, b)
    assert ctx.warnings == ["none: no rows of table 'cells' match {'where': ['n > 99']}"]
    run_steps([{**step, "name": "many", "max_visible": 1}, {**step, "name": "ok"}], ctx, b)
    assert b.layers[-2]["visible"] is False and b.layers[-1]["visible"] is True
    assert ctx.warnings[-1].startswith("many: 2 masks selected (more than 1), so the layer")


def test_points_filtered_sampled_and_coloured(ctx: RenderContext) -> None:
    """Points honour conditions and limits; sampled points keep the full colour range."""
    b = Builder()
    step = {
        "block": "annotations_from_table",
        "table": "cells",
        "name": "p",
        "centroid": ["z", "y", "x"],
        "where": "n >= 1",
        "color_by": "n",
        "limit": 1,
    }
    run_steps([step], ctx, b)
    layer = b.layers[0]
    assert len(layer["annotations"]) == 1 and len(layer["annotations"][0]["props"]) == 1
    assert layer["annotationProperties"] == [{"id": "color", "type": "rgb"}]
    assert "prop_color()" in layer["shader"] and "8.0" not in layer["shader"]
    assert ctx.notes == [
        "p: showing a fixed sample of 1 points; raise the limit for more",
        "p: coloured by n, viridis from 1.08 to 4.92",
    ]
    run_steps([{**step, "where": "n > 99", "color_by": "", "limit": ""}], ctx, b)
    assert b.layers[1]["annotations"] == [] and "prop_color" not in b.layers[1]["shader"]
    assert ctx.warnings == ["p: no rows of table 'cells' match ['n > 99']"]
    # Cell 1 has two rows: the limit counts points (unique cells), not rows, so it isn't pushed
    # into the query, where a sample of rows could be one cell's duplicates.
    per_cell = {**step, "color_by": "", "unique_by": ["cell_id"], "name": "u"}
    limits: list[int | None] = []
    query = ctx.table_rows

    def spy(*a: Any, limit: int | None = None, **kw: Any) -> list[dict[str, str]]:  # noqa: ANN401
        """Record the pushed-down limit.

        Parameters
        ----------
        *a : Any
            Positional arguments.
        limit : int or None
            Row limit.
        **kw : Any
            Keyword arguments.

        Returns
        -------
        list[dict[str, str]]
            Rows.
        """
        limits.append(limit)
        return query(*a, limit=limit, **kw)

    ctx.table_rows = spy  # type: ignore[method-assign]
    run_steps([{**per_cell, "limit": 2}, {**per_cell, "limit": 1}], ctx, b)
    assert limits == [None, None]
    assert [len(layer["annotations"]) for layer in b.layers[2:]] == [2, 1]
    assert ctx.notes[-1] == "u: showing a fixed sample of 1 points; raise the limit for more"
    assert [len(layer["annotations"]) for layer in b.layers[2:]] == [2, 1]
    assert ctx.notes[-1] == "u: showing a fixed sample of 1 points; raise the limit for more"


def test_color_helpers() -> None:
    """Blanks and NaN are grey; flat ranges use the first stop; categories cycle colours."""
    assert colors.numeric_range(["", "x"]) is None
    assert not colors.is_numeric(["", ""]) and not colors.is_numeric(["1", "x"])
    assert colors.numeric_colors(["", "nan", "5"], "viridis", [5, 5]) == [
        colors.MISSING,
        colors.MISSING,
        colors.NUMERIC["viridis"][0].lower(),
    ]
    many = [str(i) for i in range(12)] + [""]
    mapping = colors.category_colors(many, {"3": "#ffffff"})
    assert mapping[""] == colors.MISSING and mapping["3"] == "#ffffff"
    assert mapping["0"] == colors.CATEGORICAL[0] and mapping["9"] == mapping["0"]  # 11th unnamed


def test_missing_filter_values_warn(ctx: RenderContext) -> None:
    """Each filter column's missing values are reported on their own, not blamed on others."""
    step = {
        "block": "annotations_from_table",
        "table": "cells",
        "name": "p",
        "centroid": ["z", "y", "x"],
        "filter": {"tag": "zz", "cell_id": [1, 2, 3], "n": []},
    }
    run_steps([step], ctx, Builder())
    assert [w for w in ctx.warnings if "not in table" in w] == [
        "p: tag ['zz'] not in table 'cells'",
        "p: cell_id [3] not in table 'cells'",
    ]


def test_contrast_without_fallback(ctx: RenderContext) -> None:
    """A percentile window that can't be computed fails when there's no fallback."""
    preset = ctx.pack.presets["eng.image"]
    preset.settings["contrast"] = {"method": "percentile", "from_level": 0}
    with pytest.raises(EngineError, match="auto-contrast failed"):
        run_steps(
            [{"block": "image_channels", "asset": "fused", "preset": "eng.image"}], ctx, Builder()
        )


def test_channels_without_label(ctx: RenderContext) -> None:
    """Channels whose label isn't defined are named '?'."""
    b = Builder()
    step = {
        "block": "image_channels",
        "asset": "fused",
        "wavelengths": ["488"],
        "channel_label": "x",
    }
    run_steps([{**step, "label": "{x} {wavelength}"}], ctx, b)
    assert b.layers[0]["name"] == "? 488"


# --- state assembly ------------------------------------------------------------------------


def test_panel_layouts() -> None:
    """Rows, columns and grids of panels; unlinked zoom sets a per-panel scale."""
    b = Builder(panels=[Panel(view={"zoom_um": 80}, link={"zoom": "unlinked"}), Panel()])
    assert panel_layout(b, 0)["children"][0]["crossSectionScale"] == {
        "link": "unlinked",
        "value": 0.1,
    }
    b.layout = {"type": "column"}
    assert panel_layout(b, 0)["type"] == "column"
    b.layout = {"type": "grid", "max_cols": 3}
    assert panel_layout(b, 0)["type"] == "row"
    assert "position" not in assemble(b, ["z", "y", "x"])
    b = Builder(view={"gpu_memory_limit_gb": 2, "system_memory_limit_gb": 4.5})
    state = assemble(b, ["z", "y", "x"])
    assert (state["gpuMemoryLimit"], state["systemMemoryLimit"]) == (2_000_000_000, 4_500_000_000)


def test_views_without_camera_open_on_annotations() -> None:
    """With no centre set, the view opens on the volume's centre, else the first annotation."""
    layers = [{"name": "img"}, {"name": "pts", "annotations": [{"point": [4.0, 5.0, 6.0]}]}]
    assert assemble(Builder(layers=layers), ["c", "z", "y", "x"])["position"] == [
        4.0,
        5.0,
        6.0,
        0.5,
    ]
    only_points = assemble(Builder(layers=layers[1:]), ["c", "z", "y", "x"])
    only_points["layers"][0]["type"] = "annotation"
    assert assemble(Builder(layers=only_points["layers"]), ["c", "z", "y", "x"])["position"] == [
        4.0,
        5.0,
        6.0,
    ]
    centred = Builder(layers=layers, default_center=[1.0, 2.0, 3.0])
    assert assemble(centred, ["z", "y", "x"])["position"] == [1.0, 2.0, 3.0]


def test_state_url_uses_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """The viewer comes from NGW_NEUROGLANCER_URL when not given."""
    monkeypatch.setenv("NGW_NEUROGLANCER_URL", "https://mine/")
    assert state_url({}).startswith("https://mine/#!")


# --- sources, zarr and discovery -----------------------------------------------------------


def test_local_path() -> None:
    """URLs map to scheme/host/path; other schemes have no layout."""
    assert str(local_path("s3://b/k/x.json")) == "s3/b/k/x.json"
    assert str(local_path("https://h.org/a")) == "https/h.org/a"
    assert str(local_path("co-asset://Asset_1/x.parquet")) == "co-asset/Asset_1/x.parquet"
    with pytest.raises(SourceError):
        local_path("ftp://x/y")


def test_asset_files(tmp_path: Path) -> None:
    """co-asset:// files: a cache copy, a folder named like the asset, or a confirmed copy."""
    cache, data = tmp_path / "cache", tmp_path / "data"
    by_id = cache / "data-assets" / "id-1"
    by_id.mkdir(parents=True)
    (by_id / "t.parquet").write_bytes(b"by id")
    src = HttpSource(cache, asset_roots=[cache / "data-assets", data])
    with pytest.raises(SourceError, match="can't confirm it is asset 'A'"):
        src.read_bytes("co-asset://A/t.parquet")
    (by_id / "data_description.json").write_text('{"name": "A"}', encoding="utf-8")
    assert src.read_bytes("co-asset://A/t.parquet") == b"by id"
    (data / "A").mkdir(parents=True)
    (data / "A" / "t.parquet").write_bytes(b"mounted")
    assert src.file("co-asset://A/t.parquet") == data / "A" / "t.parquet"
    (cache / "co-asset" / "A").mkdir(parents=True)
    (cache / "co-asset" / "A" / "t.parquet").write_bytes(b"cached")
    assert src.read_bytes("co-asset://A/t.parquet") == b"cached"
    with pytest.raises(SourceError, match="'C' is not available locally"):
        find_asset_file("co-asset://C/v.parquet", [tmp_path / "none"])
    assert HttpSource(None).asset_roots == [sources.CAPSULE_DATA]
    local = by_id / "t.parquet"
    assert src.file(str(local)) == local
    with pytest.raises(SourceError, match="can't read"):
        src.file(str(by_id / "missing.parquet"))


def test_local_files(tmp_path: Path) -> None:
    """Readers that need a path get the cache file, a fixture file or a temporary copy."""
    src = HttpSource(tmp_path, lambda _url: io.BytesIO(b"data"))
    assert src.file("s3://b/k.parquet") == tmp_path / "s3" / "b" / "k.parquet"
    temp = HttpSource(None, lambda _url: io.BytesIO(b"data")).file("https://h/k.csv")
    assert temp.suffix == ".csv" and temp.read_bytes() == b"data"
    assert DirSource(tmp_path).file("s3://b/k.parquet").read_bytes() == b"data"
    assert (
        local_file(MemorySource({"s3://b/x.parquet": b"m"}), "s3://b/x.parquet").read_bytes()
        == b"m"
    )


def test_default_cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Environment variables, then a workspace marker, then the home directory."""
    monkeypatch.setenv("NGW_CACHE_DIR", str(tmp_path / "a"))
    assert default_cache_dir() == tmp_path / "a"
    monkeypatch.delenv("NGW_CACHE_DIR")
    monkeypatch.setenv("BIRD_CACHE_ROOT", str(tmp_path / "b"))
    assert default_cache_dir() == tmp_path / "b"
    monkeypatch.delenv("BIRD_CACHE_ROOT")
    (tmp_path / "bird.code-workspace").touch()
    (tmp_path / "sub").mkdir()
    assert default_cache_dir(tmp_path / "sub") == tmp_path.resolve() / ".cache"
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    assert (
        default_cache_dir(Path(tmp_path.anchor))
        == tmp_path / "home" / ".cache" / "neuroglancer-workbench"
    )


def test_dir_source(tmp_path: Path) -> None:
    """Fixture directories are read with the cache layout."""
    (tmp_path / "s3" / "b").mkdir(parents=True)
    (tmp_path / "s3" / "b" / "x").write_bytes(b"hi")
    assert DirSource(tmp_path).read_bytes("s3://b/x") == b"hi"
    with pytest.raises(SourceError, match="fetch-fixture"):
        DirSource(tmp_path).read_bytes("s3://b/y")


def test_http_source_caches(tmp_path: Path) -> None:
    """Fetches map s3:// to HTTPS, are cached, and failures become SourceError."""
    calls: list[str] = []

    def opener(url: str) -> io.BytesIO:
        """Record the URL and return a response.

        Parameters
        ----------
        url : str
            Requested URL.

        Returns
        -------
        io.BytesIO
            Response body.

        Raises
        ------
        OSError
            For URLs containing ``fail``.
        """
        calls.append(url)
        if "fail" in url:
            raise OSError("boom")
        return io.BytesIO(b"{}")

    src = HttpSource(tmp_path, opener)
    assert src.read_bytes("s3://b/k.json") == b"{}"
    assert src.read_bytes("s3://b/k.json") == b"{}"
    assert calls == ["https://b.s3.amazonaws.com/k.json"]
    assert (tmp_path / "s3" / "b" / "k.json").read_bytes() == b"{}"
    assert HttpSource(None, opener).read_bytes("https://h/a") == b"{}"
    with pytest.raises(SourceError, match="boom"):
        src.read_bytes("https://h/fail")
    with pytest.raises(SourceError, match="unsupported scheme"):
        src.read_bytes("ftp://x/y")
    local = tmp_path / "local.txt"
    local.write_bytes(b"x")
    assert src.read_bytes(str(local)) == b"x"
    with pytest.raises(SourceError, match="can't read"):
        src.read_bytes(str(tmp_path / "missing.txt"))


def test_http_source_refreshes_mutable_urls(tmp_path: Path) -> None:
    """Non-S3 URLs are re-fetched (cache only when offline); refresh re-fetches S3 too."""
    responses = {"https://h/rec.json": b"v1", "https://b.s3.amazonaws.com/k": b"s3"}
    calls: list[str] = []

    def opener(url: str) -> io.BytesIO:
        """Serve ``responses``.

        Parameters
        ----------
        url : str
            Requested URL.

        Returns
        -------
        io.BytesIO
            Response body.

        Raises
        ------
        OSError
            When the URL is not served (offline).
        """
        calls.append(url)
        if url not in responses:
            raise OSError("offline")
        return io.BytesIO(responses[url])

    src = HttpSource(tmp_path, opener)
    assert src.read_bytes("https://h/rec.json") == b"v1"
    responses["https://h/rec.json"] = b"v2"
    assert src.read_bytes("https://h/rec.json") == b"v2"
    del responses["https://h/rec.json"]
    assert src.read_bytes("https://h/rec.json") == b"v2"
    assert len(calls) == 3
    src.read_bytes("s3://b/k")
    fresh = HttpSource(tmp_path, opener, refresh=True)
    assert fresh.read_bytes("s3://b/k") == b"s3"
    assert calls.count("https://b.s3.amazonaws.com/k") == 2
    with pytest.raises(SourceError, match="offline"):
        fresh.read_bytes("https://h/rec.json")


def test_http_source_survives_cache_write_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cache that can't be written still returns the data and leaves no partial files."""
    (tmp_path / "s3").write_text("a file where the cache wants a folder")
    assert HttpSource(tmp_path, lambda _: io.BytesIO(b"d")).read_bytes("s3://b/k") == b"d"

    def locked(*_: object) -> None:
        """Simulate a file held by another process.

        Raises
        ------
        PermissionError
            Always.
        """
        raise PermissionError("in use")

    cache = tmp_path / "cache"
    monkeypatch.setattr(sources.os, "replace", locked)
    assert HttpSource(cache, lambda _: io.BytesIO(b"d")).read_bytes("s3://b/k") == b"d"
    assert list((cache / "s3" / "b").iterdir()) == []


def test_read_json_rejects_invalid() -> None:
    """Invalid JSON is reported as a SourceError."""
    with pytest.raises(SourceError, match="not valid JSON"):
        read_json(MemorySource({"u": b"{"}), "u")


def test_zarr_metadata() -> None:
    """Voxel sizes convert units; bad levels, units and stores are reported."""
    files = {
        "nm/.zattrs": json.dumps(ome(unit="nanometer")).encode(),
        "ft/.zattrs": json.dumps(ome(unit="foot")).encode(),
        "bare/.zattrs": b"{}",
    }
    src = MemorySource(files)
    assert zarr.voxel_size_um(src, "nm", 1) == {"z": 0.002, "y": 0.001, "x": 0.001}
    with pytest.raises(SourceError, match="no pyramid level 5"):
        zarr.voxel_size_um(src, "nm", 5)
    with pytest.raises(SourceError, match="unsupported unit 'foot'"):
        zarr.voxel_size_um(src, "ft", 0)
    with pytest.raises(SourceError, match="no OME-Zarr multiscales"):
        zarr.coarsest_level(src, "bare")


def test_zarr_extent() -> None:
    """Bounds come from the level's shape, scale and translation, in µm."""
    shifted = ome(unit="nanometer")
    shifted["multiscales"][0]["datasets"][0]["coordinateTransformations"].append({
        "type": "translation",
        "translation": [0, 0, 100, 0, 0],
    })
    shape = json.dumps({"shape": [1, 1, 10, 8, 4]}).encode()
    files = {
        "um/.zattrs": json.dumps(ome()).encode(),
        "um/0/.zarray": shape,
        "nm/.zattrs": json.dumps(shifted).encode(),
        "nm/0/.zarray": shape,
        "ft/.zattrs": json.dumps(ome(unit="foot")).encode(),
        "ft/0/.zarray": shape,
    }
    src = MemorySource(files)
    assert zarr.extent_um(src, "um") == {"z": (0.0, 20.0), "y": (0.0, 4.0), "x": (0.0, 2.0)}
    assert zarr.extent_um(src, "nm")["z"] == pytest.approx((0.1, 0.12))
    with pytest.raises(SourceError, match="no pyramid level 3"):
        zarr.extent_um(src, "um", 3)
    with pytest.raises(SourceError, match="unsupported unit 'foot'"):
        zarr.extent_um(src, "ft")
    # Multiscale-level transforms apply on top; old (0.3) layouts are reported, not crashed on.
    outer = ome()
    outer["multiscales"][0]["coordinateTransformations"] = [
        {"type": "translation", "translation": [0, 0, 5, 0, 0]}
    ]
    old = {"multiscales": [{"axes": ["z", "y", "x"], "datasets": [{"path": "0"}]}]}
    files.update({
        "outer/.zattrs": json.dumps(outer).encode(),
        "outer/0/.zarray": shape,
        "old/.zattrs": json.dumps(old).encode(),
        "old/0/.zarray": shape,
    })
    assert zarr.extent_um(src, "outer")["z"] == (5.0, 25.0)
    with pytest.raises(SourceError, match="can't read the volume's bounds"):
        zarr.extent_um(src, "old")


def test_views_centre_on_the_volume(ctx: RenderContext) -> None:
    """A view with images and no camera is centred on the first image volume."""
    ctx.source.files["s3://b/r1/ch_405.zarr/0/.zarray"] = json.dumps({
        "shape": [1, 1, 10, 8, 4]
    }).encode()
    b = Builder()
    run_steps([{"block": "image_channels", "asset": "fused", "preset": "eng.image"}], ctx, b)
    assert b.default_center == [1.0, 2.0, 10.0]
    assert assemble(b, ["t", "c", "z", "y", "x"])["position"][:3] == [1.0, 2.0, 10.0]
    flat = ome()
    flat["multiscales"][0]["axes"][2]["type"] = "channel"  # no z: no centre, and no crash
    ctx.source.files["s3://b/r1/ch_405.zarr/.zattrs"] = json.dumps(flat).encode()
    fresh = RenderContext(ctx.pack, ctx.source, ctx.record, ctx.variables)
    b = Builder()
    run_steps([{"block": "image_channels", "asset": "fused", "preset": "eng.image"}], fresh, b)
    assert b.default_center is None


def test_zarr_chunks() -> None:
    """Chunks decode with filters and no compressor; empty samples have no window."""
    values = np.arange(64, dtype="<u2").reshape(1, 1, 4, 4, 4)
    files = {"s/.zattrs": json.dumps(ome(levels=1)).encode()}
    files.update(chunk_files("s/0", values, None, [{"id": "zlib", "level": 1}]))
    chunk = zarr.central_chunk(MemorySource(files), "s", 0)
    assert np.array_equal(chunk, values.ravel())
    with pytest.raises(SourceError, match="empty"):
        zarr.percentile_range(np.zeros(4), 1, 99)


def test_discovery_adapters() -> None:
    """The catalog adapter reads a record by key; static lists records inline."""
    spec = DiscoverySpec(
        adapter="ophys_mfish_catalog", key="mouse", options={"url": "c/{key}.json"}
    )
    assert discovery.discover(MemorySource({"c/7.json": b'{"rounds": {}}'}), spec, "7") == {
        "rounds": {}
    }
    default = DiscoverySpec(adapter="ophys_mfish_catalog", key="mouse")
    url = discovery.CATALOG_URL.format(key="7")
    assert discovery.discover(MemorySource({url: b"{}"}), default, "7") == {}


def test_entity_points(ctx: RenderContext) -> None:
    """Centroids stream from the table, keep the first row per entity, and convert units."""
    keys, points = ctx.entity_points("cell")
    assert keys == ["1", "2"]
    assert points[0].tolist() == [3.25, 2.25, 5.0]
    project = ctx.project
    tables = {
        **project.tables,
        "cells": project.tables["cells"].model_copy(update={"coordinates": None}),
    }
    ctx.project = project.model_copy(update={"tables": tables})
    assert ctx.entity_points("cell")[1][0].tolist() == [6.0, 4.0, 2.0]
    cell = project.entities["cell"]
    for update, message in [
        ({"centroid": None}, "has no centroid table"),
        ({"table": "later"}, "can't be streamed"),
        ({"table": "feats"}, "can't be streamed"),
        ({"centroid": ["q", "y", "x"]}, "'q' is not in list"),
    ]:
        entities = {"cell": cell.model_copy(update=update)}
        ctx.project = project.model_copy(update={"entities": entities, "tables": tables})
        with pytest.raises(EngineError, match=message):
            ctx.entity_points("cell")


def test_center_on_selection(ctx: RenderContext) -> None:
    """``center: selection`` centres on the median position of selected masks and points."""
    ctx.source.files["s3://b/r1/cells.csv"] += b"3,,,,4,c\n"  # type: ignore[attr-defined]
    b = Builder()
    masks = {
        "block": "segmentation",
        "asset": "mask",
        "select_table": "cells",
        "select_column": "cell_id",
        "where": "n >= 1",
        "centroid": ["z", "y", "x"],
    }
    run_steps([masks, {"block": "view", "center": "selection", "zoom_um": 50}], ctx, b)
    assert b.layers[0]["segments"] == ["1", "2", "3"]  # cell 3 has no position but is shown
    assert len(b.focus) == 3 and b.view["center"] == b.focus[1]
    points = {
        "block": "annotations_from_table",
        "table": "cells",
        "name": "p",
        "centroid": ["z", "y", "x"],
    }
    run_steps([points], ctx, b)
    assert len(b.layers[1]["annotations"]) == 3
    assert ctx.notes == ["p: 1 row(s) have no position (z, y, x) and aren't shown"]
    empty = Builder()
    run_steps([{"block": "view", "center": "selection", "preset": "eng.view"}], ctx, empty)
    assert "center" not in empty.view
    panels = Builder(focus=[[1.0, 2.0, 3.0]])
    selected = {**points, "name": "q", "filter": {"cell_id": 2}}
    run_steps(
        [{"block": "panel", "layers": [selected], "view": {"center": "selection"}}], ctx, panels
    )
    assert panels.panels[0].view["center"] == panels.focus[1]  # its own cell, not the earlier one
