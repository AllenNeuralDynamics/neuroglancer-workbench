"""Helpers for the ``{field}`` templates used in pack files.

Pack templates look like ``str.format`` fields, with one difference: an index written as
a bare name, as in ``{rounds[round]}``, is looked up by the *value* of the variable
``round`` when rendered, not by the literal key ``"round"``. Use a dot for a literal key:
``{derived_assets.roi_classifier_3d}``.
"""

from __future__ import annotations

import re
from string import Formatter
from typing import Any

_ROOT = re.compile(r"^[^.\[]+")


def template_roots(template: str) -> set[str]:
    """Return the root names referenced by a ``str.format``-style template.

    ``"{rounds[round]}/x"`` references ``rounds`` (the index ``round`` is read as a key,
    so it is not a root) and ``"{entity.cell.centroid}"`` references ``entity``.

    Parameters
    ----------
    template : str
        Template string.

    Returns
    -------
    set[str]
        Root names, without index or attribute parts.

    Raises
    ------
    ValueError
        If the template is malformed (e.g. an unmatched brace) or uses a positional field.
    """
    roots = set()
    for _, name, _, _ in Formatter().parse(template):
        if name is None:
            continue
        match = _ROOT.match(name)
        if not match or match.group(0).isdigit():
            raise ValueError(f"template {template!r} uses a positional or empty field")
        roots.add(match.group(0))
    return roots


def index_names(template: str) -> set[str]:
    """Return names used as unquoted indexes, e.g. ``round`` in ``{rounds[round]}``.

    Parameters
    ----------
    template : str
        Template string.

    Returns
    -------
    set[str]
        Index names that must be defined when the template is rendered.
    """
    names = set()
    for _, name, _, _ in Formatter().parse(template):
        if name:
            names.update(re.findall(r"\[([A-Za-z_]\w*)\]", name))
    return names


def entity_names(template: str) -> set[str]:
    """Return the entities a template refers to, e.g. ``cell`` in ``{entity.cell.centroid}``.

    Parameters
    ----------
    template : str
        A well-formed template string.

    Returns
    -------
    set[str]
        Entity names.
    """
    return {
        match.group(1)
        for _, name, _, _ in Formatter().parse(template)
        if name and (match := re.match(r"^entity\.(\w+)", name))
    }


def is_template(value: Any) -> bool:  # noqa: ANN401
    """Whether a value is a string containing a template field.

    Malformed strings (e.g. a lone ``{``) count as templates so validation reports them.

    Parameters
    ----------
    value : Any
        Any YAML value.

    Returns
    -------
    bool
        True for strings with at least one ``{field}``, or with unbalanced braces.
    """
    if not isinstance(value, str):
        return False
    try:
        return any(name is not None for _, name, _, _ in Formatter().parse(value))
    except ValueError:
        return True


def iter_strings(value: Any) -> list[str]:  # noqa: ANN401
    """Collect every string nested inside a YAML value.

    Parameters
    ----------
    value : Any
        A scalar, list or mapping.

    Returns
    -------
    list[str]
        All strings, depth-first.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in iter_strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in iter_strings(v)]
    return []
