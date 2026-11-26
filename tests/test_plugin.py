"""Tests for the contract-test pytest plugin, run in isolated pytest sessions."""

from __future__ import annotations

from typing import Any

import pytest

from neuroglancer_workbench.testkit import plugin
from tests.conftest import write_files


def test_valid_pack_collects_passing_schema_test(
    pytester: pytest.Pytester, pack_files: dict[str, Any]
) -> None:
    """A project.yaml becomes a passing, tier1-marked schema item."""
    write_files(pytester.path / "projects" / "demo", pack_files)
    result = pytester.runpytest("projects", "-v", "-m", "tier1")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*project.yaml::schema PASSED*"])


def test_invalid_pack_shows_issue_list(
    pytester: pytest.Pytester, pack_files: dict[str, Any]
) -> None:
    """Failures list the pack issues rather than a traceback."""
    pack_files["recipes/view.yaml"]["id"] = "other"
    write_files(pytester.path / "projects" / "demo", pack_files)
    result = pytester.runpytest("projects")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*pack 'demo' has 1 issue(s):*", "*must match the file name*"])


def test_unrelated_project_yaml_is_ignored(pytester: pytest.Pytester) -> None:
    """A project.yaml without a pack schema_version is not collected."""
    (pytester.path / "other").mkdir()
    (pytester.path / "other" / "project.yaml").write_text(
        "name: something else\n", encoding="utf-8"
    )
    result = pytester.runpytest("other")
    assert result.ret == pytest.ExitCode.NO_TESTS_COLLECTED


def test_unexpected_errors_keep_traceback(
    pytester: pytest.Pytester, pack_files: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Errors other than pack issues are reported normally."""

    def boom(_: object) -> None:
        """Simulate a bug in the loader.

        Raises
        ------
        RuntimeError
            Always.
        """
        raise RuntimeError("loader bug")

    monkeypatch.setattr(plugin, "load_pack", boom)
    write_files(pytester.path / "projects" / "demo", pack_files)
    result = pytester.runpytest("projects")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*RuntimeError: loader bug*"])
