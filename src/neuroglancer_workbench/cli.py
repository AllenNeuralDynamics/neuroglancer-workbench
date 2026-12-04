"""``ngw`` command line: scaffold, validate and list project packs."""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any

from neuroglancer_workbench.atlas import cli as atlas_cli
from neuroglancer_workbench.engine import (
    DirSource,
    EngineError,
    HttpSource,
    SourceError,
    View,
    default_cache_dir,
    render_recipe,
)
from neuroglancer_workbench.engine.discovery import discover
from neuroglancer_workbench.engine.sources import local_path
from neuroglancer_workbench.packs import PackValidationError, discover_packs, load_pack
from neuroglancer_workbench.packs.models import SLUG_PATTERN
from neuroglancer_workbench.viewers import (
    STORE_ENV,
    LinkError,
    LiveViewer,
    ViewerError,
    expand_link,
    share_link,
    store_from_env,
    summarize,
)
from neuroglancer_workbench.viewers.live import DEFAULT_BIND
from neuroglancer_workbench.workbench import PACKS_ENV, Workbench, default_packs_dir

_PROJECT_TEMPLATE = """\
schema_version: "0.1"
id: {id}
name: {name}
description: >
  TODO: what the project is and what data it holds. Run `ngw project inspect` on the
  project or its subjects and write down facts here, not guesses.
owners: []
authors: []              # GitHub handles of whoever wrote and reviewed the recipes
prompts: []              # example requests to the assistant that use the recipes
variables: []
discovery:
  adapter: static        # TODO: ophys_mfish_catalog, aind_docdb or static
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
DIR_HELP = (
    f"directory holding packs (default: ${PACKS_ENV}, ./projects, or projects/ in a "
    "neuroglancer-workbench-packs checkout beside this one)"
)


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


def _render_view(args: argparse.Namespace) -> View | int:
    """Render the recipe named by CLI arguments (shared by ``recipe render`` and ``view``).

    Parameters
    ----------
    args : argparse.Namespace
        Arguments with ``pack``, ``recipe``, ``param``, ``offline``, ``refresh`` and ``dir``.

    Returns
    -------
    View or int
        The view, or an exit code after printing the error.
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
        return render_recipe(pack, args.recipe, params, source)
    except (PackValidationError, EngineError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


def _render(args: argparse.Namespace) -> int:
    """Render a recipe and print its link (or JSON).

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``recipe render`` arguments.

    Returns
    -------
    int
        0 on success, 1 or 2 on failure.
    """
    view = _render_view(args)
    if isinstance(view, int):
        return view
    warnings = list(view.warnings)
    url = view.url
    if args.share:
        try:
            store = store_from_env()
        except LinkError as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
        if store is None:
            warnings.append(f"{STORE_ENV} is not set, so the link carries the state inline")
        else:
            link = share_link(view.state, store, provenance=view.ran_with)
            url = link.url
            warnings += link.warnings
    if args.json:
        out = {"url": url, "warnings": warnings, "ran_with": view.ran_with, "state": view.state}
        print(json.dumps(out, indent=1))
    else:
        print(url)
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
    return 0


def _expand(args: argparse.Namespace) -> int:
    """Print the state behind a Neuroglancer link, summarized or in full.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``link expand`` arguments.

    Returns
    -------
    int
        0 on success, 1 on failure.
    """
    try:
        state, pointer = expand_link(args.url, HttpSource(default_cache_dir()))
    except LinkError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    out = state if args.json else {"pointer": pointer, **summarize(state)}
    print(json.dumps(out, indent=1))
    return 0


def _mcp(args: argparse.Namespace) -> int:
    """Serve the workbench over MCP until the client disconnects.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``mcp`` arguments.

    Returns
    -------
    int
        0 on a clean exit, 1 if the link store setting is invalid.
    """
    from neuroglancer_workbench.server import serve  # noqa: PLC0415 - needs the mcp extra

    try:
        workbench = _session(args)
    except LinkError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    app = None
    if args.app is not None:
        from neuroglancer_workbench.app.server import AppServer  # noqa: PLC0415

        site = _atlas_dir(args.atlas) / "site"
        app = AppServer(workbench, site, port=args.app, chat=_chat(args, workbench)).start()
        print(f"workbench app: {app.url}", file=sys.stderr)  # stdout carries MCP
    try:
        serve(workbench, args.transport)
    finally:
        if app is not None:
            app.close()
    return 0


def _atlas_dir(folder: str | None) -> Path:
    """Return the atlas folder.

    Parameters
    ----------
    folder : str or None
        Atlas folder (``--atlas``); defaults to ``<cache>/ngw-atlas``.

    Returns
    -------
    Path
        The folder (its page is in ``site/``).
    """
    return Path(folder) if folder else default_cache_dir() / "ngw-atlas"


def _session(args: argparse.Namespace) -> Workbench:
    """Make the workbench for ``app`` or ``mcp``.

    Parameters
    ----------
    args : argparse.Namespace
        Arguments with ``packs`` and ``atlas``; ``bind`` and ``viewer_port`` (``app``) place the
        live viewer, so other machines can reach it when the app serves on ``0.0.0.0``.

    Returns
    -------
    Workbench
        The session; raises ``LinkError`` for a bad link store setting.
    """
    packs = Path(args.packs) if args.packs else None
    bind, port = getattr(args, "bind", DEFAULT_BIND), getattr(args, "viewer_port", 0)
    public = getattr(args, "viewer_public_url", None)
    return Workbench(
        packs,
        atlas_dir=_atlas_dir(args.atlas),
        viewer_factory=lambda: LiveViewer(bind, port, public_url=public),
    )


def _chat(args: argparse.Namespace, workbench: Workbench) -> Any:  # noqa: ANN401
    """Make the app's chat agent, with the API key from the environment or a ``.env`` file.

    Parameters
    ----------
    args : argparse.Namespace
        Arguments with ``env_file`` and ``key_env``.
    workbench : Workbench
        The session.

    Returns
    -------
    ChatAgent
        The agent.
    """
    from neuroglancer_workbench.app.chat import ChatAgent  # noqa: PLC0415

    agent = ChatAgent(workbench, env_file=Path(args.env_file), key_env=args.key_env)
    agent.warm()
    return agent


def _app(args: argparse.Namespace) -> int:
    """Serve the workbench app (live viewer, atlas and chat) until interrupted.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``app`` arguments.

    Returns
    -------
    int
        0 after the server stops, 1 if the link store setting is invalid.
    """
    if args.export:
        from neuroglancer_workbench.app import static  # noqa: PLC0415

        packs = Path(args.packs) if args.packs else None
        done = static.export(
            Path(args.export), Workbench(packs), args.atlas_url or static.ATLAS_URL
        )
        print(f"static app: {args.export} ({done['projects']} projects)")
        return 0
    from neuroglancer_workbench.app.server import AppServer  # noqa: PLC0415

    try:
        workbench = _session(args)
    except LinkError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    site = _atlas_dir(args.atlas) / "site"
    if args.login:

        def new_session() -> tuple[Workbench, Any]:
            """Give a user who logs in their own workbench (and live viewer) and chat.

            Returns
            -------
            tuple
                The workbench and its chat agent.
            """
            mine = _session(args)
            return mine, _chat(args, mine)

        app = AppServer(workbench, site, args.bind, args.port, new_session=new_session)
    else:
        app = AppServer(workbench, site, args.bind, args.port, chat=_chat(args, workbench))
    print(f"workbench app: {app.url}", flush=True)
    app.serve_forever(open_browser=args.open)
    return 0


def _eval_run(args: argparse.Namespace) -> int:
    """Run eval cases and write results and a report.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``eval run`` arguments.

    Returns
    -------
    int
        0 if every run passed, 1 if any failed, 2 if the cases are invalid, 3 if a model
        can't be used (bad key, no credit).
    """
    import asyncio  # noqa: PLC0415
    import logging  # noqa: PLC0415

    from neuroglancer_workbench import evals  # noqa: PLC0415 - needs the evals extra

    for noisy in ("httpx", "httpx2", "mcp"):  # request lines and expected tool errors
        logging.getLogger(noisy).setLevel(logging.CRITICAL)

    packs = Path(args.dir)
    paths = [Path(p) for p in args.cases] or [p / "evals" for p in discover_packs(packs)]
    try:
        cases = evals.load_cases([p for p in paths if p.exists()])
    except evals.CaseError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    if args.only:
        pick = re.compile(args.only)
        cases = [
            c for c in cases if pick.search(f"{c.project}/{c.id}") or any(map(pick.search, c.tags))
        ]
    if not cases:
        print("error: no cases selected", file=sys.stderr)
        return 2
    names = [m.strip() for m in args.models.split(",") if m.strip()]
    if any(n != "scripted" for n in names):
        evals.load_env_key(Path(args.env_file), args.key_env)
    factories = [
        evals.ScriptedModel if n == "scripted" else (lambda _case, n=n: evals.AnthropicModel(n))
        for n in names
    ]

    def progress(result: evals.Result) -> None:
        """Print one line per finished run.

        Parameters
        ----------
        result : evals.Result
            The run.
        """
        mark = "PASS" if result.passed else "FAIL"
        detail = "" if result.passed else "  " + "; ".join(result.failures)[:300]
        print(
            f"{mark} {result.model:<20} {result.case:<32} {result.seconds:6.1f}s{detail}",
            flush=True,
        )

    print(f"{len(cases)} cases x {len(names)} models x {args.repeat}", flush=True)
    try:
        results = asyncio.run(
            evals.run_matrix(
                cases, factories, packs, args.repeat, args.offline, args.concurrency, progress
            )
        )
    except evals.FatalModelError as err:
        print(f"error: stopped: {err}", file=sys.stderr)
        return 3
    out = Path(args.out) if args.out else Path("evals/results") / time.strftime("%Y%m%d-%H%M%S")
    jsonl, report = evals.write_results(results, out)
    print(f"\n{evals.report_markdown(results, details=False)}\nwrote {jsonl} and {report}")
    return 0 if all(r.passed for r in results) else 1


def _eval_report(args: argparse.Namespace) -> int:
    """Print the report for saved results, or rewrite its ``report.md``.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``eval report`` arguments.

    Returns
    -------
    int
        Always 0.
    """
    from neuroglancer_workbench import evals  # noqa: PLC0415
    from neuroglancer_workbench.evals.shots import load_shots  # noqa: PLC0415

    paths = [Path(p) for p in args.results]
    results = [r for path in paths for r in evals.read_results(path)]
    text = evals.report_markdown(results, load_shots(paths[0].parent))
    if args.write:
        (paths[0].parent / "report.md").write_text(text, encoding="utf-8")
        print(f"wrote {paths[0].parent / 'report.md'}")
    else:
        print(text)
    return 0


def _eval_shots(args: argparse.Namespace) -> int:
    """Screenshot the views eval runs ended with, then rewrite the report with them.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``eval shots`` arguments.

    Returns
    -------
    int
        0 if at least one view was captured, 1 otherwise.
    """
    from neuroglancer_workbench import evals  # noqa: PLC0415
    from neuroglancer_workbench.evals.shots import take_screenshots  # noqa: PLC0415

    path = Path(args.results)
    results = evals.read_results(path)
    width, height = (int(v) for v in args.size.lower().split("x"))
    try:
        viewer = LiveViewer(args.bind, args.port)
    except ViewerError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(f"viewer: {viewer.url}  (open it in a browser and keep the tab visible)", flush=True)
    if args.open:
        webbrowser.open(viewer.url)

    def progress(case: str, error: str | None) -> None:
        """Print one line per case.

        Parameters
        ----------
        case : str
            Case.
        error : str or None
            Why it failed, or None.
        """
        print(f"{'FAIL' if error else 'shot'} {case}{'  ' + error if error else ''}", flush=True)

    index = take_screenshots(
        results,
        path.parent,
        viewer,
        (width, height),
        args.prefer,
        timeout=args.timeout,
        on_shot=progress,
        redo=args.redo,
    )
    report = path.parent / "report.md"
    report.write_text(evals.report_markdown(results, index), encoding="utf-8")
    print(f"{len(index)} screenshots; wrote {report}")
    return 0 if index else 1


def _wait_forever() -> None:
    """Block until Ctrl+C."""
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


def _view_state(args: argparse.Namespace) -> tuple[dict[str, Any], list[str]] | int:
    """Get the state named by CLI arguments: a recipe (PACK RECIPE -p ...) or ``--link``.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``view`` or ``shot`` arguments.

    Returns
    -------
    tuple or int
        ``(state, warnings)``, or an exit code after printing the error.
    """
    if args.link:
        try:
            state, _ = expand_link(args.link, HttpSource(default_cache_dir()))
        except LinkError as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
        return state, []
    if args.pack and args.recipe:
        view = _render_view(args)
        if isinstance(view, int):
            return view
        return view.state, view.warnings
    print("error: give PACK RECIPE, or --link URL", file=sys.stderr)
    return 2


def _shot(args: argparse.Namespace) -> int:
    """Screenshot a recipe or link in headless Chrome, giving up after a timeout.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``shot`` arguments.

    Returns
    -------
    int
        0 when the view loaded, 4 when it timed out (the screenshot is still written),
        1 or 2 on failure.
    """
    from neuroglancer_workbench.viewers.headless import capture_isolated  # noqa: PLC0415

    got = _view_state(args)
    if isinstance(got, int):
        return got
    state, warnings = got
    width, height = (int(v) for v in args.size.lower().split("x"))
    try:
        viewer = LiveViewer(DEFAULT_BIND, 0)
        viewer.show(state)
        info = capture_isolated(
            viewer.url, Path(args.out), (width, height), args.timeout, channel=args.browser
        )
    except ViewerError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(json.dumps({**info, "warnings": warnings}, indent=1))
    return 0 if info["ready"] else 4


def _view(args: argparse.Namespace) -> int:
    """Serve a recipe (or an existing link) in a live viewer until Ctrl+C.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``view`` arguments.

    Returns
    -------
    int
        0 on success, 1 or 2 on failure.
    """
    got = _view_state(args)
    if isinstance(got, int):
        return got
    state, warnings = got
    try:
        viewer = LiveViewer(args.bind, args.port)
    except ViewerError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    viewer.show(state)
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print(f"viewer: {viewer.url}  (Ctrl+C to stop)", flush=True)
    if args.open:
        webbrowser.open(viewer.url)
    _wait_forever()
    return 0


def _inspect(args: argparse.Namespace) -> int:
    """Summarize what DocDB holds for a project or subjects.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``project inspect`` arguments.

    Returns
    -------
    int
        0 on success, 1 if DocDB can't be read, 2 without a project or subject.
    """
    from neuroglancer_workbench import onboarding  # noqa: PLC0415

    projects, subjects = list(args.project_name), list(args.subject)
    if args.pack:
        try:
            aind = load_pack(_pack_root(args)).project.aind
        except PackValidationError as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
        projects += aind.project_names
        subjects += aind.subjects
    try:
        summary = onboarding.inventory(HttpSource(default_cache_dir()), projects, subjects)
    except ValueError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    except SourceError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=1) if args.json else onboarding.markdown(summary, args.names))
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
    urls = list(args.urls)
    if args.discover:
        # Record what the pack's discovery reads (e.g. DocDB queries), to replay offline.
        seen: list[str] = []

        class Recorder:
            """Pass reads through, noting each URL."""

            def read_bytes(self, url: str) -> bytes:
                """Read and note a URL.

                Parameters
                ----------
                url : str
                    URL.

                Returns
                -------
                bytes
                    Content.
                """
                seen.append(url)
                return source.read_bytes(url)

        try:
            spec = load_pack(_pack_root(args)).project.discovery
            discover(Recorder(), spec, args.discover)
        except (PackValidationError, SourceError) as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
        urls += seen
    if not urls:
        print("error: give URLs or --discover KEY", file=sys.stderr)
        return 2
    keep = None
    if args.rows:
        column, _, values = args.rows.partition("=")
        keep = (column, {v.strip() for v in values.split(",")})
    for url in urls:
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
    init.add_argument("--dir", help=DIR_HELP)
    init.set_defaults(func=_init)

    for name, func, text in (
        ("validate", _validate, "validate packs (contract tier 1)"),
        ("list", _list, "list packs and their recipes"),
    ):
        cmd = commands.add_parser(name, help=text)
        cmd.add_argument("packs", nargs="*", help="pack directories (default: all under --dir)")
        cmd.add_argument("--dir", help=DIR_HELP)
        cmd.set_defaults(func=func)

    fetch = commands.add_parser("fetch-fixture", help="copy remote files into a pack's fixtures")
    fetch.add_argument("pack", help="pack id or directory")
    fetch.add_argument("urls", nargs="*", help="s3:// or https:// URLs")
    fetch.add_argument("--discover", metavar="KEY", help="also record discovery reads for KEY")
    fetch.add_argument("--rows", help="for CSVs, keep only rows where column=v1,v2,…")
    fetch.add_argument("--dir", help=DIR_HELP)
    fetch.set_defaults(func=_fetch_fixture)

    inspect = commands.add_parser(
        "inspect", help="summarize DocDB records of a project or subjects (onboarding)"
    )
    inspect.add_argument(
        "--project-name",
        action="append",
        default=[],
        help="data_description.project_name, e.g. OpenScope (repeatable)",
    )
    inspect.add_argument("--subject", action="append", default=[], help="subject id (repeatable)")
    inspect.add_argument("--pack", help="use a pack's aind.project_names and aind.subjects")
    inspect.add_argument("--dir", help=DIR_HELP)
    inspect.add_argument("--names", action="store_true", help="list every asset name")
    inspect.add_argument("--json", action="store_true", help="print the full summary as JSON")
    inspect.set_defaults(func=_inspect)

    recipe = groups.add_parser("recipe", help="render view recipes")
    recipe_cmds = recipe.add_subparsers(dest="command", required=True)
    render = recipe_cmds.add_parser("render", help="render a recipe to a Neuroglancer link")
    _recipe_args(render, required=True)
    render.add_argument("--json", action="store_true", help="print state, warnings and provenance")
    render.add_argument(
        "--share", action="store_true", help=f"short link via the state store (${STORE_ENV})"
    )
    render.set_defaults(func=_render)

    link = groups.add_parser("link", help="work with Neuroglancer links")
    link_cmds = link.add_subparsers(dest="command", required=True)
    expand = link_cmds.add_parser("expand", help="show the state behind a link")
    expand.add_argument("url", help="Neuroglancer link (inline or #!s3://… pointer)")
    expand.add_argument("--json", action="store_true", help="print the full state")
    expand.set_defaults(func=_expand)

    view = groups.add_parser("view", help="open a recipe or a link in a live viewer")
    _recipe_args(view, required=False)
    view.add_argument("--link", help="open an existing Neuroglancer link instead of a recipe")
    view.add_argument(
        "--bind", default=DEFAULT_BIND, help="address to serve on (0.0.0.0 for remote)"
    )
    view.add_argument("--port", type=int, default=0, help="port (default: any free port)")
    view.add_argument("--open", action="store_true", help="open the viewer in a browser")
    view.set_defaults(func=_view)

    shot = groups.add_parser(
        "shot", help="screenshot a recipe or a link in headless Chrome (time-limited)"
    )
    _recipe_args(shot, required=False)
    shot.add_argument("--link", help="screenshot an existing Neuroglancer link instead")
    shot.add_argument("--out", default="shot.png", help="PNG to write")
    shot.add_argument("--size", default="1200x800", help="window size, WIDTHxHEIGHT")
    shot.add_argument(
        "--timeout", type=float, default=90.0, help="seconds to wait for the data to load"
    )
    shot.add_argument(
        "--browser", default="chrome", choices=["chrome", "msedge"], help="installed browser"
    )
    shot.set_defaults(func=_shot)

    mcp = groups.add_parser("mcp", help="run the MCP server (stdio) for coding agents")
    mcp.add_argument("--packs", help=DIR_HELP)
    mcp.add_argument(
        "--transport", choices=["stdio", "streamable-http"], default="stdio", help="MCP transport"
    )
    mcp.add_argument(
        "--app",
        type=int,
        nargs="?",
        const=8771,
        metavar="PORT",
        help="also serve the workbench app, sharing the agent's viewer (default port 8771)",
    )
    mcp.add_argument("--atlas", help="atlas folder for the app (default: <cache>/ngw-atlas)")
    _key_args(mcp)
    mcp.set_defaults(func=_mcp)

    app = groups.add_parser("app", help="serve the workbench app: live viewer and atlas tabs")
    app.add_argument("--packs", help=DIR_HELP)
    app.add_argument("--atlas", help="atlas folder (default: <cache>/ngw-atlas)")
    app.add_argument(
        "--bind", default=DEFAULT_BIND, help="address to serve on (0.0.0.0 for remote users)"
    )
    app.add_argument("--port", type=int, default=8771, help="port (0: any free port)")
    app.add_argument(
        "--viewer-port",
        type=int,
        default=0,
        help="live Neuroglancer viewer port (0: any free port)",
    )
    app.add_argument(
        "--viewer-public-url",
        default=os.environ.get("NGW_VIEWER_PUBLIC_URL"),
        help="base URL browsers reach the viewer at behind a reverse proxy, e.g. http://vm:8080 "
        "(default: $NGW_VIEWER_PUBLIC_URL)",
    )
    app.add_argument("--open", action="store_true", help="open the app in a browser")
    app.add_argument(
        "--login",
        action="store_true",
        help="shared server: ask each visitor for a name (no password) and give each their own "
        "viewer and chat",
    )
    app.add_argument(
        "--export",
        metavar="DIR",
        help="write the app as a static site (GitHub Pages) to DIR instead of serving it",
    )
    app.add_argument("--atlas-url", help="published atlas the static site reads (default: scratch)")
    _key_args(app)
    app.set_defaults(func=_app)

    evals = groups.add_parser("eval", help="evaluate models driving the MCP tools")
    eval_cmds = evals.add_subparsers(dest="command", required=True)
    run = eval_cmds.add_parser("run", help="run eval cases with one or more models")
    run.add_argument(
        "cases", nargs="*", help="case files or folders (default: every pack's evals/ folder)"
    )
    run.add_argument(
        "--models",
        default="scripted",
        help="comma-separated: scripted, haiku, sonnet, opus, fable or a model id",
    )
    run.add_argument("--only", help="regex on <pack>/<case id> or tags to select cases")
    run.add_argument("--repeat", type=int, default=1, help="runs per case and model")
    run.add_argument("--concurrency", type=int, default=4, help="runs in flight at once")
    run.add_argument("--offline", action="store_true", help="read only the packs' fixtures")
    run.add_argument("--dir", help=DIR_HELP)
    run.add_argument("--env-file", default=".env", help=".env file holding the API key")
    run.add_argument(
        "--key-env", default="ANTHROPIC_API_KEY", help="variable holding the Anthropic API key"
    )
    run.add_argument("--out", help="output folder (default: evals/results/<time>)")
    run.set_defaults(func=_eval_run)
    report = eval_cmds.add_parser("report", help="re-render the report from results.jsonl")
    report.add_argument("results", nargs="+", help="results.jsonl files (combined)")
    report.add_argument(
        "--write", action="store_true", help="rewrite report.md beside the first results file"
    )
    report.set_defaults(func=_eval_report)
    shots = eval_cmds.add_parser(
        "shots", help="screenshot each case's final view in a live viewer, for the report"
    )
    shots.add_argument("results", help="results.jsonl")
    shots.add_argument("--prefer", help="take views from this model when it passed (substring)")
    shots.add_argument("--size", default="960x600", help="image size, WIDTHxHEIGHT")
    shots.add_argument("--timeout", type=float, default=120.0, help="seconds per screenshot")
    shots.add_argument("--bind", default=DEFAULT_BIND, help="address to serve on")
    shots.add_argument("--port", type=int, default=0, help="port (default: any free port)")
    shots.add_argument("--open", action="store_true", help="open the viewer in a browser")
    shots.add_argument(
        "--redo", action="store_true", help="recapture cases that already have a screenshot"
    )
    shots.set_defaults(func=_eval_shots)
    atlas_cli.add_parser(groups)
    return parser


def _key_args(cmd: argparse.ArgumentParser) -> None:
    """Add the options that find the chat's Anthropic API key.

    Parameters
    ----------
    cmd : argparse.ArgumentParser
        Sub-command parser.
    """
    cmd.add_argument("--env-file", default=".env", help="chat: .env file holding the API key")
    cmd.add_argument(
        "--key-env", default="ANTHROPIC_API_KEY", help="chat: variable holding the API key"
    )


def _recipe_args(cmd: argparse.ArgumentParser, required: bool) -> None:
    """Add the arguments that select and parameterize a recipe.

    Parameters
    ----------
    cmd : argparse.ArgumentParser
        Sub-command parser.
    required : bool
        Whether PACK and RECIPE are required.
    """
    nargs = None if required else "?"
    cmd.add_argument("pack", nargs=nargs, help="pack id or directory")
    cmd.add_argument("recipe", nargs=nargs, help="recipe id")
    cmd.add_argument("-p", "--param", action="append", default=[], help="name=value (lists: a,b,c)")
    cmd.add_argument("--offline", action="store_true", help="read only the pack's fixtures")
    cmd.add_argument("--refresh", action="store_true", help="re-fetch data, ignoring the cache")
    cmd.add_argument("--dir", help=DIR_HELP)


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
    if getattr(args, "dir", "") is None:
        args.dir = str(default_packs_dir())
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
