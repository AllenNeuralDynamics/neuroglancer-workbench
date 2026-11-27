"""MCP server: the workbench as tools for coding agents (VS Code Copilot, Claude Code, ...).

Run with ``ngw mcp`` (stdio). Each tool is a thin wrapper over :class:`Workbench`; the tool
descriptions below are what the agent reads, so they say when to use each tool.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from .review import ReviewError
from .workbench import Workbench, WorkbenchError

INSTRUCTIONS = """\
Neuroglancer workbench: opens curated views of AIND imaging datasets in Neuroglancer.

Each project (pack) defines its datasets, display presets and view recipes. Typical flow:
1. Pick a project and recipe from the catalog below (describe_project has full details).
2. describe_dataset to see what a dataset holds (e.g. rounds and genes per round).
3. run_recipe to build a view. It opens in the live viewer; give the user viewer_url.
4. get_view to see what the user is looking at now (they may have moved or edited it);
   screenshot to see it; share_link for a link they can send to others.
5. For quality reviews: start_review, then the user draws regions (or mark_region for
   "mark this view"); label_regions, review_summary, export_review, cells_in_regions.

Report the warnings tools return, and the notes (e.g. what layer colours mean). Don't paste
Neuroglancer state JSON to the user; use links. Prefer recipes over building views by hand.
"""


def instructions(workbench: Workbench) -> str:
    """Server instructions plus a compact catalog of the projects and their recipes.

    With the catalog up front, an agent can usually call run_recipe directly instead of
    first calling list_projects and describe_project.

    Parameters
    ----------
    workbench : Workbench
        The session whose packs to list.

    Returns
    -------
    str
        Instructions for the agent.
    """
    lines = [INSTRUCTIONS, "Projects (describe_project has full parameter details):"]
    for project in workbench.list_projects():
        if "error" in project:
            lines.append(f"- {project['id']}: invalid ({project['error'].splitlines()[0]})")
            continue
        info = workbench.describe_project(project["id"])
        lines.append(f"- {info['id']}: {info['name']}. Dataset key: {info['dataset_key']}.")
        for name, entity in workbench.pack(info["id"]).project.entities.items():
            if entity.label_asset and len(entity.key) == 1:
                lines.append(
                    f"  Segment ids in {entity.label_asset} layers are {name} "
                    f"{entity.key[0]} values: a selected segment 4 is {name} {entity.key[0]} 4."
                )
        for recipe in info["recipes"]:
            params = ", ".join(_signature(name, p) for name, p in recipe["params"].items())
            lines.append(f"  - {recipe['id']}({params}): {recipe['description']}")
    return "\n".join(lines) + "\n"


def _signature(name: str, param: dict[str, Any]) -> str:
    """Show one recipe parameter like a Python signature, with its choices.

    Parameters
    ----------
    name : str
        Parameter name.
    param : dict
        Its description from ``describe_project``.

    Returns
    -------
    str
        E.g. ``preset="hcr.default" (hcr.default|hcr.pipeline)``.
    """
    text = name if param["required"] else f"{name}={json.dumps(param['default'])}"
    return f"{text} ({'|'.join(map(str, param['choices']))})" if "choices" in param else text


def _require_mcp() -> Any:  # noqa: ANN401
    """Import the MCP SDK.

    Returns
    -------
    module
        ``mcp.server.mcpserver``.

    Raises
    ------
    SystemExit
        If the ``mcp`` extra is not installed.
    """
    try:
        from mcp.server import mcpserver  # noqa: PLC0415 - optional dependency
    except ImportError:
        raise SystemExit(
            "the MCP server needs: pip install 'neuroglancer-workbench[mcp]'"
        ) from None
    return mcpserver


def build_server(workbench: Workbench) -> Any:  # noqa: ANN401, C901
    """Create the MCP server for one workbench session.

    Parameters
    ----------
    workbench : Workbench
        The session the tools act on.

    Returns
    -------
    MCPServer
        Server ready to ``run()``.
    """
    sdk = _require_mcp()
    server = sdk.MCPServer("neuroglancer-workbench", instructions=instructions(workbench))

    def run(method: Callable[..., Any], *args: Any) -> Any:  # noqa: ANN401
        """Call a workbench method, reporting expected failures as tool errors.

        Parameters
        ----------
        method : Callable
            Workbench method.
        *args : Any
            Its arguments.

        Returns
        -------
        Any
            Its result.

        Raises
        ------
        ToolError
            With the workbench's explanation, for the agent to act on.
        """
        try:
            return method(*args)
        except (WorkbenchError, ReviewError) as err:
            raise sdk.exceptions.ToolError(str(err)) from None

    @server.tool()
    def list_projects() -> list[dict[str, Any]]:
        """List the projects (packs) available, with their dataset key and recipe count."""
        return run(workbench.list_projects)

    @server.tool()
    def describe_project(project: str) -> dict[str, Any]:
        """Describe a project: its dataset key, entities, tables and recipes with parameters.

        Read this before run_recipe to learn the recipe ids and their parameters.
        """
        return run(workbench.describe_project, project)

    @server.tool()
    def describe_dataset(project: str, dataset: str) -> dict[str, Any]:
        """List what one dataset holds, e.g. its rounds and the gene in each channel per round.

        `dataset` is the project's dataset key value, e.g. a mouse id like "800792".
        """
        return run(workbench.describe_dataset, project, dataset)

    @server.tool()
    def run_recipe(
        project: str, recipe: str, params: dict[str, Any], show: bool = True
    ) -> dict[str, Any]:
        """Build a view from a recipe and (by default) show it in the live viewer.

        `params` are the recipe's parameters, e.g. {"mouse": "800792", "cell_id": 59012,
        "rounds": ["R1", "R2"]}. Empty lists usually mean "all". Returns a compact summary
        of the view, warnings to pass on, and viewer_url for the user to open. A recipe
        with a review layer starts a review, as start_review does.
        """
        return run(workbench.run_recipe, project, recipe, params, show)

    @server.tool()
    def open_link(url: str, show: bool = True) -> dict[str, Any]:
        """Load an existing Neuroglancer link (inline or #!s3://... pointer) as the current view."""
        return run(workbench.open_link, url, show)

    @server.tool()
    def open_viewer() -> dict[str, Any]:
        """Start the live viewer if needed and return its address (viewer_url)."""
        return run(workbench.open_viewer)

    @server.tool()
    def get_view() -> dict[str, Any]:
        """Summarize the current view: layers, selected segments, position (µm), panels.

        Includes changes the user made in the browser.
        """
        return run(workbench.get_view)

    @server.tool()
    def share_link() -> dict[str, Any]:
        """Make a link to the current view that the user can send to others.

        Short (state saved to S3) when a link store is configured; otherwise the link
        carries the whole state and a warning says so.
        """
        return run(workbench.share)

    @server.tool()
    def undo() -> dict[str, Any]:
        """Go back to the previous view in the live viewer."""
        return run(workbench.undo)

    @server.tool()
    def screenshot(width: int = 1200, height: int = 800) -> Any:  # noqa: ANN401
        """Capture the live view as an image. The user must have the viewer open in a browser."""
        return sdk.Image(data=run(workbench.screenshot, width, height), format="png")

    @server.tool()
    def start_review(
        project: str, params: dict[str, Any], recipe: str | None = None
    ) -> dict[str, Any]:
        """Start (or resume) a region review: a view with a review layer the user draws in.

        `params` are the review recipe's parameters, e.g. {"mouse": "800792", "round": "R2"}.
        Regions are saved as they're drawn and come back when the same review is started
        again. Tell the user the hotkeys (Alt+1… label the hovered region).
        """
        return run(workbench.start_review, project, params, recipe)

    @server.tool()
    def mark_region(
        labels: dict[str, Any] | None = None,
        size_um: float | None = None,
        depth_um: float = 10.0,
        center_um: list[float] | None = None,
    ) -> dict[str, Any]:
        """Add a labelled box around what the user is looking at now.

        Use for "mark this view as bad alignment". The box spans the current field of view
        (or size_um) and depth_um in z, centred on the current position (or center_um,
        [x, y, z] µm). `labels` maps review fields to values, e.g. {"alignment": "bad"}.
        """
        return run(workbench.mark_region, labels, size_um, depth_um, center_um)

    @server.tool()
    def label_regions(
        labels: dict[str, Any], ids: list[str] | None = None, last: int | None = None
    ) -> dict[str, Any]:
        """Set labels on regions: by id, the last N drawn, or (default) the one selected.

        E.g. labels={"expression": "weak", "gene": "Vip"}, last=5. A null value clears a field.
        """
        return run(workbench.label_regions, labels, ids, last)

    @server.tool()
    def review_summary() -> dict[str, Any]:
        """Count the review's regions by shape and label, and list the latest ones."""
        return run(workbench.review_summary)

    @server.tool()
    def export_review(path: str | None = None) -> dict[str, Any]:
        """Export the review as CSV: one row per region with labels, µm bounds and voxel slices.

        Voxel start/stop columns per grid (e.g. level 0 and 2) can slice the zarr stores
        directly. A JSON file beside the CSV records the review and a link to the view.
        """
        return run(workbench.export_review, path)

    @server.tool()
    def cells_in_regions(
        where: dict[str, Any] | None = None, entity: str | None = None
    ) -> dict[str, Any]:
        """Find the cells whose centroids lie in the review's boxes and ellipsoids.

        `where` keeps only regions with these labels, e.g. {"alignment": "bad"}. Returns
        counts per region and the path of a CSV listing every (region, cell) pair.
        """
        return run(workbench.cells_in_regions, where, entity)

    return server


def serve(workbench: Workbench, transport: str = "stdio") -> None:
    """Run the MCP server until the client disconnects.

    Parameters
    ----------
    workbench : Workbench
        The session.
    transport : str
        ``stdio`` or ``streamable-http``.
    """
    build_server(workbench).run(transport)
