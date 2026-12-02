"""Export the app as a static site (GitHub Pages): no server, so no live viewer edits or chat.

The site is the same page in static mode. Links open in the public Neuroglancer viewer. The Atlas
tab loads the atlas published on S3 (``atlas.json`` and thumbnails, read at runtime, so the site
needn't be rebuilt when the atlas is). The Projects tab reads cards and source files written here.
"""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

from neuroglancer_workbench.app.atlas_page import render_page
from neuroglancer_workbench.engine.state import DEFAULT_VIEWER
from neuroglancer_workbench.workbench import Workbench

ATLAS_URL = "https://aind-scratch-data.s3.amazonaws.com/neuroglancer-workbench/atlas/"
STATIC = "/*__NGW_STATIC__*/null"


def export(
    out: Path, workbench: Workbench, atlas_url: str = ATLAS_URL, viewer: str = DEFAULT_VIEWER
) -> dict:
    """Write the static app to ``out``.

    Parameters
    ----------
    out : Path
        Site folder (created).
    workbench : Workbench
        Reads the packs for the Projects tab.
    atlas_url : str
        Where the atlas is published (``…/atlas/``).
    viewer : str
        Neuroglancer viewer links open in.

    Returns
    -------
    dict
        ``pages`` and ``projects`` written.
    """
    out.mkdir(parents=True, exist_ok=True)
    config = json.dumps({"viewer": viewer, "atlas_url": atlas_url})
    shell = resources.files("neuroglancer_workbench.app").joinpath("app.html").read_text("utf-8")
    (out / "index.html").write_text(shell.replace(STATIC, config), "utf-8")
    (out / "atlas").mkdir(exist_ok=True)
    (out / "atlas" / "index.html").write_text(render_page("null", remote=atlas_url), "utf-8")
    cards = workbench.project_cards()
    (out / "projects.json").write_text(json.dumps(cards, ensure_ascii=False), "utf-8")
    (out / "projects").mkdir(exist_ok=True)
    valid = [c["id"] for c in cards if "error" not in c]
    for project in valid:
        sources = workbench.project_sources(project)
        (out / "projects" / f"{project}.json").write_text(
            json.dumps(sources, ensure_ascii=False), "utf-8"
        )
    (out / ".nojekyll").write_text("", "utf-8")
    return {"pages": 2, "projects": len(valid)}
