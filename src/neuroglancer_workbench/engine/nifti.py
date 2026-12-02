"""Read NIfTI-1 volumes (``.nii`` or ``.nii.gz``): header, world placement and data.

Only what views and thumbnails need, with numpy alone. World coordinates follow Neuroglancer:
the sform when it is set, else the qform, else the voxel size; voxel corners sit on integer
indices, so a volume's centre is ``affine · (shape / 2)``.
"""

from __future__ import annotations

import gzip
import re
import struct
from typing import Any

import numpy as np

from .sources import DataSource

NIFTI = re.compile(r"\.nii(\.gz)?$", re.IGNORECASE)
HEADER_BYTES = 348
# NIfTI datatype code -> numpy type; Neuroglancer can show all but the 64-bit ones.
DTYPES = {
    2: "u1", 4: "i2", 8: "i4", 16: "f4", 64: "f8", 256: "i1", 512: "u2", 768: "u4",
    1024: "i8", 1280: "u8",
}  # fmt: skip
VIEWABLE = {2, 4, 8, 16, 256, 512, 768}
INTEGER = {2, 4, 8, 256, 512, 768}
# xyzt_units & 7 -> µm per unit; 0 (unknown) is read as mm, as Neuroglancer does.
UNIT_UM = {0: 1e3, 1: 1e6, 2: 1e3, 3: 1.0}


class NiftiError(ValueError):
    """A file isn't a NIfTI-1 volume this reader handles."""


def _unzip(data: bytes) -> bytes:
    """Return the file content, gunzipped if needed.

    Parameters
    ----------
    data : bytes
        ``.nii`` or ``.nii.gz`` content.

    Returns
    -------
    bytes
        Uncompressed content.

    Raises
    ------
    NiftiError
        If gzip data is corrupt.
    """
    if data[:2] != b"\x1f\x8b":
        return data
    try:
        return gzip.decompress(data)
    except (OSError, EOFError) as err:
        raise NiftiError(f"bad gzip data: {err}") from None


def _quaternion_affine(values: tuple[float, ...], qfac: float, pixdim: list[float]) -> np.ndarray:
    """Build the qform affine.

    Parameters
    ----------
    values : tuple[float, ...]
        ``quatern_b, c, d`` and ``qoffset_x, y, z``.
    qfac : float
        ``pixdim[0]``: -1 flips the third axis.
    pixdim : list[float]
        Voxel size per axis.

    Returns
    -------
    np.ndarray
        3 x 4 affine.
    """
    b, c, d, *offset = values
    a = float(np.sqrt(max(0.0, 1.0 - (b * b + c * c + d * d))))
    rotation = np.array([
        [a * a + b * b - c * c - d * d, 2 * (b * c - a * d), 2 * (b * d + a * c)],
        [2 * (b * c + a * d), a * a + c * c - b * b - d * d, 2 * (c * d - a * b)],
        [2 * (b * d - a * c), 2 * (c * d + a * b), a * a + d * d - c * c - b * b],
    ])
    scale = np.array([pixdim[0], pixdim[1], pixdim[2] * (-1.0 if qfac < 0 else 1.0)])
    return np.column_stack([rotation * scale, offset])


def parse_header(data: bytes) -> dict[str, Any]:
    """Read a NIfTI-1 header.

    Parameters
    ----------
    data : bytes
        File content (gzipped or not); only the first 348 bytes are used.

    Returns
    -------
    dict
        ``shape`` (x, y, z voxels), ``datatype`` (code), ``dtype`` (numpy, with byte order),
        ``offset`` (data start), ``slope``/``inter`` (scaling), ``unit_um`` and ``affine``
        (3 x 4, in file units).

    Raises
    ------
    NiftiError
        If the header is truncated, not NIfTI-1, or has an unknown datatype.
    """
    raw = _unzip(data)
    if len(raw) < HEADER_BYTES:
        raise NiftiError("truncated header")
    order = "<" if struct.unpack("<i", raw[:4])[0] == HEADER_BYTES else ">"
    if struct.unpack(f"{order}i", raw[:4])[0] != HEADER_BYTES:
        raise NiftiError("not a NIfTI-1 file")
    dim = struct.unpack(f"{order}8h", raw[40:56])
    datatype = struct.unpack(f"{order}h", raw[70:72])[0]
    if datatype not in DTYPES:
        raise NiftiError(f"unknown datatype {datatype}")
    pixdim = list(struct.unpack(f"{order}8f", raw[76:108]))
    offset, slope, inter = struct.unpack(f"{order}fff", raw[108:120])
    qform, sform = struct.unpack(f"{order}hh", raw[252:256])
    shape = [max(int(dim[i]), 1) if i <= dim[0] else 1 for i in (1, 2, 3)]
    if sform > 0:
        affine = np.array(struct.unpack(f"{order}12f", raw[280:328]), dtype=float).reshape(3, 4)
    elif qform > 0:
        quaternion = struct.unpack(f"{order}6f", raw[256:280])
        affine = _quaternion_affine(quaternion, pixdim[0], pixdim[1:4])
    else:
        affine = np.column_stack([np.diag([abs(p) or 1.0 for p in pixdim[1:4]]), np.zeros(3)])
    return {
        "shape": shape,
        "datatype": datatype,
        "dtype": order + DTYPES[datatype],
        "offset": max(int(offset), HEADER_BYTES + 4),
        "slope": slope,
        "inter": inter,
        "unit_um": UNIT_UM.get(raw[123] & 7, 1e3),
        "affine": affine,
    }


def world_box_um(header: dict[str, Any]) -> tuple[list[float], list[float]]:
    """Return a volume's centre and size along the world x, y, z axes, in µm.

    Parameters
    ----------
    header : dict
        From :func:`parse_header`.

    Returns
    -------
    tuple[list[float], list[float]]
        Centre and extent.
    """
    affine = header["affine"] * header["unit_um"]
    shape = np.array(header["shape"], dtype=float)
    center = affine[:, :3] @ (shape / 2) + affine[:, 3]
    extent = np.abs(affine[:, :3]) @ shape
    return [round(float(v), 3) for v in center], [round(float(v), 3) for v in extent]


def voxel_um(header: dict[str, Any]) -> float:
    """Return the smallest voxel step in µm.

    Parameters
    ----------
    header : dict
        From :func:`parse_header`.

    Returns
    -------
    float
        Step.
    """
    steps = np.linalg.norm(header["affine"][:, :3], axis=0) * header["unit_um"]
    return round(float(steps.min()), 4)


def read_header(source: DataSource, url: str) -> dict[str, Any]:
    """Read a remote volume's header (the whole file is read and cached by ``source``).

    Parameters
    ----------
    source : DataSource
        Reader.
    url : str
        ``s3://…/*.nii(.gz)``.

    Returns
    -------
    dict
        See :func:`parse_header`.
    """
    return parse_header(source.read_bytes(url))


def read_volume(source: DataSource, url: str) -> tuple[np.ndarray, dict[str, Any]]:
    """Read a volume's first 3D frame as float32, indexed (z, y, x).

    Parameters
    ----------
    source : DataSource
        Reader.
    url : str
        ``s3://…/*.nii(.gz)``.

    Returns
    -------
    tuple[np.ndarray, dict]
        Data (scaled by ``scl_slope``/``scl_inter`` when set) and header.

    Raises
    ------
    NiftiError
        If the data is shorter than the header says.
    """
    raw = _unzip(source.read_bytes(url))
    header = parse_header(raw)
    count = int(np.prod(header["shape"]))
    if len(raw) < header["offset"] + count * np.dtype(header["dtype"]).itemsize:
        raise NiftiError("truncated data")
    flat = np.frombuffer(raw, dtype=header["dtype"], count=count, offset=header["offset"])
    volume = flat.reshape(header["shape"][::-1]).astype(np.float32)
    if header["slope"] and np.isfinite(header["slope"]) and header["slope"] != 1:
        volume = volume * header["slope"] + header["inter"]
    return volume, header
