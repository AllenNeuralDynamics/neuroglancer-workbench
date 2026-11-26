"""Regions: review annotations read as labelled shapes, and labels written back to them.

Enum and bool fields are stored as annotation properties (value 0 means "unset"). Text and
number fields are stored as ``field: value`` lines in the annotation's description (numbers
are also shown as properties). Free text that isn't a ``field: value`` line goes to a text
field named ``note``.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from neuroglancer_workbench.engine.layers import UNSET
from neuroglancer_workbench.packs.models import ReviewSchemaSpec

NOTE = "note"
_LINE = re.compile(r"^\s*([A-Za-z_]\w*)\s*:\s*(.*)$")
_TRUE = {"true", "yes", "1"}
_FALSE = {"false", "no", "0"}
_TYPES = {
    "axis_aligned_bounding_box": "box",
    "ellipsoid": "ellipsoid",
    "point": "point",
    "line": "line",
}


class ReviewError(Exception):
    """A review request can't be carried out; the message says why."""


@dataclass
class Region:
    """One reviewed region.

    Attributes
    ----------
    id : str
        Annotation id.
    type : str
        ``point``, ``box``, ``ellipsoid`` or ``line``.
    lo : np.ndarray
        Lower ``[x, y, z]`` bound, µm.
    hi : np.ndarray
        Upper ``[x, y, z]`` bound, µm.
    radii : np.ndarray or None
        Ellipsoid radii, µm.
    labels : dict[str, Any]
        Field -> value; None when unset.
    """

    id: str
    type: str
    lo: np.ndarray
    hi: np.ndarray
    radii: np.ndarray | None = None
    labels: dict[str, Any] = field(default_factory=dict)

    @property
    def center(self) -> np.ndarray:
        """Centre, µm.

        Returns
        -------
        np.ndarray
            ``[x, y, z]``.
        """
        return (self.lo + self.hi) / 2

    def contains(self, points: np.ndarray) -> np.ndarray:
        """Which ``[x, y, z]`` µm points lie inside the region (points and lines hold none).

        Parameters
        ----------
        points : np.ndarray
            ``(n, 3)`` array.

        Returns
        -------
        np.ndarray
            Boolean mask.
        """
        if self.type == "box":
            return np.all((points >= self.lo) & (points <= self.hi), axis=1)
        if self.type == "ellipsoid" and np.all(self.radii > 0):
            return np.sum(((points - self.center) / self.radii) ** 2, axis=1) <= 1
        return np.zeros(len(points), dtype=bool)


def _geometry(annotation: dict[str, Any]) -> tuple[str, np.ndarray, np.ndarray, np.ndarray | None]:
    """Read an annotation's shape.

    Parameters
    ----------
    annotation : dict
        Neuroglancer annotation JSON.

    Returns
    -------
    tuple
        Type, lower bound, upper bound and (for ellipsoids) radii.

    Raises
    ------
    ReviewError
        For shapes reviews don't support.
    """
    kind = _TYPES.get(annotation.get("type", ""))
    if kind is None:
        raise ReviewError(f"unsupported annotation type {annotation.get('type')!r}")
    if kind == "point":
        p = np.asarray(annotation["point"], dtype=float)
        return kind, p, p, None
    if kind == "ellipsoid":
        c = np.asarray(annotation["center"], dtype=float)
        r = np.abs(np.asarray(annotation["radii"], dtype=float))
        return kind, c - r, c + r, r
    a = np.asarray(annotation["pointA"], dtype=float)
    b = np.asarray(annotation["pointB"], dtype=float)
    return kind, np.minimum(a, b), np.maximum(a, b), None


DESCRIBED = ("str", "int", "float")


def _described_fields(description: str | None, schema: ReviewSchemaSpec) -> dict[str, Any]:
    """Read the fields kept in an annotation description (text and numbers).

    Parameters
    ----------
    description : str or None
        Description.
    schema : ReviewSchemaSpec
        Review schema.

    Returns
    -------
    dict[str, Any]
        Field -> value; numbers that don't parse are left out.
    """
    kinds = {n: f.type for n, f in schema.fields.items() if f.type in DESCRIBED}
    out: dict[str, Any] = {}
    loose = []
    for line in (description or "").splitlines():
        match = _LINE.match(line)
        if match and match.group(1) in kinds:
            name, text = match.group(1), match.group(2).strip()
            try:
                out[name] = {"int": int, "float": float}.get(kinds[name], str)(text)
            except ValueError:
                continue
        elif line.strip():
            loose.append(line.strip())
    if loose and kinds.get(NOTE) == "str":
        out[NOTE] = " ".join([str(out.get(NOTE, "")), *loose]).strip()
    return out


def read_labels(
    annotation: dict[str, Any], layer: dict[str, Any], schema: ReviewSchemaSpec
) -> dict[str, Any]:
    """Decode an annotation's labels.

    Parameters
    ----------
    annotation : dict
        Annotation JSON.
    layer : dict
        Its layer JSON (for the property definitions).
    schema : ReviewSchemaSpec
        Review schema.

    Returns
    -------
    dict[str, Any]
        Every schema field -> value, None when unset.
    """
    definitions = {p["id"]: p for p in layer.get("annotationProperties", [])}
    values = dict(zip(definitions, annotation.get("props", [])))
    described = _described_fields(annotation.get("description"), schema)
    labels: dict[str, Any] = {}
    for name, spec in schema.fields.items():
        raw = values.get(name)
        if spec.type in DESCRIBED:
            value = described.get(name)
            labels[name] = None if value == "" else value
        elif raw is not None and name in definitions:
            prop = definitions[name]
            label = dict(zip(prop["enum_values"], prop["enum_labels"])).get(int(raw), UNSET)
            if label == UNSET:
                labels[name] = None
            else:
                labels[name] = label == "yes" if spec.type == "bool" else label
        else:
            labels[name] = None
    return labels


def read_regions(layer: dict[str, Any], schema: ReviewSchemaSpec) -> list[Region]:
    """Read every annotation of a review layer as a region.

    Parameters
    ----------
    layer : dict
        Review layer JSON.
    schema : ReviewSchemaSpec
        Review schema.

    Returns
    -------
    list[Region]
        Regions in drawing order; unsupported shapes (e.g. polylines) are skipped.
    """
    out = []
    for annotation in layer.get("annotations", []):
        try:
            kind, lo, hi, radii = _geometry(annotation)
        except ReviewError:
            continue
        labels = read_labels(annotation, layer, schema)
        out.append(Region(str(annotation["id"]), kind, lo, hi, radii, labels))
    return out


def check_labels(labels: dict[str, Any], schema: ReviewSchemaSpec) -> dict[str, Any]:
    """Validate and normalize labels against a schema (None clears a field).

    Parameters
    ----------
    labels : dict
        Field -> value.
    schema : ReviewSchemaSpec
        Review schema.

    Returns
    -------
    dict[str, Any]
        Normalized labels.

    Raises
    ------
    ReviewError
        For unknown fields or values of the wrong type.
    """
    out: dict[str, Any] = {}
    for name, value in labels.items():
        spec = schema.fields.get(name)
        if spec is None:
            raise ReviewError(f"unknown field '{name}'; fields are {sorted(schema.fields)}")
        if value is None:
            out[name] = None
        elif spec.type == "enum":
            match = [v for v in spec.values if v.lower() == str(value).strip().lower()]
            if not match:
                raise ReviewError(f"'{value}' is not a value of '{name}'; use one of {spec.values}")
            out[name] = match[0]
        elif spec.type == "bool":
            text = str(value).strip().lower()
            if text not in _TRUE | _FALSE:
                raise ReviewError(f"'{name}' needs true or false, got {value!r}")
            out[name] = text in _TRUE
        elif spec.type in ("int", "float"):
            try:
                out[name] = int(value) if spec.type == "int" else float(value)
            except (TypeError, ValueError):
                raise ReviewError(f"'{name}' needs a number, got {value!r}") from None
        else:
            out[name] = str(value).strip()
    return out


def write_labels(
    annotation: dict[str, Any],
    layer: dict[str, Any],
    schema: ReviewSchemaSpec,
    labels: dict[str, Any],
) -> None:
    """Set labels on an annotation in place (fields not given keep their values).

    Parameters
    ----------
    annotation : dict
        Annotation JSON, changed in place.
    layer : dict
        Its layer JSON.
    schema : ReviewSchemaSpec
        Review schema.
    labels : dict
        Normalized labels (see :func:`check_labels`).
    """
    current = read_labels(annotation, layer, schema)
    current.update(labels)
    props = []
    for prop in layer.get("annotationProperties", []):
        value = current.get(prop["id"])
        if "enum_labels" in prop:
            if isinstance(value, bool):
                value = "yes" if value else "no"
            codes = dict(zip(prop["enum_labels"], prop["enum_values"]))
            props.append(codes.get(UNSET if value is None else value, 0))
        else:
            props.append(0 if value is None else value)
    annotation["props"] = props
    # Text and numbers go in the description as `field: value` lines, so unset stays unset
    # and a note can't be mistaken for another field.
    lines = [
        f"{n}: {' '.join(str(current[n]).split())}"
        for n, f in schema.fields.items()
        if f.type in DESCRIBED and current.get(n) is not None and current.get(n) != ""
    ]
    if lines:
        annotation["description"] = "\n".join(lines)
    else:
        annotation.pop("description", None)


def new_box(lo: list[float], hi: list[float]) -> dict[str, Any]:
    """Make a box annotation.

    Parameters
    ----------
    lo : list[float]
        One corner, ``[x, y, z]`` µm.
    hi : list[float]
        The opposite corner.

    Returns
    -------
    dict[str, Any]
        Annotation JSON with a new id and no labels.
    """
    return {
        "type": "axis_aligned_bounding_box",
        "id": uuid.uuid4().hex,
        "pointA": [float(v) for v in lo],
        "pointB": [float(v) for v in hi],
        "props": [],
    }
