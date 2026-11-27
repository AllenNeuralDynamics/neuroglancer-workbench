"""Where the engine reads data from: the network (with a local cache) or a fixture directory.

Both use one layout for local copies, ``<root>/<scheme>/<host-or-bucket>/<path>``, so a cache
directory and a pack's ``fixtures/data`` directory are interchangeable.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any, Protocol
from urllib.parse import urlparse

_Opener = Callable[[str], Any]
# Files inside Code Ocean data assets: co-asset://<asset name>/<path in the asset>.
CO_ASSET = "co-asset"
# Where Code Ocean mounts attached data assets inside a capsule.
CAPSULE_DATA = Path("/data")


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
        ``s3://bucket/key``, ``http(s)://host/path`` or ``co-asset://<asset name>/<file>``.

    Returns
    -------
    PurePosixPath
        ``s3/bucket/key``, ``https/host/path`` or ``co-asset/<asset name>/<file>``. A query
        string (e.g. a DocDB query) adds ``@q-<hash>`` to the file name, so queries don't collide.

    Raises
    ------
    SourceError
        For schemes that have no local layout.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("s3", "http", "https", CO_ASSET) or not parsed.netloc:
        raise SourceError(f"no local layout for {url!r}")
    path = parsed.path.lstrip("/")
    if parsed.query:
        path += "@q-" + hashlib.sha1(parsed.query.encode()).hexdigest()[:16]  # noqa: S324
    return PurePosixPath(parsed.scheme, parsed.netloc, path)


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

    def file(self, url: str) -> Path:
        """Return the fixture file for a URL (tables are read in place).

        Parameters
        ----------
        url : str
            URL to look up.

        Returns
        -------
        Path
            The file; raises ``SourceError`` if it is not in the directory.
        """
        self.read_bytes(url)
        return self.root / local_path(url)


def find_asset_file(url: str, roots: list[Path]) -> Path:
    """Find a ``co-asset://<asset name>/<path>`` file in local copies of data assets.

    Looks for ``<root>/<asset name>/<path>`` in each root, then for a copy in a folder named
    otherwise (e.g. by asset id) whose ``data_description.json`` names the asset. A file
    with the right name in an unconfirmed folder is not used: it may be another run.

    Parameters
    ----------
    url : str
        ``co-asset://`` URL.
    roots : list[Path]
        Folders holding data assets, e.g. the cache's ``data-assets`` and ``/data``.

    Returns
    -------
    Path
        The file.

    Raises
    ------
    SourceError
        If no confirmed copy is found.
    """
    parsed = urlparse(url)
    name, inner = parsed.netloc, parsed.path.lstrip("/")
    for root in roots:
        if (root / name / inner).is_file():
            return root / name / inner
    found = sorted({p for root in roots if root.is_dir() for p in root.glob(f"*/{inner}")})
    for path in found:
        if _asset_name(path.parent) == name:
            return path
    target = f"<root>/{name}/{inner}"
    if found:
        raise SourceError(
            f"{url}: found {', '.join(map(str, found))}, but can't confirm it is asset '{name}' "
            f"(no matching data_description.json); copy or link it to {target}"
        )
    where = ", ".join(str(r) for r in roots)
    raise SourceError(
        f"{url}: Code Ocean data asset '{name}' is not available locally; download "
        f"{inner} from it into {target} (roots: {where})"
    )


def _asset_name(folder: Path) -> str | None:
    """Read the asset name from a folder's ``data_description.json``.

    Parameters
    ----------
    folder : Path
        Local copy of a data asset.

    Returns
    -------
    str or None
        The ``name``, or None if there is no readable description.
    """
    try:
        return json.loads((folder / "data_description.json").read_text(encoding="utf-8"))["name"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


class HttpSource:
    """Read URLs over HTTP(S), mapping ``s3://`` to anonymous S3 HTTPS, with a local cache.

    ``s3://`` objects (processed assets, which don't change) are served from the cache once
    fetched. Other URLs, such as catalog records on GitHub, are fetched every time and fall
    back to the cached copy only when the network fails.

    Parameters
    ----------
    cache_dir : Path or None
        Cache root; None disables caching.
    opener : Callable or None
        Function returning a context-managed response for a URL (for tests).
    refresh : bool
        Fetch everything again, ignoring cached copies.
    asset_roots : list[Path] or None
        Folders holding Code Ocean data assets for ``co-asset://`` URLs; defaults to the
        cache's ``data-assets`` folder and the capsule mount ``/data``.
    """

    def __init__(
        self,
        cache_dir: Path | None = None,
        opener: _Opener | None = None,
        refresh: bool = False,
        asset_roots: list[Path] | None = None,
    ) -> None:
        """Set up the cache and the URL opener."""
        self.cache_dir = cache_dir
        self.refresh = refresh
        self._open = opener or (lambda u: urllib.request.urlopen(u, timeout=120))  # noqa: S310
        if asset_roots is None:
            asset_roots = [*([cache_dir / "data-assets"] if cache_dir else []), CAPSULE_DATA]
        self.asset_roots = list(asset_roots)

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
        if scheme == CO_ASSET:
            return self.file(url).read_bytes()
        http = self.http_url(url)
        target = self.cache_dir / local_path(url) if self.cache_dir else None
        cached = target is not None and target.is_file()
        if cached and scheme == "s3" and not self.refresh:
            return target.read_bytes()
        try:
            with self._open(http) as response:
                data = response.read()
        except Exception as err:  # noqa: BLE001 - any network failure becomes a SourceError
            if cached and not self.refresh:
                return target.read_bytes()
            raise SourceError(f"can't fetch {url}: {err}") from err
        if target:
            _write_atomic(target, data)
        return data

    def file(self, url: str) -> Path:
        """Return a local file holding the content at ``url`` (for readers that need a path).

        ``co-asset://`` files come from local copies of the data asset. Other URLs are
        fetched into the cache (or a temporary file when there is no cache).

        Parameters
        ----------
        url : str
            URL.

        Returns
        -------
        Path
            Local file; raises ``SourceError`` if the content can't be found or fetched.
        """
        if urlparse(url).scheme == CO_ASSET:
            if self.cache_dir and (self.cache_dir / local_path(url)).is_file():
                return self.cache_dir / local_path(url)
            return find_asset_file(url, self.asset_roots)
        if len(urlparse(url).scheme) <= 1:  # already a local path
            self.read_bytes(url)
            return Path(url)
        data = self.read_bytes(url)
        target = self.cache_dir / local_path(url) if self.cache_dir else None
        if target is not None and target.is_file():
            return target
        return _temp_file(url, data)


def _write_atomic(target: Path, data: bytes) -> None:
    """Write a cache file via a uniquely named temporary file; a failed write is skipped.

    Parameters
    ----------
    target : Path
        Cache file.
    data : bytes
        Content.
    """
    tmp = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=target.name, suffix=".partial")
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.replace(tmp, target)
    except OSError:
        # Another process may hold the file (Windows) or the cache may be read-only; the
        # caller still gets the data, it just isn't cached this time.
        if tmp:
            with contextlib.suppress(OSError):
                Path(tmp).unlink()


def _temp_file(url: str, data: bytes) -> Path:
    """Write content to a temporary file named after the URL's file (kept for the process).

    Parameters
    ----------
    url : str
        URL (its suffix is kept, so readers can tell the format).
    data : bytes
        Content.

    Returns
    -------
    Path
        The file.
    """
    suffix = PurePosixPath(urlparse(url).path).suffix
    fd, name = tempfile.mkstemp(prefix="ngw-", suffix=suffix)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
    return Path(name)


def local_file(source: DataSource, url: str) -> Path:
    """Return a local file holding the content at ``url``, for readers that need a path.

    Parameters
    ----------
    source : DataSource
        Where to read from; sources without a ``file`` method get a temporary copy.
    url : str
        URL.

    Returns
    -------
    Path
        Local file.
    """
    file = getattr(source, "file", None)
    return file(url) if file else _temp_file(url, source.read_bytes(url))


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
