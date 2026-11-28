"""Tests for pack loading and cross-file validation (contract tier 1)."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from neuroglancer_workbench.packs import PackValidationError, discover_packs, load_pack, loader
from neuroglancer_workbench.packs.models import ProjectSpec

REPO_PROJECTS = Path(__file__).parents[1] / "projects"


def _set(files: dict[str, Any], dotted: str, value: Any) -> None:  # noqa: ANN401
    """Set a nested value; the first part names the file, the rest index into it.

    Parameters
    ----------
    files : dict[str, Any]
        Pack files to mutate.
    dotted : str
        ``"<file>|key.key.0.key"``.
    value : Any
        New value.
    """
    file, _, path = dotted.partition("|")
    node = files[file]
    parts = path.split(".")
    for part in parts[:-1]:
        node = node[int(part)] if isinstance(node, list) else node[part]
    last = parts[-1]
    if isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value


P = "project.yaml"
R = "recipes/view.yaml"

# (mutation, expected fragment of one reported issue)
CASES: list[tuple[Callable[[dict[str, Any]], None], str]] = [
    (lambda f: f.update({P: "a: ["}), "invalid YAML"),
    (lambda f: f.update({P: "- a\n"}), "expected a mapping"),
    (lambda f: f.pop(P), "file not found"),
    (lambda f: _set(f, f"{P}|asets", {}), "asets"),
    (lambda f: _set(f, f"{R}|id", "other"), "must match the file name"),
    (lambda f: _set(f, f"{R}|status", "bogus"), "recipes/view.yaml: status"),
    (lambda f: _set(f, "presets/demo.image.yaml|extends", "nope"), "unknown preset 'nope'"),
    (
        lambda f: f.update({
            "presets/a.yaml": {"id": "a", "kind": "image", "extends": "b"},
            "presets/b.yaml": {"id": "b", "kind": "image", "extends": "a"},
        }),
        "loops",
    ),
    (lambda f: _set(f, "presets/demo.image.yaml|extends", "base.segmentation"), "different kind"),
    (lambda f: f.update({"presets/base.x.yaml": {"id": "base.x", "kind": "image"}}), "reserved"),
    (lambda f: _set(f, f"{P}|assets.img.path", "{nope}/x"), "unknown template field(s) ['nope']"),
    (
        lambda f: _set(f, f"{P}|assets.root", "s3://b/{rounds[zz]}"),
        "unknown index variable(s) ['zz']",
    ),
    (lambda f: _set(f, f"{P}|assets.img.path", "{root"), "before end of string"),
    (lambda f: _set(f, f"{P}|assets.img.path", "{0}/x"), "positional or empty field"),
    (lambda f: _set(f, f"{P}|assets.img.path", "{img}/x"), "refers back to itself"),
    (lambda f: _set(f, f"{P}|assets.seg.voxel_size", {"q": 1.0}), "assets.seg.voxel_size"),
    (lambda f: _set(f, f"{P}|labels.gene.asset", "img"), "is not a json asset"),
    (lambda f: _set(f, f"{P}|coordinates.voxel_size", {"q": 1.0}), "coordinates.voxel_size"),
    (lambda f: _set(f, f"{P}|tables.cells.path", "{nope}"), "tables.cells.path"),
    (lambda f: _set(f, f"{P}|entities.thing.table", "nope"), "unknown table 'nope'"),
    (lambda f: _set(f, f"{P}|entities.cell.label_asset", "img"), "is not a segmentation asset"),
    (lambda f: _set(f, f"{P}|entities.group.members_of", "nope"), "unknown entity 'nope'"),
    (lambda f: _set(f, f"{P}|entities.cell.centroid", ["x", "y", "w"]), "columns ['w']"),
    (lambda f: _set(f, f"{R}|requires", ["tables.nope"]), "unknown input 'tables.nope'"),
    (lambda f: _set(f, f"{R}|requires", ["assets.img"]), "unknown input 'assets.img'"),
    (lambda f: _set(f, f"{R}|requires", ["entities.group"]), "which is pending"),
    (lambda f: _set(f, f"{R}|params.preset.choices", ["x"]), "default is not one of the choices"),
    (lambda f: f[R]["build"].append({"block": "nope"}), "unknown or missing block"),
    (lambda f: _set(f, f"{R}|build.1.do", ["x"]), "unknown or missing block"),
    (lambda f: f[R]["build"].append({"block": "layout"}), "missing argument(s) ['type']"),
    (lambda f: _set(f, f"{R}|build.4.extra", 1), "unknown argument(s) ['extra']"),
    (
        lambda f: _set(f, f"{R}|build.1.do.0.layers.0.select_table", "cells"),
        "'select_table' needs ['select_column']",
    ),
    (
        lambda f: _set(f, f"{P}|tables.cells.computed", {"two words": "1"}),
        "computed column names must be identifiers",
    ),
    (
        lambda f: f[R]["build"].append({"block": "for_each", "var": "r", "in": "x", "do": "x"}),
        "expected a list of steps",
    ),
    (lambda f: _set(f, f"{R}|build.0.asset", "nope"), "unknown asset 'nope'"),
    (
        lambda f: f[R]["params"].update({"preset": {"type": "str", "default": "nope"}}),
        "unknown preset 'nope'",
    ),
    (lambda f: _set(f, f"{R}|build.2.schema", "nope"), "unknown review 'nope'"),
    (lambda f: _set(f, f"{R}|build.0.round", "{nope}"), "unknown template field(s) ['nope']"),
    (
        lambda f: _set(f, f"{R}|build.1.do.0.view.center", "{entity.cell.centroids[zz]}"),
        "unknown index variable(s) ['zz']",
    ),
    # Review findings: preset kinds, param choices, pending inputs used without `requires`,
    # entity references and loop variable names.
    (lambda f: _set(f, f"{R}|build.3.preset", "base.view"), "this block needs 'annotation'"),
    (
        lambda f: _set(f, f"{R}|params.preset.choices", ["demo.image", "nope"]),
        "unknown preset 'nope'",
    ),
    (
        lambda f: f[R]["build"].append({
            "block": "annotations_from_table",
            "table": "groups",
            "name": "g",
        }),
        "uses pending tables.groups",
    ),
    (
        lambda f: _set(f, f"{R}|build.1.do.0.layers.0.select", "{entity.nope.id}"),
        "unknown entity 'nope'",
    ),
    (
        lambda f: _set(f, f"{R}|build.1.do.0.view.center", "{entity.group.centroid}"),
        "uses pending entities.group",
    ),
    (lambda f: _set(f, f"{R}|build.1.var", 5), "must be a plain name"),
    (lambda f: _set(f, f"{R}|build.1.var", "entity"), "must be a plain name"),
    # Grids, table coordinates, variable defaults and affine-only layer transforms.
    (lambda f: _set(f, f"{P}|assets.seg2.grid.asset", "nope"), "'nope' is not another image"),
    (lambda f: _set(f, f"{P}|assets.seg2.grid.asset", "seg2"), "'seg2' is not another image"),
    (lambda f: _set(f, f"{P}|assets.seg2.grid.asset", "meta"), "'meta' is not another image"),
    # Preferred (precomputed) copies, segment-properties assets and their builds.
    (
        lambda f: _set(f, f"{P}|assets.seg2.prefer", "seg"),
        "'seg' is not another segmentation asset",
    ),
    (lambda f: _set(f, f"{P}|assets.seg2.prefer", "nope"), "'nope' is not another segmentation"),
    (
        lambda f: _set(f, f"{P}|assets.props", {"path": "p", "kind": "segment_properties"}),
        "segment_properties need format 'precomputed'",
    ),
    (
        lambda f: _set(f, f"{P}|assets.seg.build", {"table": "cells", "id_column": "cell_id"}),
        "only segment_properties assets are built",
    ),
    (
        lambda f: _set(
            f,
            f"{P}|assets.props",
            {
                "path": "p",
                "kind": "segment_properties",
                "format": "precomputed",
                "build": {"table": "nope", "id_column": "cell_id"},
            },
        ),  # fmt: skip
        "unknown table 'nope'",
    ),
    (
        lambda f: _set(
            f,
            f"{P}|assets.props",
            {
                "path": "p",
                "kind": "segment_properties",
                "format": "precomputed",
                "build": {"table": "cells", "id_column": "cell_id", "numbers": ["x", "zz"]},
            },
        ),  # fmt: skip
        "columns ['zz'] are not in table 'cells'",
    ),
    (
        lambda f: _set(f, f"{R}|build.1.do.0.layers.0.properties", ["seg2"]),
        "unknown segment_properties 'seg2'",
    ),
    (
        lambda f: _set(f, f"{P}|tables.cells.coordinates.grid.asset", "meta"),
        "tables.cells.coordinates.grid",
    ),
    (lambda f: _set(f, f"{P}|defaults", {"nope": "x"}), "defaults: ['nope'] not in variables"),
    (
        lambda f: _set(f, f"{P}|transforms.to_ref.kind", "displacement_field"),
        "Neuroglancer layers only apply affine",
    ),
    # Discovery adapters, domains, centroid axes, recipe keys and examples.
    (lambda f: _set(f, f"{P}|discovery.adapter", "nope"), "unknown adapter 'nope'"),
    (lambda f: _set(f, f"{P}|domains", {"x": {"discovery": "rounds"}}), "not a declared variable"),
    (lambda f: _set(f, f"{P}|domains", {"round": {"discovery": "no"}}), "not a discovery field"),
    (
        lambda f: _set(f, f"{P}|domains", {"round": {"asset": "img", "json_path": "a"}}),
        "'img' is not a json asset",
    ),
    (lambda f: _set(f, f"{P}|domains", {"round": {}}), "give either 'discovery'"),
    (
        lambda f: _set(f, f"{P}|entities.cell.centroid_axes", ["q", "y", "x"]),
        "centroid_axes: axes not in coordinates.axes",
    ),
    (lambda f: f[R]["params"].pop("dataset"), "needs the dataset parameter 'dataset'"),
    (lambda f: f[R]["params"].pop("cell_id"), "needs parameter(s) ['cell_id']"),
    (lambda f: _set(f, f"{R}|examples", [{"dataset": "d", "nope": 1}]), "unknown parameter(s)"),
    (lambda f: _set(f, f"{R}|examples", [{"dataset": "d"}]), "missing required parameter(s)"),
    (
        lambda f: _set(f, f"{R}|examples", [{"dataset": "d", "round": "R1", "preset": "x"}]),
        "is not one of the choices",
    ),
    (
        lambda f: _set(f, f"{P}|tables.d", {"sql": "SELECT 1"}),
        "tables.d.sql: refers to no other table",
    ),
    (lambda f: _set(f, f"{P}|tables.d", {"columns": ["a"]}), "give a path or sql"),
    (lambda f: _set(f, f"{P}|tables.d", {"path": "{root}/d.csv"}), "give the table's format"),
    (
        lambda f: _set(f, f"{P}|transforms.d", {"kind": "affine", "reference": "img"}),
        "give a path, or mark the input",
    ),
    (
        lambda f: _set(
            f, f"{P}|tables.d", {"sql": "SELECT * FROM cells", "path": "x", "format": "csv"}
        ),
        "not both",
    ),
    (
        lambda f: f[P]["tables"].update({
            "d": {"sql": "SELECT * FROM cells"},
            "e": {"sql": "SELECT * FROM d"},
        }),
        "refers to derived table(s) ['d']",
    ),
    (
        lambda f: (
            _set(f, f"{P}|tables.d", {"sql": "SELECT * FROM groups"}),
            f[R]["build"].append({"block": "annotations_from_table", "table": "d", "name": "g"}),
        ),
        "uses pending tables.d",
    ),
]


def test_minimal_pack_loads(
    pack_files: dict[str, Any], write_pack: Callable[[dict[str, Any]], Path]
) -> None:
    """The fixture pack is valid and presets resolve through ``base.``."""
    pack = load_pack(write_pack(pack_files))
    assert set(pack.recipes) == {"view"}
    settings = pack.resolve_preset("demo.image")
    assert settings["contrast"] == {"method": "fixed", "range": [1, 2]}
    assert settings["blend"] == "additive"
    assert pack.get_preset("base.view").kind == "view"
    with pytest.raises(KeyError):
        pack.get_preset("nope")
    with pytest.raises(KeyError, match="unknown preset"):
        pack.resolve_preset("nope")


def test_computed_columns_count_as_columns(
    pack_files: dict[str, Any], write_pack: Callable[[dict[str, Any]], Path]
) -> None:
    """An entity may key on a computed column."""
    _set(pack_files, f"{P}|tables.cells.computed", {"cx": "x * 2"})
    _set(pack_files, f"{P}|entities.cell.centroid", ["cx", "y", "z"])
    assert load_pack(write_pack(pack_files)).project.tables["cells"].computed


@pytest.mark.parametrize(("mutate", "expected"), CASES, ids=[c[1] for c in CASES])
def test_issue_reported(
    pack_files: dict[str, Any],
    write_pack: Callable[[dict[str, Any]], Path],
    mutate: Callable[[dict[str, Any]], None],
    expected: str,
) -> None:
    """Each mutation is reported with a message naming the problem."""
    mutate(pack_files)
    with pytest.raises(PackValidationError) as err:
        load_pack(write_pack(pack_files))
    assert any(expected in issue for issue in err.value.issues), err.value.issues
    assert "issue(s)" in str(err.value)


def test_base_presets_must_not_extend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Engine presets are roots of inheritance chains."""
    (tmp_path / "x.yaml").write_text(
        yaml.safe_dump({"id": "x", "kind": "image", "extends": "y"}), encoding="utf-8"
    )
    monkeypatch.setattr(loader, "BASE_PRESETS_DIR", tmp_path)
    with pytest.raises(PackValidationError, match="must not extend"):
        loader.load_base_presets()


def test_discover_packs(
    pack_files: dict[str, Any], write_pack: Callable[[dict[str, Any]], Path]
) -> None:
    """Only directories holding a project.yaml are packs."""
    root = write_pack(pack_files)
    (root.parent / "not_a_pack").mkdir()
    assert discover_packs(root.parent) == [root]


def test_asset_shorthand_only_for_mappings() -> None:
    """A non-mapping ``assets`` value is left for pydantic to reject."""
    with pytest.raises(ValidationError):
        ProjectSpec.model_validate({"assets": ["x"]})


def test_hcr_ctl_pack() -> None:
    """The shipped HCR pack loads; recipes waiting on unpublished inputs are pending."""
    pack = load_pack(REPO_PROJECTS / "hcr_ctl")
    ready = {r.id for r in pack.recipes.values() if r.status == "ready"}
    assert ready == {
        "round_view",
        "review_round",
        "cell",
        "cell_passport",
        "cell_annotations",
        "roi_classes",
        "cell_query",
    }
    assert pack.project.assets["mask_l2"].grid.level == 2
    assert pack.resolve_preset("hcr.default")["colors"]["488"] == "#2E8B57"
    assert pack.resolve_preset("hcr.pipeline")["contrast"]["range"] == [90, 1200]


# --- kits ----------------------------------------------------------------------------------


def _kit(root: Path, files: dict[str, Any]) -> None:
    """Write a kit's files.

    Parameters
    ----------
    root : Path
        Kit directory.
    files : dict[str, Any]
        Relative path -> YAML mapping or text.
    """
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else yaml.safe_dump(content)
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def kits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pack_files: dict[str, Any]) -> Path:
    """Point the loader at a temporary kits folder holding kit ``k`` (the demo pack's recipe).

    Parameters
    ----------
    tmp_path : Path
        Pytest temporary directory.
    monkeypatch : pytest.MonkeyPatch
        Patcher.
    pack_files : dict
        Demo pack files; its recipe and preset move into the kit.

    Returns
    -------
    Path
        The kits folder.
    """
    root = tmp_path / "kits"
    monkeypatch.setattr(loader, "KITS_DIR", root)
    project = pack_files["project.yaml"]
    _kit(
        root / "k",
        {
            "kit.yaml": {
                "id": "k",
                "requires": {"key": "dataset", "fields": ["rounds"]},
                "variables": ["round", "extra"],
                "assets": {
                    **project["assets"],
                    "img": {"path": "{root}/kit.zarr", "kind": "image"},
                },
                "coordinates": project["coordinates"],
                "tables": project["tables"],
                "entities": project["entities"],
            },
            "recipes/view.yaml": pack_files[R],
            **{k: v for k, v in pack_files.items() if k.startswith(("presets/", "reviews/"))},
        },
    )
    _kit(root / "unnamed", {"kit.yaml": {}})
    return root


def _kit_pack(pack_files: dict[str, Any], include: Any) -> dict[str, Any]:  # noqa: ANN401
    """Turn the demo pack into one that takes its model and recipe from kit ``k``.

    Parameters
    ----------
    pack_files : dict
        Demo pack files.
    include : Any
        The ``include`` value.

    Returns
    -------
    dict
        Pack files without the parts the kit provides.
    """
    project = dict(pack_files["project.yaml"])
    for key in ("tables", "entities", "coordinates"):
        project.pop(key)
    project["assets"] = {"img": {"path": "{root}/pack.zarr", "kind": "image"}}
    project["include"] = include
    return {"project.yaml": project}


def test_kit_merges_under_the_pack(
    kits: Path, pack_files: dict[str, Any], write_pack: Callable[[dict[str, Any]], Path]
) -> None:
    """Kit sections, recipes and presets join the pack; the pack's own entries win."""
    files = _kit_pack(pack_files, ["k"])
    examples = [{"dataset": "d", "round": "R1", "cell_id": 1}]
    files["examples.yaml"] = {"view": examples}
    pack = load_pack(write_pack(files))
    assert pack.project.variables == ["round", "extra"]
    assert pack.project.assets["img"].path == "{root}/pack.zarr"
    assert pack.project.assets["seg"].kind == "segmentation"
    assert set(pack.recipes) == {"view"} and pack.recipes["view"].examples == examples
    assert pack.get_preset("demo.image").kind == "image"
    assert set(loader.available_kits()) == {"k", "unnamed"}


def test_kit_review_fixes(
    kits: Path, pack_files: dict[str, Any], write_pack: Callable[[dict[str, Any]], Path]
) -> None:
    """Wrong types are reported, kit files are named in issues, and the first kit wins."""
    files = _kit_pack(pack_files, ["k"])
    files["project.yaml"]["variables"] = "round"
    files["project.yaml"]["assets"] = ["x"]
    with pytest.raises(PackValidationError) as err:
        load_pack(write_pack(files))
    issues = "\n".join(err.value.issues)
    assert "project.yaml: variables: Input should be a valid list" in issues
    assert "project.yaml: assets: Input should be a valid dictionary" in issues
    for include, message in (
        ("k", "include: expected a list of kits"),
        ([{"kit": "k", "recipes": [{"x": 1}]}], "recipes must be a list of recipe ids"),
    ):
        bad = _kit_pack(pack_files, include)
        with pytest.raises(PackValidationError, match=re.escape(message)):
            load_pack(write_pack(bad))
    # A pack asset override that breaks a kit recipe: the issue names the kit's file.
    files = _kit_pack(pack_files, ["k"])
    files["project.yaml"]["transforms"] = {}
    with pytest.raises(PackValidationError) as err:
        load_pack(write_pack(files))
    issues = err.value.issues
    assert any(i.startswith("kit k: recipes/view.yaml") for i in issues), issues
    # Two kits with the same recipe: the first one's wins, as for data sections.
    second = {**pack_files[R], "description": "second"}
    _kit(kits / "k2", {"kit.yaml": {"id": "k2"}, "recipes/view.yaml": second})
    first = load_pack(write_pack(_kit_pack(pack_files, ["k", "k2"])))
    assert first.recipes["view"].description == pack_files[R]["description"]
    # Broken and duplicate kits are skipped with a note, not a crash.
    _kit(kits / "broken", {"kit.yaml": "id: [unclosed"})
    _kit(kits / "dup", {"kit.yaml": {"id": "k"}})
    with pytest.raises(PackValidationError) as err:
        load_pack(write_pack(_kit_pack(pack_files, ["k", "nope"])))
    issues = "\n".join(err.value.issues)
    assert "kits: broken/kit.yaml: invalid YAML" in issues
    assert "kit.yaml: kit id 'k' is used twice" in issues
    assert issues.count("is used twice") == 1


@pytest.mark.parametrize(
    ("include", "extra", "expected"),
    [
        (["nope"], {}, "unknown kit 'nope'"),
        ([{"kit": "k", "x": 1}], {}, "include: unknown key(s) ['x']"),
        ([{"kit": "k", "recipes": ["zz"]}], {}, "no recipe(s) ['zz'] in the kit"),
        (["k"], {"examples.yaml": {"zz": []}}, "examples.yaml: no recipe 'zz'"),
        (["k"], {"examples.yaml": {"view": "x"}}, "expected a list of parameter mappings"),
    ],
)
def test_kit_issues(
    kits: Path,
    pack_files: dict[str, Any],
    write_pack: Callable[[dict[str, Any]], Path],
    include: Any,  # noqa: ANN401
    extra: dict[str, Any],
    expected: str,
) -> None:
    """Bad includes and examples are reported."""
    with pytest.raises(PackValidationError) as err:
        load_pack(write_pack({**_kit_pack(pack_files, include), **extra}))
    assert any(expected in issue for issue in err.value.issues), err.value.issues


def test_kit_requirements_and_own_problems(
    kits: Path, pack_files: dict[str, Any], write_pack: Callable[[dict[str, Any]], Path]
) -> None:
    """A pack must meet the kit's discovery needs; problems inside the kit name the kit."""
    files = _kit_pack(pack_files, [{"kit": "k", "recipes": []}])
    files["project.yaml"]["discovery"] = {"adapter": "static", "key": "mouse", "fields": []}
    _kit(kits / "k", {"recipes/bad.yaml": {"id": "other"}})
    (kits / "k" / "kit.yaml").write_text(
        (kits / "k" / "kit.yaml").read_text(encoding="utf-8") + "discovery: {}\n", encoding="utf-8"
    )
    with pytest.raises(PackValidationError) as err:
        load_pack(write_pack(files))
    issues = "\n".join(err.value.issues)
    assert "the kit needs discovery.key 'dataset'" in issues
    assert "the kit needs discovery.fields ['rounds']" in issues
    assert "kit k: kit.yaml: 'discovery' can't be set by a kit" in issues
    assert "kit k: recipes/bad.yaml" in issues


def test_hcr_kit_recipes_have_no_examples() -> None:
    """The shipped HCR kit leaves examples to packs (they depend on a pack's fixtures)."""
    kit = loader.available_kits()["aind.hcr"]
    for path in (kit / "recipes").glob("*.yaml"):
        assert "examples" not in yaml.safe_load(path.read_text(encoding="utf-8")), path.name
