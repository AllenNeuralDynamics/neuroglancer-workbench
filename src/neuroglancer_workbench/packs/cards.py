"""Project cards for the app's Projects tab: what a pack offers, how to call it, its files.

A card summarises a pack for people: what its recipes use (tables, entities, kits), each recipe with
its example calls, example prompts for the assistant, and who wrote the recipes. Its sources are the
files the pack is built from, plus the description the assistant receives (``describe_project``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .loader import Pack, available_kits

# Human docs read next to project.yaml, in this order, when present.
DOCS = ("CONTEXT.md", "README.md", "TODO.md", "examples.yaml")
GITHUB = "https://github.com/"


def kit_dirs(pack: Pack) -> dict[str, Path]:
    """Return the folders of the kits a pack includes.

    Parameters
    ----------
    pack : Pack
        Loaded pack.

    Returns
    -------
    dict[str, Path]
        Kit id -> folder, in ``include`` order.
    """
    kits = available_kits(pack_root=pack.root)
    ids = [e if isinstance(e, str) else str(e.get("kit", "")) for e in pack.project.include]
    return {k: kits[k] for k in ids if k in kits}


def _source(pack: Pack, kind: str, item_id: str) -> tuple[str, Path] | None:
    """Find the file a recipe or preset came from: the pack's own, else a kit's.

    Parameters
    ----------
    pack : Pack
        Loaded pack.
    kind : str
        ``recipes`` or ``presets``.
    item_id : str
        Recipe or preset id.

    Returns
    -------
    tuple[str, Path] or None
        Where it comes from (``pack`` or the kit id) and the file.
    """
    own = pack.root / kind / f"{item_id}.yaml"
    if own.is_file():
        return "pack", own
    for kit, folder in kit_dirs(pack).items():
        path = folder / kind / f"{item_id}.yaml"
        if path.is_file():
            return kit, path
    return None


def call(project: str, recipe: str, params: dict[str, Any]) -> str:
    """Write a recipe call as the assistant would make it.

    Parameters
    ----------
    project : str
        Pack id.
    recipe : str
        Recipe id.
    params : dict
        Parameters.

    Returns
    -------
    str
        ``run_recipe("<project>", "<recipe>", {...})``.
    """
    return f'run_recipe("{project}", "{recipe}", {json.dumps(params, ensure_ascii=False)})'


def card(pack: Pack) -> dict[str, Any]:
    """Summarise a pack for the Projects tab.

    Parameters
    ----------
    pack : Pack
        Loaded pack.

    Returns
    -------
    dict
        ``id``, ``name``, ``description``, ``authors`` (with GitHub URLs), ``owners``, ``kits``,
        ``subjects``, ``aind_projects``, ``modalities``, ``dataset_key``, ``uses`` (tables,
        entities, presets), ``recipes`` (description, status, origin, parameters, example
        calls) and ``prompts``.
    """
    p = pack.project
    recipes = []
    for rid, r in pack.recipes.items():
        found = _source(pack, "recipes", rid)
        recipes.append({
            "id": rid,
            "description": " ".join(r.description.split()),
            "status": r.status,
            "origin": found[0] if found else "pack",
            "params": {
                name: {"type": s.type, "required": s.required}
                | ({} if s.required else {"default": s.default})
                for name, s in r.params.items()
            },
            "calls": [call(p.id, rid, example) for example in r.examples],
        })
    recipes.sort(key=lambda r: (r["origin"] != "pack", not r["calls"], r["id"]))
    authors = p.authors or p.owners
    return {
        "id": p.id,
        "name": p.name,
        "description": " ".join(p.description.split()),
        "authors": [{"handle": a, "url": GITHUB + a.lstrip("@")} for a in authors],
        "owners": p.owners,
        "kits": list(kit_dirs(pack)),
        "subjects": p.aind.subjects,
        "aind_projects": p.aind.project_names,
        "modalities": p.aind.modalities,
        "dataset_key": p.discovery.key,
        "uses": {
            "tables": {
                name: " ".join((t.description or "").split())
                for name, t in p.tables.items()
                if not t.pending
            },
            "entities": list(p.entities),
            "presets": sorted(pack.presets),
        },
        "recipes": recipes,
        "prompts": p.prompts,
    }


def sources(pack: Pack, described: dict[str, Any]) -> list[dict[str, str]]:
    """Collect the files a pack is built from, for reading in full.

    Parameters
    ----------
    pack : Pack
        Loaded pack.
    described : dict
        ``Workbench.describe_project`` output: what the assistant is told about the pack.

    Returns
    -------
    list[dict]
        ``title``, ``group`` (``assistant``, ``pack``, ``recipes``, ``presets``, ``kit``),
        ``path`` (relative, for display), ``language`` (``yaml``, ``markdown``, ``json``) and
        ``text``.
    """
    out = [
        {
            "title": "What the assistant sees",
            "group": "assistant",
            "path": f"describe_project('{pack.project.id}')",
            "language": "json",
            "text": json.dumps(described, indent=2, ensure_ascii=False),
        }
    ]

    def add(group: str, title: str, path: Path, base: Path) -> None:
        """Append one file.

        Parameters
        ----------
        group : str
            Section.
        title : str
            Tab title.
        path : Path
            File.
        base : Path
            Folder the displayed path is relative to.
        """
        language = {".md": "markdown", ".json": "json"}.get(path.suffix, "yaml")
        rel = path.relative_to(base).as_posix()
        out.append({
            "title": title,
            "group": group,
            "path": f"{base.name}/{rel}",
            "language": language,
            "text": path.read_text("utf-8"),
        })

    root = pack.root
    add("pack", "project.yaml", root / "project.yaml", root.parent)
    for name in DOCS:
        if (root / name).is_file():
            add("pack", name, root / name, root.parent)
    for kind in ("recipes", "presets"):
        ids = pack.recipes if kind == "recipes" else pack.presets
        for item_id in sorted(ids):
            found = _source(pack, kind, item_id)
            if found:
                origin, path = found
                base = root.parent if origin == "pack" else path.parents[2]
                add(kind, item_id + ("" if origin == "pack" else f" ({origin})"), path, base)
    for kit, folder in kit_dirs(pack).items():
        for name in ("kit.yaml", "README.md"):
            if (folder / name).is_file():
                add("kit", f"{kit} {name}", folder / name, folder.parent)
    return out
