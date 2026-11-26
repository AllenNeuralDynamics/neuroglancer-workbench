"""Pytest plugin: every ``project.yaml`` under a collected path becomes a set of contract tests.

Installed packages register this plugin automatically (``pytest11`` entry point), so a repo
holding packs only needs ``pytest projects/``. Tier 1 (schema) is implemented; tiers 2-3
(render, data contract) add more items per pack as the engine grows.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from neuroglancer_workbench.packs import PackValidationError, load_pack


def pytest_configure(config: pytest.Config) -> None:
    """Register the contract-tier markers.

    Parameters
    ----------
    config : pytest.Config
        Pytest configuration.
    """
    config.addinivalue_line("markers", "tier1: pack schema checks (offline, fast)")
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
            One item per contract check.
        """
        item = PackSchemaItem.from_parent(self, name="schema")
        item.add_marker("tier1")
        yield item


class PackSchemaItem(pytest.Item):
    """Tier 1: the pack loads and every cross-file reference resolves."""

    def runtest(self) -> None:
        """Load and validate the pack."""
        load_pack(self.path.parent)

    def repr_failure(self, excinfo: pytest.ExceptionInfo[BaseException]) -> str:
        """Show the list of pack issues instead of a traceback.

        Parameters
        ----------
        excinfo : pytest.ExceptionInfo
            The failure.

        Returns
        -------
        str
            Readable failure text.
        """
        if isinstance(excinfo.value, PackValidationError):
            return str(excinfo.value)
        return str(super().repr_failure(excinfo))

    def reportinfo(self) -> tuple[Path, int | None, str]:
        """Describe the item in reports.

        Returns
        -------
        tuple[Path, int or None, str]
            File, line and label.
        """
        return self.path, None, f"pack schema: {self.path.parent.name}"
