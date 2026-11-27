"""AIND DocDB: the metadata index of every data asset (one ``metadata.nd.json`` per asset).

DocDB is read through its public REST API, which needs no credentials. Records hold the asset
``name``, its ``location`` (S3 prefix) and the metadata files (``data_description``,
``subject``, ``procedures``, ``acquisition``/``session``, ``instrument``/``rig``,
``processing``, ``quality_control``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

from .sources import DataSource, SourceError, read_json

DOCDB_URL = "https://api.allenneuraldynamics.org/v1/metadata_index/data_assets"
PAGE = 500
# <modality>_<subject>_<acquisition datetime>[_<process>_<datetime>]
NAME = re.compile(
    r"^(?P<platform>[A-Za-z][\w-]*?)_(?P<subject>[\w-]+?)_"
    r"(?P<acquired>\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})"
    r"(?:_(?P<process>.+?)_(?P<processed>\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}))?$"
)


def subject_filter(subject: str) -> dict[str, Any]:
    """Match records of one subject, by ``subject.json`` or ``data_description.json``.

    Derived assets built from several acquisitions may have no subject record, so both
    fields are tried.

    Parameters
    ----------
    subject : str
        Subject id.

    Returns
    -------
    dict
        A DocDB (MongoDB) filter.
    """
    return {"$or": [{"subject.subject_id": subject}, {"data_description.subject_id": subject}]}


def find(
    source: DataSource,
    query: Mapping[str, Any],
    projection: Mapping[str, Any],
    url: str = DOCDB_URL,
    page: int = PAGE,
) -> list[dict[str, Any]]:
    """Return every record matching a query, a page at a time.

    Parameters
    ----------
    source : DataSource
        Reads (and caches) the API responses.
    query : Mapping
        DocDB (MongoDB) filter.
    projection : Mapping
        Fields to return.
    url : str
        Collection endpoint.
    page : int
        Records per request.

    Returns
    -------
    list[dict]
        Records, sorted by name.

    Raises
    ------
    SourceError
        If DocDB returns something other than a list of records.
    """
    records: list[dict[str, Any]] = []
    while True:
        params = {
            "filter": json.dumps(query, sort_keys=True),
            "projection": json.dumps(projection, sort_keys=True),
            "sort": json.dumps({"name": 1}),
            "limit": page,
            "skip": len(records),
        }
        batch = read_json(source, f"{url}?{urlencode(params)}")
        if not isinstance(batch, list):
            raise SourceError(f"DocDB returned {type(batch).__name__}, not a list of records")
        records += batch
        if len(batch) < page:
            return records


def parse_name(name: str) -> dict[str, str] | None:
    """Split an AIND asset name into platform, subject, acquisition and processing parts.

    Parameters
    ----------
    name : str
        E.g. ``HCR_839909_2026-07-23_13-00-00_processed_2026-07-30_21-17-42``.

    Returns
    -------
    dict or None
        ``platform``, ``subject``, ``acquired``, ``process`` (``raw`` when absent) and
        ``processed``; None for names that don't follow the convention.
    """
    match = NAME.match(name)
    if not match:
        return None
    parts = match.groupdict()
    if parts["process"] is None:
        parts["process"], parts["processed"] = "raw", ""
    return parts
