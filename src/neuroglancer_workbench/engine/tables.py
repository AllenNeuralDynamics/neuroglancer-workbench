"""Table queries with DuckDB: Parquet tables, computed columns, derived tables and conditions.

Table SQL and computed columns come from pack files. Conditions (``"Sst >= 5"``) come from
recipe parameters, so agents can write them: they are parsed into column, operator and
values, column names are checked against the table, and values are bound as parameters.
"""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

READERS = {"parquet": "read_parquet", "csv": "read_csv_auto"}
_CONDITION = re.compile(
    r"^\s*(?P<column>[A-Za-z_][\w.\-]*)\s*"
    r"(?P<op>>=|<=|!=|==|=|<|>|\bnot\s+in\b|\bin\b)\s*(?P<value>.+?)\s*$",
    re.IGNORECASE,
)
OPERATORS = (">=", "<=", "!=", "=", "<", ">", "in", "not in")


@dataclass(frozen=True)
class Source:
    """A table file, registered as a view for derived-table SQL.

    Attributes
    ----------
    path : Path
        Local file.
    fmt : str
        ``parquet`` or ``csv``.
    computed : tuple[tuple[str, str], ...]
        Computed columns (name, SQL expression).
    """

    path: Path
    fmt: str
    computed: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Condition:
    """One parsed condition, e.g. ``Sst >= 5``.

    Attributes
    ----------
    column : str
        Column name as written.
    op : str
        One of :data:`OPERATORS`.
    values : tuple[str, ...]
        Value(s) as text.
    """

    column: str
    op: str
    values: tuple[str, ...]


def parse_condition(text: str) -> Condition:
    """Parse ``<column> <op> <value>``; ``in`` takes values separated by ``,`` or ``|``.

    Parameters
    ----------
    text : str
        E.g. ``"Sst >= 5"``, ``"class = good"``, ``"class in good|bad_ok"``.

    Returns
    -------
    Condition
        The parsed condition.

    Raises
    ------
    ValueError
        If the text isn't a condition.
    """
    match = _CONDITION.match(str(text))
    if not match:
        raise ValueError(
            f"can't read condition {text!r}; write <column> <op> <value> with op one of "
            f"{', '.join(OPERATORS)} (e.g. 'Sst >= 5', 'class in good|bad_ok')"
        )
    op = " ".join(match["op"].lower().split()).replace("==", "=")
    raw = match["value"]
    parts = re.split(r"[,|]", raw) if op in ("in", "not in") else [raw]
    values = tuple(p.strip().strip("'\"") for p in parts if p.strip())
    return Condition(match["column"], op, values)


def _name(column: str) -> str:
    """Quote a column or view name for SQL.

    Parameters
    ----------
    column : str
        Name.

    Returns
    -------
    str
        ``"name"`` with embedded quotes doubled.
    """
    return '"' + column.replace('"', '""') + '"'


def _text(value: Any) -> str:  # noqa: ANN401
    """Turn a cell into the string a CSV reader would give.

    Parameters
    ----------
    value : Any
        Cell value.

    Returns
    -------
    str
        Text; empty for nulls.
    """
    return "" if value is None else str(value)


def _number(value: str) -> float | None:
    """Read a value as a number, if it is one.

    Parameters
    ----------
    value : str
        Text.

    Returns
    -------
    float or None
        The number, or None.
    """
    try:
        return float(value)
    except ValueError:
        return None


def _scan(source: Source) -> str:
    """Build the SQL reading a table file, with its computed columns.

    Parameters
    ----------
    source : Source
        The table.

    Returns
    -------
    str
        A ``SELECT``.
    """
    path = "'" + str(source.path).replace("'", "''") + "'"
    extra = "".join(f", ({expr}) AS {_name(name)}" for name, expr in source.computed)
    return f"SELECT *{extra} FROM {READERS[source.fmt]}({path})"


def _run(sql: str, params: Sequence[Any] = (), views: Mapping[str, Source] | None = None) -> Any:  # noqa: ANN401
    """Run a query in a fresh in-memory database.

    Parameters
    ----------
    sql : str
        Query.
    params : Sequence
        Bound parameters.
    views : Mapping[str, Source] or None
        Tables to register as views first.

    Returns
    -------
    Any
        ``(column names, rows)``.

    Raises
    ------
    ValueError
        If DuckDB rejects a statement.
    """
    import duckdb  # noqa: PLC0415 - imported on first table query

    try:
        with duckdb.connect() as con:
            for name, source in (views or {}).items():
                con.execute(f"CREATE VIEW {_name(name)} AS {_scan(source)}")
            cursor = con.execute(sql, list(params))
            names = [d[0] for d in cursor.description] if cursor.description else []
            return names, cursor.fetchall()
    except duckdb.Error as err:
        raise ValueError(str(err).splitlines()[0]) from None


def materialize(views: Mapping[str, Source], sql: str, out: Path) -> Path:
    """Run a derived table's SQL once and cache the result as Parquet.

    Parameters
    ----------
    views : Mapping[str, Source]
        Tables the SQL refers to, by name.
    sql : str
        The table's query.
    out : Path
        Parquet file to write (kept when it exists).

    Returns
    -------
    Path
        ``out``.
    """
    if out.is_file():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.name}.{os.getpid()}.partial")
    target = "'" + str(tmp).replace("'", "''") + "'"
    try:
        # Sorted, so row order (and segment and point order) doesn't depend on DuckDB's threads.
        _run(
            f"COPY (SELECT * FROM ({sql}) AS d ORDER BY ALL) TO {target} (FORMAT parquet)",
            views=views,
        )
        os.replace(tmp, out)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
    return out


def columns(source: Source) -> list[str]:
    """Column names of a table, computed columns included.

    Parameters
    ----------
    source : Source
        The table.

    Returns
    -------
    list[str]
        Names, in order.
    """
    names, _ = _run(f"SELECT * FROM ({_scan(source)}) AS t LIMIT 0")
    return names


def resolve(column: str, names: list[str]) -> str:
    """Match a column name, case-insensitively when there is no exact match.

    Parameters
    ----------
    column : str
        Name as written.
    names : list[str]
        The table's columns.

    Returns
    -------
    str
        The table's spelling.

    Raises
    ------
    ValueError
        If no column matches; the message lists the columns.
    """
    if column in names:
        return column
    folded = [n for n in names if n.lower() == column.lower()]
    if len(folded) == 1:
        return folded[0]
    shown = ", ".join(names[:60]) + (" …" if len(names) > 60 else "")
    raise ValueError(f"no column '{column}'; columns are: {shown}")


def select(
    source: Source,
    filters: Mapping[str, Any] | None = None,
    where: Sequence[str] = (),
    fields: Sequence[str] | None = None,
    distinct: bool = False,
    limit: int | None = None,
) -> list[dict[str, str]]:
    """Query a table file.

    Parameters
    ----------
    source : Source
        The table.
    filters : Mapping[str, Any] or None
        Column -> value or list of values, compared as text; an empty list means no filter.
    where : Sequence[str]
        Conditions such as ``"Sst >= 5"``; numbers compare numerically.
    fields : Sequence[str] or None
        Columns to return (default: all).
    distinct : bool
        Drop duplicate rows (sorted by the returned columns).
    limit : int or None
        Keep at most this many rows: a fixed pseudo-random sample, by the first column.

    Returns
    -------
    list[dict[str, str]]
        Matching rows, values as text. Raises `ValueError` for unknown columns,
        unreadable conditions or queries DuckDB rejects.
    """
    names = columns(source)
    clauses, params = [], []
    for name, wanted in (filters or {}).items():
        values = wanted if isinstance(wanted, list) else [wanted]
        if values:
            column = _name(resolve(name, names))
            clauses.append(f"CAST({column} AS VARCHAR) IN ({', '.join('?' * len(values))})")
            params += [str(v) for v in values]
    for text in where:
        cond = parse_condition(text)
        column = _name(resolve(cond.column, names))
        numbers = [_number(v) for v in cond.values]
        numeric = all(n is not None for n in numbers)
        lhs = f"TRY_CAST({column} AS DOUBLE)" if numeric else f"CAST({column} AS VARCHAR)"
        if cond.op in ("in", "not in"):
            clauses.append(f"{lhs} {cond.op.upper()} ({', '.join('?' * len(cond.values))})")
        else:
            clauses.append(f"{lhs} {'<>' if cond.op == '!=' else cond.op} ?")
        params += numbers if numeric else list(cond.values)
    chosen = [resolve(f, names) for f in fields] if fields else names
    what = ", ".join(_name(f) for f in chosen)
    query = f"SELECT {'DISTINCT ' if distinct else ''}{what} FROM ({_scan(source)}) AS t"
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    if limit is not None:
        query = f"SELECT * FROM ({query}) AS s ORDER BY hash(CAST({_name(chosen[0])} AS VARCHAR))"
        query += f" LIMIT {int(limit)}"
    elif distinct:
        query += " ORDER BY " + ", ".join(_name(f) for f in chosen)
    out_names, rows = _run(query, params)
    return [{n: _text(v) for n, v in zip(out_names, row)} for row in rows]
