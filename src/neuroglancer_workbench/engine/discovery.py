"""Discovery adapters: turn a dataset key (e.g. a mouse id) into its record."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from neuroglancer_workbench.packs.models import DiscoverySpec

from .sources import DataSource, SourceError, read_json

CATALOG_URL = "https://raw.githubusercontent.com/AllenNeuralDynamics/ophys-mfish-dataset-catalog/main/mice/{key}.json"


def ophys_mfish_catalog(source: DataSource, spec: DiscoverySpec, key: str) -> dict[str, Any]:
    """Read a mouse record from the ophys-mFISH dataset catalog.

    Parameters
    ----------
    source : DataSource
        Where to read from.
    spec : DiscoverySpec
        Discovery settings; ``options.url`` overrides the catalog URL template (``{key}``).
    key : str
        Mouse id.

    Returns
    -------
    dict[str, Any]
        The mouse record (``rounds``, ``derived_assets``, ...).
    """
    return read_json(source, spec.options.get("url", CATALOG_URL).format(key=key))


def static(source: DataSource, spec: DiscoverySpec, key: str) -> dict[str, Any]:  # noqa: ARG001
    """Return a record listed inline in ``discovery.options.records``.

    Parameters
    ----------
    source : DataSource
        Unused.
    spec : DiscoverySpec
        Discovery settings holding ``options.records``.
    key : str
        Record key.

    Returns
    -------
    dict[str, Any]
        The record.

    Raises
    ------
    SourceError
        If the key is not listed.
    """
    records = spec.options.get("records", {})
    if key not in records:
        raise SourceError(f"no record '{key}' in discovery.options.records")
    return records[key]


ADAPTERS: dict[str, Callable[[DataSource, DiscoverySpec, str], dict[str, Any]]] = {
    "ophys_mfish_catalog": ophys_mfish_catalog,
    "static": static,
}


def discover(source: DataSource, spec: DiscoverySpec, key: str) -> dict[str, Any]:
    """Look up one dataset record with the pack's adapter.

    Parameters
    ----------
    source : DataSource
        Where to read from.
    spec : DiscoverySpec
        Discovery settings.
    key : str
        Dataset key.

    Returns
    -------
    dict[str, Any]
        The record.
    """
    return ADAPTERS[spec.adapter](source, spec, key)
