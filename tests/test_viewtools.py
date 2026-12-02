"""Tests for direct view edits, atlas/DocDB lookups and the workbench methods built on them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import numpy as np
import pytest
from mcp import Client

from neuroglancer_workbench.atlas import query, store
from neuroglancer_workbench.atlas.query import AtlasError, AtlasIndex
from neuroglancer_workbench.engine import docdb
from neuroglancer_workbench.engine.sources import SourceError
from neuroglancer_workbench.server import build_server
from neuroglancer_workbench.viewtools import ViewError, find_layer, um_per_unit, um_to_position
from neuroglancer_workbench.workbench import Workbench, WorkbenchError
from tests.test_atlas import MemorySource, nifti_file, ome_store
from tests.test_workbench import PROJECTS, FakeViewer

NG = "https://ng/"
UM = [1e-6, "m"]


def state(position: bool = True) -> dict[str, Any]:
    """Return a small state: two image channels, a segmentation, µm dimensions.

    Parameters
    ----------
    position : bool
        Include a camera position.

    Returns
    -------
    dict
        Neuroglancer state.
    """
    out = {
        "dimensions": {"x": [5e-7, "m"], "y": [5e-7, "m"], "z": [2e-6, "m"], "t": [0.001, "s"]},
        "layers": [
            {"type": "image", "name": "CH_405", "source": "zarr://s3://b/A/ch405.zarr"},
            {"type": "image", "name": "CH_488 Sst", "source": "zarr://s3://b/A/ch488.zarr",
             "shader": "void main() { emitGrayscale(toNormalized(getDataValue())); }"},
            {"type": "segmentation", "name": "mask", "source": "precomputed://s3://b/A/mask",
             "segments": ["1", "!2"]},
        ],
    }  # fmt: skip
    if position:
        out["position"] = [10.0, 20.0, 3.0, 0.5]
    return out


def make_files() -> dict[str, bytes]:
    """Return S3 files: dataset A's view (no camera) and its 488 store.

    Returns
    -------
    dict
        URL -> bytes.
    """
    out = {"s3://b/A/fused_ng.json": json.dumps(state(position=False)).encode()}
    ome_store(out, "s3://b/A/ch488.zarr", np.ones((1, 1, 4, 8, 8), dtype="<u2"), (1, 1, 4, 8, 8))
    return out


def make_atlas(tmp_path: Path) -> Path:
    """Write a four-dataset atlas table.

    Parameters
    ----------
    tmp_path : Path
        Folder.

    Returns
    -------
    Path
        Atlas folder.
    """
    views = [{"kind": "fused", "path": "fused_ng.json"}, {"kind": "tiles", "path": "t.json"},
             {"kind": "spots", "path": "s", "url": "https://ng/#!inline"}]  # fmt: skip
    rows = [
        {"name": "HCR_1_2025-01-01_00-00-00_processed_2025-02-01_00-00-00", "family": "hcr",
         "subject_id": "1", "genotype": "Slc32a1-IRES-Cre/wt", "labelled_class": "inhibitory",
         "genes": ["Sst", "Vip"], "n_cells": 10, "n_spots": 5, "spots_by_gene": '{"Sst": 5}',
         "acquired": "2025-01-01", "latest": True, "views": views, "location": "s3://b/A",
         "ng_url": f"{NG}#!s3://b/A/fused_ng.json", "x_all": 0.1, "y_all": 0.1},
        {"name": "HCR_1_2025-01-01_00-00-00_processed_2024-12-01_00-00-00", "family": "hcr",
         "subject_id": "1", "labelled_class": "inhibitory", "latest": False, "views": [],
         "location": "s3://b/A0", "ng_url": f"{NG}#!x", "x_all": 0.1, "y_all": 0.2},
        {"name": "SmartSPIM_2_2024-05-01_00-00-00_stitched_2024-06-01_00-00-00",
         "family": "smartspim", "subject_id": "2", "project_name": "Toolbox", "genes": None,
         "n_cells": 99, "acquired": "2024-05-01", "latest": True, "views": [],
         "location": "s3://b/S", "ng_url": f"{NG}#!y", "x_all": 0.5, "y_all": 0.5},
        {"name": "SmartSPIM_3_2024-05-01_00-00-00_stitched_2024-06-01_00-00-00",
         "family": "smartspim", "subject_id": "3", "latest": True, "views": [],
         "location": "s3://b/T", "ng_url": f"{NG}#!z", "x_all": None, "y_all": None},
    ]  # fmt: skip
    store.write_rows(tmp_path / store.ATLAS, rows, json_columns=("views",))
    return tmp_path


def make_wb(files: dict[str, bytes], atlas: Path, monkeypatch: pytest.MonkeyPatch) -> Workbench:
    """Return a workbench over the fake S3 and atlas, with a fake live viewer.

    Parameters
    ----------
    files : dict
        Fake S3.
    atlas : Path
        Atlas folder.
    monkeypatch : pytest.MonkeyPatch
        Clears the link store setting.

    Returns
    -------
    Workbench
        Session.
    """
    monkeypatch.delenv("NGW_LINK_STORE", raising=False)
    return Workbench(PROJECTS, MemorySource(files), viewer_factory=FakeViewer, atlas_dir=atlas)


@pytest.fixture
def files() -> dict[str, bytes]:
    """Return the fake S3 files.

    Returns
    -------
    dict
        URL -> bytes.
    """
    return make_files()


@pytest.fixture
def atlas(tmp_path: Path) -> Path:
    """Write the atlas table.

    Parameters
    ----------
    tmp_path : Path
        Folder.

    Returns
    -------
    Path
        Atlas folder.
    """
    return make_atlas(tmp_path)


@pytest.fixture
def wb(files: dict[str, bytes], atlas: Path, monkeypatch: pytest.MonkeyPatch) -> Workbench:
    """Return the session.

    Parameters
    ----------
    files : dict
        Fake S3.
    atlas : Path
        Atlas folder.
    monkeypatch : pytest.MonkeyPatch
        Environment.

    Returns
    -------
    Workbench
        Session.
    """
    return make_wb(files, atlas, monkeypatch)


def open_inline(wb: Workbench, st: dict[str, Any], show: bool = True) -> None:
    """Open an inline state.

    Parameters
    ----------
    wb : Workbench
        Session.
    st : dict
        State.
    show : bool
        Show it live.
    """
    from urllib.parse import quote  # noqa: PLC0415

    wb.open_link(f"{NG}#!{quote(json.dumps(st))}", show=show)


# --- helpers ------------------------------------------------------------------------------


def test_find_layer_and_coordinates() -> None:
    """Layers by exact, case-insensitive or partial name; µm <-> global coordinates."""
    st = {"layers": {"A one": {"type": "image"}, "a two": {"type": "image"}}}
    assert find_layer(st, "A one")["name"] == "A one" and isinstance(st["layers"], list)
    assert find_layer(st, "A TWO")["name"] == "a two"
    with pytest.raises(ViewError, match="several"):
        find_layer(st, "a")
    with pytest.raises(ViewError, match="no layer"):
        find_layer({"layers": "junk"}, "x")
    st = state()
    assert um_to_position(st, [1, 2, 4]) == [2.0, 4.0, 2.0, 0.5]
    assert um_to_position(
        {"dimensions": {"x": [1, ""], "y": [1, ""], "z": [1, ""]}}, [1, 2, 3]
    ) == [1, 2, 3]
    with pytest.raises(ViewError, match=r"\[x, y, z\]"):
        um_to_position(st, [1, 2])
    with pytest.raises(ViewError, match="no x, y, z"):
        um_to_position({"dimensions": {"x": UM}}, [1, 2, 3])
    assert um_per_unit({}) == 1.0 and um_per_unit(st) == 0.5


# --- view tools ---------------------------------------------------------------------------


def test_view_tools_need_a_view(wb: Workbench) -> None:
    """Every edit explains that something must be opened first."""
    with pytest.raises(ViewError, match="no view yet"):
        wb.set_view(layout="xy")


def test_set_view_and_describe(wb: Workbench) -> None:
    """Centre, zoom and layout; layer JSON with annotations summarised and long JSON trimmed."""
    open_inline(wb, state())
    out = wb.set_view([4, 6, 8], 100, "4panel")
    assert out == {"position_um": [4.0, 6.0, 8.0], "field_of_view_um": 100, "layout": "4panel"}
    live = wb._viewer.state
    assert live["position"] == [8.0, 12.0, 4.0, 0.5] and live["crossSectionScale"] == 0.25
    assert wb.set_view(layout="3d") == {"layout": "3d"}
    with pytest.raises(ViewError, match="layout"):
        wb.set_view(layout="wide")
    with pytest.raises(ViewError, match="positive"):
        wb.set_view(field_of_view_um=0)
    wb.add_annotations(points=[[1, 2, 3]])
    described = wb.describe_layer("annotations")
    assert "<1 annotations>" in described["layer"] and not described["trimmed"]
    wb.set_layer("488", shader="//" + "x" * 5000)
    assert wb.describe_layer("488")["trimmed"]


def test_set_layer(wb: Workbench) -> None:
    """Visibility, opacity, contrast (LUT), colour, shader and blend, with validation."""
    open_inline(wb, state(), show=False)  # edits the held view, not the live one
    out = wb.set_layer("488", visible=False, opacity=0.5, contrast=[10, 100], blend="default")
    assert out["contrast"] == [10.0, 100.0] and out["visible"] is False and out["opacity"] == 0.5
    layer = find_layer(wb.current_state(), "488")
    assert "invlerp normalized" in layer["shader"]  # a grayscale shader gains a LUT control
    assert layer["shaderControls"]["normalized"]["window"] == [-80.0, 190.0]
    assert wb.set_layer("488", color="#ff00ff")["color"] == "#ff00ff"
    layer = find_layer(wb.current_state(), "488")
    assert "vec3 color" in layer["shader"] and layer["shaderControls"]["normalized"]["range"]
    wb.set_layer("405", color="#00ff00")  # no shader yet: one with colour and LUT is made
    wb.set_layer("405", contrast=[1, 2])  # keeps the existing controls
    assert find_layer(wb.current_state(), "405")["shaderControls"]["color"] == "#00ff00"
    assert wb.set_layer("mask", opacity=0.3)["name"] == "mask"
    assert find_layer(wb.current_state(), "mask")["selectedAlpha"] == 0.3
    wb.add_annotations(points=[[1, 2, 3]], layer="pts")
    assert wb.set_layer("pts", color="#123456")["color"] == "#123456"
    for kwargs, message in [
        ({"opacity": 2}, "opacity"),
        ({"contrast": [5, 1]}, "low < high"),
        ({"blend": "max"}, "blend"),
        ({"color": "red"}, "rrggbb"),
    ]:
        with pytest.raises(ViewError, match=message):
            wb.set_layer("488", **kwargs)
    with pytest.raises(ViewError, match="image layers"):
        wb.set_layer("pts", contrast=[1, 2])
    with pytest.raises(ViewError, match="not segmentation"):
        wb.set_layer("mask", color="#ffffff")


def test_annotations_segments_layers(wb: Workbench) -> None:
    """Annotation shapes, segment selection, adding and removing layers."""
    open_inline(wb, state())
    out = wb.add_annotations(
        points=[[1, 2, 3]],
        boxes=[[[0, 0, 0], [1, 1, 1]]],
        lines=[[[0, 0, 0], [2, 2, 2]]],
        ellipsoids=[{"center": [1, 1, 1], "radii": [2, 2, 2]}],
        color="#ff0000",
        description="check",
    )
    assert out["added"] == 4 and out["annotations"] == 4 and out["color"] == "#ff0000"
    notes = find_layer(wb.current_state(), "annotations")["annotations"]
    assert [a["type"] for a in notes] == ["point", "axis_aligned_bounding_box", "line", "ellipsoid"]
    assert all(a["description"] == "check" for a in notes)
    assert wb.add_annotations(points=[[0, 0, 0]], color="#00ff00")["annotations"] == 5
    for kwargs, message in [
        ({}, "give points"),
        ({"points": [[1, 2]]}, r"\[x, y, z\]"),
        ({"points": [["a", 1, 2]]}, r"\[x, y, z\]"),
        ({"boxes": [[[1, 2, 3]]]}, "two corners"),
        ({"ellipsoids": [{"center": [1, 2, 3]}]}, "radii"),
        ({"points": [[1, 2, 3]], "color": "blue"}, "rrggbb"),
        ({"points": [[1, 2, 3]], "layer": "mask"}, "segmentation layer"),
    ]:
        with pytest.raises(ViewError, match=message):
            wb.add_annotations(**kwargs)
    assert wb.select_segments("mask", [3, 4])["segments"] == 2
    assert wb.select_segments("mask", [4, 5], "add")["segments"] == 3
    assert find_layer(wb.current_state(), "mask")["segments"] == ["3", "4", "5"]
    assert wb.select_segments("mask", [3], "remove")["segments"] == 2
    with pytest.raises(ViewError, match="mode"):
        wb.select_segments("mask", [1], "toggle")
    with pytest.raises(ViewError, match="not a segmentation"):
        wb.select_segments("488", [1])
    added = [
        wb.add_layer("s3://b/x.zarr", color="#00ffff", contrast=[0, 10]),
        wb.add_layer("s3://b/brain.nii.gz", name="mri"),
        wb.add_layer("s3://b/seg", kind="segmentation"),
        wb.add_layer("zarr://s3://b/y.zarr", name="y"),
    ]
    assert [a["name"] for a in added] == ["x.zarr", "mri", "seg", "y"]
    sources = {x["name"]: x["source"] for x in wb.current_state()["layers"]}
    assert sources["mri"] == "nifti://s3://b/brain.nii.gz"
    assert sources["seg"] == "precomputed://s3://b/seg" and sources["y"] == "zarr://s3://b/y.zarr"
    with pytest.raises(ViewError, match="already exists"):
        wb.add_layer("s3://b/x.zarr")
    with pytest.raises(ViewError, match="kind"):
        wb.add_layer("s3://b/z.zarr", kind="mesh")
    assert wb.remove_layer("mri")["removed"] == "mri"
    assert "mri" not in [x["name"] for x in wb.current_state()["layers"]]


def test_edit_state(wb: Workbench) -> None:
    """Set, delete and append by path (layer names allowed); bad ops change nothing."""
    open_inline(wb, state())
    ops = [
        {"op": "set", "path": "showAxisLines", "value": False},
        {"op": "set", "path": "layers/CH_405/opacity", "value": 0.2},
        {"op": "delete", "path": "layers/0/source"},
        {"op": "append", "path": "layers/mask/segments", "value": "9"},
        {"op": "append", "path": "extra", "value": 1},
        {"op": "append", "path": "layers", "value": {"type": "annotation", "name": "n"}},
    ]
    assert wb.edit_state(ops) == {"applied": 6}
    st = wb.current_state()
    assert st["showAxisLines"] is False and st["layers"][0]["opacity"] == 0.2
    assert "source" not in st["layers"][0] and st["layers"][2]["segments"][-1] == "9"
    assert st["extra"] == [1] and st["layers"][-1]["name"] == "n"
    for ops, message in [
        ([], "at least one"),
        ([{"op": "move", "path": "a"}], "bad op"),
        ([{"op": "set", "path": ""}], "bad op"),
        ([{"op": "set", "path": "nothing/here", "value": 1}], "no 'nothing'"),
        ([{"op": "delete", "path": "missing"}], "doesn't exist"),
        ([{"op": "append", "path": "showAxisLines"}], "not a list"),
        ([{"op": "append", "path": "layers/0"}], "not a list"),
        ([{"op": "set", "path": "layers/nope/x", "value": 1}], "no item 'nope'"),
        ([{"op": "set", "path": "showAxisLines/x", "value": 1}], "can't step"),
        ([{"op": "set", "path": "layers/0/opacity", "value": 1},
          {"op": "delete", "path": "layers/9"}], "doesn't exist"),
    ]:  # fmt: skip
        with pytest.raises(ViewError, match=message):
            wb.edit_state(ops)
    assert wb.current_state()["layers"][0]["opacity"] == 0.2  # nothing half-applied


# --- atlas and DocDB ----------------------------------------------------------------------


def test_atlas_search(atlas: Path) -> None:
    """Word search, filters, sorting, and briefs; the table reloads when it changes."""
    index = AtlasIndex(atlas)
    assert index.search()["total"] == 3  # the older processing is hidden
    assert index.search(latest_only=False)["total"] == 4
    found = index.search("sst inhibitory", family="hcr", labelled="inhibitory")
    assert found["total"] == 1
    brief = found["datasets"][0]
    assert brief["spots_by_gene"] == {"Sst": 5} and brief["views"] == ["fused", "spots", "tiles"]
    assert "project" not in brief  # empty fields are left out
    assert [d["subject_id"] for d in index.search(sort_by="cells")["datasets"]] == ["2", "1", "3"]
    assert index.search(sort_by="spots")["datasets"][0]["subject_id"] == "1"
    assert index.search(sort_by="acquired")["datasets"][0]["subject_id"] == "1"
    assert index.search(sort_by="name", limit=0)["datasets"][0]["subject_id"] == "1"
    with pytest.raises(AtlasError, match="sort_by"):
        index.search(sort_by="size")
    store.write_rows(atlas / store.ATLAS, [{"name": "only", "latest": True}])
    assert index.search()["total"] == 1
    with pytest.raises(AtlasError, match="build it"):
        AtlasIndex(atlas / "none").rows()


def test_atlas_lookup(atlas: Path) -> None:
    """By name or a unique part (newest processing first), view links, and neighbours."""
    index = AtlasIndex(atlas)
    assert (
        index.get("SmartSPIM_2_2024-05-01_00-00-00_stitched_2024-06-01_00-00-00")["subject_id"]
        == "2"
    )
    assert index.get("HCR_1")["latest"] is True
    with pytest.raises(AtlasError, match="no dataset"):
        index.get("nothing")
    with pytest.raises(AtlasError, match="matches 2"):
        index.get("SmartSPIM")
    assert index.view_url("HCR_1")[1] == f"{NG}#!s3://b/A/fused_ng.json"
    assert index.view_url("HCR_1", "tiles")[1] == f"{NG}#!s3://b/A/t.json"
    assert index.view_url("HCR_1", "spots")[1] == "https://ng/#!inline"
    with pytest.raises(AtlasError, match="no 'atlas' view"):
        index.view_url("HCR_1", "atlas")
    near = index.similar("HCR_1", k=5)
    assert [n["subject_id"] for n in near["neighbours"]] == ["2"]  # unplaced and older skipped
    with pytest.raises(AtlasError, match="isn't placed"):
        index.similar("SmartSPIM_3")


def test_find_assets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Filters build one indexed query; counts cover all matches; a subject falls back."""
    calls: list = []
    records = [
        {"name": "HCR_1_2025-01-01_00-00-00", "modalities": ["SPIM"], "data_level": "raw"},
        {"name": "odd", "modalities": None, "data_level": None, "location": ""},
    ]

    def post(url: str, body: bytes) -> bytes:
        """Answer from ``records``, empty for indexed subject queries of mouse 9.

        Parameters
        ----------
        url : str
            Endpoint.
        body : bytes
            Pipeline.

        Returns
        -------
        bytes
            Records.
        """
        stages = json.loads(body)
        calls.append(stages[0]["$match"])
        if stages[0]["$match"].get("subject.subject_id") == "9":
            return b"[]"
        return json.dumps(records).encode()

    out = query.find_assets(subject_id="1", project_name="P(1)", name_contains="HCR",
                            modality="SPIM", data_level="raw", limit=1, post=post)  # fmt: skip
    assert out["total"] == 2 and not out["capped"] and len(out["assets"]) == 1
    assert out["by_modality"] == {"SPIM": 1, "unknown": 1}
    assert out["by_level"] == {"raw": 1, "unknown": 1}
    assert out["assets"][0]["acquired"] == "2025-01-01_00-00-00"
    assert calls[0]["data_description.project_name"]["$regex"] == r"P\(1\)"
    assert query.find_assets(subject_id="9", post=post)["total"] == 2
    assert calls[-1] == {"data_description.subject_id": "9"}
    assert "acquired" not in query.find_assets(name_contains="odd", post=post)["assets"][1]
    with pytest.raises(AtlasError, match="at least one"):
        query.find_assets(post=post)


def test_workbench_datasets(wb: Workbench, monkeypatch: pytest.MonkeyPatch) -> None:
    """Search, neighbours, opening (centred on the volume) and DocDB through the session."""
    assert wb.find_datasets("sst", sort_by="cells")["total"] == 1
    assert wb.similar_datasets("HCR_1")["neighbours"]
    assert wb.view_label() is None
    out = wb.open_dataset("HCR_1")
    assert out["dataset"]["subject_id"] == "1" and out["url"].endswith("fused_ng.json")
    assert wb.view_label() == "HCR_1_2025-01-01_00-00-00_processed_2025-02-01_00-00-00"
    # The saved view had no camera: it is centred on the 488 store (4 x 8 x 8 voxels).
    assert wb.get_view()["position_um"] == [2.0, 2.0, 4.0]
    assert wb.current_state()["crossSectionScale"] == 8 / 800  # 4 µm = 8 units of 0.5 µm
    monkeypatch.setattr(docdb, "_post", lambda url, body: b"[]")
    assert wb.find_assets(subject_id="1")["total"] == 0

    def down(url: str, body: bytes) -> bytes:
        """Fail like the network.

        Parameters
        ----------
        url : str
            Endpoint.
        body : bytes
            Pipeline.

        Raises
        ------
        OSError
            Always.
        """
        raise OSError("offline")

    monkeypatch.setattr(docdb, "_post", down)
    with pytest.raises(WorkbenchError, match="offline"):
        wb.find_assets(subject_id="1")


def test_place_camera(wb: Workbench) -> None:
    """Only views without a position and with x, y, z get a camera; failures leave it unset."""
    kept = state()
    wb._place_camera(kept)
    assert kept["position"] == [10.0, 20.0, 3.0, 0.5]
    flat = {"dimensions": {"x": UM}, "layers": []}
    wb._place_camera(flat)
    assert "position" not in flat
    odd = state(position=False)
    odd["layers"] = ["junk", {"type": "image", "source": "precomputed://s3://b/p"},
                     {"type": "image", "source": "zarr://s3://b/missing.zarr"}]  # fmt: skip
    wb._place_camera(odd)
    assert "position" not in odd
    zoomed = state(position=False)
    zoomed["layers"] = [zoomed["layers"][1]]
    zoomed["crossSectionScale"] = 7
    wb._place_camera(zoomed)
    assert zoomed["position"] and zoomed["crossSectionScale"] == 7
    brain = state(position=False)
    brain["layers"] = [{"type": "image", "source": "nifti://s3://b/brain.nii.gz"}]
    wb.source.files["s3://b/brain.nii.gz"] = nifti_file(np.ones((2, 3, 4), dtype=np.uint16))
    wb._place_camera(brain)
    assert brain["position"][:3] == [1800.0, 3850.0, 1525.0]  # x, y in 0.5 µm units, z in 2 µm
    assert brain["crossSectionScale"] == 0.5
    junk = state(position=False)
    junk["layers"] = [{"type": "image", "source": "nifti://s3://b/junk.nii"}]
    wb.source.files["s3://b/junk.nii"] = b"junk"
    wb._place_camera(junk)
    assert "position" not in junk
    with pytest.raises(SourceError):
        wb.source.read_bytes("s3://b/missing.zarr/.zattrs")


def test_new_mcp_tools(wb: Workbench, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each new tool works over MCP; unexpected errors reach the agent with their message."""
    monkeypatch.setattr(docdb, "_post", lambda url, body: b"[]")

    async def session() -> None:
        """Call every new tool once through an in-process client."""
        async with Client(build_server(wb)) as client:
            calls = [
                ("find_datasets", {"query": "sst"}),
                ("similar_datasets", {"name": "HCR_1"}),
                ("open_dataset", {"name": "HCR_1"}),
                ("find_assets", {"subject_id": "1"}),
                ("set_view", {"field_of_view_um": 50}),
                ("set_layer", {"layer": "488", "visible": False}),
                ("describe_layer", {"layer": "488"}),
                ("add_annotations", {"points": [[1, 2, 3]]}),
                ("select_segments", {"layer": "mask", "ids": [1]}),
                ("add_layer", {"url": "s3://b/q.zarr"}),
                ("remove_layer", {"layer": "q.zarr"}),
                ("edit_state", {"ops": [{"op": "set", "path": "showScaleBar", "value": False}]}),
            ]
            for name, args in calls:
                result = await client.call_tool(name, args)
                assert not result.is_error, (name, result.content[0].text)
            opened = json.loads(
                (await client.call_tool("open_dataset", {"name": "HCR_1"})).content[0].text
            )
            assert "url" not in opened  # long and not needed by the agent
            bad = await client.call_tool("set_layer", {"layer": "nope"})
            assert bad.is_error and "no layer" in bad.content[0].text
            monkeypatch.setattr(wb, "find_datasets", lambda *a: 1 / 0)
            broken = await client.call_tool("find_datasets", {})
            assert "internal error: ZeroDivisionError" in broken.content[0].text

    anyio.run(session)
