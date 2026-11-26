"""Pytest plugin: every pack ``project.yaml`` under a collected path becomes contract tests.

Installed packages register this plugin automatically (``pytest11`` entry point), so a repo
holding packs only needs ``pytest projects/``.

- Tier 1 (``schema``): the pack loads and every cross-file reference resolves.
- Tier 2 (``render[<recipe>#<n>]``): each recipe example renders offline from the pack's
  ``fixtures/data`` and matches its golden snapshot in ``fixtures/golden``. Refresh
  snapshots with ``pytest --ngw-update-golden`` and review the diff.
"""

from __future__ import annotations

import difflib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from neuroglancer_workbench.engine import DirSource, EngineError, render_recipe
from neuroglancer_workbench.packs import PackValidationError, load_pack

GOLDEN_VIEWER = "https://neuroglancer.invalid/"


class GoldenMismatch(AssertionError):
    """A rendered view differs from its golden snapshot."""


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add ``--ngw-update-golden``.

    Parameters
    ----------
    parser : pytest.Parser
        Pytest option parser.
    """
    parser.addoption(
        "--ngw-update-golden",
        action="store_true",
        default=False,
        help="rewrite pack golden snapshots from the current render",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Register the contract-tier markers.

    Parameters
    ----------
    config : pytest.Config
        Pytest configuration.
    """
    config.addinivalue_line("markers", "tier1: pack schema checks (offline, fast)")
    config.addinivalue_line("markers", "tier2: recipe renders match golden snapshots (offline)")
    config.addinivalue_line("markers", "network: needs network access to data stores")


def pytest_collect_file(parent: pytest.Collector, file_path: Path) -> PackFile | None:
    """Collect pack contract tests from ``project.yaml`` files that declare a pack schema.

    Only files with a top-level ``schema_version:`` line are packs, so unrelated
    ``project.yaml`` files in repos that install this package are left alone.

    Parameters
    ----------
    parent : pytest.Collector
        Parent collector.
    file_path : Path
        Candidate file.

    Returns
    -------
    PackFile or None
        A collector for pack files, otherwise None.
    """
    if file_path.name == "project.yaml" and _declares_pack(file_path):
        return PackFile.from_parent(parent, path=file_path)
    return None


def _declares_pack(path: Path) -> bool:
    """Whether a file has a top-level ``schema_version:`` line (even if the YAML is broken).

    Parameters
    ----------
    path : Path
        A ``project.yaml`` file.

    Returns
    -------
    bool
        True for pack files.
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    return any(line.startswith("schema_version:") for line in text.splitlines())


class PackFile(pytest.File):
    """Collector for one pack, keyed on its ``project.yaml``."""

    def collect(self) -> Iterator[pytest.Item]:
        """Yield the pack's contract test items.

        Yields
        ------
        pytest.Item
            The schema check, then one render check per recipe example.
        """
        item = PackSchemaItem.from_parent(self, name="schema")
        item.add_marker("tier1")
        yield item
        try:
            pack = load_pack(self.path.parent)
        except Exception:  # noqa: BLE001 - the schema item reports why, with its traceback
            return
        for recipe in pack.recipes.values():
            for index in range(len(recipe.examples)):
                render = RenderItem.from_parent(
                    self, name=f"render[{recipe.id}#{index}]", recipe=recipe.id, index=index
                )
                render.add_marker("tier2")
                yield render


class _PackItem(pytest.Item):
    """Shared failure formatting for pack items."""

    def repr_failure(self, excinfo: pytest.ExceptionInfo[BaseException]) -> str:
        """Show pack issues, render errors and golden diffs without a traceback.

        Parameters
        ----------
        excinfo : pytest.ExceptionInfo
            The failure.

        Returns
        -------
        str
            Readable failure text.
        """
        if isinstance(excinfo.value, (PackValidationError, EngineError, GoldenMismatch)):
            return str(excinfo.value)
        return str(super().repr_failure(excinfo))

    def reportinfo(self) -> tuple[Path, int | None, str]:
        """Describe the item in reports.

        Returns
        -------
        tuple[Path, int or None, str]
            File, line and label.
        """
        return self.path, None, f"pack {self.path.parent.name}: {self.name}"


class PackSchemaItem(_PackItem):
    """Tier 1: the pack loads and every cross-file reference resolves."""

    def runtest(self) -> None:
        """Load and validate the pack."""
        load_pack(self.path.parent)


class RenderItem(_PackItem):
    """Tier 2: one recipe example renders from fixtures and matches its golden snapshot."""

    def __init__(self, *, recipe: str, index: int, **kwargs: Any) -> None:  # noqa: ANN401
        """Remember which recipe example to render."""
        super().__init__(**kwargs)
        self.recipe = recipe
        self.index = index

    def runtest(self) -> None:
        """Render the example and compare it to (or refresh) the golden snapshot.

        Raises
        ------
        GoldenMismatch
            If the snapshot is missing or differs.
        """
        root = self.path.parent
        pack = load_pack(root)
        example = pack.recipes[self.recipe].examples[self.index]
        view = render_recipe(
            pack, self.recipe, example, DirSource(root / "fixtures" / "data"), GOLDEN_VIEWER
        )
        rendered = json.dumps(
            {"state": view.state, "warnings": view.warnings}, indent=1, sort_keys=True
        )
        golden = root / "fixtures" / "golden" / f"{self.recipe}-{self.index}.json"
        if self.config.getoption("ngw_update_golden"):
            golden.parent.mkdir(parents=True, exist_ok=True)
            golden.write_text(rendered + "\n", encoding="utf-8", newline="\n")
            return
        if not golden.is_file():
            raise GoldenMismatch(
                f"no golden snapshot {golden.name}; run pytest --ngw-update-golden"
            )
        expected = golden.read_text(encoding="utf-8").rstrip("\n")
        if expected != rendered:
            diff = difflib.unified_diff(
                expected.splitlines(), rendered.splitlines(), "golden", "rendered", lineterm="", n=2
            )
            lines = list(diff)
            raise GoldenMismatch(
                f"{golden.name} differs from the render:\n" + "\n".join(lines[:80])
            )
