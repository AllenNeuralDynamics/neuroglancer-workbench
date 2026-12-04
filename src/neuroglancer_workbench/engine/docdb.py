"""AIND DocDB: the metadata index of every data asset (one ``metadata.nd.json`` per asset).

DocDB is read through its public REST API, which needs no credentials. Records hold the asset
``name``, its ``location`` (S3 prefix) and the metadata files (``data_description``,
``subject``, ``procedures``, ``acquisition``/``session``, ``instrument``/``rig``,
``processing``, ``quality_control``).
"""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlencode

from .sources import DataSource, SourceError, read_json

DOCDB_URL = "https://api.allenneuraldynamics.org/v1/metadata_index/data_assets"
# Mongo aggregation pipelines (POST a JSON list); no credentials needed.
AGGREGATE_URL = "https://api.allenneuraldynamics.org/v2/metadata_index/data_assets/aggregate"
PAGE = 500
Poster = Callable[[str, bytes], bytes]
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


def _post(url: str, body: bytes) -> bytes:
    """POST a JSON body and return the response (the default ``Poster``).

    Parameters
    ----------
    url : str
        Endpoint.
    body : bytes
        JSON request body.

    Returns
    -------
    bytes
        Response body.
    """
    request = urllib.request.Request(  # noqa: S310 - fixed https endpoint
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(request, timeout=300) as response:  # noqa: S310
        return response.read()


def aggregate(
    pipeline: list[dict[str, Any]],
    post: Poster | None = None,
    url: str = AGGREGATE_URL,
    page: int | None = PAGE,
) -> list[dict[str, Any]]:
    """Run a DocDB aggregation pipeline, a page at a time.

    Parameters
    ----------
    pipeline : list[dict]
        Mongo pipeline stages (``$match``, ``$project``, ``$group``, …).
    post : Poster or None
        Function ``(url, body) -> bytes``; defaults to an HTTPS POST.
    url : str
        Aggregate endpoint.
    page : int or None
        Records per request (``$skip``/``$limit`` are appended); None runs it once, for
        pipelines that return few rows (e.g. ``$group``).

    Returns
    -------
    list[dict]
        Result documents.

    Raises
    ------
    SourceError
        If the request fails or DocDB returns something other than a list.
    """
    post = post or _post
    results: list[dict[str, Any]] = []
    while True:
        stages = (
            pipeline if page is None else [*pipeline, {"$skip": len(results)}, {"$limit": page}]
        )
        try:
            batch = json.loads(post(url, json.dumps(stages).encode("utf-8")))
        except Exception as err:  # noqa: BLE001 - network and decode errors alike
            raise SourceError(f"DocDB aggregate failed: {err}") from err
        if not isinstance(batch, list):
            raise SourceError(f"DocDB returned {type(batch).__name__}, not a list of records")
        results += batch
        if page is None or len(batch) < page:
            return results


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
