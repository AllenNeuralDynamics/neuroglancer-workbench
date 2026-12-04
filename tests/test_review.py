"""Tests for region review: regions and labels, the review session, and the workbench tools."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from neuroglancer_workbench.engine import DirSource
from neuroglancer_workbench.packs import PackValidationError, load_pack
from neuroglancer_workbench.packs.models import ReviewSchemaSpec
from neuroglancer_workbench.review import (
    Region,
    Review,
    ReviewError,
    cells_in,
    check_labels,
    default_review_dir,
    default_reviewer,
    new_box,
    read_regions,
    write_csv,
    write_labels,
)
from neuroglancer_workbench.review.tools import STATUS_KEY
from neuroglancer_workbench.workbench import Workbench
from tests.conftest import write_files
from tests.test_engine import MemorySource, data_files, eng_pack_files
from tests.test_workbench import CELL_4_R2, FIXTURES, PROJECTS, FakeViewer

SCHEMA = ReviewSchemaSpec.model_validate({
    "id": "quality",
    "description": "Quality.",
    "geometry": ["box", "ellipsoid", "point"],
    "fields": {
        "ok": {"type": "enum", "values": ["Yes", "No"]},
        "flag": {"type": "bool"},
        "score": {"type": "float"},
        "count": {"type": "int"},
        "gene": {"type": "str"},
        "note": {"type": "str"},
    },
})
PROPS = [
    {"id": "ok", "type": "uint8", "enum_values": [0, 1, 2], "enum_labels": ["unset", "Yes", "No"]},
    {
        "id": "flag",
        "type": "uint8",
        "enum_values": [0, 1, 2],
        "enum_labels": ["unset", "no", "yes"],
    },
    {"id": "score", "type": "float32"},
    {"id": "count", "type": "int32"},
]
R2 = {"mouse": "800792", "round": "R2"}


@pytest.fixture
def wb(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Workbench:
    """Return a workbench over the shipped packs, reading hcr_ctl fixtures.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Clears the link store setting.
    tmp_path : Path
        Holds saved reviews.

    Returns
    -------
    Workbench
        The session.
    """
    monkeypatch.delenv("NGW_LINK_STORE", raising=False)
    return Workbench(
        PROJECTS, DirSource(FIXTURES), viewer_factory=FakeViewer, review_dir=tmp_path / "reviews"
    )


def layer(*annotations: dict[str, Any]) -> dict[str, Any]:
    """Make a review layer.

    Parameters
    ----------
    *annotations : dict
        Annotations.

    Returns
    -------
    dict
        Layer JSON.
    """
    return {
        "name": "rev",
        "type": "annotation",
        "annotationProperties": PROPS,
        "annotations": list(annotations),
    }


# --- regions and labels --------------------------------------------------------------------


def test_regions_geometry() -> None:
    """Every supported shape becomes a region with bounds; others are skipped."""
    shapes = [
        {"type": "axis_aligned_bounding_box", "id": "b", "pointA": [4, 0, 0], "pointB": [0, 2, 2]},
        {"type": "ellipsoid", "id": "e", "center": [0, 0, 0], "radii": [2, -1, 1]},
        {"type": "ellipsoid", "id": "flat", "center": [0, 0, 0], "radii": [2, 0, 1]},
        {"type": "point", "id": "p", "point": [1, 1, 1]},
        {"type": "line", "id": "l", "pointA": [0, 0, 0], "pointB": [1, 1, 1]},
        {"type": "polyline", "id": "x", "points": []},
    ]
    regions = read_regions(layer(*shapes), SCHEMA)
    assert [r.id for r in regions] == ["b", "e", "flat", "p", "l"]
    box, ellipsoid, flat, point, line = regions
    assert (box.lo.tolist(), box.hi.tolist(), box.center.tolist()) == (
        [0, 0, 0],
        [4, 2, 2],
        [2, 1, 1],
    )
    assert ellipsoid.radii.tolist() == [2, 1, 1]
    pts = np.array([[1, 1, 1], [1.9, 0, 0], [0, 0.99, 0], [3, 3, 3]], dtype=float)
    assert box.contains(pts).tolist() == [True, True, True, False]
    assert ellipsoid.contains(pts).tolist() == [False, True, True, False]
    for region in (flat, point, line):
        assert not region.contains(pts).any()


def test_labels_round_trip() -> None:
    """Labels are written as properties and description lines, and read back."""
    annotation = new_box([0, 0, 0], [1, 1, 1])
    assert annotation["props"] == [] and len(annotation["id"]) == 32
    lay = layer(annotation)
    assert read_regions(lay, SCHEMA)[0].labels == dict.fromkeys(SCHEMA.fields)
    labels = check_labels(
        {"ok": "no", "flag": "YES", "score": "1.5", "count": 3, "gene": " Vip ", "note": "dim"},
        SCHEMA,
    )
    write_labels(annotation, lay, SCHEMA, labels)
    assert annotation["props"] == [2, 2, 1.5, 3]
    assert annotation["description"] == "score: 1.5\ncount: 3\ngene: Vip\nnote: dim"
    assert read_regions(lay, SCHEMA)[0].labels == {
        "ok": "No",
        "flag": True,
        "score": 1.5,
        "count": 3,
        "gene": "Vip",
        "note": "dim",
    }
    write_labels(
        annotation, lay, SCHEMA, {"flag": False, "gene": None, "note": None, "score": None}
    )
    assert annotation["props"] == [2, 1, 0, 3] and annotation["description"] == "count: 3"
    labels = read_regions(lay, SCHEMA)[0].labels
    assert (labels["score"], labels["count"]) == (None, 3)  # cleared numbers stay unset
    write_labels(annotation, lay, SCHEMA, {"ok": None, "count": None})
    assert annotation["props"][0] == 0 and "description" not in annotation
    # A note that looks like another field survives, and so does that field.
    write_labels(annotation, lay, SCHEMA, {"gene": "Hpse", "note": "gene: unclear,\nmaybe Sst"})
    labels = read_regions(lay, SCHEMA)[0].labels
    assert (labels["gene"], labels["note"]) == ("Hpse", "gene: unclear, maybe Sst")


def test_text_fields_from_hand_written_descriptions() -> None:
    """Typed ``field: value`` lines set text fields; other lines join the note."""
    annotation = {
        "type": "point",
        "id": "p",
        "point": [0, 0, 0],
        "props": [9, 0, 0, 0],
        "description": "gene: Sst\nlooks smeared\n\nunknown: x\ncount: many",
    }
    labels = read_regions(layer(annotation), SCHEMA)[0].labels
    assert (labels["gene"], labels["note"], labels["ok"], labels["count"]) == (
        "Sst",
        "looks smeared unknown: x",
        None,
        None,
    )
    no_note = ReviewSchemaSpec.model_validate({
        **SCHEMA.model_dump(),
        "hotkeys": None,
        "fields": {"gene": {"type": "str"}},
    })
    assert read_regions(layer(annotation), no_note)[0].labels == {"gene": "Sst"}


@pytest.mark.parametrize(
    ("labels", "message"),
    [
        ({"nope": 1}, "unknown field 'nope'"),
        ({"ok": "maybe"}, "'maybe' is not a value of 'ok'"),
        ({"flag": "perhaps"}, "needs true or false"),
        ({"count": "x"}, "needs a number"),
    ],
)
def test_bad_labels(labels: dict[str, Any], message: str) -> None:
    """Labels are checked against the schema."""
    with pytest.raises(ReviewError, match=message):
        check_labels(labels, SCHEMA)


# --- the review session --------------------------------------------------------------------


def make_review(tmp_path: Path, schema: ReviewSchemaSpec = SCHEMA) -> Review:
    """Make a review with one grid.

    Parameters
    ----------
    tmp_path : Path
        Reviews directory.
    schema : ReviewSchemaSpec
        Schema.

    Returns
    -------
    Review
        The review.
    """
    params = {"mouse": "800792", "round": "R2", "genes": ["Vip"]}
    review = Review(
        "proj",
        "rec",
        params,
        schema,
        "rev",
        "Ann Lee",
        tmp_path,
        identity={"mouse": "800792", "round": "R2"},
    )
    review.grids = {"img_l0": {"x": 0.5, "y": 0.5, "z": 2.0}}
    return review


def test_review_identity_and_persistence(tmp_path: Path) -> None:
    """Reviews are identified by what is reviewed, save only changes, and resume by label."""
    review = make_review(tmp_path)
    assert review.id == "mouse-800792_round-r2_quality_ann-lee"
    assert review.path("regions.csv") == tmp_path / "proj" / f"{review.id}.regions.csv"
    assert review.restore(layer()) == 0
    box = new_box([0, 0, 0], [1, 1, 1])
    lay = layer(box)
    write_labels(box, lay, SCHEMA, {"ok": "No", "count": 4})
    state = {"layers": [lay]}
    assert review.save(state) is True
    assert review.save(state) is False
    saved = json.loads(review.path("review.json").read_text(encoding="utf-8"))
    assert saved["review"]["identity"] == {"mouse": "800792", "round": "R2"}
    assert saved["labels"][box["id"]]["ok"] == "No" and len(saved["first_seen"]) == 1

    # The schema gains a value and a field: saved labels keep their meaning.
    changed = ReviewSchemaSpec.model_validate({
        **SCHEMA.model_dump(),
        "fields": {
            "new": {"type": "enum", "values": ["a"]},
            **{
                k: ({"type": "enum", "values": ["Maybe", "Yes", "No"]} if k == "ok" else v)
                for k, v in SCHEMA.model_dump()["fields"].items()
                if k != "flag"
            },
        },
    })
    props = [
        {"id": "new", "type": "uint8", "enum_values": [0, 1], "enum_labels": ["unset", "a"]},
        {
            "id": "ok",
            "type": "uint8",
            "enum_values": [0, 1, 2, 3],
            "enum_labels": ["unset", "Maybe", "Yes", "No"],
        },
        {"id": "score", "type": "float32"},
        {"id": "count", "type": "int32"},
    ]
    again = make_review(tmp_path, changed)
    fresh = {"name": "rev", "annotationProperties": props, "annotations": []}
    assert again.restore(fresh) == 1
    assert again.first_seen == saved["first_seen"]
    restored = read_regions(fresh, changed)[0].labels
    assert (restored["ok"], restored["count"], restored["new"]) == ("No", 4, None)
    assert fresh["annotations"][0]["props"] == [0, 3, 0, 4]
    with pytest.raises(ReviewError, match="no 'rev' layer"):
        review.regions({"layers": []})


def test_review_reports(tmp_path: Path) -> None:
    """Summaries count labels; status lines list hotkeys; rows give µm and voxel bounds."""
    review = make_review(tmp_path)
    box = new_box([1.0, 2.0, 3.0], [2.2, 3.0, 9.0])
    lay = layer(box, {"type": "point", "id": "p", "point": [0, 0, 0], "props": [1, 0, 0, 0]})
    write_labels(box, lay, SCHEMA, {"ok": "No", "flag": True})
    state = {"layers": [lay]}
    summary = review.summary(state)
    assert summary["regions"] == 2 and summary["unlabelled"] == 0
    assert summary["labels"]["ok"] == {"no": 1, "yes": 1}
    assert summary["labels"]["flag"] == {"true": 1, "unset": 1}
    assert summary["by_type"] == {"box": 1, "point": 1}
    assert summary["latest"][0]["labels"] == {"ok": "No", "flag": True}
    assert review.status(state).startswith("quality: 2 regions, 0 without ok · Alt+1 Yes, Alt+2 No")
    row = review.rows(state)[0]
    assert (row["x_min_um"], row["z_max_um"], row["y_center_um"]) == (1.0, 9.0, 2.5)
    assert (row["img_l0_x_start"], row["img_l0_x_stop"]) == (2, 5)
    assert (row["img_l0_z_start"], row["img_l0_z_stop"]) == (1, 5)
    assert row["reviewer"] == "Ann Lee" and row["first_seen"] is None
    no_enum = ReviewSchemaSpec.model_validate({
        **SCHEMA.model_dump(),
        "hotkeys": None,
        "fields": {"note": {"type": "str"}},
    })
    plain = make_review(tmp_path, no_enum)
    assert plain.hotkey_values() == [] and plain.summary(state)["unlabelled"] is None
    assert plain.status(state) == "quality: 2 regions"


def test_csv_and_cells(tmp_path: Path) -> None:
    """CSV writing, and finding cells inside regions."""
    path = write_csv(tmp_path / "out" / "a.csv", [{"a": 1, "b": 2}])
    assert path.read_text(encoding="utf-8").splitlines() == ["a,b", "1,2"]
    assert write_csv(tmp_path / "b.csv", []).read_text(encoding="utf-8").strip() == ""
    box = Region("r", "box", np.zeros(3), np.ones(3))
    points = np.array([[0.5, 0.5, 0.5], [2, 2, 2]])
    assert cells_in([box], ["c1", "c2"], points) == {"r": ["c1"]}
    assert cells_in([box], [], np.zeros((0, 3))) == {"r": []}


def test_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Review directory and reviewer come from the environment when set."""
    monkeypatch.setenv("NGW_REVIEW_DIR", str(tmp_path))
    monkeypatch.setenv("NGW_REVIEWER", "rev1")
    assert (default_review_dir(), default_reviewer()) == (tmp_path, "rev1")
    monkeypatch.delenv("NGW_REVIEW_DIR")
    monkeypatch.delenv("NGW_REVIEWER")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr("getpass.getuser", lambda: "login")
    assert default_review_dir() == tmp_path / "home" / ".neuroglancer-workbench" / "reviews"
    assert default_reviewer() == "login"


def test_schema_checks(tmp_path: Path, pack_files: dict[str, Any]) -> None:
    """Hotkeys must name an enum field; export grids must be image assets."""
    with pytest.raises(ValueError, match="not an enum field"):
        ReviewSchemaSpec.model_validate({**SCHEMA.model_dump(), "hotkeys": "note"})
    pack_files["reviews/quality.yaml"]["grids"] = [{"asset": "meta"}]
    with pytest.raises(PackValidationError, match=r"grids\[0\]: 'meta' is not an image"):
        load_pack(write_files(tmp_path / "demo", pack_files))


# --- workbench tools -----------------------------------------------------------------------


def test_review_flow_hcr(wb: Workbench) -> None:
    """Start, mark, label, summarize, export and join cells on the HCR fixtures."""
    with pytest.raises(ReviewError, match="no review is active"):
        wb.review_summary()
    out = wb.start_review("hcr_ctl", R2, reviewer="tester")
    assert (out["resumed_regions"], out["layer"]) == (0, "R2 review")
    assert out["hotkeys"] == {"Alt+1": "good", "Alt+2": "marginal", "Alt+3": "bad"}
    assert out["fields"]["gene"] == "str"
    assert wb._viewer.state["selectedLayer"] == {"layer": "R2 review", "visible": True}
    assert "region_quality: 0 regions" in wb._viewer.status[STATUS_KEY]
    with pytest.raises(ReviewError, match="no position"):
        wb._viewer.state.pop("position")  # e.g. a pasted link without a camera
        wb.mark_region({"alignment": "bad"})
    marked = wb.mark_region({"alignment": "bad", "gene": "Tac"}, size_um=20, center_um=CELL_4_R2)
    assert marked["summary"]["labels"]["alignment"] == {"bad": 1}
    wb.mark_region({"expression": "weak"}, center_um=[0, 0, 0])
    with pytest.raises(ReviewError, match="give at least one label"):
        wb.label_regions({})
    with pytest.raises(ReviewError, match="no regions"):
        wb.label_regions({"confidence": "low"}, ids=["nope"])
    with pytest.raises(ReviewError, match="no region is selected"):
        wb.label_regions({"confidence": "low"})
    assert wb.label_regions({"confidence": "high"}, last=2)["labelled"] == [
        marked["region"],
        wb.review_summary()["latest"][-1]["id"],
    ]
    wb._viewer.state["selection"] = {"layers": {"R2 review": {"annotationId": marked["region"]}}}
    assert wb.label_regions({"note": "smeared"})["labelled"] == [marked["region"]]
    assert wb.label_regions({"confidence": "low"}, ids=[marked["region"]])["labelled"] == [
        marked["region"]
    ]

    exported = wb.export_review()
    rows = list(csv.DictReader(Path(exported["csv"]).open(encoding="utf-8")))
    assert exported["regions"] == 2 and rows[0]["gene"] == "Tac" and rows[0]["note"] == "smeared"
    assert rows[0]["fused_channel_l2_x_start"] and rows[0]["reviewer"] == "tester"
    assert json.loads(Path(exported["metadata"]).read_text(encoding="utf-8"))[
        "view_link"
    ].startswith("https://")

    found = wb.cells_in_regions({"alignment": ["BAD"]})
    assert found["entity"] == "cell" and found["cells_total"] == 1
    assert found["regions"][0]["sample"] == ["4"]
    assert (
        Path(found["csv"])
        .read_text(encoding="utf-8")
        .splitlines()[1]
        .startswith(f"{marked['region']},4,")
    )
    assert wb.cells_in_regions({"alignment": "good"})["regions"] == []

    resumed = wb.start_review("hcr_ctl", R2, reviewer="tester")
    assert resumed["resumed_regions"] == 2
    assert wb._viewer.state["position"][:3] == [0.0, 0.0, 0.0]


def test_hotkeys_and_autosave(wb: Workbench) -> None:
    """Alt+number labels the hovered or selected region; browser edits are saved."""
    wb.start_review("hcr_ctl", R2, reviewer="tester")
    viewer = wb._viewer
    region = wb.mark_region(center_um=[1, 2, 3])["region"]
    assert set(viewer.keys) == {f"alt+digit{d}" for d in range(10)}
    viewer.keys["alt+digit3"]({"selectedValues": {"R2 review": {"annotationId": region}}})
    assert wb.review_summary()["latest"][0]["labels"] == {"alignment": "bad"}
    selection = {"viewerState": {"selection": {"layers": {"R2 review": {"annotationId": region}}}}}
    viewer.keys["alt+digit0"](selection)
    assert wb.review_summary()["unlabelled"] == 1
    viewer.keys["alt+digit9"]({})
    assert "Alt+9 isn't bound" in viewer.status[STATUS_KEY]
    viewer.keys["alt+digit1"]({})
    assert "hover over a region" in viewer.status[STATUS_KEY]
    viewer.keys["alt+digit1"]({"selectedValues": {"R2 review": {"annotationId": "gone"}}})
    assert "no regions ['gone']" in viewer.status[STATUS_KEY]

    viewer.state["layers"][-1]["annotations"].append(new_box([5, 5, 5], [6, 6, 6]))
    viewer.callbacks[0](viewer.state)  # a box drawn in the browser
    review_file = wb._review.path("review.json")
    assert len(json.loads(review_file.read_text(encoding="utf-8"))["annotations"]) == 2
    viewer.callbacks[0]({"layers": []})  # another view replaced the review
    assert viewer.status[STATUS_KEY] is None

    wb.start_review("hcr_ctl", R2, reviewer="tester")  # hooks are installed once per viewer
    assert len(viewer.callbacks) == 1
    wb._review = None
    viewer.keys["alt+digit1"]({})
    viewer.callbacks[0](viewer.state)


@pytest.fixture
def eng_wb(tmp_path: Path) -> tuple[Workbench, dict[str, Any]]:
    """Return a workbench over the engine test pack, and that pack's files for editing.

    Parameters
    ----------
    tmp_path : Path
        Pack and review directories.

    Returns
    -------
    tuple[Workbench, dict]
        Session and pack files.
    """
    files = eng_pack_files()
    files["reviews/quality.yaml"]["grids"] = [{"asset": "fused", "level": 9}]
    files["reviews/quality.yaml"]["geometry"] = ["point"]
    write_files(tmp_path / "packs" / "eng", files)
    wb = Workbench(
        tmp_path / "packs",
        MemorySource(data_files()),
        viewer_factory=FakeViewer,
        review_dir=tmp_path / "reviews",
    )
    return wb, files


def test_review_edge_cases(eng_wb: tuple[Workbench, dict[str, Any]], tmp_path: Path) -> None:
    """Unreadable grids warn; point-only schemas can't mark boxes; hidden reviews still edit."""
    wb, files = eng_wb
    out = wb.start_review("eng", {"dataset": "d1"}, show=False)
    assert any("no voxel bounds for fused_l9" in w for w in out["warnings"])
    assert "viewer_url" not in out
    with pytest.raises(ReviewError, match="doesn't allow boxes"):
        wb.mark_region()
    state = wb.current_state()
    state["layers"][-2]["annotations"].append({
        "type": "point",
        "id": "p",
        "point": [3.25, 2.25, 5.0],
    })
    wb._view.state = state
    assert wb.label_regions({"ok": "yes", "count": 2}, ids=["p"])["labelled"] == ["p"]
    assert wb.export_review(str(tmp_path / "x.csv"))["regions"] == 1
    assert wb.cells_in_regions()["regions"][0]["cells"] == 0  # points hold no cells
    with pytest.raises(ReviewError, match="has no review layer"):
        wb.start_review("eng", {"dataset": "d1", "cell_id": 1}, recipe="passport")

    files["recipes/overview.yaml"]["build"] = [{"block": "view"}]
    write_files(
        tmp_path / "packs" / "bare",
        {**files, "project.yaml": {**files["project.yaml"], "id": "bare"}},
    )
    with pytest.raises(ReviewError, match="has no recipe with a review layer"):
        wb.start_review("bare", {"dataset": "d1"})


def test_cells_in_regions_errors(eng_wb: tuple[Workbench, dict[str, Any]], tmp_path: Path) -> None:
    """No entity with centroids, or an unreadable table, is explained."""
    wb, files = eng_wb
    wb.start_review("eng", {"dataset": "d1"})
    export = wb.export_review()
    assert export["regions"] == 0 and export["columns"][:2] == ["id", "type"]
    wb._review.variables["dataset"] = "bad"  # a record whose rounds can't be indexed
    with pytest.raises(ReviewError, match="can't read cell centroids"):
        wb.cells_in_regions()
    files["project.yaml"]["entities"] = {"thing": {"key": ["thing_id"]}}
    for recipe in ("passport",):
        files.pop(f"recipes/{recipe}.yaml")
    write_files(
        tmp_path / "packs" / "flat",
        {**files, "project.yaml": {**files["project.yaml"], "id": "flat"}},
    )
    wb.start_review("flat", {"dataset": "d1"})
    with pytest.raises(ReviewError, match="no entity with centroids"):
        wb.cells_in_regions()


def test_run_recipe_starts_reviews(wb: Workbench) -> None:
    """Running a recipe with a review layer starts the review, hotkeys and all."""
    out = wb.run_recipe("hcr_ctl", "review_round", R2)
    assert wb._review is not None and out["review"] == wb._review.id and "Alt+3" in out["hotkeys"]


def test_review_ends_when_the_view_changes(wb: Workbench) -> None:
    """Another render, a link or undo ends the review, so its file is never overwritten."""
    wb.start_review("hcr_ctl", R2, reviewer="t")
    wb.mark_region({"alignment": "bad"}, center_um=[1, 2, 3])
    saved = wb._review.path("review.json")
    viewer = wb._viewer
    # A view with an empty layer of the same name (e.g. a pasted link) ends the review.
    empty = {"layers": [{"type": "annotation", "name": "R2 review", "annotations": []}]}
    wb.open_link("https://ng/#!" + json.dumps(empty))
    assert wb._review is None
    viewer.callbacks[0](viewer.state)
    viewer.keys["alt+digit3"]({"selectedValues": {"R2 review": {"annotationId": "x"}}})
    assert len(json.loads(saved.read_text(encoding="utf-8"))["annotations"]) == 1
    assert viewer.status[STATUS_KEY] is None
    with pytest.raises(ReviewError, match="no review is active"):
        wb.review_summary()
    # Display choices aren't part of the review's identity, so it resumes.
    assert (
        wb.start_review("hcr_ctl", {**R2, "genes": ["Tac"]}, reviewer="t")["resumed_regions"] == 1
    )
    with pytest.raises(ReviewError, match="no entity 'nope'"):
        wb.cells_in_regions(entity="nope")
    wb.open_link("https://ng/#!" + json.dumps({"layers": []}))
    assert wb._review is None
    wb.start_review("hcr_ctl", R2, reviewer="t")
    wb.run_recipe("hcr_ctl", "cell", {"mouse": "800792", "cell_id": 4, "round": "R2"})
    wb.start_review("hcr_ctl", R2, reviewer="t")
    assert wb.undo()["undone"] is True and wb._review is None
