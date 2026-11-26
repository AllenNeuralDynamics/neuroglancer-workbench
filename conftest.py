"""Repository pytest configuration.

The contract-test plugin is loaded here instead of through its ``pytest11`` entry point (which
``pyproject.toml`` disables for this repo with ``-p no:neuroglancer_workbench``), so that coverage
is already running when the plugin module is imported.
"""

pytest_plugins = ["neuroglancer_workbench.testkit.plugin"]
