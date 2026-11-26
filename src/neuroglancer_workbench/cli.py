"""``ngw`` command line: scaffold, validate and list project packs."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from pathlib import Path

from neuroglancer_workbench.engine import (
    DirSource,
    EngineError,
    HttpSource,
    SourceError,
    default_cache_dir,
    render_recipe,
)
from neuroglancer_workbench.engine.sources import local_path
from neuroglancer_workbench.packs import PackValidationError, discover_packs, load_pack
from neuroglancer_workbench.packs.models import SLUG_PATTERN

_PROJECT_TEMPLATE = """\
schema_version: "0.1"
id: {id}
name: {name}
description: >
  TODO: what the project is and what data it holds. Run `ngw project inspect` (planned)
  on a real dataset and write down facts here, not guesses.
owners: []
variables: []
discovery:
  adapter: static        # TODO: how datasets are enumerated (catalog, S3 prefix, DocDB, ...)
  key: dataset
  fields: []
assets: {{}}
coordinates:
  units: um
  axes: [z, y, x]
  voxel_size_from: ome_zarr
entities: {{}}
tables: {{}}
"""

_CONTEXT_TEMPLATE = """\
# {name}: dataset context

Facts that recipe authors (people and coding agents) need. Keep each fact checkable.

## Datasets and locations

## Formats and coordinates

## Entities and tables

## Display conventions

## Gotchas
"""

_RECIPE_TEMPLATE = """\
id: overview
description: TODO - the first view scientists want for this project.
status: draft
params:
  dataset: {type: str, description: TODO - which dataset to show.}
build:
  - block: view
    preset: base.view
"""


def _init(args: argparse.Namespace) -> int:
    """Create a new pack skeleton that passes validation.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``project init`` arguments.

    Returns
    -------
    int
        Exit code.
    """
    if not re.match(SLUG_PATTERN, args.id):
        print(f"error: pack id '{args.id}' must be a lowercase slug ({SLUG_PATTERN})")
        return 2
    root = Path(args.dir) / args.id
    if root.exists():
        print(f"error: {root} already exists")
        return 1
    for sub in ("presets", "recipes", "reviews", "fixtures", "evals"):
        (root / sub).mkdir(parents=True)
        (root / sub / ".gitkeep").touch()
    name = json.dumps(args.name or args.id)  # a quoted YAML scalar, whatever the name contains
    (root / "project.yaml").write_text(
        _PROJECT_TEMPLATE.format(id=args.id, name=name), encoding="utf-8"
    )
    (root / "CONTEXT.md").write_text(
        _CONTEXT_TEMPLATE.format(name=args.name or args.id), encoding="utf-8"
    )
    (root / "recipes" / "overview.yaml").write_text(_RECIPE_TEMPLATE, encoding="utf-8")
    print(f"created {root}; next: describe the data in project.yaml, then run")
    print(f"  ngw project validate {root}")
    return 0


def _targets(args: argparse.Namespace) -> list[Path]:
    """Return the pack directories a command should act on.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments with ``packs`` and ``dir``.

    Returns
    -------
    list[Path]
        Explicit packs if given, otherwise every pack under ``--dir``.
    """
    return [Path(p) for p in args.packs] if args.packs else discover_packs(Path(args.dir))


def _validate(args: argparse.Namespace) -> int:
    """Validate packs and print a summary or the issues.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``project validate`` arguments.

    Returns
    -------
    int
        0 if every pack is valid, 1 otherwise.
    """
    targets = _targets(args)
    if not targets:
        print(f"no packs found under {args.dir}")
        return 1
    failed = 0
    for root in targets:
        try:
            pack = load_pack(root)
        except PackValidationError as err:
            failed += 1
            print(f"FAIL {err}")
            continue
        print(
            f"ok   {pack.project.id}: {len(pack.recipes)} recipe(s), "
            f"{len(pack.presets)} preset(s), {len(pack.reviews)} review schema(s)"
        )
    return 1 if failed else 0


def _list(args: argparse.Namespace) -> int:
    """List packs and their recipes with status.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``project list`` arguments.

    Returns
    -------
    int
        0 if every pack loads, 1 otherwise.
    """
    code = 0
    for root in _targets(args):
        try:
            pack = load_pack(root)
        except PackValidationError:
            print(f"{root.name}: invalid (run `ngw project validate {root}`)")
            code = 1
            continue
        print(f"{pack.project.id}: {pack.project.name}")
        for recipe in pack.recipes.values():
            print(
                f"  {recipe.id:<24} {recipe.status:<8} {recipe.description.strip().splitlines()[0]}"
            )
    return code


def _pack_root(args: argparse.Namespace) -> Path:
    """Resolve a pack argument given as a directory or as an id under ``--dir``.

    Parameters
    ----------
    args : argparse.Namespace
        Arguments with ``pack`` and ``dir``.

    Returns
    -------
    Path
        Pack directory.
    """
    given = Path(args.pack)
    return given if (given / "project.yaml").exists() else Path(args.dir) / args.pack


def _render(args: argparse.Namespace) -> int:
    """Render a recipe and print its link (or JSON).

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``recipe render`` arguments.

    Returns
    -------
    int
        0 on success, 1 on failure.
    """
    params = {}
    for item in args.param:
        key, sep, value = item.partition("=")
        if not sep:
            print(f"error: parameter '{item}' must look like name=value", file=sys.stderr)
            return 2
        params[key.strip()] = value.strip()
    try:
        pack = load_pack(_pack_root(args))
        root = pack.root / "fixtures" / "data"
        source = (
            DirSource(root)
            if args.offline
            else HttpSource(default_cache_dir(), refresh=args.refresh)
        )
        view = render_recipe(pack, args.recipe, params, source)
    except (PackValidationError, EngineError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if args.json:
        out = {
            "url": view.url,
            "warnings": view.warnings,
            "ran_with": view.ran_with,
            "state": view.state,
        }
        print(json.dumps(out, indent=1))
    else:
        print(view.url)
        for warning in view.warnings:
            print(f"warning: {warning}", file=sys.stderr)
    return 0


def _fetch_fixture(args: argparse.Namespace) -> int:
    """Copy remote files into a pack's fixtures, optionally keeping only some CSV rows.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``project fetch-fixture`` arguments.

    Returns
    -------
    int
        0 on success, 1 on failure.
    """
    root = _pack_root(args) / "fixtures" / "data"
    source = HttpSource(default_cache_dir())
    keep = None
    if args.rows:
        column, _, values = args.rows.partition("=")
        keep = (column, {v.strip() for v in values.split(",")})
    for url in args.urls:
        try:
            data = source.read_bytes(url)
            target = root / local_path(url)
        except SourceError as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
        if keep and url.endswith(".csv"):
            reader = csv.DictReader(io.StringIO(data.decode("utf-8")))
            out = io.StringIO()
            writer = csv.DictWriter(out, fieldnames=reader.fieldnames, lineterminator="\n")
            writer.writeheader()
            writer.writerows(r for r in reader if r.get(keep[0]) in keep[1])
            data = out.getvalue().encode("utf-8")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        print(f"wrote {target} ({len(data)} bytes)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the ``ngw`` argument parser.

    Returns
    -------
    argparse.ArgumentParser
        The parser.
    """
    parser = argparse.ArgumentParser(prog="ngw", description="Neuroglancer workbench tools.")
    groups = parser.add_subparsers(dest="group", required=True)
    project = groups.add_parser("project", help="work with project packs")
    commands = project.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", help="create a new pack skeleton")
    init.add_argument("id", help="pack id (lowercase slug)")
    init.add_argument("--name", help="human-readable project name")
    init.add_argument("--dir", default="projects", help="directory holding packs")
    init.set_defaults(func=_init)

    for name, func, text in (
        ("validate", _validate, "validate packs (contract tier 1)"),
        ("list", _list, "list packs and their recipes"),
    ):
        cmd = commands.add_parser(name, help=text)
        cmd.add_argument("packs", nargs="*", help="pack directories (default: all under --dir)")
        cmd.add_argument("--dir", default="projects", help="directory holding packs")
        cmd.set_defaults(func=func)

    fetch = commands.add_parser("fetch-fixture", help="copy remote files into a pack's fixtures")
    fetch.add_argument("pack", help="pack id or directory")
    fetch.add_argument("urls", nargs="+", help="s3:// or https:// URLs")
    fetch.add_argument("--rows", help="for CSVs, keep only rows where column=v1,v2,…")
    fetch.add_argument("--dir", default="projects", help="directory holding packs")
    fetch.set_defaults(func=_fetch_fixture)

    recipe = groups.add_parser("recipe", help="render view recipes")
    recipe_cmds = recipe.add_subparsers(dest="command", required=True)
    render = recipe_cmds.add_parser("render", help="render a recipe to a Neuroglancer link")
    render.add_argument("pack", help="pack id or directory")
    render.add_argument("recipe", help="recipe id")
    render.add_argument(
        "-p", "--param", action="append", default=[], help="name=value (lists: a,b,c)"
    )
    render.add_argument("--offline", action="store_true", help="read only the pack's fixtures")
    render.add_argument("--refresh", action="store_true", help="re-fetch data, ignoring the cache")
    render.add_argument("--json", action="store_true", help="print state, warnings and provenance")
    render.add_argument("--dir", default="projects", help="directory holding packs")
    render.set_defaults(func=_render)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the ``ngw`` command line.

    Parameters
    ----------
    argv : list[str] or None
        Arguments; defaults to ``sys.argv[1:]``.

    Returns
    -------
    int
        Exit code.
    """
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
