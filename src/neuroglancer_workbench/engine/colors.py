"""Colour maps for colouring cells by a table column."""

from __future__ import annotations

import math

import numpy as np

# Sampled from matplotlib's perceptually uniform maps (9 evenly spaced stops).
NUMERIC = {
    "viridis": [
        "#440154", "#472d7b", "#3b528b", "#2c728e", "#21918c",
        "#28ae80", "#5ec962", "#addc30", "#fde725",
    ],
    "magma": [
        "#000004", "#1c1044", "#4f127b", "#812581", "#b5367a",
        "#e55064", "#fb8761", "#fec287", "#fcfdbf",
    ],
    "coolwarm": [
        "#3b4cc0", "#5f7fe8", "#8db0fe", "#b8d0f9", "#dddddd",
        "#f5c4ac", "#f49a7b", "#de604d", "#b40426",
    ],
}  # fmt: skip
# Tableau 10, for categories without colours of their own.
CATEGORICAL = [
    "#4e79a7", "#f28e2b", "#e15759", "#76b7b2", "#59a14f",
    "#edc948", "#b07aa1", "#ff9da7", "#9c755f", "#bab0ac",
]  # fmt: skip
MISSING = "#808080"


def _rgb(color: str) -> np.ndarray:
    """Parse ``#rrggbb``.

    Parameters
    ----------
    color : str
        Hex colour.

    Returns
    -------
    np.ndarray
        RGB in 0–255.
    """
    return np.array([int(color[i : i + 2], 16) for i in (1, 3, 5)], dtype=float)


def _hex(rgb: np.ndarray) -> str:
    """Format an RGB triple as ``#rrggbb``.

    Parameters
    ----------
    rgb : np.ndarray
        RGB in 0–255.

    Returns
    -------
    str
        Hex colour.
    """
    return "#" + "".join(f"{int(round(c)):02x}" for c in rgb)


def _number(value: str) -> float | None:
    """Read a finite number.

    Parameters
    ----------
    value : str
        Text.

    Returns
    -------
    float or None
        The number, or None for text, blanks and NaN.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def numeric_range(values: list[str], low: float = 2, high: float = 98) -> list[float] | None:
    """Pick a colour range from percentiles of the numeric values.

    Parameters
    ----------
    values : list[str]
        Values as text.
    low : float
        Lower percentile.
    high : float
        Upper percentile.

    Returns
    -------
    list[float] or None
        ``[min, max]``, or None when no value is numeric.
    """
    numbers = [n for n in map(_number, values) if n is not None]
    if not numbers:
        return None
    lo, hi = np.percentile(numbers, [low, high])
    return [float(lo), float(hi)]


def is_numeric(values: list[str]) -> bool:
    """Whether every non-blank value is a number.

    Parameters
    ----------
    values : list[str]
        Values as text.

    Returns
    -------
    bool
        True if the column should get a continuous colour map.
    """
    present = [v for v in values if v != ""]
    return bool(present) and all(_number(v) is not None for v in present)


def numeric_colors(values: list[str], colormap: str, rng: list[float]) -> list[str]:
    """Map numbers onto a colour map; blanks get grey.

    Parameters
    ----------
    values : list[str]
        Values as text.
    colormap : str
        Name in :data:`NUMERIC`.
    rng : list[float]
        ``[min, max]``; values outside are clipped.

    Returns
    -------
    list[str]
        Hex colours.

    Raises
    ------
    ValueError
        For an unknown colour map.
    """
    if colormap not in NUMERIC:
        raise ValueError(f"unknown colour map '{colormap}'; use one of {sorted(NUMERIC)}")
    stops = np.array([_rgb(c) for c in NUMERIC[colormap]])
    lo, hi = rng
    out = []
    for value in values:
        number = _number(value)
        if number is None:
            out.append(MISSING)
            continue
        t = 0.0 if hi <= lo else min(max((number - lo) / (hi - lo), 0.0), 1.0)
        pos = t * (len(stops) - 1)
        i = min(int(pos), len(stops) - 2)
        out.append(_hex(stops[i] + (stops[i + 1] - stops[i]) * (pos - i)))
    return out


def category_colors(values: list[str], named: dict[str, str] | None = None) -> dict[str, str]:
    """Give each category a colour: its own from ``named``, else from Tableau 10 in order.

    Parameters
    ----------
    values : list[str]
        Values as text.
    named : dict[str, str] or None
        Colours for known categories (e.g. a preset's class colours).

    Returns
    -------
    dict[str, str]
        Category -> hex colour (blank -> grey).
    """
    named = named or {}
    out: dict[str, str] = {}
    spare = iter(CATEGORICAL * (1 + len(set(values)) // len(CATEGORICAL)))
    for value in sorted(set(values)):
        out[value] = MISSING if value == "" else named.get(value) or next(spare)
    return out
