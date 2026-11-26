"""Helpers for the ``{field}`` templates used in pack files.

Pack templates look like ``str.format`` fields, with one difference: an index written as
a bare name, as in ``{rounds[round]}``, is looked up by the *value* of the variable
``round`` when rendered, not by the literal key ``"round"``. Use a dot for a literal key:
``{derived_assets.roi_classifier_3d}``.
"""

from __future__ import annotations

import _string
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


class TemplateError(Exception):
    """A template field could not be resolved."""


def _step(obj: Any, key: Any, field: str) -> Any:  # noqa: ANN401
    """Take one ``.key`` or ``[key]`` step into an object.

    Parameters
    ----------
    obj : Any
        Current value.
    key : Any
        Key or attribute name.
    field : str
        Full field, for messages.

    Returns
    -------
    Any
        The value at ``key``.

    Raises
    ------
    TemplateError
        If ``obj`` has no such key or attribute.
    """
    try:
        return obj[key]
    except (KeyError, IndexError, TypeError):
        pass
    if isinstance(key, str) and hasattr(obj, key):
        return getattr(obj, key)
    raise TemplateError(f"'{field}': no '{key}' in {type(obj).__name__}")


def lookup(field: str, namespace: Any, variables: dict[str, Any]) -> Any:  # noqa: ANN401
    """Resolve one template field against a namespace.

    Parameters
    ----------
    field : str
        Field name, e.g. ``rounds[round]`` or ``entity.cell.centroid[round]``.
    namespace : Any
        Mapping of root names to values.
    variables : dict[str, Any]
        Variables; a bare-name index is replaced by the variable's value.

    Returns
    -------
    Any
        The resolved value.

    Raises
    ------
    TemplateError
        If the root or any step is missing.
    """
    first, rest = _string.formatter_field_name_split(field)
    try:
        obj = namespace[first]
    except KeyError:
        raise TemplateError(f"'{field}': '{first}' is not defined") from None
    for is_attr, key in rest:
        if not is_attr and isinstance(key, str) and key in variables:
            key = variables[key]
        obj = _step(obj, key, field)
    return obj


def render(value: Any, namespace: Any, variables: dict[str, Any]) -> Any:  # noqa: ANN401
    """Render templates inside a YAML value.

    A string that is exactly one field returns the field's value unchanged (so a list
    parameter stays a list); other strings are formatted. Mappings and lists are rendered
    item by item; other values pass through.

    Parameters
    ----------
    value : Any
        Value to render.
    namespace : Any
        Mapping of root names to values.
    variables : dict[str, Any]
        Variables for bare-name indexes.

    Returns
    -------
    Any
        The rendered value.

    Raises
    ------
    TemplateError
        If a field can't be formatted with its format spec.
    """
    if isinstance(value, dict):
        return {k: render(v, namespace, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, namespace, variables) for v in value]
    if not isinstance(value, str):
        return value
    parts = list(Formatter().parse(value))
    if (
        len(parts) == 1
        and parts[0][0] == ""
        and parts[0][1]
        and not parts[0][2]
        and not parts[0][3]
    ):
        return lookup(parts[0][1], namespace, variables)
    out = []
    for literal, field, spec, conversion in parts:
        out.append(literal)
        if field is not None:
            found = lookup(field, namespace, variables)
            try:
                if conversion:
                    found = Formatter().convert_field(found, conversion)
                out.append(format(found, spec or ""))
            except (TypeError, ValueError) as err:
                raise TemplateError(
                    f"'{field}': can't format {found!r} with '{spec}' ({err})"
                ) from None
    return "".join(out)
