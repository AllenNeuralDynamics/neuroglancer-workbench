"""Block D: thumbnails and image features from the coarsest useful pyramid level.

No browser is involved. Each thumbnail reads one coarse pyramid level per channel (tens to
hundreds of KB), takes a maximum-intensity projection along z, and composites up to three
channels in the standard palette. The same projection gives a small, model-free feature vector:
the radial power spectrum (texture and scale), the intensity distribution, and how much of the
field holds tissue.
"""

from __future__ import annotations

import re
import struct
import zlib
from pathlib import Path

import numpy as np

from neuroglancer_workbench.engine import nifti
from neuroglancer_workbench.engine.nifti import NIFTI
from neuroglancer_workbench.engine.sources import DataSource
from neuroglancer_workbench.engine.zarr import read_level

from .links import THUMB_SIDE, channel_color, thumb_level, wavelength

MAX_CHANNELS = 3
SPECTRUM_BINS = 12
HISTOGRAM_BINS = 8
N_FEATURES = SPECTRUM_BINS + HISTOGRAM_BINS + 2


def safe_name(name: str) -> str:
    """Turn an asset name into a file name.

    Parameters
    ----------
    name : str
        Asset name.

    Returns
    -------
    str
        Name with anything but letters, digits, ``-``, ``_`` and ``.`` replaced.
    """
    return re.sub(r"[^\w.-]", "_", name)


def png_bytes(rgb: np.ndarray) -> bytes:
    """Encode an 8-bit RGB image as PNG.

    Parameters
    ----------
    rgb : np.ndarray
        ``(height, width, 3)`` uint8.

    Returns
    -------
    bytes
        PNG file content.
    """
    height, width, _ = rgb.shape
    raw = b"".join(b"\x00" + rgb[row].tobytes() for row in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        """Return one PNG chunk.

        Parameters
        ----------
        tag : bytes
            Chunk type.
        data : bytes
            Payload.

        Returns
        -------
        bytes
            Length, type, payload and CRC.
        """
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def projection(
    source: DataSource, url: str, chunks: DataSource | None = None, side: int = THUMB_SIDE
) -> np.ndarray:
    """Return the z maximum-intensity projection of a store's thumbnail level.

    NIfTI volumes are small and whole: their central z section is returned instead.

    Parameters
    ----------
    source : DataSource
        Metadata reader.
    url : str
        OME-Zarr store (axes ending in z, y, x) or NIfTI volume.
    chunks : DataSource or None
        Chunk reader.
    side : int
        Minimum longer side of the level read, in pixels.

    Returns
    -------
    np.ndarray
        2D float array (y, x).
    """
    if NIFTI.search(url):
        # MRI and templates: the central section; a projection would show only the skull.
        volume, _ = nifti.read_volume(source, url)
        return volume[volume.shape[0] // 2]
    volume = read_level(source, url, thumb_level(source, url, side), chunks=chunks)
    while volume.ndim > 3:
        volume = volume[0]
    return volume.max(axis=0).astype(np.float32)


def normalize(image: np.ndarray) -> np.ndarray:
    """Scale an image to 0â€“1 between the 1st and 99.5th percentiles of its non-zero pixels.

    Parameters
    ----------
    image : np.ndarray
        2D image.

    Returns
    -------
    np.ndarray
        Scaled image; all zeros when there is no signal.
    """
    signal = image[image > 0]
    if signal.size == 0:
        return np.zeros_like(image, dtype=np.float32)
    low, high = np.percentile(signal, [1, 99.5])
    return np.clip((image - low) / max(high - low, 1e-6), 0, 1).astype(np.float32)


def pick_channels(sources: list[list[str]]) -> list[list[str]]:
    """Choose up to ``MAX_CHANNELS`` image layers, skipping 405 nm when others exist.

    NIfTI layers are separate scans rather than channels: only the first (main) one is used.

    Parameters
    ----------
    sources : list[list[str]]
        (layer name, store URL) pairs from the best view.

    Returns
    -------
    list[list[str]]
        The chosen pairs.
    """
    if sources and NIFTI.search(sources[0][1]):
        return sources[:1]
    others = [s for s in sources if wavelength(s[0] + " " + s[1]) != 405]
    return (others or sources)[:MAX_CHANNELS]


def composite(images: list[np.ndarray], colors: list[str]) -> np.ndarray:
    """Blend normalized channels additively into an 8-bit RGB image.

    Parameters
    ----------
    images : list[np.ndarray]
        Normalized 2D images of equal shape.
    colors : list[str]
        Hex colour per image.

    Returns
    -------
    np.ndarray
        ``(height, width, 3)`` uint8.
    """
    rgb = np.zeros((*images[0].shape, 3), dtype=np.float32)
    for image, color in zip(images, colors):
        value = np.array([int(color[i : i + 2], 16) for i in (1, 3, 5)], dtype=np.float32) / 255
        rgb += image[..., None] * value
    peak = rgb.max()
    return (np.clip(rgb / peak if peak > 0 else rgb, 0, 1) * 255).astype(np.uint8)


def image_features(gray: np.ndarray) -> list[float]:
    """Describe an image with a small, model-free vector.

    Parameters
    ----------
    gray : np.ndarray
        Normalized 2D image (0â€“1).

    Returns
    -------
    list[float]
        ``SPECTRUM_BINS`` radial log-power bins (shape only, mean removed), a
        ``HISTOGRAM_BINS`` intensity histogram of tissue pixels, the tissue fraction and the
        log aspect ratio.
    """
    height, width = gray.shape
    power = np.abs(np.fft.fftshift(np.fft.fft2(gray - gray.mean()))) ** 2
    yy, xx = np.indices(power.shape)
    radius = np.hypot((yy - height / 2) / height, (xx - width / 2) / width)
    edges = np.linspace(0, 0.5, SPECTRUM_BINS + 1)
    spectrum = []
    for low, high in zip(edges[:-1], edges[1:]):
        ring = power[(radius >= low) & (radius < high)]
        spectrum.append(float(np.log10(ring.mean() + 1e-9)) if ring.size else -9.0)
    spectrum_arr = np.array(spectrum)
    spectrum_arr -= spectrum_arr.mean()
    tissue = gray > 0.05
    hist, _ = np.histogram(gray[tissue], bins=HISTOGRAM_BINS, range=(0, 1))
    hist = hist / max(hist.sum(), 1)
    return [
        *(round(float(v), 4) for v in spectrum_arr),
        *(round(float(v), 4) for v in hist),
        round(float(tissue.mean()), 4),
        round(float(np.log(width / height)), 4),
    ]


def make(
    name: str,
    sources: list[list[str]],
    thumb_dir: Path,
    source: DataSource,
    chunks: DataSource | None = None,
    side: int = THUMB_SIDE,
) -> dict[str, object]:
    """Write an asset's thumbnail and return its image features.

    Parameters
    ----------
    name : str
        Asset name (the file is ``<thumb_dir>/<safe name>.png``).
    sources : list[list[str]]
        (layer name, store URL) pairs from the best view.
    thumb_dir : Path
        Output folder.
    source : DataSource
        Metadata reader.
    chunks : DataSource or None
        Chunk reader.
    side : int
        Minimum longer side of the level read, in pixels.

    Returns
    -------
    dict
        ``thumb`` (path relative to the site folder) and ``image_features``.

    Raises
    ------
    ValueError
        If the channels hold no signal or have different shapes.
    """
    chosen = pick_channels(sources)
    images = [normalize(projection(source, url, chunks, side)) for _, url in chosen]
    if len({im.shape for im in images}) != 1:
        raise ValueError(f"channels differ in shape: {[im.shape for im in images]}")
    gray = np.max(images, axis=0)
    if not gray.any():
        raise ValueError("no signal at the thumbnail level")
    rgb = composite(images, [channel_color(n + " " + u) for n, u in chosen])
    thumb_dir.mkdir(parents=True, exist_ok=True)
    file = thumb_dir / f"{safe_name(name)}.png"
    file.write_bytes(png_bytes(rgb))
    return {"thumb": f"thumbs/{file.name}", "image_features": image_features(gray)}
