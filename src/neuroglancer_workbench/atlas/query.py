"""Search the link atlas and DocDB: the dataset context an agent works from.

``AtlasIndex`` reads ``atlas.parquet`` (rebuilt by ``ngw atlas build``) once per change and
answers text searches, nearest neighbours in a layout, and lookups by name. ``find_assets``
queries DocDB directly for assets that may not have views (raw data, derived tables).
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from neuroglancer_workbench.engine.docdb import Poster, aggregate, parse_name

from .store import ATLAS, loads, read_rows

SEARCH_FIELDS = (
    "name", "family", "subject_id", "project_name", "genotype", "labelled_class", "cre_driver",
    "genes", "injection_targets", "injection_materials", "scale_tier",
)  # fmt: skip
MAX_RESULTS = 50


class AtlasError(Exception):
    """The atlas can't answer; the message says why."""


def _words(value: Any) -> str:  # noqa: ANN401
    """Turn a cell (text, number, list, or null) into searchable text.

    Parameters
    ----------
    value : Any
        Cell value.

    Returns
    -------
    str
        Space-joined text.
    """
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return " ".join(map(str, value))
    return str(value)


def brief(row: dict[str, Any]) -> dict[str, Any]:
    """Describe a dataset in a few fields.

    Parameters
    ----------
    row : dict
        Atlas row.

    Returns
    -------
    dict
        Name, family, mouse, project, genotype, labelled class, genes, counts, scale and
        the kinds of view available.
    """
    genes = loads(row.get("genes"), None) or []
    views = loads(row.get("views"), []) or []
    out = {
        "name": row["name"],
        "family": row.get("family"),
        "subject_id": row.get("subject_id"),
        "project": row.get("project_name"),
        "genotype": row.get("genotype"),
        "labelled": row.get("labelled_class"),
        "genes": genes[:12] if genes else None,
        "cells": row.get("n_cells"),
        "spots": row.get("n_spots"),
        "spots_by_gene": loads(row.get("spots_by_gene"), None),
        "scale": row.get("scale_tier"),
        "acquired": row.get("acquired"),
        "views": sorted({v["kind"] for v in views}),
        "location": row.get("location"),
    }
    return {k: v for k, v in out.items() if v not in (None, [], "")}


class AtlasIndex:
    """The atlas table, reloaded when its file changes.

    Parameters
    ----------
    directory : Path
        Atlas directory holding ``atlas.parquet``.
    """

    def __init__(self, directory: Path) -> None:
        """Remember where the table is."""
        self.path = Path(directory) / ATLAS
        self._stamp: int | None = None
        self._rows: list[dict[str, Any]] = []
        self._text: list[str] = []

    def rows(self) -> list[dict[str, Any]]:
        """Return all rows, reading the table again if it changed.

        Returns
        -------
        list[dict]
            Atlas rows.

        Raises
        ------
        AtlasError
            If the atlas hasn't been built.
        """
        if not self.path.is_file():
            raise AtlasError(f"no atlas at {self.path}; build it with `ngw atlas build`")
        stamp = self.path.stat().st_mtime_ns
        if stamp != self._stamp:
            self._rows = read_rows(self.path)
            self._text = [
                " ".join(_words(r.get(f)) for f in SEARCH_FIELDS).lower() for r in self._rows
            ]
            self._stamp = stamp
        return self._rows

    def search(
        self,
        query: str = "",
        family: str | None = None,
        labelled: str | None = None,
        latest_only: bool = True,
        limit: int = 10,
        sort_by: str | None = None,
    ) -> dict[str, Any]:
        """Find datasets whose metadata contains every word of the query.

        Parameters
        ----------
        query : str
            Words to match (name, mouse, project, genotype, genes, injections, …).
        family : str or None
            ``hcr``, ``smartspim``, ``exaspim``, ``mri`` or ``template``.
        labelled : str or None
            Labelled class, e.g. ``inhibitory``.
        latest_only : bool
            Only the newest processing of each acquisition.
        limit : int
            Most results returned.
        sort_by : str or None
            ``cells``, ``spots`` (most first), ``acquired`` (newest first) or ``name``.

        Returns
        -------
        dict
            ``total`` matches and the first ``datasets``.

        Raises
        ------
        AtlasError
            For an unknown sort.
        """
        rows = self.rows()
        words = [w for w in re.split(r"\s+", query.lower().strip()) if w]
        hits = [
            row
            for row, text in zip(rows, self._text)
            if all(w in text for w in words)
            and (family is None or row.get("family") == family)
            and (labelled is None or row.get("labelled_class") == labelled)
            and (not latest_only or row.get("latest") is not False)
        ]
        sorts = {
            "cells": (lambda r: r.get("n_cells") or -1, True),
            "spots": (lambda r: r.get("n_spots") or -1, True),
            "acquired": (lambda r: r.get("acquired") or "", True),
            "name": (lambda r: r["name"], False),
        }
        if sort_by is not None:
            if sort_by not in sorts:
                raise AtlasError(f"sort_by must be one of {list(sorts)}")
            key, reverse = sorts[sort_by]
            hits.sort(key=key, reverse=reverse)
        limit = max(1, min(int(limit), MAX_RESULTS))
        return {"total": len(hits), "datasets": [brief(r) for r in hits[:limit]]}

    def get(self, name: str) -> dict[str, Any]:
        """Return a dataset by exact name, or by a unique part of it.

        Parameters
        ----------
        name : str
            Asset name or a unique fragment.

        Returns
        -------
        dict
            Atlas row.

        Raises
        ------
        AtlasError
            If nothing, or several datasets, match.
        """
        rows = self.rows()
        exact = [r for r in rows if r["name"] == name]
        if exact:
            return exact[0]
        hits = [r for r in rows if name.lower() in r["name"].lower()]
        latest = [r for r in hits if r.get("latest") is not False]
        if len(latest) == 1 or len(hits) == 1:
            return (latest or hits)[0]
        if not hits:
            raise AtlasError(f"no dataset matches '{name}'; use find_datasets")
        raise AtlasError(
            f"'{name}' matches {len(hits)} datasets, e.g. {[h['name'] for h in hits[:5]]}"
        )

    def view_url(self, name: str, kind: str | None = None) -> tuple[dict[str, Any], str]:
        """Return a dataset and the link of its best view (or of a given kind).

        Parameters
        ----------
        name : str
            Dataset name (or a unique part).
        kind : str or None
            View kind, e.g. ``fused``, ``atlas``, ``tiles``, ``spots``.

        Returns
        -------
        tuple[dict, str]
            Row and Neuroglancer link.

        Raises
        ------
        AtlasError
            If the dataset has no view of that kind.
        """
        row = self.get(name)
        if kind is None:
            return row, row["ng_url"]
        base = row["ng_url"].split("#!", 1)[0]
        for view in loads(row.get("views"), []) or []:
            if view["kind"] == kind:
                return row, view.get("url") or f"{base}#!{row['location']}/{view['path']}"
        kinds = sorted({v["kind"] for v in loads(row.get("views"), []) or []})
        raise AtlasError(f"{row['name']} has no '{kind}' view; it has {kinds}")

    def similar(self, name: str, k: int = 5, layout: str = "all") -> dict[str, Any]:
        """Return the datasets nearest to one in a layout of the map.

        Parameters
        ----------
        name : str
            Dataset name (or a unique part).
        k : int
            How many.
        layout : str
            ``all``, ``content``, ``metadata``, ``appearance`` or ``scale``.

        Returns
        -------
        dict
            The dataset and its ``neighbours`` (each with a ``distance`` in map units).

        Raises
        ------
        AtlasError
            If the dataset isn't placed in that layout.
        """
        row = self.get(name)
        x, y = row.get(f"x_{layout}"), row.get(f"y_{layout}")
        if x is None or y is None:
            raise AtlasError(f"{row['name']} isn't placed in the '{layout}' layout")
        scored = []
        for other in self.rows():
            ox, oy = other.get(f"x_{layout}"), other.get(f"y_{layout}")
            if other is row or ox is None or oy is None or other.get("latest") is False:
                continue
            scored.append((math.hypot(ox - x, oy - y), other))
        scored.sort(key=lambda pair: pair[0])
        k = max(1, min(int(k), MAX_RESULTS))
        return {
            "dataset": brief(row),
            "neighbours": [{**brief(o), "distance": round(d, 4)} for d, o in scored[:k]],
        }


def find_assets(
    subject_id: str | None = None,
    project_name: str | None = None,
    name_contains: str | None = None,
    modality: str | None = None,
    data_level: str | None = None,
    limit: int = 20,
    post: Poster | None = None,
) -> dict[str, Any]:
    """Look up a/ND data assets in DocDB (all modalities, with or without views).

    Parameters
    ----------
    subject_id : str or None
        Mouse id.
    project_name : str or None
        ``data_description.project_name`` (case-insensitive substring).
    name_contains : str or None
        Substring of the asset name (case-insensitive).
    modality : str or None
        Modality abbreviation, e.g. ``SPIM``, ``pophys``, ``ecephys``.
    data_level : str or None
        ``raw`` or ``derived``.
    limit : int
        Most assets returned (newest first).
    post : Poster or None
        DocDB transport (for tests).

    Returns
    -------
    dict
        ``total`` matches (up to 500 counted, ``capped`` when the cap was hit), counts
        ``by_modality`` and ``by_level`` over all matches, and the first ``assets``.

    Raises
    ------
    AtlasError
        If no filter is given.
    """
    match: dict[str, Any] = {}
    if subject_id:
        # subject.subject_id is indexed (sub-second); the $or with data_description isn't (~12 s).
        match["subject.subject_id"] = str(subject_id)
    if project_name:
        pattern = {"$regex": re.escape(project_name), "$options": "i"}
        match["data_description.project_name"] = pattern
    if name_contains:
        match["name"] = {"$regex": re.escape(name_contains), "$options": "i"}
    if modality:
        match["data_description.modalities.abbreviation"] = modality
    if data_level:
        match["data_description.data_level"] = data_level
    if not match:
        raise AtlasError("give at least one of subject_id, project_name, name_contains, modality")
    projection = {
        "_id": 0,
        "name": 1,
        "location": 1,
        "project": "$data_description.project_name",
        "modalities": "$data_description.modalities.abbreviation",
        "data_level": "$data_description.data_level",
        "subject_id": {"$ifNull": ["$subject.subject_id", "$data_description.subject_id"]},
    }
    records = aggregate(
        [
            {"$match": match},
            {"$sort": {"_last_modified": -1}},
            {"$limit": 500},
            {"$project": projection},
        ],  # fmt: skip
        post=post,
        page=None,
    )
    if not records and subject_id:
        # Derived assets of several acquisitions may name the subject only here.
        del match["subject.subject_id"]
        match["data_description.subject_id"] = str(subject_id)
        records = aggregate(
            [{"$match": match}, {"$limit": 500}, {"$project": projection}], post=post, page=None
        )
    limit = max(1, min(int(limit), MAX_RESULTS))
    assets = []
    by_modality: dict[str, int] = {}
    by_level: dict[str, int] = {}
    for record in records:
        for modality_name in record.get("modalities") or ["unknown"]:
            by_modality[modality_name] = by_modality.get(modality_name, 0) + 1
        level = record.get("data_level") or "unknown"
        by_level[level] = by_level.get(level, 0) + 1
    for record in records[:limit]:
        parts = parse_name(record.get("name", "")) or {}
        assets.append({
            **{k: v for k, v in record.items() if v not in (None, [], "")},
            **({"acquired": parts["acquired"]} if parts.get("acquired") else {}),
        })
    return {
        "total": len(records),
        "capped": len(records) == 500,
        "by_modality": dict(sorted(by_modality.items(), key=lambda kv: -kv[1])),
        "by_level": by_level,
        "assets": assets,
    }
