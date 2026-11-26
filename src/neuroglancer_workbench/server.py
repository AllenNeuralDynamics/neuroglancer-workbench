"""MCP server: the workbench as tools for coding agents (VS Code Copilot, Claude Code, ...).

Run with ``ngw mcp`` (stdio). Each tool is a thin wrapper over :class:`Workbench`; the tool
descriptions below are what the agent reads, so they say when to use each tool.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .workbench import Workbench, WorkbenchError

INSTRUCTIONS = """\
Neuroglancer workbench: opens curated views of AIND imaging datasets in Neuroglancer.

Each project (pack) defines its datasets, display presets and view recipes. Typical flow:
1. list_projects, then describe_project to see recipes and their parameters.
2. describe_dataset to see what a dataset holds (e.g. rounds and genes per round).
3. run_recipe to build a view. It opens in the live viewer; give the user viewer_url.
4. get_view to see what the user is looking at now (they may have moved or edited it);
   screenshot to see it; share_link for a link they can send to others.

Report the warnings tools return. Don't paste Neuroglancer state JSON to the user;
use links. Prefer recipes over building views by hand.
"""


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
    server = sdk.MCPServer("neuroglancer-workbench", instructions=INSTRUCTIONS)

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
        except WorkbenchError as err:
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
        of the view, warnings to pass on, and viewer_url for the user to open.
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
