"""Table queries with DuckDB: Parquet tables, and CSV tables with computed columns.

Filters and selected columns come from pack files, never from agents, but names are still
quoted and values passed as parameters.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

READERS = {"parquet": "read_parquet", "csv": "read_csv_auto"}


def _name(column: str) -> str:
    """Quote a column name for SQL.

    Parameters
    ----------
    column : str
        Column name.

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


def select(
    path: Path,
    fmt: str,
    computed: Mapping[str, str],
    filters: Mapping[str, Any],
    column: str | None = None,
) -> list[dict[str, str]] | list[str]:
    """Query a table file.

    Parameters
    ----------
    path : Path
        Local table file.
    fmt : str
        ``parquet`` or ``csv``.
    computed : Mapping[str, str]
        Extra columns: name -> SQL expression.
    filters : Mapping[str, Any]
        Column -> value or list of values (compared as text); an empty list means no filter.
    column : str or None
        Return the distinct values of this column (sorted) instead of whole rows.

    Returns
    -------
    list[dict[str, str]] or list[str]
        Matching rows as text (in file order), or the column's distinct values.

    Raises
    ------
    ValueError
        If DuckDB rejects the query (e.g. an unknown column or a bad expression).
    """
    import duckdb  # noqa: PLC0415 - imported on first table query

    extra = "".join(f", ({expr}) AS {_name(name)}" for name, expr in computed.items())
    source = "'" + str(path).replace("'", "''") + "'"
    sql = f"SELECT *{extra} FROM {READERS[fmt]}({source})"
    where, params = [], []
    for name, wanted in filters.items():
        values = wanted if isinstance(wanted, list) else [wanted]
        if values:
            where.append(f"CAST({_name(name)} AS VARCHAR) IN ({', '.join('?' * len(values))})")
            params += [str(v) for v in values]
    what = f"DISTINCT {_name(column)}" if column else "*"
    query = f"SELECT {what} FROM ({sql}) AS t"
    if where:
        query += " WHERE " + " AND ".join(where)
    if column:
        query += f" ORDER BY {_name(column)}"
    try:
        with duckdb.connect() as con:
            cursor = con.execute(query, params)
            names = [d[0] for d in cursor.description]
            found = cursor.fetchall()
    except duckdb.Error as err:
        raise ValueError(str(err).splitlines()[0]) from None
    if column:
        return [_text(row[0]) for row in found]
    return [{n: _text(v) for n, v in zip(names, row)} for row in found]
