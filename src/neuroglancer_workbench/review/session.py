"""A review session: which layer and schema, where it's saved, and what it exports."""

from __future__ import annotations

import csv
import getpass
import json
import math
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from neuroglancer_workbench.packs.models import ReviewSchemaSpec

from .regions import Region, ReviewError, read_regions, write_labels

REVIEW_DIR_ENV = "NGW_REVIEW_DIR"
REVIEWER_ENV = "NGW_REVIEWER"
ZARR_AXES = ("z", "y", "x")
XYZ = ("x", "y", "z")


def default_review_dir() -> Path:
    """Where reviews are saved: ``NGW_REVIEW_DIR``, else ``~/.neuroglancer-workbench/reviews``.

    Returns
    -------
    Path
        Directory (not created).
    """
    env = os.environ.get(REVIEW_DIR_ENV)
    return Path(env) if env else Path.home() / ".neuroglancer-workbench" / "reviews"


def default_reviewer() -> str:
    """Who is reviewing: ``NGW_REVIEWER``, else the login name.

    Returns
    -------
    str
        Reviewer name.
    """
    return os.environ.get(REVIEWER_ENV) or getpass.getuser()


def _slug(text: str) -> str:
    """Make text safe for a file name.

    Parameters
    ----------
    text : str
        Any text.

    Returns
    -------
    str
        Lowercase letters, digits, ``.``, ``_`` and ``-``.
    """
    return re.sub(r"[^a-z0-9._-]+", "-", text.lower()).strip("-")


def _now() -> str:
    """Return the current UTC time.

    Returns
    -------
    str
        ISO 8601 timestamp.
    """
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Review:
    """One reviewer's review of one view (e.g. a round of a mouse) with one schema.

    Attributes
    ----------
    project : str
        Pack id.
    recipe : str
        Recipe that made the view.
    params : dict[str, Any]
        Recipe parameters.
    schema : ReviewSchemaSpec
        Review schema.
    layer : str
        Name of the review layer.
    reviewer : str
        Who is reviewing.
    directory : Path
        Reviews directory (files go under ``<directory>/<project>/``).
    variables : dict[str, Any]
        Render variables of the review layer (dataset key, round, ...), for table and grid
        lookups.
    identity : dict[str, Any]
        What is being reviewed (e.g. ``{"mouse": "800792", "round": "R2"}``): the dataset key
        and project variables, but not display choices such as genes.
    grids : dict[str, dict[str, float]]
        Grid name -> voxel size (µm per axis), for voxel bounds in exports.
    first_seen : dict[str, str]
        Annotation id -> when it was first saved.
    """

    project: str
    recipe: str
    params: dict[str, Any]
    schema: ReviewSchemaSpec
    layer: str
    reviewer: str
    directory: Path
    variables: dict[str, Any] = field(default_factory=dict)
    identity: dict[str, Any] = field(default_factory=dict)
    grids: dict[str, dict[str, float]] = field(default_factory=dict)
    first_seen: dict[str, str] = field(default_factory=dict)
    _saved: Any = field(default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def id(self) -> str:
        """Stable id from what is reviewed, the schema and the reviewer.

        Returns
        -------
        str
            File-name-safe id.
        """
        parts = [f"{key}-{self.identity[key]}" for key in sorted(self.identity)]
        return _slug("_".join([*parts, self.schema.id, self.reviewer]))

    def path(self, suffix: str) -> Path:
        """Path of one of the review's files.

        Parameters
        ----------
        suffix : str
            E.g. ``review.json``, ``regions.csv``.

        Returns
        -------
        Path
            ``<directory>/<project>/<id>.<suffix>``.
        """
        return self.directory / self.project / f"{self.id}.{suffix}"

    # --- state access -------------------------------------------------------------------

    def layer_json(self, state: dict[str, Any]) -> dict[str, Any]:
        """Find the review layer in a state.

        Parameters
        ----------
        state : dict
            Neuroglancer state.

        Returns
        -------
        dict
            Layer JSON.

        Raises
        ------
        ReviewError
            If the view no longer has the layer.
        """
        for layer in state.get("layers", []):
            if layer.get("name") == self.layer:
                return layer
        raise ReviewError(
            f"the view has no '{self.layer}' layer any more; call start_review again to resume"
        )

    def regions(self, state: dict[str, Any]) -> list[Region]:
        """Read the regions drawn so far.

        Parameters
        ----------
        state : dict
            Neuroglancer state.

        Returns
        -------
        list[Region]
            Regions in drawing order.
        """
        return read_regions(self.layer_json(state), self.schema)

    # --- persistence --------------------------------------------------------------------

    def restore(self, layer: dict[str, Any]) -> int:
        """Put saved regions into a review layer (to resume a review).

        Labels are saved decoded and re-encoded here against the current schema, so adding,
        removing or reordering schema fields doesn't shift saved labels; fields no longer in
        the schema are dropped.

        Parameters
        ----------
        layer : dict
            Review layer JSON, changed in place.

        Returns
        -------
        int
            Regions restored.
        """
        path = self.path("review.json")
        if not path.is_file():
            return 0
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.first_seen.update(saved.get("first_seen", {}))
        annotations = []
        for annotation in saved["annotations"]:
            labels = saved.get("labels", {}).get(str(annotation["id"]), {})
            fresh = {k: v for k, v in annotation.items() if k not in ("props", "description")}
            write_labels(
                fresh,
                layer,
                self.schema,
                {k: v for k, v in labels.items() if k in self.schema.fields},
            )
            annotations.append(fresh)
        layer["annotations"] = annotations
        return len(annotations)

    def save(self, state: dict[str, Any]) -> bool:
        """Save the regions and their decoded labels if they changed since the last save.

        Parameters
        ----------
        state : dict
            Neuroglancer state.

        Returns
        -------
        bool
            Whether anything was written.
        """
        layer = self.layer_json(state)
        annotations = layer.get("annotations", [])
        with self._lock:
            if annotations == self._saved:
                return False
            now = _now()
            ids = {str(a["id"]) for a in annotations}
            for annotation_id in ids - set(self.first_seen):
                self.first_seen[annotation_id] = now
            record = {
                "review": self.metadata(),
                "saved": now,
                "first_seen": {k: v for k, v in self.first_seen.items() if k in ids},
                "labels": {r.id: r.labels for r in read_regions(layer, self.schema)},
                "annotations": annotations,
            }
            path = self.path("review.json")
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(path.name + ".partial")
            partial.write_text(json.dumps(record, indent=1), encoding="utf-8")
            partial.replace(path)
            self._saved = json.loads(json.dumps(annotations))
        return True

    def metadata(self) -> dict[str, Any]:
        """Describe the review (for saved files and exports).

        Returns
        -------
        dict
            Project, what is reviewed, recipe, parameters, schema, layer, reviewer and grids.
        """
        return {
            "id": self.id,
            "project": self.project,
            "identity": self.identity,
            "recipe": self.recipe,
            "params": self.params,
            "schema": self.schema.id,
            "layer": self.layer,
            "reviewer": self.reviewer,
            "grids": self.grids,
        }

    # --- reporting ----------------------------------------------------------------------

    def summary(self, state: dict[str, Any], recent: int = 5) -> dict[str, Any]:
        """Count regions by shape and label.

        Parameters
        ----------
        state : dict
            Neuroglancer state.
        recent : int
            How many of the latest regions to list.

        Returns
        -------
        dict
            Totals, counts per enum/bool field value, and the latest regions.
        """
        regions = self.regions(state)
        counts: dict[str, dict[str, int]] = {}
        for name, spec in self.schema.fields.items():
            if spec.type in ("enum", "bool"):
                tally: dict[str, int] = {}
                for r in regions:
                    value = r.labels[name]
                    key = "unset" if value is None else str(value).lower()
                    tally[key] = tally.get(key, 0) + 1
                counts[name] = tally
        hotkey = self.schema.hotkeys
        return {
            "review": self.id,
            "regions": len(regions),
            "by_type": {
                t: sum(r.type == t for r in regions) for t in sorted({r.type for r in regions})
            },
            "unlabelled": sum(r.labels.get(hotkey) is None for r in regions) if hotkey else None,
            "labels": counts,
            "latest": [_brief(r) for r in regions[-recent:]],
            "saved_to": str(self.path("review.json")),
        }

    def status(self, state: dict[str, Any]) -> str:
        """One-line progress for the viewer's status bar.

        Parameters
        ----------
        state : dict
            Neuroglancer state.

        Returns
        -------
        str
            E.g. ``review: 4 regions, 1 unlabelled · Alt+1 good, Alt+2 marginal …``.
        """
        regions = self.regions(state)
        text = f"{self.schema.id}: {len(regions)} regions"
        hotkey = self.schema.hotkeys
        if hotkey:
            unlabelled = sum(r.labels.get(hotkey) is None for r in regions)
            keys = ", ".join(f"Alt+{i} {v}" for i, v in enumerate(self.hotkey_values(), start=1))
            text += f", {unlabelled} without {hotkey} · {keys}, Alt+0 clear"
        return text

    def hotkey_values(self) -> list[str]:
        """Values that Alt+1…9 set.

        Returns
        -------
        list[str]
            Up to nine values of the hotkey field.
        """
        if not self.schema.hotkeys:
            return []
        return list(self.schema.fields[self.schema.hotkeys].values[:9])

    def rows(self, state: dict[str, Any]) -> list[dict[str, Any]]:
        """One export row per region: labels, µm bounds and voxel slices per grid.

        Voxel ``start``/``stop`` are zarr slice bounds (stop exclusive) on each grid, for the
        voxels the region touches, in z, y, x order.

        Parameters
        ----------
        state : dict
            Neuroglancer state.

        Returns
        -------
        list[dict]
            Rows.
        """
        rows = []
        for r in self.regions(state):
            row: dict[str, Any] = {"id": r.id, "type": r.type, **r.labels}
            for i, axis in enumerate(XYZ):
                row[f"{axis}_min_um"] = round(float(r.lo[i]), 3)
                row[f"{axis}_max_um"] = round(float(r.hi[i]), 3)
            for i, axis in enumerate(XYZ):
                row[f"{axis}_center_um"] = round(float(r.center[i]), 3)
            for name, size in self.grids.items():
                for axis in ZARR_AXES:
                    i = XYZ.index(axis)
                    row[f"{name}_{axis}_start"] = max(0, math.floor(r.lo[i] / size[axis]))
                    row[f"{name}_{axis}_stop"] = max(0, math.floor(r.hi[i] / size[axis]) + 1)
            row["reviewer"] = self.reviewer
            row["first_seen"] = self.first_seen.get(r.id)
            rows.append(row)
        return rows


def _brief(region: Region) -> dict[str, Any]:
    """Describe a region in a line.

    Parameters
    ----------
    region : Region
        Region.

    Returns
    -------
    dict
        Id, type, set labels and centre (µm).
    """
    labels = {k: v for k, v in region.labels.items() if v is not None}
    center = [round(float(v), 1) for v in region.center]
    return {"id": region.id, "type": region.type, "labels": labels, "center_um": center}


def write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str] | None = None) -> Path:
    """Write rows to CSV.

    Parameters
    ----------
    path : Path
        Output file.
    rows : list[dict]
        Rows.
    columns : list[str] or None
        Column order; defaults to the first row's keys.

    Returns
    -------
    Path
        The file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = columns or (list(rows[0]) if rows else [])
    with path.open("w", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    return path


def cells_in(regions: list[Region], keys: list[str], points: np.ndarray) -> dict[str, list[str]]:
    """Find which cells (by centroid) lie in each region.

    Parameters
    ----------
    regions : list[Region]
        Regions (only boxes and ellipsoids contain cells).
    keys : list[str]
        Cell keys.
    points : np.ndarray
        ``(n, 3)`` centroids, ``[x, y, z]`` µm.

    Returns
    -------
    dict[str, list[str]]
        Region id -> cell keys inside it.
    """
    out = {}
    for region in regions:
        inside = np.nonzero(region.contains(points))[0] if len(points) else []
        out[region.id] = [keys[i] for i in inside]
    return out
