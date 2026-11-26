"""Shareable links: store a state as JSON and link to it by pointer, or expand such links.

Neuroglancer loads ``<viewer>#!s3://bucket/key.json`` by fetching the JSON, so a state saved
to a public-read bucket with CORS gives a short link that works in any viewer. Keys are the
hash of the state, so saving the same view twice gives the same link.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import unquote, urlparse

from neuroglancer_workbench.engine.sources import DataSource, SourceError, read_json
from neuroglancer_workbench.engine.state import state_url

STORE_ENV = "NGW_LINK_STORE"
# Above this length an inline link may be cut off by chat tools and email clients.
LONG_LINK = 8000


class LinkError(Exception):
    """A link could not be stored or expanded."""


class LinkStore(Protocol):
    """Somewhere public that Neuroglancer can fetch state JSON from."""

    def put(self, name: str, data: bytes, metadata: dict[str, str]) -> str:
        """Store a state file and return its pointer URL.

        Parameters
        ----------
        name : str
            File name, e.g. ``<hash>.json``.
        data : bytes
            State JSON.
        metadata : dict[str, str]
            Provenance to attach (ASCII).
        """


class S3LinkStore:
    """Store states under an S3 prefix (the bucket must allow public reads and CORS GET).

    Parameters
    ----------
    prefix : str
        ``s3://bucket/prefix/``.
    client : Any or None
        A boto3 S3 client; created on first use when None.
    """

    def __init__(self, prefix: str, client: Any = None) -> None:  # noqa: ANN401
        """Parse the prefix.

        Raises
        ------
        LinkError
            If the prefix is not an ``s3://`` URL.
        """
        parsed = urlparse(prefix)
        if parsed.scheme != "s3" or not parsed.netloc:
            raise LinkError(f"{STORE_ENV} must look like s3://bucket/prefix/, got {prefix!r}")
        self.bucket = parsed.netloc
        self.prefix = parsed.path.strip("/")
        self._client = client

    def put(self, name: str, data: bytes, metadata: dict[str, str]) -> str:
        """Upload a state file.

        Parameters
        ----------
        name : str
            File name.
        data : bytes
            State JSON.
        metadata : dict[str, str]
            Provenance, stored as S3 object metadata.

        Returns
        -------
        str
            ``s3://bucket/key``.

        Raises
        ------
        LinkError
            If boto3 is missing or the upload fails.
        """
        key = f"{self.prefix}/{name}" if self.prefix else name
        try:
            if self._client is None:
                import boto3  # noqa: PLC0415 - optional dependency

                self._client = boto3.client("s3")
            self._client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=data,
                ContentType="application/json",
                Metadata=metadata,
            )
        except ImportError:
            raise LinkError(
                "short links need boto3: pip install 'neuroglancer-workbench[s3]'"
            ) from None
        except Exception as err:  # noqa: BLE001 - credentials, permissions, network
            raise LinkError(f"can't save to s3://{self.bucket}/{key}: {err}") from err
        return f"s3://{self.bucket}/{key}"


def store_from_env() -> LinkStore | None:
    """Return the store named by ``NGW_LINK_STORE``, if set.

    Returns
    -------
    LinkStore or None
        The configured store.
    """
    prefix = os.environ.get(STORE_ENV)
    return S3LinkStore(prefix) if prefix else None


@dataclass
class SharedLink:
    """A link to a view.

    Attributes
    ----------
    url : str
        Link to open.
    pointer : str or None
        Where the state JSON is stored, for short links.
    warnings : list[str]
        Why the link is not short, if it isn't.
    """

    url: str
    pointer: str | None = None
    warnings: list[str] = field(default_factory=list)


def _metadata(provenance: dict[str, Any] | None) -> dict[str, str]:
    """Flatten provenance into ASCII S3 metadata (2 KB limit).

    Parameters
    ----------
    provenance : dict or None
        E.g. ``View.ran_with``.

    Returns
    -------
    dict[str, str]
        Metadata.
    """
    if not provenance:
        return {}
    return {"ngw-ran-with": json.dumps(provenance, sort_keys=True, default=str)[:1800]}


def share_link(
    state: dict[str, Any],
    store: LinkStore | None = None,
    viewer_url: str | None = None,
    provenance: dict[str, Any] | None = None,
) -> SharedLink:
    """Make a shareable link: short if a store is available, otherwise inline.

    Parameters
    ----------
    state : dict
        Neuroglancer state.
    store : LinkStore or None
        Where to save the state; None means inline.
    viewer_url : str or None
        Neuroglancer viewer.
    provenance : dict or None
        Pack, recipe and parameters, saved with the state.

    Returns
    -------
    SharedLink
        The link and any warnings.
    """
    warnings = []
    if store is not None:
        # Hash a canonical form, but upload the original: Neuroglancer reads axis order from
        # the key order of `dimensions` (and of transforms), so the keys must not be sorted.
        canonical = json.dumps(state, separators=(",", ":"), sort_keys=True).encode("utf-8")
        data = json.dumps(state, separators=(",", ":")).encode("utf-8")
        name = hashlib.sha256(canonical).hexdigest()[:20] + ".json"
        try:
            pointer = store.put(name, data, _metadata(provenance))
        except LinkError as err:
            warnings.append(f"{err}; the link carries the state inline instead")
        else:
            base = state_url({}, viewer_url).split("#!", 1)[0]
            return SharedLink(f"{base}#!{pointer}", pointer)
    url = state_url(state, viewer_url)
    if store is None and len(url) > LONG_LINK:
        warnings.append(
            f"the link is {len(url)} characters; "
            f"set {STORE_ENV}=s3://bucket/prefix/ for short links"
        )
    return SharedLink(url, None, warnings)


def pointer_url(pointer: str) -> str:
    """Map a ``gs://`` pointer to HTTPS; other schemes pass through.

    Parameters
    ----------
    pointer : str
        ``s3://``, ``gs://`` or ``http(s)://`` URL.

    Returns
    -------
    str
        A URL the engine's data sources can read.
    """
    parsed = urlparse(pointer)
    if parsed.scheme == "gs":
        return f"https://storage.googleapis.com/{parsed.netloc}/{parsed.path.lstrip('/')}"
    return pointer


def expand_link(link: str, source: DataSource) -> tuple[dict[str, Any], str | None]:
    """Read the state behind a Neuroglancer link.

    Parameters
    ----------
    link : str
        ``<viewer>#!<inline JSON or pointer>``, or a bare pointer URL.
    source : DataSource
        Where to fetch pointers from.

    Returns
    -------
    tuple[dict, str or None]
        The state, and the pointer it came from (None for inline states).

    Raises
    ------
    LinkError
        If the link holds no state, or the state can't be read.
    """
    fragment = link.split("#!", 1)[1] if "#!" in link else link
    text = unquote(fragment).strip()
    if text.startswith("{"):
        pointer = None
    elif urlparse(text).scheme in ("s3", "gs", "http", "https"):
        pointer = text
    else:
        raise LinkError(f"no Neuroglancer state in {link[:120]!r}")
    try:
        state = json.loads(text) if pointer is None else read_json(source, pointer_url(pointer))
    except (json.JSONDecodeError, SourceError) as err:
        raise LinkError(f"can't read the state of {link[:120]!r}: {err}") from err
    if not isinstance(state, dict):
        raise LinkError("the link's state is not a JSON object")
    return state, pointer
