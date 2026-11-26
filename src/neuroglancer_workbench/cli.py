"""``ngw`` command line: scaffold, validate and list project packs."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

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
