"""Where the atlas keeps its tables, and how they are read and written (Parquet via DuckDB)."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeVar

import duckdb

from neuroglancer_workbench.engine.sources import default_cache_dir

T = TypeVar("T")
R = TypeVar("R")
ASSETS = "assets.parquet"
LINKS = "links.parquet"
FEATURES = "features.parquet"
ATLAS = "atlas.parquet"


def atlas_dir(root: Path | None = None) -> Path:
    """Return (and create) the atlas directory.

    Parameters
    ----------
    root : Path or None
        Explicit directory; defaults to ``<cache>/ngw-atlas``.

    Returns
    -------
    Path
        The directory.
    """
    path = Path(root) if root else default_cache_dir() / "ngw-atlas"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _nested(value: Any) -> bool:  # noqa: ANN401
    """Return whether a value is a dict or a list holding containers.

    Parameters
    ----------
    value : Any
        Cell value.

    Returns
    -------
    bool
        True for values stored as JSON text.
    """
    if isinstance(value, dict):
        return True
    return isinstance(value, (list, tuple)) and any(
        isinstance(v, (dict, list, tuple)) for v in value
    )


def write_rows(path: Path, rows: list[dict[str, Any]], json_columns: Iterable[str] = ()) -> None:
    """Write rows to a Parquet file atomically.

    A column named in ``json_columns``, or holding a dict or nested list in any row, is stored
    as JSON text in every row, so columns keep one type. Every row gets every column (missing
    ones are null).

    Parameters
    ----------
    path : Path
        Target ``.parquet`` file.
    rows : list[dict]
        Rows.
    json_columns : Iterable[str]
        Columns always stored as JSON text.
    """
    columns = list(dict.fromkeys(k for row in rows for k in row))
    as_json = set(json_columns) | {c for c in columns if any(_nested(row.get(c)) for row in rows)}

    def cell(row: dict[str, Any], column: str) -> Any:  # noqa: ANN401
        """Return a row's value for the file.

        Parameters
        ----------
        row : dict
            Row.
        column : str
            Column.

        Returns
        -------
        Any
            The value, as JSON text in JSON columns (text already there is kept).
        """
        value = row.get(column)
        if column in as_json and value is not None and not isinstance(value, str):
            return json.dumps(value, sort_keys=True)
        return list(value) if isinstance(value, tuple) else value

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, ndjson = tempfile.mkstemp(dir=path.parent, suffix=".ndjson")
    tmp = path.with_name(path.name + ".partial")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            for row in rows:
                out.write(json.dumps({c: cell(row, c) for c in columns}) + "\n")
        con = duckdb.connect()
        if rows:
            con.execute(
                f"COPY (SELECT * FROM read_json('{_sql_path(ndjson)}', "
                f"format='newline_delimited', sample_size=-1)) "
                f"TO '{_sql_path(tmp)}' (FORMAT parquet)"
            )
        else:
            con.execute(
                f"COPY (SELECT NULL AS empty WHERE false) TO '{_sql_path(tmp)}' (FORMAT parquet)"
            )
        con.close()
        os.replace(tmp, path)
    finally:
        Path(ndjson).unlink(missing_ok=True)


def _sql_path(path: Path | str) -> str:
    """Quote a file path for a DuckDB string literal.

    Parameters
    ----------
    path : Path or str
        File path.

    Returns
    -------
    str
        Path with forward slashes and doubled single quotes.
    """
    return str(path).replace("\\", "/").replace("'", "''")


def read_rows(path: Path) -> list[dict[str, Any]]:
    """Read a Parquet table written by ``write_rows``.

    Parameters
    ----------
    path : Path
        ``.parquet`` file; a missing file reads as no rows.

    Returns
    -------
    list[dict]
        Rows.
    """
    if not Path(path).is_file():
        return []
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    table = f"read_parquet('{_sql_path(path)}')"
    columns = []
    for name, kind, *_ in con.execute(f"DESCRIBE SELECT * FROM {table}").fetchall():
        quoted = '"' + name.replace('"', '""') + '"'
        if kind.startswith("TIMESTAMP"):
            # Times stay text, as DocDB writes them (Python has no tz database on Windows).
            quoted = f"strftime(CAST({quoted} AS TIMESTAMP), '%Y-%m-%dT%H:%M:%S.%gZ') AS {quoted}"
        elif kind == "DATE":
            quoted = f"CAST({quoted} AS VARCHAR) AS {quoted}"
        columns.append(quoted)
    cursor = con.execute(f"SELECT {', '.join(columns)} FROM {table}")
    names = [d[0] for d in cursor.description]
    rows = [dict(zip(names, values)) for values in cursor.fetchall()]
    con.close()
    return rows


def loads(value: Any, default: Any = None) -> Any:  # noqa: ANN401
    """Parse a JSON text cell written for a dict or nested list.

    Parameters
    ----------
    value : Any
        Cell value.
    default : Any
        Returned for null cells.

    Returns
    -------
    Any
        Parsed value, or the value itself when it isn't text.
    """
    if value is None:
        return default
    return json.loads(value) if isinstance(value, str) else value


def parallel(
    fn: Callable[[T], R], items: Iterable[T], workers: int, progress: str | None = None
) -> Iterator[R]:
    """Map a function over items with threads, yielding results in order.

    Parameters
    ----------
    fn : Callable
        Function of one item.
    items : Iterable
        Items.
    workers : int
        Threads; 1 runs in this thread.
    progress : str or None
        Label for a progress line every 500 items (on stdout).

    Yields
    ------
    R
        Results, in input order.
    """
    items = list(items)
    if workers <= 1:
        results: Iterable[R] = map(fn, items)
        for i, result in enumerate(results, 1):
            _progress(progress, i, len(items))
            yield result
        return
    with ThreadPoolExecutor(workers) as pool:
        for i, result in enumerate(pool.map(fn, items), 1):
            _progress(progress, i, len(items))
            yield result


def _progress(label: str | None, done: int, total: int) -> None:
    """Print a progress line every 500 items and at the end.

    Parameters
    ----------
    label : str or None
        Stage label; None prints nothing.
    done : int
        Items done.
    total : int
        All items.
    """
    if label and (done % 500 == 0 or done == total):
        print(f"  {label}: {done}/{total}", flush=True)


CHECKPOINT = 250  # results between saves, so an interrupted run keeps its work


def collect(
    path: Path,
    held: dict[str, dict[str, Any]],
    results: Iterable[dict[str, Any]],
    names: set[str],
    json_columns: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Merge new rows into held ones by name, saving every ``CHECKPOINT`` rows and at the end.

    Parameters
    ----------
    path : Path
        Table to write.
    held : dict
        Name -> row, updated in place.
    results : Iterable[dict]
        New rows (each with ``name``).
    names : set[str]
        Names to keep in the table.
    json_columns : Iterable[str]
        Columns stored as JSON text.

    Returns
    -------
    list[dict]
        The table as written, read back.
    """
    json_columns = tuple(json_columns)

    def save() -> None:
        """Write the rows held for ``names``, sorted by name."""
        rows = sorted((r for n, r in held.items() if n in names), key=lambda r: r["name"])
        write_rows(path, rows, json_columns)

    for i, row in enumerate(results, 1):
        held[row["name"]] = row
        if i % CHECKPOINT == 0:
            save()
    save()
    return read_rows(path)
