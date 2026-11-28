"""Render context: resolves a pack's assets, labels, domains, grids, tables and entities."""

from __future__ import annotations

import csv
import hashlib
import io
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from neuroglancer_workbench.packs import Pack
from neuroglancer_workbench.packs.loader import sql_references
from neuroglancer_workbench.packs.models import GridRef
from neuroglancer_workbench.packs.templates import render

from . import tables, zarr
from .sources import DataSource, SourceError, local_file, read_json


class EngineError(Exception):
    """A recipe could not be rendered; the message says why."""


def walk(doc: Any, dotted: str) -> Any:  # noqa: ANN401
    """Follow a dotted path of keys into nested mappings.

    Parameters
    ----------
    doc : Any
        Parsed JSON.
    dotted : str
        Path such as ``gene_dict.488.gene``.

    Returns
    -------
    Any
        The value, or None if any key is missing.
    """
    for part in dotted.split("."):
        if not isinstance(doc, dict) or part not in doc:
            return None
        doc = doc[part]
    return doc


class RenderContext:
    """Everything a block needs while rendering, for the current variable values.

    Child contexts made with :meth:`with_vars` share the cache and the warning list.

    Parameters
    ----------
    pack : Pack
        The project pack.
    source : DataSource
        Where data is read from.
    record : dict[str, Any]
        The discovery record of the dataset.
    variables : dict[str, Any]
        Parameter and loop-variable values.
    cache : dict or None
        Shared memo of fetched and derived values.
    warnings : list[str] or None
        Shared list of warnings.
    notes : list[str] or None
        Shared list of notes for the user, such as colour legends.
    """

    def __init__(
        self,
        pack: Pack,
        source: DataSource,
        record: dict[str, Any],
        variables: dict[str, Any],
        cache: dict[Any, Any] | None = None,
        warnings: list[str] | None = None,
        notes: list[str] | None = None,
    ) -> None:
        """Store the inputs."""
        self.pack = pack
        self.project = pack.project
        self.source = source
        self.record = record
        self.variables = dict(variables)
        self._cache = {} if cache is None else cache
        self.warnings = [] if warnings is None else warnings
        self.notes = [] if notes is None else notes

    def with_vars(self, **values: Any) -> RenderContext:  # noqa: ANN401
        """Return a child context with some variables set.

        Parameters
        ----------
        **values : Any
            Variables to set.

        Returns
        -------
        RenderContext
            The child context.
        """
        return RenderContext(
            self.pack,
            self.source,
            self.record,
            {**self.variables, **values},
            self._cache,
            self.warnings,
            self.notes,
        )

    def note(self, message: str) -> None:
        """Record a note for the user once (e.g. what the colours of a layer mean).

        Parameters
        ----------
        message : str
            Note text.
        """
        if message not in self.notes:
            self.notes.append(message)

    def warn(self, message: str) -> None:
        """Record a warning once.

        Parameters
        ----------
        message : str
            Warning text.
        """
        if message not in self.warnings:
            self.warnings.append(message)

    def memo(self, key: Any, compute: Callable[[], Any]) -> Any:  # noqa: ANN401
        """Return a cached value, computing it on first use.

        Parameters
        ----------
        key : Any
            Cache key.
        compute : Callable[[], Any]
            Function producing the value.

        Returns
        -------
        Any
            The value.
        """
        if key not in self._cache:
            self._cache[key] = compute()
        return self._cache[key]

    def render(self, value: Any, project_only: bool = False) -> Any:  # noqa: ANN401
        """Render templates in a value against this context.

        Parameters
        ----------
        value : Any
            Value to render.
        project_only : bool
            Resolve only project variables, not recipe parameters. Used for paths in
            ``project.yaml``, which were validated against project variables, so that a
            recipe parameter (e.g. ``rounds``) can't shadow a discovery field.

        Returns
        -------
        Any
            Rendered value.
        """
        variables = self.variables
        if project_only:
            allowed = set(self.project.variables) | {self.project.discovery.key}
            variables = {k: v for k, v in variables.items() if k in allowed}
        return render(value, _Namespace(self, variables), variables)

    # --- assets, labels, domains ---------------------------------------------------------

    def asset_url(self, name: str) -> str:
        """Resolve an asset's location for the current variables.

        Parameters
        ----------
        name : str
            Asset name.

        Returns
        -------
        str
            The URL.
        """
        return str(self.render(self.project.assets[name].path, project_only=True))

    def published(self, name: str) -> bool:
        """Whether a precomputed asset exists for the current variables (its ``info`` reads).

        Parameters
        ----------
        name : str
            Asset name (format ``precomputed``).

        Returns
        -------
        bool
            True if ``<url>/info`` can be read.
        """
        url = self.asset_url(name)

        def probe() -> bool:
            """Read the ``info``.

            Returns
            -------
            bool
                False if it can't be read.
            """
            try:
                read_json(self.source, f"{url}/info")
            except SourceError:
                return False
            return True

        return bool(self.memo(("published", url), probe))

    def served_asset(self, name: str) -> str:
        """Return the asset to load for ``name``: its ``prefer`` asset when published, else itself.

        Parameters
        ----------
        name : str
            Asset name.

        Returns
        -------
        str
            ``name`` or its preferred asset.
        """
        preferred = self.project.assets[name].prefer
        return preferred if preferred and self.published(preferred) else name

    def json(self, url: str) -> Any:  # noqa: ANN401
        """Read a JSON document once per render.

        Parameters
        ----------
        url : str
            Document URL.

        Returns
        -------
        Any
            Parsed JSON.
        """
        return self.memo(("json", url), lambda: read_json(self.source, url))

    def label(self, name: str) -> Any:  # noqa: ANN401
        """Read a display label (e.g. the gene of the current wavelength).

        Parameters
        ----------
        name : str
            Label name in ``project.labels``.

        Returns
        -------
        Any
            The label value, or None if the document doesn't have it.
        """
        spec = self.project.labels[name]
        path = self.render(spec.json_path, project_only=True)
        return walk(self.json(self.asset_url(spec.asset)), path)

    def domain(self, variable: str) -> list[Any]:
        """List every value a variable can take for this dataset.

        Parameters
        ----------
        variable : str
            Variable name.

        Returns
        -------
        list[Any]
            Values in source order.

        Raises
        ------
        EngineError
            If the project defines no domain for the variable, or it can't be read.
        """
        spec = self.project.domains.get(variable)
        if spec is None:
            raise EngineError(f"no domain for variable '{variable}': give its values explicitly")
        if spec.discovery:
            values = self.record.get(spec.discovery)
        else:
            path = self.render(spec.json_path, project_only=True)
            values = walk(self.json(self.asset_url(spec.asset)), path)
        if not isinstance(values, (dict, list)):
            raise EngineError(f"domain of '{variable}' is not a mapping or list")
        return list(values)

    # --- grids and coordinates ------------------------------------------------------------

    def grid_voxel_size(self, grid: GridRef) -> dict[str, float]:
        """Voxel size (µm per space axis) at a level of another asset.

        Parameters
        ----------
        grid : GridRef
            Asset and level.

        Returns
        -------
        dict[str, float]
            Axis -> µm.
        """
        url = self.asset_url(grid.asset)
        return self.memo(
            ("vox", url, grid.level), lambda: zarr.voxel_size_um(self.source, url, grid.level)
        )

    def grid_center_um(self, grid: GridRef) -> list[float]:
        """Centre of another asset's volume, as ``[x, y, z]`` µm.

        Parameters
        ----------
        grid : GridRef
            Asset and level.

        Returns
        -------
        list[float]
            The midpoint of its bounds.

        Raises
        ------
        SourceError
            If the bounds can't be read or the volume lacks an x, y or z axis.
        """
        url = self.asset_url(grid.asset)
        bounds = self.memo(
            ("extent", url, grid.level), lambda: zarr.extent_um(self.source, url, grid.level)
        )
        missing = [a for a in ("x", "y", "z") if a not in bounds]
        if missing:
            raise SourceError(f"{url} has no {missing} axes")
        return [(bounds[a][0] + bounds[a][1]) / 2 for a in ("x", "y", "z")]

    def asset_voxel_size(self, name: str) -> dict[str, float]:
        """Voxel size of an image or segmentation asset at its stored resolution.

        Parameters
        ----------
        name : str
            Asset name.

        Returns
        -------
        dict[str, float]
            Axis -> µm.

        Raises
        ------
        EngineError
            If nothing says what the voxel size is.
        """
        spec = self.project.assets[name]
        if spec.grid:
            return self.grid_voxel_size(spec.grid)
        if spec.voxel_size:
            return dict(spec.voxel_size)
        if spec.format == "ome_zarr":
            return self.grid_voxel_size(GridRef(asset=name, level=0))
        if self.project.coordinates.voxel_size:
            return dict(self.project.coordinates.voxel_size)
        raise EngineError(f"asset '{name}': no voxel size (add 'grid' or 'voxel_size')")

    # --- tables and entities --------------------------------------------------------------

    def table_rows(
        self,
        name: str,
        filters: Mapping[str, Any],
        where: Sequence[str] = (),
        fields: Sequence[str] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, str]]:
        """Read a table for the current variables and keep rows matching filters and conditions.

        Plain CSV tables queried by equality only are parsed in Python and cached whole;
        everything else (Parquet, computed columns, derived tables, conditions) goes to DuckDB.

        Parameters
        ----------
        name : str
            Table name.
        filters : Mapping[str, Any]
            Column -> value or list of values; an empty list means no filter.
        where : Sequence[str]
            Conditions such as ``"Sst >= 5"`` (see :func:`tables.parse_condition`).
        fields : Sequence[str] or None
            Columns to return (default: all).
        limit : int or None
            Keep at most this many rows (a fixed sample).

        Returns
        -------
        list[dict[str, str]]
            Matching rows, values as text.
        """
        spec = self._spec(name)
        if self._plain_csv(spec) and not where and not fields and limit is None:
            url = self.asset_url_for(spec.path)

            def load() -> list[dict[str, str]]:
                """Read and parse the CSV.

                Returns
                -------
                list[dict[str, str]]
                    All rows.
                """
                text = self.source.read_bytes(url).decode("utf-8")
                return list(csv.DictReader(io.StringIO(text)))

            rows = self.memo(("rows", url), load)
            for column, wanted in filters.items():
                values = wanted if isinstance(wanted, list) else [wanted]
                if values:
                    keep = {str(v) for v in values}
                    rows = [r for r in rows if r.get(column) in keep]
            return rows
        return self._query(name, filters, where, fields, False, limit)

    def table_values(
        self, name: str, column: str, filters: Mapping[str, Any], where: Sequence[str] = ()
    ) -> list[str]:
        """Distinct values of one column, for rows matching filters and conditions.

        Parameters
        ----------
        name : str
            Table name.
        column : str
            Column to return.
        filters : Mapping[str, Any]
            Column -> value or list of values.
        where : Sequence[str]
            Conditions such as ``"Sst >= 5"``.

        Returns
        -------
        list[str]
            Values, as text.

        Raises
        ------
        EngineError
            If the column doesn't exist.
        """
        spec = self._spec(name)
        if self._plain_csv(spec) and not where:
            try:
                return list(dict.fromkeys(row[column] for row in self.table_rows(name, filters)))
            except KeyError:
                raise EngineError(f"table '{name}' has no column '{column}'") from None
        rows = self._query(name, filters, where, [column], True, None)
        return [next(iter(row.values())) for row in rows]

    def table_columns(self, name: str) -> list[str]:
        """Column names of a table for the current variables (e.g. one per gene of a round).

        Parameters
        ----------
        name : str
            Table name.

        Returns
        -------
        list[str]
            Names, computed columns included.

        Raises
        ------
        EngineError
            If the table can't be read.
        """
        source = self.table_source(name)
        try:
            return self.memo(("columns", source), lambda: tables.columns(source))
        except ValueError as err:
            raise EngineError(f"table '{name}': {err}") from None

    @staticmethod
    def _plain_csv(spec: Any) -> bool:  # noqa: ANN401
        """Whether a table is a CSV file without computed columns.

        Parameters
        ----------
        spec : Any
            Table spec.

        Returns
        -------
        bool
            True if Python can filter it directly.
        """
        return spec.format == "csv" and not spec.computed and not spec.sql

    def _spec(self, name: str) -> Any:  # noqa: ANN401
        """Look up a readable table.

        Parameters
        ----------
        name : str
            Table name.

        Returns
        -------
        Any
            Its spec.

        Raises
        ------
        EngineError
            If the table is pending.
        """
        spec = self.project.tables[name]
        if spec.pending:
            raise EngineError(f"table '{name}' is pending (no published location yet)")
        return spec

    def table_source(self, name: str) -> tables.Source:
        """Return the local file behind a table (fetched, or computed and cached if derived).

        Parameters
        ----------
        name : str
            Table name.

        Returns
        -------
        tables.Source
            File, format and computed columns.

        Raises
        ------
        EngineError
            If an input can't be found or the derived table's SQL fails.
        """
        spec = self._spec(name)
        computed = tuple(spec.computed.items())
        if not spec.sql:
            url = self.asset_url_for(spec.path)
            try:
                path = self.memo(("file", url), lambda: local_file(self.source, url))
            except SourceError as err:
                raise EngineError(f"table '{name}': {err}") from None
            return tables.Source(path, spec.format, computed)
        others = [t for t in self.project.tables if t != name]
        views = {ref: self.table_source(ref) for ref in sql_references(spec.sql, others)}

        def build() -> tables.Source:
            """Compute the derived table, or reuse its cached Parquet.

            Returns
            -------
            tables.Source
                The cached Parquet.

            Raises
            ------
            EngineError
                If the SQL fails.
            """
            digest = hashlib.sha1(b"sorted-v2|" + spec.sql.encode())  # noqa: S324 - a cache key
            for ref, src in sorted(views.items()):
                stat = src.path.stat()
                digest.update(
                    f"{ref}|{src.path}|{stat.st_size}|{stat.st_mtime_ns}|{src.computed}".encode()
                )
            out = self._derived_dir() / f"{name}-{digest.hexdigest()[:16]}.parquet"
            try:
                return tables.Source(tables.materialize(views, spec.sql, out), "parquet", computed)
            except ValueError as err:
                raise EngineError(f"table '{name}': {err}") from None

        return self.memo(("derived", name, tuple(sorted(views.items()))), build)

    def _derived_dir(self) -> Path:
        """Folder for derived tables: the source's cache, or the temporary folder.

        Returns
        -------
        Path
            ``<cache>/ngw-derived`` or ``<temp>/neuroglancer-workbench/derived``.
        """
        cache = getattr(self.source, "cache_dir", None)
        if cache:
            return Path(cache) / "ngw-derived"
        return Path(tempfile.gettempdir()) / "neuroglancer-workbench" / "derived"

    def _query(
        self,
        name: str,
        filters: Mapping[str, Any],
        where: Sequence[str],
        fields: Sequence[str] | None,
        distinct: bool,
        limit: int | None,
    ) -> list[dict[str, str]]:
        """Query a table with DuckDB, memoized.

        Parameters
        ----------
        name : str
            Table name.
        filters : Mapping[str, Any]
            Column -> value or list of values.
        where : Sequence[str]
            Conditions.
        fields : Sequence[str] or None
            Columns to return.
        distinct : bool
            Drop duplicate rows.
        limit : int or None
            Row limit.

        Returns
        -------
        list[dict[str, str]]
            Rows; raises `EngineError` if the query fails.
        """
        source = self.table_source(name)
        frozen = tuple(
            sorted(
                (k, tuple(map(str, v if isinstance(v, list) else [v]))) for k, v in filters.items()
            )
        )
        key = ("query", name, source, frozen, tuple(where), tuple(fields or ()), distinct, limit)

        def run() -> list[dict[str, str]]:
            """Run the query.

            Returns
            -------
            list[dict[str, str]]
                Rows.

            Raises
            ------
            EngineError
                If DuckDB rejects it.
            """
            try:
                return tables.select(source, filters, where, fields, distinct, limit)
            except ValueError as err:
                raise EngineError(f"table '{name}': {err}") from None

        return self.memo(key, run)

    def asset_url_for(self, template: str) -> str:
        """Render a ``project.yaml`` path template (tables, transforms).

        Parameters
        ----------
        template : str
            Path template.

        Returns
        -------
        str
            The URL.
        """
        return str(self.render(template, project_only=True))

    def table_point_um(
        self, table: str, row: Mapping[str, str], columns: list[str], axes: list[str]
    ) -> dict[str, float]:
        """Convert a row's coordinate columns to µm.

        Parameters
        ----------
        table : str
            Table name (for its coordinate convention).
        row : Mapping[str, str]
            The row.
        columns : list[str]
            Coordinate columns.
        axes : list[str]
            Axis of each column.

        Returns
        -------
        dict[str, float]
            Axis -> µm.

        Raises
        ------
        EngineError
            If a coordinate column is missing.
        """
        coords = self.project.tables[table].coordinates
        try:
            values = [float(row[c]) for c in columns]
        except KeyError as err:
            raise EngineError(f"table '{table}' has no column {err}") from None
        if coords is not None and coords.units == "voxel":
            size = self.grid_voxel_size(coords.grid)
            return {a: (v + 0.5) * size[a] for a, v in zip(axes, values)}
        factor = {"nm": 1e-3, "um": 1.0, "mm": 1e3}[coords.units if coords else "um"]
        return {a: v * factor for a, v in zip(axes, values)}

    def entity_centroid(self, name: str) -> list[float] | None:
        """Centroid of the entity selected by the current variables, as ``[x, y, z]`` µm.

        Parameters
        ----------
        name : str
            Entity name.

        Returns
        -------
        list[float] or None
            The centroid, or None (with a warning) if the entity isn't in the table.
        """
        spec = self.project.entities[name]
        filters = {k: self.variables[k] for k in spec.key}
        rows = self.table_rows(spec.table, filters)
        if not rows:
            where = ", ".join(
                f"{k}={self.variables[k]}" for k in sorted(self.variables) if k != "entity"
            )
            self.warn(f"{name} {filters} not found in table '{spec.table}' ({where})")
            return None
        point = self.table_point_um(spec.table, rows[0], spec.centroid, spec.centroid_axes)
        return [point["x"], point["y"], point["z"]]

    def entity_points(self, name: str) -> tuple[list[str], np.ndarray]:
        """Every entity's centroid for the current variables, streamed from its table.

        Rows repeating an entity (e.g. one row per cell and gene) keep the first centroid.

        Parameters
        ----------
        name : str
            Entity name.

        Returns
        -------
        tuple[list[str], np.ndarray]
            Keys (joined with ``-`` for multi-column keys) and an ``(n, 3)`` array of
            ``[x, y, z]`` µm.

        Raises
        ------
        EngineError
            If the entity has no centroid table or the table can't be read this way.
        """
        spec = self.project.entities[name]
        if not (spec.table and spec.centroid):
            raise EngineError(f"entity '{name}' has no centroid table")
        table = self.project.tables[spec.table]
        if table.pending or table.format != "csv":
            raise EngineError(f"table '{spec.table}' can't be streamed (pending or not CSV)")
        data = self.source.read_bytes(self.asset_url_for(table.path))
        reader = csv.reader(io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", newline=""))
        header = next(reader)
        try:
            key_cols = [header.index(c) for c in spec.key]
            xyz_cols = [header.index(c) for c in spec.centroid]
        except ValueError as err:
            raise EngineError(f"table '{spec.table}': {err}") from None
        found: dict[str, list[float]] = {}
        for row in reader:
            key = "-".join(row[i] for i in key_cols)
            if key not in found:
                found[key] = [float(row[i]) for i in xyz_cols]
        keys = list(found)
        raw = np.array([found[k] for k in keys], dtype=float).reshape(-1, 3)
        by_axis = dict(zip(spec.centroid_axes, raw.T))
        coords = table.coordinates
        if coords is not None and coords.units == "voxel":
            size = self.grid_voxel_size(coords.grid)
            um = {a: (by_axis[a] + 0.5) * size[a] for a in by_axis}
        else:
            factor = {"nm": 1e-3, "um": 1.0, "mm": 1e3}[coords.units if coords else "um"]
            um = {a: by_axis[a] * factor for a in by_axis}
        return keys, np.stack([um["x"], um["y"], um["z"]], axis=1)


class _Namespace(Mapping):
    """Template namespace: variables, then ``entity``, then record fields, then assets."""

    def __init__(self, ctx: RenderContext, variables: dict[str, Any]) -> None:
        """Wrap a context and the variables visible to this render."""
        self.ctx = ctx
        self.variables = variables

    def __getitem__(self, key: str) -> Any:  # noqa: ANN401
        """Resolve a root name.

        Parameters
        ----------
        key : str
            Root name.

        Returns
        -------
        Any
            Its value.

        Raises
        ------
        KeyError
            If the name is not defined.
        """
        ctx = self.ctx
        if key in self.variables:
            return self.variables[key]
        if key == "entity":
            return _Entities(ctx)
        if key in ctx.record:
            return ctx.record[key]
        if key in ctx.project.assets:
            return ctx.asset_url(key)
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        """Iterate the variable names.

        Returns
        -------
        Iterator[str]
            Variable names.
        """
        return iter(self.variables)

    def __len__(self) -> int:
        """Count the variables.

        Returns
        -------
        int
            Number of variables.
        """
        return len(self.variables)


class _Entities:
    """``entity`` in templates: ``entity.<name>.<field>`` for the current variables."""

    def __init__(self, ctx: RenderContext) -> None:
        """Wrap a context."""
        self.ctx = ctx

    def __getitem__(self, name: str) -> Any:  # noqa: ANN401
        """Return one entity's fields.

        Parameters
        ----------
        name : str
            Entity name.

        Returns
        -------
        Any
            Field accessor.

        Raises
        ------
        KeyError
            If there is no such entity.
        """
        if name not in self.ctx.project.entities:
            raise KeyError(name)
        return _EntityFields(self.ctx, name)


class _EntityFields:
    """``entity.<name>.centroid`` or ``entity.<name>.<key column>``."""

    def __init__(self, ctx: RenderContext, name: str) -> None:
        """Wrap a context and an entity name."""
        self.ctx = ctx
        self.name = name

    def __getitem__(self, field: str) -> Any:  # noqa: ANN401
        """Return a field of the entity.

        Parameters
        ----------
        field : str
            ``centroid`` or a key column.

        Returns
        -------
        Any
            The value.

        Raises
        ------
        KeyError
            For unknown fields.
        """
        if field == "centroid":
            return self.ctx.entity_centroid(self.name)
        if field in self.ctx.project.entities[self.name].key:
            return self.ctx.variables[field]
        raise KeyError(field)
