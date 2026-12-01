"""``ngw atlas``: build and serve the Neuroglancer link atlas."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from neuroglancer_workbench.engine.sources import HttpSource, SourceError, default_cache_dir

from .catalog import FAMILIES, update_catalog
from .embed import embed
from .features import update_features
from .links import update_links
from .store import ASSETS, FEATURES, LINKS, atlas_dir, read_rows

STAGES = ["index", "features", "embed"]


def _families(text: str) -> list[str]:
    """Parse a comma-separated family list.

    Parameters
    ----------
    text : str
        E.g. ``hcr,smartspim``.

    Returns
    -------
    list[str]
        Family names.

    Raises
    ------
    argparse.ArgumentTypeError
        For unknown families.
    """
    names = [t.strip() for t in text.split(",") if t.strip()]
    unknown = [n for n in names if n not in FAMILIES]
    if unknown:
        raise argparse.ArgumentTypeError(f"unknown families {unknown}; known: {sorted(FAMILIES)}")
    return names


def _stamp(label: str, start: float) -> None:
    """Print a stage's elapsed time.

    Parameters
    ----------
    label : str
        What finished.
    start : float
        ``time.monotonic()`` at the start.
    """
    print(f"{label} ({time.monotonic() - start:.1f} s)", flush=True)


def run(args: argparse.Namespace, stages: list[str]) -> int:
    """Run atlas stages in order.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``atlas`` arguments.
    stages : list[str]
        Subset of ``STAGES``.

    Returns
    -------
    int
        0 on success, 1 if DocDB or S3 can't be read.
    """
    from neuroglancer_workbench.app.atlas_page import build_page  # noqa: PLC0415

    directory = atlas_dir(Path(args.out) if args.out else None)
    source = HttpSource(default_cache_dir())
    families = set(args.families)
    try:
        if "index" in stages:
            start = time.monotonic()
            _, fetched = update_catalog(directory, args.families, full=args.full, limit=args.limit)
            _stamp(f"catalog: {fetched} assets fetched from DocDB", start)
        assets = [a for a in read_rows(directory / ASSETS) if a["family"] in families]
        if "index" in stages:
            start = time.monotonic()
            links = update_links(directory, assets, source, workers=args.workers, full=args.full)
            found = sum(1 for r in links if r.get("ng_url"))
            _stamp(f"links: {found} of {len(links)} assets have a view", start)
        links = read_rows(directory / LINKS)
        if "features" in stages:
            start = time.monotonic()
            features = update_features(
                directory,
                assets,
                links,
                source,
                with_thumbs=not args.no_thumbs,
                chunks=HttpSource(None),
                workers=args.workers,
                full=args.full,
            )
            thumbs = sum(1 for r in features if r.get("thumb"))
            _stamp(f"features: {len(features)} assets, {thumbs} thumbnails", start)
        features = read_rows(directory / FEATURES)
        if "embed" in stages:
            start = time.monotonic()
            rows, reducer = embed(directory, assets, links, features)
            page = build_page(directory / "site", rows, reducer)
            _stamp(f"embed: {len(rows)} points ({reducer}) -> {page}", start)
    except SourceError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


def _serve(args: argparse.Namespace) -> int:
    """Serve the atlas page.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed ``atlas serve`` arguments.

    Returns
    -------
    int
        0 after the server stops, 1 if no page has been built.
    """
    from neuroglancer_workbench.app.atlas_page import serve  # noqa: PLC0415

    site = atlas_dir(Path(args.out) if args.out else None) / "site"
    if not (site / "index.html").is_file():
        print(f"error: no atlas page in {site}; run `ngw atlas build` first", file=sys.stderr)
        return 1
    server = serve(site, args.port, args.open)
    try:
        server.serve_forever()
    except KeyboardInterrupt:  # pragma: no cover - interactive stop
        pass
    finally:
        server.server_close()
    return 0


def add_parser(groups: argparse._SubParsersAction) -> None:
    """Add ``ngw atlas`` and its commands.

    Parameters
    ----------
    groups : argparse._SubParsersAction
        The top-level sub-command group.
    """
    atlas = groups.add_parser("atlas", help="build and serve the Neuroglancer link atlas")
    commands = atlas.add_subparsers(dest="command", required=True)
    steps = {
        "build": (STAGES, "index, extract features, embed and write the page"),
        "index": (["index"], "refresh the asset catalog (DocDB) and their views (S3)"),
        "features": (["features"], "compute features and thumbnails for indexed assets"),
        "embed": (["embed"], "compute layouts and write the page"),
    }
    for name, (stages, text) in steps.items():
        cmd = commands.add_parser(name, help=text)
        cmd.add_argument(
            "--families",
            type=_families,
            default=sorted(FAMILIES),
            help=f"comma-separated, from {', '.join(sorted(FAMILIES))} (default: all)",
        )
        cmd.add_argument("--out", help="atlas folder (default: <cache>/ngw-atlas)")
        cmd.add_argument("--full", action="store_true", help="redo everything, not just new assets")
        cmd.add_argument("--limit", type=int, help="first N assets per family (quick runs)")
        cmd.add_argument("--no-thumbs", action="store_true", help="skip thumbnails (block D)")
        cmd.add_argument("--workers", type=int, default=16, help="parallel S3 requests")
        cmd.set_defaults(func=lambda args, stages=stages: run(args, stages))
    serve = commands.add_parser("serve", help="serve the atlas page on localhost")
    serve.add_argument("--out", help="atlas folder (default: <cache>/ngw-atlas)")
    serve.add_argument("--port", type=int, default=8770, help="port (0: any free port)")
    serve.add_argument("--open", action="store_true", help="open the page in a browser")
    serve.set_defaults(func=_serve)
