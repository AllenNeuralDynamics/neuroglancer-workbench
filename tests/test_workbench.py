"""Tests for the workbench session and the MCP server built on it."""

from __future__ import annotations

import copy
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

import anyio
import pytest
from mcp import Client

from neuroglancer_workbench import cli, server
from neuroglancer_workbench.cli import main
from neuroglancer_workbench.engine import DirSource
from neuroglancer_workbench.packs import cards
from neuroglancer_workbench.server import build_server
from neuroglancer_workbench.viewers import S3LinkStore, ViewerError
from neuroglancer_workbench.workbench import Workbench, WorkbenchError, default_packs_dir
from tests.conftest import minimal_files, write_files
from tests.test_engine import MemorySource, data_files, eng_pack_files
from tests.test_viewers import FakeS3

PROJECTS = Path(__file__).parent / "packs" / "projects"
FIXTURES = PROJECTS / "hcr_ctl" / "fixtures" / "data"
CELL = {"mouse": "800792", "cell_id": 4, "round": "R2"}
CELL_4_R2 = [283.41, 189.80, 124.5]  # µm, from the R2 cell table


class FakeViewer:
    """Stands in for the live viewer."""

    url = "http://127.0.0.1:1/v/x/"

    def __init__(self) -> None:
        """Start empty."""
        self.state: dict[str, Any] = {}
        self.history: list[dict[str, Any]] = []
        self.fail_screenshot = False
        self.keys: dict[str, Any] = {}
        self.callbacks: list[Any] = []
        self.status: dict[str, str | None] = {}

    def edit(self, change: Any) -> dict[str, Any]:  # noqa: ANN401
        """Apply a change to a copy of the state.

        Parameters
        ----------
        change : Callable
            State -> new state.

        Returns
        -------
        dict
            New state.
        """
        self.state = change(copy.deepcopy(self.state))
        return self.state

    def bind_key(self, key: str, action: str, handler: Any) -> None:  # noqa: ANN401, ARG002
        """Remember a key handler.

        Parameters
        ----------
        key : str
            Key.
        action : str
            Action name.
        handler : Callable
            Handler.
        """
        self.keys[key] = handler

    def on_change(self, callback: Any) -> None:  # noqa: ANN401
        """Remember a change callback.

        Parameters
        ----------
        callback : Callable
            Callback.
        """
        self.callbacks.append(callback)

    def set_status(self, key: str, text: str | None) -> None:
        """Record a status message.

        Parameters
        ----------
        key : str
            Slot.
        text : str or None
            Message.
        """
        self.status[key] = text

    def show(self, state: dict[str, Any]) -> None:
        """Show a state, keeping the previous one.

        Parameters
        ----------
        state : dict
            State.
        """
        if self.state:
            self.history.append(self.state)
        self.state = state

    def undo(self) -> bool:
        """Restore the previous state.

        Returns
        -------
        bool
            Whether there was one.
        """
        if not self.history:
            return False
        self.state = self.history.pop()
        return True

    def screenshot(self, size: tuple[int, int], timeout: float) -> bytes:  # noqa: ARG002
        """Return a fake PNG.

        Parameters
        ----------
        size : tuple[int, int]
            Requested size.
        timeout : float
            Unused.

        Returns
        -------
        bytes
            Image bytes.

        Raises
        ------
        ViewerError
            When no browser is attached.
        """
        if self.fail_screenshot:
            raise ViewerError("no browser is showing the viewer")
        return b"\x89PNG"


def no_viewer() -> None:
    """Simulate a missing live extra.

    Raises
    ------
    ViewerError
        Always.
    """
    raise ViewerError("the live viewer needs the live extra")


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


# --- projects and datasets -----------------------------------------------------------------


def test_projects(wb: Workbench, tmp_path: Path) -> None:
    """Packs are listed and described; unknown and invalid packs are explained."""
    assert [p["id"] for p in wb.list_projects()] == ["hcr_ctl", "p3"]
    info = wb.describe_project("hcr_ctl")
    assert info["dataset_key"] == "mouse"
    assert info["tables"]["cell_centroids"]["available"] is True
    assert info["tables"]["roi_quality"]["available"] is True
    assert "class" in info["tables"]["roi_quality"]["columns"]
    assert info["tables"]["roi_features"]["available"] is True
    passport = next(r for r in info["recipes"] if r["id"] == "cell_passport")
    assert passport["params"]["cell_id"]["required"] is True
    assert passport["params"]["rounds"]["default"] == []
    assert "description" in passport["params"]["rounds"]
    assert passport["example"]["cell_id"] == 4
    round_view = next(r for r in info["recipes"] if r["id"] == "round_view")
    assert round_view["params"]["preset"]["choices"] == ["hcr.default", "hcr.pipeline"]
    with pytest.raises(WorkbenchError, match=r"known projects: \['hcr_ctl', 'p3'\]"):
        wb.pack("nope")
    files = minimal_files()
    files["recipes/view.yaml"]["id"] = "other"
    write_files(tmp_path / "broken", files)
    listed = Workbench(tmp_path, MemorySource({})).list_projects()
    assert "must match the file name" in listed[0]["error"]
    catalog = server.instructions(wb)
    assert "Segment ids in mask layers are cell cell_id values" in catalog
    assert (
        '  - round_view(mouse, round, genes=[], preset="hcr.default" (hcr.default|hcr.pipeline))'
        in catalog
    )
    assert "- broken: invalid (" in server.instructions(Workbench(tmp_path, MemorySource({})))


def test_project_cards(wb: Workbench, tmp_path: Path) -> None:
    """Cards summarise each pack with calls, prompts and authors; sources hold every file."""
    cards_ = {c["id"]: c for c in wb.project_cards()}
    p3 = cards_["p3"]
    assert p3["authors"] == [{"handle": "@mattjdavis", "url": "https://github.com/mattjdavis"}]
    assert p3["kits"] == ["aind.hcr"] and p3["subjects"] == ["839909"] and p3["prompts"]
    assert [r["id"] for r in p3["recipes"][:2]] == ["cell_types", "type_query"]  # own recipes first
    assert p3["recipes"][0]["calls"][0] == 'run_recipe("p3", "cell_types", {"mouse": "839909"})'
    assert p3["recipes"][2]["origin"] == "aind.hcr" and "typed_cells" in p3["uses"]["tables"]
    assert p3["recipes"][0]["params"]["round"] == {
        "type": "str",
        "required": False,
        "default": "R1",
    }
    sources = wb.project_sources("p3")
    assert sources[0]["group"] == "assistant" and json.loads(sources[0]["text"])["id"] == "p3"
    paths = {s["path"] for s in sources}
    expected = {
        "projects/p3/project.yaml",
        "projects/p3/CONTEXT.md",
        "kits/aind_hcr/kit.yaml",
        "projects/p3/recipes/type_query.yaml",
        "kits/aind_hcr/recipes/cell.yaml",
    }
    assert expected <= paths
    pack = wb.pack("p3")
    assert cards._source(pack, "recipes", "nope") is None
    ghost = dataclasses.replace(
        pack, presets={**pack.presets, "ghost": pack.presets["p3.cell_types"]}
    )
    assert "ghost" not in {s["title"] for s in cards.sources(ghost, {})}
    bare = dataclasses.replace(pack, project=pack.project.model_copy(update={"authors": []}))
    assert cards.card(bare)["authors"][0]["handle"] == "@mattjdavis"  # falls back to the owners
    files = minimal_files()
    files["recipes/view.yaml"]["id"] = "other"
    write_files(tmp_path / "broken", files)
    assert "must match" in Workbench(tmp_path, MemorySource({})).project_cards()[0]["error"]


def test_describe_dataset(wb: Workbench) -> None:
    """Rounds come from the catalog; genes per round from each manifest, when readable."""
    info = wb.describe_dataset("hcr_ctl", "800792")
    assert info["domains"]["round"][:2] == ["R1", "R2"]
    assert info["domains"]["wavelength"]["R2"]["638"] == {"gene": "Tac"}
    assert info["domains"]["wavelength"]["R3"].startswith("unavailable:")
    with pytest.raises(WorkbenchError, match="no dataset '1'"):
        wb.describe_dataset("hcr_ctl", "1")


def test_describe_dataset_flat_and_unlabelled(tmp_path: Path) -> None:
    """Without record-backed variables, domains are listed flat; unlabelled ones as lists."""
    files = eng_pack_files()
    files["project.yaml"]["domains"] = {"wavelength": {"asset": "manifest", "json_path": "genes"}}
    files["project.yaml"]["defaults"]["round"] = "R1"
    write_files(tmp_path / "eng", files)
    wb = Workbench(tmp_path, MemorySource(data_files()))
    assert wb.describe_dataset("eng", "d1")["domains"]["wavelength"] == {
        "405": {"gene": "Rn28s"},
        "488": {"gene": "GFP"},
        "561": {"gene": "Slc"},
    }
    files["project.yaml"]["labels"] = {}
    for recipe in ("passport", "overview"):
        files.pop(f"recipes/{recipe}.yaml")
    files["recipes/plain.yaml"] = {
        "id": "plain",
        "description": "Plain.",
        "params": {"dataset": {"type": "str"}},
        "build": [{"block": "view"}],
    }
    write_files(
        tmp_path / "plain", {**files, "project.yaml": {**files["project.yaml"], "id": "plain"}}
    )
    plain = Workbench(tmp_path, MemorySource(data_files()))
    assert plain.describe_dataset("plain", "d1")["domains"]["wavelength"] == ["405", "488", "561"]
    files["project.yaml"]["domains"] = {"round": {"discovery": "rounds"}}
    write_files(tmp_path / "bad", {**files, "project.yaml": {**files["project.yaml"], "id": "bad"}})
    with pytest.raises(WorkbenchError, match="not a mapping or list"):
        Workbench(tmp_path, MemorySource(data_files())).describe_dataset("bad", "bad")


# --- views ---------------------------------------------------------------------------------


def test_run_recipe_and_view(wb: Workbench) -> None:
    """Recipes render to a summary and open in the live viewer; the view can be read back."""
    with pytest.raises(WorkbenchError, match="no view yet"):
        wb.get_view()
    out = wb.run_recipe("hcr_ctl", "cell", CELL, show=False)
    assert "viewer_url" not in out and out["ran_with"]["recipe"] == "cell"
    assert wb.get_view()["layers"][-1]["segments"] == ["4"]
    out = wb.run_recipe("hcr_ctl", "cell", {**CELL, "cell_id": 14})
    assert out["viewer_url"] == FakeViewer.url
    assert wb.open_viewer() == {"viewer_url": FakeViewer.url}
    wb._viewer.state["layers"][-1]["segments"] = ["99"]  # the user selects another cell
    assert wb.get_view()["layers"][-1]["segments"] == ["99"]
    wb.run_recipe("hcr_ctl", "cell", {**CELL, "cell_id": 6}, show=False)
    assert wb.get_view()["layers"][-1]["segments"] == ["6"]  # a hidden render is now current
    assert wb._viewer.state["layers"][-1]["segments"] == ["99"]  # and the user's view is untouched
    with pytest.raises(WorkbenchError, match="missing required parameter"):
        wb.run_recipe("hcr_ctl", "cell", {"mouse": "800792"})
    query = {"mouse": "800792", "where": ["Slc17a7 >= 20"], "color_by": "volume"}
    out = wb.run_recipe("hcr_ctl", "cell_query", query, show=False)
    assert out["notes"] == ["R1 selected cells: coloured by volume, viridis from 61077.8 to 610735"]
    assert "notes" not in wb.run_recipe("hcr_ctl", "cell", CELL, show=False)


def test_undo_share_and_screenshot(wb: Workbench) -> None:
    """Undo, links and screenshots act on the live view, with clear errors before it exists."""
    with pytest.raises(WorkbenchError, match="nothing to undo"):
        wb.undo()
    with pytest.raises(WorkbenchError, match="call open_viewer first"):
        wb.screenshot()
    wb.run_recipe("hcr_ctl", "cell", CELL)
    wb.run_recipe("hcr_ctl", "cell", {**CELL, "cell_id": 14})
    assert wb.undo()["summary"]["layers"][-1]["segments"] == ["4"]
    assert wb.undo()["undone"] is False
    link = wb.share()
    assert link["short"] is False and link["url"].startswith("https://")
    s3 = FakeS3()
    wb.link_store = S3LinkStore("s3://b/p/", client=s3)
    assert wb.share()["short"] is True
    assert s3.puts[0]["Metadata"] == {}  # the restored view's recipe isn't known
    assert '"segments":["4"]' in s3.puts[0]["Body"].decode()
    wb.run_recipe("hcr_ctl", "cell", {**CELL, "cell_id": 6}, show=False)
    wb.share()
    assert '"cell_id": 6' in s3.puts[1]["Metadata"]["ngw-ran-with"]
    assert '"segments":["6"]' in s3.puts[1]["Body"].decode()
    assert wb.screenshot(64, 32) == b"\x89PNG"
    wb._viewer.fail_screenshot = True
    with pytest.raises(WorkbenchError, match="no browser"):
        wb.screenshot()


def test_open_link(wb: Workbench) -> None:
    """Existing links become the current view."""
    state = {"layers": [{"name": "a", "type": "image", "source": "zarr://x"}]}
    out = wb.open_link("https://ng/#!" + quote(json.dumps(state)))
    assert (out["pointer"], out["viewer_url"]) == (None, FakeViewer.url)
    assert wb.get_view()["layers"][0]["name"] == "a"
    assert "viewer_url" not in wb.open_link("https://ng/#!" + quote(json.dumps(state)), show=False)
    with pytest.raises(WorkbenchError, match="no Neuroglancer state"):
        wb.open_link("https://ng/#!nothing")


def test_without_live_viewer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the live extra, views still render and the agent is told to share a link."""
    monkeypatch.delenv("NGW_LINK_STORE", raising=False)
    wb = Workbench(PROJECTS, DirSource(FIXTURES), viewer_factory=no_viewer)
    out = wb.run_recipe("hcr_ctl", "cell", CELL)
    assert "share_link" in out["viewer_warning"]
    with pytest.raises(WorkbenchError, match="live extra"):
        wb.open_viewer()


def test_default_packs_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``NGW_PACKS_DIR``, then ./projects, then a packs checkout beside a parent folder."""
    monkeypatch.delenv("NGW_PACKS_DIR", raising=False)
    work = tmp_path / "code" / "neuroglancer-workbench" / "src"
    work.mkdir(parents=True)
    assert default_packs_dir(work) == work.resolve() / "projects"  # nothing found
    sibling = tmp_path / "code" / "neuroglancer-workbench-packs" / "projects"
    sibling.mkdir(parents=True)
    assert default_packs_dir(work) == sibling.resolve()
    (work / "projects").mkdir()
    assert default_packs_dir(work) == work.resolve() / "projects"
    monkeypatch.chdir(work)
    assert default_packs_dir() == work.resolve() / "projects"
    monkeypatch.setenv("NGW_PACKS_DIR", "/packs")
    assert default_packs_dir() == Path("/packs")


# --- MCP server ----------------------------------------------------------------------------


def test_mcp_tools_over_the_protocol(wb: Workbench) -> None:
    """Agents see the tools, get JSON results and readable errors, and images for screenshots."""

    async def session() -> None:
        """Drive the server through an in-process MCP client."""
        async with Client(build_server(wb)) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            assert names == {
                "list_projects",
                "describe_project",
                "describe_dataset",
                "run_recipe",
                "open_link",
                "open_viewer",
                "get_view",
                "share_link",
                "undo",
                "screenshot",
                "start_review",
                "mark_region",
                "label_regions",
                "review_summary",
                "export_review",
                "cells_in_regions",
                "set_view",
                "set_layer",
                "describe_layer",
                "add_annotations",
                "select_segments",
                "add_layer",
                "remove_layer",
                "edit_state",
                "find_datasets",
                "similar_datasets",
                "open_dataset",
                "find_assets",
            }
            calls = [
                ("list_projects", {}),
                ("describe_project", {"project": "hcr_ctl"}),
                ("describe_dataset", {"project": "hcr_ctl", "dataset": "800792"}),
                (
                    "start_review",
                    {"project": "hcr_ctl", "params": {"mouse": "800792", "round": "R2"}},
                ),
                ("mark_region", {"labels": {"alignment": "bad"}, "center_um": CELL_4_R2}),
                ("label_regions", {"labels": {"confidence": "high"}, "last": 1}),
                ("review_summary", {}),
                ("export_review", {}),
                ("cells_in_regions", {"where": {"alignment": "bad"}}),
                ("run_recipe", {"project": "hcr_ctl", "recipe": "cell", "params": CELL}),
                ("open_viewer", {}),
                ("get_view", {}),
                ("share_link", {}),
                ("undo", {}),
                ("open_link", {"url": "https://ng/#!" + quote('{"layers": []}')}),
            ]
            for name, args in calls:
                result = await client.call_tool(name, args)
                assert not result.is_error, (name, result.content)
            ran = await client.call_tool(
                "run_recipe", {"project": "hcr_ctl", "recipe": "cell", "params": CELL}
            )
            assert json.loads(ran.content[0].text)["viewer_url"] == FakeViewer.url
            shot = await client.call_tool("screenshot", {"width": 64, "height": 32})
            assert shot.content[0].type == "image" and shot.content[0].mime_type == "image/png"
            error = await client.call_tool("describe_project", {"project": "nope"})
            assert error.is_error and "known projects" in error.content[0].text

    anyio.run(session)


def test_mcp_needs_extra(monkeypatch: pytest.MonkeyPatch, wb: Workbench) -> None:
    """A clear message when the mcp extra is missing."""
    monkeypatch.setitem(sys.modules, "mcp.server", None)
    with pytest.raises(SystemExit, match=r"\[mcp\]"):
        build_server(wb)


def test_serve_and_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """``ngw mcp`` builds a workbench over the packs and serves it."""
    runs: list[tuple[Path, str]] = []

    class FakeServer:
        """Records how the server is run."""

        def __init__(self, workbench: Workbench) -> None:
            """Keep the workbench."""
            self.workbench = workbench

        def run(self, transport: str) -> None:
            """Record the run.

            Parameters
            ----------
            transport : str
                Transport.
            """
            runs.append((self.workbench.packs_dir, transport))

    monkeypatch.setattr(server, "build_server", FakeServer)
    monkeypatch.delenv("NGW_LINK_STORE", raising=False)
    assert main(["mcp", "--packs", str(PROJECTS)]) == 0
    assert main(["mcp", "--transport", "streamable-http"]) == 0
    assert runs == [(PROJECTS, "stdio"), (default_packs_dir(), "streamable-http")]
    monkeypatch.setenv("NGW_LINK_STORE", "not-s3")
    assert main(["mcp"]) == 1
    assert "must look like s3://" in capsys.readouterr().err
    assert cli.PACKS_ENV == "NGW_PACKS_DIR"
