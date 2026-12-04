"""Shared fixtures: a small, valid pack that tests mutate to provoke specific issues."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml


def minimal_files() -> dict[str, Any]:
    """Return the files of a small pack that exercises every validated reference.

    Returns
    -------
    dict[str, Any]
        Relative path -> YAML content (a mapping) or raw text.
    """
    return {
        "project.yaml": {
            "schema_version": "0.1",
            "id": "demo",
            "name": "Demo",
            "description": "A demo project.",
            "variables": ["round"],
            "defaults": {"round": "R1"},
            "discovery": {"adapter": "static", "key": "dataset", "fields": ["rounds"]},
            "assets": {
                "root": "s3://bucket/{rounds[round]}",
                "img": {"path": "{root}/img.zarr", "kind": "image"},
                "seg": {
                    "path": "{root}/seg.zarr",
                    "kind": "segmentation",
                    "voxel_size": {"x": 1.0},
                },
                "seg2": {
                    "path": "{root}/seg2.zarr",
                    "kind": "segmentation",
                    "grid": {"asset": "img", "level": 2},
                },
                "meta": {"path": "{root}/meta.json", "kind": "json"},
            },
            "labels": {"gene": {"asset": "meta", "json_path": "genes.{round}"}},
            "coordinates": {
                "units": "um",
                "axes": ["z", "y", "x"],
                "voxel_size": {"x": 1.0, "y": 1.0, "z": 1.0},
            },
            "entities": {
                "cell": {
                    "key": ["cell_id"],
                    "table": "cells",
                    "label_asset": "seg",
                    "centroid": ["x", "y", "z"],
                },
                "group": {
                    "key": ["group_id"],
                    "table": "groups",
                    "members_of": "cell",
                    "member_key": ["cell_id"],
                },
                "thing": {"key": ["thing_id"]},
            },
            "tables": {
                "cells": {
                    "path": "{root}/cells.parquet",
                    "format": "parquet",
                    "columns": ["cell_id", "x", "y", "z"],
                    "coordinates": {"units": "voxel", "grid": {"asset": "img"}},
                },
                "groups": {
                    "pending": True,
                    "format": "parquet",
                    "columns": ["group_id", "cell_id"],
                },
            },
            "transforms": {
                "to_ref": {"path": "{root}/t.json", "kind": "affine", "reference": "R1"}
            },
        },
        "presets/demo.image.yaml": {
            "id": "demo.image",
            "kind": "image",
            "extends": "base.image",
            "settings": {"contrast": {"range": [1, 2]}},
        },
        "recipes/view.yaml": {
            "id": "view",
            "description": "A view.",
            "requires": ["tables.cells", "entities.thing"],
            "params": {
                "dataset": {"type": "str"},
                "cell_id": {"type": "int", "default": 1},
                "round": {"type": "str"},
                "preset": {"type": "str", "default": "demo.image", "choices": ["demo.image"]},
                "rounds": {"type": "list[str]", "default": []},
            },
            "build": [
                {
                    "block": "image_channels",
                    "asset": "img",
                    "round": "{round}",
                    "preset": "{preset}",
                    "transform": "to_ref",
                },
                {
                    "block": "for_each",
                    "var": "r",
                    "in": "{rounds}",
                    "do": [
                        {
                            "block": "panel",
                            "layers": [
                                {
                                    "block": "segmentation",
                                    "asset": "seg",
                                    "round": "{r}",
                                    "select": "{entity.cell.id}",
                                }
                            ],
                            "view": {"center": "{entity.cell.centroids[r]}"},
                        }
                    ],
                },
                {"block": "review_layer", "schema": "quality"},
                {
                    "block": "annotations_from_table",
                    "table": "cells",
                    "name": "pts",
                    "centroid": ["x", "y", "z"],
                    "preset": "base.annotation_points",
                },
                {"block": "layout", "type": "grid"},
                {"block": "view", "preset": "{round}"},
                {"block": "view", "preset": "demo.{round}"},
            ],
        },
        "reviews/quality.yaml": {
            "id": "quality",
            "description": "Quality review.",
            "geometry": ["box"],
            "fields": {"ok": {"type": "enum", "values": ["yes", "no"]}},
        },
    }


def write_files(root: Path, files: dict[str, Any]) -> Path:
    """Write pack files under ``root``.

    Parameters
    ----------
    root : Path
        Pack directory to create.
    files : dict[str, Any]
        Relative path -> mapping (dumped as YAML) or raw text.

    Returns
    -------
    Path
        The pack directory.
    """
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else yaml.safe_dump(content, sort_keys=False)
        path.write_text(text, encoding="utf-8")
    return root


@pytest.fixture
def pack_files() -> dict[str, Any]:
    """Return a fresh copy of the minimal pack's files.

    Returns
    -------
    dict[str, Any]
        Relative path -> content.
    """
    return minimal_files()


@pytest.fixture
def write_pack(tmp_path: Path) -> Callable[[dict[str, Any]], Path]:
    """Return a function that writes pack files to a temporary pack directory.

    Parameters
    ----------
    tmp_path : Path
        Pytest temporary directory.

    Returns
    -------
    Callable[[dict[str, Any]], Path]
        Writer returning the pack directory.
    """
    return lambda files: write_files(tmp_path / "projects" / "demo", files)
