"""Tests for model-level validators and template helpers."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from neuroglancer_workbench.packs.models import (
    AssetSpec,
    CoordinatesSpec,
    EntitySpec,
    ParamSpec,
    ReviewFieldSpec,
    TableCoordinates,
    TableSpec,
)
from neuroglancer_workbench.packs.templates import (
    entity_names,
    index_names,
    is_template,
    iter_strings,
    template_roots,
)


@pytest.mark.parametrize(
    ("model", "data", "message"),
    [
        (CoordinatesSpec, {"units": "um", "axes": ["x"]}, "voxel_size is required"),
        (TableSpec, {"format": "csv"}, "pending: true"),
        (EntitySpec, {"key": ["a"], "centroid": ["x", "y", "z"]}, "need a 'table'"),
        (EntitySpec, {"key": ["a"], "members_of": "cell"}, "needs a 'member_key'"),
        (ReviewFieldSpec, {"type": "enum"}, "enum fields need 'values'"),
        (
            AssetSpec,
            {"path": "p", "voxel_size": {"x": 1.0}, "grid": {"asset": "a"}},
            "not both",
        ),
        (TableCoordinates, {"units": "voxel"}, "voxel coordinates need a 'grid'"),
    ],
)
def test_model_validators(model: type, data: dict, message: str) -> None:
    """Model validators explain what is missing."""
    with pytest.raises(ValidationError, match=message):
        model.model_validate(data)


def test_param_required() -> None:
    """A parameter is required exactly when no default was written."""
    assert ParamSpec.model_validate({"type": "str"}).required
    assert not ParamSpec.model_validate({"type": "str", "default": None}).required


def test_template_roots_and_indexes() -> None:
    """Roots drop index and attribute parts; bare indexes are reported separately."""
    template = "{rounds[round]}/x/{entity.cell.centroid}/{a[0]}"
    assert template_roots(template) == {"rounds", "entity", "a"}
    assert index_names(template) == {"round"}
    assert entity_names(template + "{entity.match.members[round].id}") == {"cell", "match"}
    with pytest.raises(ValueError, match="positional"):
        template_roots("{}")


@pytest.mark.parametrize(
    ("value", "expected"),
    [(1, False), ("plain", False), ("{{escaped}}", False), ("{x}", True), ("{x", True)],
)
def test_is_template(value: object, expected: bool) -> None:
    """Only strings with fields, or malformed braces, are templates."""
    assert is_template(value) is expected


def test_iter_strings() -> None:
    """Strings are collected from nested mappings and lists."""
    assert iter_strings({"a": ["x", {"b": "y"}], "c": 1}) == ["x", "y"]
