"""Render a recipe: validate parameters, discover the dataset, run the blocks, assemble."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from neuroglancer_workbench.packs import Pack
from neuroglancer_workbench.packs.models import ParamSpec, RecipeSpec
from neuroglancer_workbench.packs.templates import TemplateError

from .context import EngineError, RenderContext
from .discovery import discover
from .layers import Builder, run_steps
from .sources import DataSource, SourceError
from .state import assemble, state_url

_TRUE = {"true", "1", "yes", "y"}
_FALSE = {"false", "0", "no", "n"}


@dataclass
class View:
    """A rendered recipe.

    Attributes
    ----------
    state : dict[str, Any]
        Neuroglancer state JSON.
    url : str
        Neuroglancer link encoding the state.
    warnings : list[str]
        Things the caller (or the agent) should tell the user.
    ran_with : dict[str, Any]
        Pack, recipe and resolved parameters, for provenance.
    reviews : list[dict[str, Any]]
        Review layers in the view (``layer``, ``schema``, ``variables``).
    default_camera : bool
        No block set the camera: the position is the volume's centre, or absent.
    notes : list[str]
        Things the user should know to read the view, such as colour legends.
    """

    state: dict[str, Any]
    url: str
    warnings: list[str] = field(default_factory=list)
    ran_with: dict[str, Any] = field(default_factory=dict)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    default_camera: bool = False
    notes: list[str] = field(default_factory=list)


def _scalar(kind: str, value: Any, name: str) -> Any:  # noqa: ANN401
    """Coerce one scalar parameter value (strings come from the command line).

    Parameters
    ----------
    kind : str
        ``str``, ``int``, ``float`` or ``bool``.
    value : Any
        Raw value.
    name : str
        Parameter name, for messages.

    Returns
    -------
    Any
        The coerced value.

    Raises
    ------
    EngineError
        If the value can't be read as that type.
    """
    if kind == "str":
        return str(value)
    if kind == "bool":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in _TRUE | _FALSE:
            return text in _TRUE
        raise EngineError(f"parameter '{name}': expected true/false, got {value!r}")
    if isinstance(value, bool):
        raise EngineError(f"parameter '{name}': expected {kind}, got {value!r}")
    if kind == "int":
        if isinstance(value, int):
            return value
        try:
            return int(str(value).strip())  # exact for large ids (e.g. uint64 segment labels)
        except ValueError:
            pass
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise EngineError(f"parameter '{name}': expected {kind}, got {value!r}") from None
    if kind == "int":
        if not number.is_integer():
            raise EngineError(f"parameter '{name}': expected int, got {value!r}")
        return int(number)
    return number


def _coerce(spec: ParamSpec, value: Any, name: str) -> Any:  # noqa: ANN401
    """Coerce a parameter value to its declared type.

    Parameters
    ----------
    spec : ParamSpec
        Parameter declaration.
    value : Any
        Raw value; lists may be given as comma-separated strings.
    name : str
        Parameter name.

    Returns
    -------
    Any
        The coerced value.

    Raises
    ------
    EngineError
        If a list parameter gets something other than a list or string.
    """
    if spec.type.startswith("list["):
        item = spec.type[5:-1]
        if isinstance(value, str):
            value = [v.strip() for v in value.split(",") if v.strip()]
        if not isinstance(value, list):
            raise EngineError(f"parameter '{name}': expected a list, got {value!r}")
        return [_scalar(item, v, name) for v in value]
    return _scalar(spec.type, value, name)


def coerce_params(recipe: RecipeSpec, raw: dict[str, Any]) -> dict[str, Any]:
    """Check parameters against a recipe, apply defaults and coerce types.

    Parameters
    ----------
    recipe : RecipeSpec
        The recipe.
    raw : dict[str, Any]
        Given parameters.

    Returns
    -------
    dict[str, Any]
        Every parameter, typed.

    Raises
    ------
    EngineError
        For unknown, missing or invalid parameters.
    """
    unknown = set(raw) - set(recipe.params)
    if unknown:
        raise EngineError(
            f"unknown parameter(s) {sorted(unknown)}; recipe takes {sorted(recipe.params)}"
        )
    values = {}
    for name, spec in recipe.params.items():
        if name in raw:
            values[name] = _coerce(spec, raw[name], name)
        elif spec.required:
            raise EngineError(f"missing required parameter '{name}'")
        else:
            values[name] = spec.default
        if spec.choices and values[name] not in spec.choices:
            raise EngineError(f"parameter '{name}': {values[name]!r} is not one of {spec.choices}")
    return values


def render_recipe(
    pack: Pack,
    recipe_id: str,
    params: dict[str, Any],
    source: DataSource,
    viewer_url: str | None = None,
) -> View:
    """Render a recipe into a Neuroglancer state and link.

    Parameters
    ----------
    pack : Pack
        The project pack.
    recipe_id : str
        Recipe to render.
    params : dict[str, Any]
        Recipe parameters.
    source : DataSource
        Where to read data from (network or fixtures).
    viewer_url : str or None
        Neuroglancer viewer for the link.

    Returns
    -------
    View
        State, link, warnings and provenance.

    Raises
    ------
    EngineError
        If the recipe can't be rendered; the message says why.
    """
    recipe = pack.recipes.get(recipe_id)
    if recipe is None:
        raise EngineError(f"unknown recipe '{recipe_id}'; pack has {sorted(pack.recipes)}")
    values = coerce_params(recipe, params)
    spec = pack.project.discovery
    try:
        record = discover(source, spec, str(values[spec.key]))
        ctx = RenderContext(pack, source, record, {**pack.project.defaults, **values})
        if recipe.status != "ready":
            ctx.warn(f"recipe '{recipe_id}' has status '{recipe.status}'")
        builder = Builder()
        run_steps(recipe.build, ctx, builder)
    except (SourceError, TemplateError) as err:
        raise EngineError(f"{recipe_id}: {err}") from err
    state = assemble(builder, pack.project.coordinates.axes)
    ran_with = {"pack": pack.project.id, "recipe": recipe_id, "params": values}
    position = state.get("position", [])[:3]
    default_camera = not position or position == builder.default_center
    return View(
        state,
        state_url(state, viewer_url),
        ctx.warnings,
        ran_with,
        builder.reviews,
        default_camera,
        ctx.notes,
    )
