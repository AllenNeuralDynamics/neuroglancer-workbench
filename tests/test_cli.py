"""Tests for the ``ngw`` command line."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from neuroglancer_workbench import cli
from neuroglancer_workbench.cli import main
from neuroglancer_workbench.engine import SourceError
from neuroglancer_workbench.packs import load_pack

PROJECTS = Path(__file__).parents[1] / "projects"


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


def test_recipe_render_offline(capsys: pytest.CaptureFixture[str]) -> None:
    """A recipe renders from the pack's fixtures to a link, or to JSON with provenance."""
    args = ["recipe", "render", "hcr_ctl", "round_view", "-p", "mouse=800792", "-p", "round=R2"]
    assert main([*args, "--offline", "--dir", str(PROJECTS)]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("https://")
    missing = ["recipe", "render", "hcr_ctl", "cell", "-p", "mouse=800792", "-p", "round=R2"]
    assert main([*missing, "-p", "cell_id=999999", "--offline", "--dir", str(PROJECTS)]) == 0
    assert "warning: cell {'cell_id': 999999} not found" in capsys.readouterr().err
    assert main([*args, "--offline", "--json", "--dir", str(PROJECTS)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ran_with"]["params"]["round"] == "R2"
    assert out["state"]["layers"][1]["name"].startswith("R2 ")


def test_recipe_render_errors(capsys: pytest.CaptureFixture[str]) -> None:
    """Malformed parameters and render failures are reported without a traceback."""
    pack = str(PROJECTS / "hcr_ctl")
    assert main(["recipe", "render", pack, "round_view", "-p", "mouse"]) == 2
    assert main(["recipe", "render", pack, "nope", "--offline"]) == 1
    assert "unknown recipe 'nope'" in capsys.readouterr().err


def test_fetch_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Remote files are copied into the fixture layout; CSVs can be cut to some rows."""
    remote = {
        "s3://b/t.csv": b"cell_id,x\n1,5\n2,6\n3,7\n",
        "https://h.org/a.json": b"{}",
    }

    class FakeSource:
        """Serve ``remote`` instead of the network."""

        def __init__(self, _cache: Path) -> None:
            """Ignore the cache directory."""

        def read_bytes(self, url: str) -> bytes:
            """Return a remote file.

            Parameters
            ----------
            url : str
                URL.

            Returns
            -------
            bytes
                Content.

            Raises
            ------
            SourceError
                If the URL is unknown.
            """
            if url not in remote:
                raise SourceError(f"missing {url}")
            return remote[url]

    monkeypatch.setattr(cli, "HttpSource", FakeSource)
    (tmp_path / "p").mkdir()
    urls = ["s3://b/t.csv", "https://h.org/a.json"]
    assert (
        main([
            "project",
            "fetch-fixture",
            "p",
            *urls,
            "--rows",
            "cell_id=1,3",
            "--dir",
            str(tmp_path),
        ])
        == 0
    )
    data = tmp_path / "p" / "fixtures" / "data"
    assert (data / "s3" / "b" / "t.csv").read_text(encoding="utf-8") == "cell_id,x\n1,5\n3,7\n"
    assert (data / "https" / "h.org" / "a.json").read_bytes() == b"{}"
    assert main(["project", "fetch-fixture", "p", "s3://b/none", "--dir", str(tmp_path)]) == 1


def test_properties_build_and_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Labels build offline into the cache (or --out); --upload copies them with the aws CLI."""
    from neuroglancer_workbench.engine import properties

    monkeypatch.setattr(cli, "default_cache_dir", lambda: tmp_path / "cache")
    base = ["project", "properties", "p3", "cell_type_properties", "--key", "839909"]
    assert main([*base, "--offline", "--dir", str(PROJECTS)]) == 0
    # outside the read cache, so an unpublished build never looks published
    written = tmp_path / "cache" / "ngw-properties" / "p3_cell_type_properties_839909.json"
    info = json.loads(written.read_text())
    assert "#" not in capsys.readouterr().out and len(info["inline"]["ids"]) > 1

    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kw: Any) -> Any:  # noqa: ANN401
        """Record the command; the first upload succeeds, later ones are denied.

        Returns
        -------
        Any
            A stand-in for ``CompletedProcess``.
        """
        calls.append(cmd)
        ok = len(calls) == 1
        return type(
            "Done",
            (),
            {"returncode": 0 if ok else 1, "stderr": "" if ok else "denied", "stdout": ""},
        )

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    out = tmp_path / "x" / "info"
    args = [*base, "--offline", "--upload", "--out", str(out), "--dir", str(PROJECTS)]
    assert main(args) == 0 and out.is_file()
    assert calls[0][:3] == ["aws", "s3", "cp"] and calls[0][4].endswith("/p3/cell_types/info")
    assert "uploaded: precomputed://s3://" in capsys.readouterr().out
    assert main(args) == 1 and "upload failed: denied" in capsys.readouterr().err

    nope = [*base[:3], "nope", *base[4:], "--offline", "--dir", str(PROJECTS)]
    assert main(nope) == 1 and "not a segment_properties asset" in capsys.readouterr().err
    monkeypatch.setattr(properties, "build_for", lambda *a: ("https://h/x", info))
    assert main(args) == 1 and "can only upload to s3://" in capsys.readouterr().err
