"""Discovery adapters: turn a dataset key (e.g. a mouse id) into its record."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from neuroglancer_workbench.packs.models import DiscoverySpec

from . import docdb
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


def aind_docdb(source: DataSource, spec: DiscoverySpec, key: str) -> dict[str, Any]:
    """Build a record from a subject's DocDB asset names.

    ``options.fields`` maps each record field to a rule over asset names:

    - ``pattern``: a regex matched against the whole name; ``{key}`` is the subject id.
    - ``number_by`` (optional): a named group. Matches are grouped by it, numbered in
      ascending order and labelled with ``label`` (default ``"{n}"``, e.g. ``"R{n}"``), so
      the field becomes ``{label: name}``. Without it the field is the single chosen name.
    - Within a group (or overall), the name that sorts last wins: for a/ND names, the latest
      processing. ``options.pin`` (field -> name, or field -> {label: name}) overrides a
      choice, and also supplies assets DocDB doesn't index.
    - A dotted field name (``derived_assets.hcr_release``) sets a nested key.

    ``options.filter`` adds a DocDB filter (e.g. a project name; combined with the subject
    by ``$and``) and ``options.url`` replaces the endpoint.

    Parameters
    ----------
    source : DataSource
        Where to read from.
    spec : DiscoverySpec
        Discovery settings.
    key : str
        Subject id.

    Returns
    -------
    dict[str, Any]
        Field -> name, or field -> {label: name}; fields without matches are left out.

    Raises
    ------
    SourceError
        If the subject has no DocDB records, or a rule is malformed.
    """
    extra = spec.options.get("filter")
    query = {"$and": [docdb.subject_filter(key), extra]} if extra else docdb.subject_filter(key)
    url = spec.options.get("url", docdb.DOCDB_URL)
    names = sorted({r["name"] for r in docdb.find(source, query, {"name": 1}, url) if "name" in r})
    if not names:
        raise SourceError(f"no DocDB records for subject '{key}'")
    record: dict[str, Any] = {}
    pins = spec.options.get("pin", {})
    for field, rule in spec.options.get("fields", {}).items():
        try:
            pattern = re.compile(str(rule["pattern"]).replace("{key}", re.escape(key)))
        except (KeyError, re.error) as err:
            raise SourceError(f"discovery field '{field}': bad pattern ({err})") from None
        matches = [(m, n) for n in names if (m := pattern.fullmatch(n))]
        group = rule.get("number_by")
        if not group:
            # A pin also covers assets DocDB doesn't index.
            chosen = pins.get(field) or (matches[-1][1] if matches else None)
            if chosen:
                _set(record, field, chosen)
            continue
        if group not in pattern.groupindex:
            raise SourceError(f"discovery field '{field}': no group '{group}' in the pattern")
        newest = {m[group]: n for m, n in matches}  # names are sorted, so the last one wins
        label = str(rule.get("label", "{n}"))
        numbered = {label.format(n=i): newest[g] for i, g in enumerate(sorted(newest), 1)}
        numbered.update(pins.get(field, {}))
        if numbered:
            _set(record, field, numbered)
    return record


def _set(record: dict[str, Any], field: str, value: Any) -> None:  # noqa: ANN401
    """Set a record field; a dotted name (``derived_assets.x``) sets a nested key.

    Parameters
    ----------
    record : dict
        Record being built.
    field : str
        Field name.
    value : Any
        Value.
    """
    *parents, last = field.split(".")
    for part in parents:
        record = record.setdefault(part, {})
    record[last] = value


ADAPTERS: dict[str, Callable[[DataSource, DiscoverySpec, str], dict[str, Any]]] = {
    "ophys_mfish_catalog": ophys_mfish_catalog,
    "aind_docdb": aind_docdb,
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
