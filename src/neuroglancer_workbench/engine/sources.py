"""Where the engine reads data from: the network (with a local cache) or a fixture directory.

Both use one layout for local copies, ``<root>/<scheme>/<host-or-bucket>/<path>``, so a cache
directory and a pack's ``fixtures/data`` directory are interchangeable.
"""

from __future__ import annotations

import json
import os
import urllib.request
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any, Protocol
from urllib.parse import urlparse

_Opener = Callable[[str], Any]


class SourceError(Exception):
    """A URL could not be read."""


class DataSource(Protocol):
    """Anything that can return the bytes behind a URL."""

    def read_bytes(self, url: str) -> bytes:
        """Return the content at ``url``.

        Parameters
        ----------
        url : str
            ``s3://``, ``https://``, ``http://`` URL or a local path.
        """


def local_path(url: str) -> PurePosixPath:
    """Map a URL to its relative path in a cache or fixture directory.

    Parameters
    ----------
    url : str
        ``s3://bucket/key`` or ``http(s)://host/path``.

    Returns
    -------
    PurePosixPath
        ``s3/bucket/key`` or ``https/host/path``.

    Raises
    ------
    SourceError
        For schemes that have no local layout.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("s3", "http", "https") or not parsed.netloc:
        raise SourceError(f"no local layout for {url!r}")
    return PurePosixPath(parsed.scheme, parsed.netloc, parsed.path.lstrip("/"))


def default_cache_dir(start: Path | None = None) -> Path:
    """Pick the local cache directory.

    Order: ``NGW_CACHE_DIR``, then ``BIRD_CACHE_ROOT``, then ``.cache`` beside the nearest
    ancestor holding ``bird.code-workspace``, then ``~/.cache/neuroglancer-workbench``.

    Parameters
    ----------
    start : Path or None
        Directory to search upward from; defaults to the working directory.

    Returns
    -------
    Path
        The cache directory (not created).
    """
    for var in ("NGW_CACHE_DIR", "BIRD_CACHE_ROOT"):
        if os.environ.get(var):
            return Path(os.environ[var])
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        if (folder / "bird.code-workspace").exists():
            return folder / ".cache"
    return Path.home() / ".cache" / "neuroglancer-workbench"


class DirSource:
    """Read URLs from a directory laid out like the cache (used for offline fixtures).

    Parameters
    ----------
    root : Path
        Directory holding ``s3/…`` and ``https/…`` trees.
    """

    def __init__(self, root: Path) -> None:
        """Remember the directory."""
        self.root = Path(root)

    def read_bytes(self, url: str) -> bytes:
        """Return a file from the directory.

        Parameters
        ----------
        url : str
            URL to look up.

        Returns
        -------
        bytes
            File content.

        Raises
        ------
        SourceError
            If the file is not in the directory.
        """
        path = self.root / local_path(url)
        if not path.is_file():
            raise SourceError(f"not in fixtures: {url} (add it with `ngw project fetch-fixture`)")
        return path.read_bytes()


class HttpSource:
    """Read URLs over HTTP(S), mapping ``s3://`` to anonymous S3 HTTPS, with a local cache.

    Parameters
    ----------
    cache_dir : Path or None
        Cache root; None disables caching.
    opener : Callable or None
        Function returning a context-managed response for a URL (for tests).
    """

    def __init__(self, cache_dir: Path | None = None, opener: _Opener | None = None) -> None:
        """Set up the cache and the URL opener."""
        self.cache_dir = cache_dir
        self._open = opener or (lambda u: urllib.request.urlopen(u, timeout=120))  # noqa: S310

    @staticmethod
    def http_url(url: str) -> str:
        """Translate ``s3://bucket/key`` to its public HTTPS URL.

        Parameters
        ----------
        url : str
            Any URL.

        Returns
        -------
        str
            An HTTP(S) URL.

        Raises
        ------
        SourceError
            For schemes that can't be fetched anonymously (e.g. ``co-asset://``).
        """
        parsed = urlparse(url)
        if parsed.scheme == "s3":
            return f"https://{parsed.netloc}.s3.amazonaws.com/{parsed.path.lstrip('/')}"
        if parsed.scheme in ("http", "https"):
            return url
        raise SourceError(f"can't fetch {url!r}: unsupported scheme '{parsed.scheme}'")

    def read_bytes(self, url: str) -> bytes:
        """Return the content at ``url``, from the cache when present.

        Parameters
        ----------
        url : str
            URL or local file path.

        Returns
        -------
        bytes
            Content.

        Raises
        ------
        SourceError
            If the URL can't be read.
        """
        scheme = urlparse(url).scheme
        if len(scheme) <= 1:  # a local path, possibly with a Windows drive letter
            try:
                return Path(url).read_bytes()
            except OSError as err:
                raise SourceError(f"can't read {url}: {err}") from err
        http = self.http_url(url)
        target = self.cache_dir / local_path(url) if self.cache_dir else None
        if target and target.is_file():
            return target.read_bytes()
        try:
            with self._open(http) as response:
                data = response.read()
        except Exception as err:  # noqa: BLE001 - any network failure becomes a SourceError
            raise SourceError(f"can't fetch {url}: {err}") from err
        if target:
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_name(target.name + ".partial")
            partial.write_bytes(data)
            partial.replace(target)
        return data


def read_json(source: DataSource, url: str) -> Any:  # noqa: ANN401
    """Read and parse a JSON document.

    Parameters
    ----------
    source : DataSource
        Where to read from.
    url : str
        Document URL.

    Returns
    -------
    Any
        Parsed JSON.

    Raises
    ------
    SourceError
        If the content is not valid JSON.
    """
    try:
        return json.loads(source.read_bytes(url))
    except json.JSONDecodeError as err:
        raise SourceError(f"{url} is not valid JSON: {err}") from err
