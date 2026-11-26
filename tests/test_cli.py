"""Tests for the ``ngw`` command line."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from neuroglancer_workbench.cli import main
from neuroglancer_workbench.packs import load_pack


def test_init_creates_valid_pack(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A freshly initialised pack validates and lists its draft recipe."""
    assert main(["project", "init", "new_proj", "--dir", str(tmp_path)]) == 0
    assert (tmp_path / "new_proj" / "CONTEXT.md").exists()
    assert main(["project", "validate", "--dir", str(tmp_path)]) == 0
    assert main(["project", "list", str(tmp_path / "new_proj")]) == 0
    out = capsys.readouterr().out
    assert "ok   new_proj" in out
    assert "overview" in out and "draft" in out


def test_init_rejects_bad_id_and_existing(tmp_path: Path) -> None:
    """Invalid ids and existing packs are refused."""
    assert main(["project", "init", "Bad-Id", "--dir", str(tmp_path)]) == 2
    (tmp_path / "taken").mkdir()
    assert main(["project", "init", "taken", "--dir", str(tmp_path)]) == 1


@pytest.mark.parametrize("name", ["HCR: cell types", "No", "a 'quoted' #name"])
def test_init_quotes_any_name(tmp_path: Path, name: str) -> None:
    """Names with YAML syntax still produce a valid pack with that exact name."""
    assert main(["project", "init", "p", "--name", name, "--dir", str(tmp_path)]) == 0
    assert load_pack(tmp_path / "p").project.name == name


def test_validate_and_list_report_failures(
    pack_files: dict[str, Any],
    write_pack: Callable[[dict[str, Any]], Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Invalid packs fail validation and are flagged in listings."""
    pack_files["recipes/view.yaml"]["id"] = "other"
    root = write_pack(pack_files)
    assert main(["project", "validate", str(root)]) == 1
    assert main(["project", "list", "--dir", str(root.parent)]) == 1
    out = capsys.readouterr().out
    assert "FAIL pack 'demo'" in out
    assert "demo: invalid" in out


def test_validate_without_packs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Validating an empty directory is an error, not a silent pass."""
    assert main(["project", "validate", "--dir", str(tmp_path)]) == 1
    assert "no packs found" in capsys.readouterr().out
