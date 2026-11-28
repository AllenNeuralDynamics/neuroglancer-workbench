"""Load project packs from disk and validate them across files (contract tier 1)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import yaml
from pydantic import BaseModel, ValidationError

from .blocks import ADAPTERS, BLOCKS
from .models import (
    EntitySpec,
    PresetSpec,
    ProjectSpec,
    RecipeSpec,
    ReviewSchemaSpec,
    TableSpec,
    TransformSpec,
)
from .templates import entity_names, index_names, is_template, iter_strings, template_roots

BASE_PREFIX = "base."
BASE_PRESETS_DIR = Path(__file__).parent / "base_presets"
KITS_DIR = Path(__file__).parents[1] / "kits"
# project.yaml sections a kit may provide (merged under the pack's own).
KIT_SECTIONS = (
    "variables",
    "defaults",
    "domains",
    "assets",
    "labels",
    "coordinates",
    "entities",
    "tables",
    "transforms",
)
_PLAIN_NAME = re.compile(r"^[A-Za-z_]\w*$")
_FILE_PREFIX = re.compile(r"^(?:presets|recipes|reviews)/[^:\[\s]+\.yaml")
_M = TypeVar("_M", bound=BaseModel)


class PackValidationError(Exception):
    """Raised when a pack has one or more problems; lists all of them at once.

    Parameters
    ----------
    root : Path
        Pack directory.
    issues : list[str]
        One message per problem, each prefixed with the file it concerns.
    """

    def __init__(self, root: Path, issues: list[str]) -> None:
        """Store the pack directory and its issues."""
        self.root = root
        self.issues = issues
        super().__init__(str(self))

    def __str__(self) -> str:
        """Format the issues as a readable list.

        Returns
        -------
        str
            Pack name, issue count and one issue per line.
        """
        lines = "\n".join(f"  - {issue}" for issue in self.issues)
        return f"pack '{self.root.name}' has {len(self.issues)} issue(s):\n{lines}"


@dataclass
class Pack:
    """A loaded, validated project pack.

    Attributes
    ----------
    root : Path
        Pack directory.
    project : ProjectSpec
        The data model from ``project.yaml``.
    presets : dict[str, PresetSpec]
        Pack presets by id.
    recipes : dict[str, RecipeSpec]
        View recipes by id.
    reviews : dict[str, ReviewSchemaSpec]
        Region-review schemas by id.
    base_presets : dict[str, PresetSpec]
        Engine presets, referenced as ``base.<id>``.
    """

    root: Path
    project: ProjectSpec
    presets: dict[str, PresetSpec]
    recipes: dict[str, RecipeSpec]
    reviews: dict[str, ReviewSchemaSpec]
    base_presets: dict[str, PresetSpec]

    def get_preset(self, ref: str) -> PresetSpec:
        """Look up a preset by local id or ``base.<id>``.

        Parameters
        ----------
        ref : str
            Preset reference.

        Returns
        -------
        PresetSpec
            The preset.

        Raises
        ------
        KeyError
            If no such preset exists.
        """
        found = _lookup_preset(ref, self.presets, self.base_presets)
        if found is None:
            raise KeyError(f"unknown preset {ref!r}")
        return found

    def resolve_preset(self, ref: str) -> dict[str, Any]:
        """Return a preset's settings merged over everything it extends.

        Parameters
        ----------
        ref : str
            Preset reference.

        Returns
        -------
        dict[str, Any]
            Effective settings; child values win, nested mappings are merged.
        """
        merged: dict[str, Any] = {}
        for preset in reversed(_preset_chain(ref, self.presets, self.base_presets)):
            merged = deep_merge(merged, preset.settings)
        return merged


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merge two mappings recursively; values in ``override`` win.

    Parameters
    ----------
    base : dict[str, Any]
        Parent settings.
    override : dict[str, Any]
        Child settings.

    Returns
    -------
    dict[str, Any]
        A new merged mapping.
    """
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def discover_packs(projects_dir: Path) -> list[Path]:
    """Find pack directories (those holding a ``project.yaml``).

    Parameters
    ----------
    projects_dir : Path
        Directory containing one sub-directory per pack.

    Returns
    -------
    list[Path]
        Pack directories, sorted by name.
    """
    return sorted(p.parent for p in Path(projects_dir).glob("*/project.yaml"))


def load_base_presets() -> dict[str, PresetSpec]:
    """Load the presets shipped with the engine.

    Returns
    -------
    dict[str, PresetSpec]
        Base presets by id (without the ``base.`` prefix).

    Raises
    ------
    PackValidationError
        If a shipped preset is invalid.
    """
    issues: list[str] = []
    presets = _load_dir(BASE_PRESETS_DIR, BASE_PRESETS_DIR.parent, PresetSpec, issues)
    issues += [
        f"base preset '{p.id}' must not extend another preset"
        for p in presets.values()
        if p.extends
    ]
    if issues:
        raise PackValidationError(BASE_PRESETS_DIR, issues)
    return presets


def load_pack(root: Path) -> Pack:
    """Load a pack and validate it within and across its files.

    Parameters
    ----------
    root : Path
        Pack directory.

    Returns
    -------
    Pack
        The validated pack.

    Raises
    ------
    PackValidationError
        Listing every problem found.
    """
    root = Path(root)
    issues: list[str] = []
    raw = _read_yaml(root / "project.yaml", root, issues)
    kit_presets: dict[str, PresetSpec] = {}
    kit_recipes: dict[str, RecipeSpec] = {}
    kit_reviews: dict[str, ReviewSchemaSpec] = {}
    origin: dict[str, str] = {}  # "recipes/<id>.yaml" -> kit id, for files a kit provided
    include = [] if raw is None else raw.get("include") or []
    if not isinstance(include, list):
        issues.append("project.yaml: include: expected a list of kits")
        include = []
    for entry in include:
        kit = _load_kit(entry, raw, issues)
        if kit is None:
            continue
        raw = _merge_kit(raw, kit.data)
        # Earlier kits win, as they do for the data sections above.
        for kind, mine, theirs in (
            ("presets", kit_presets, kit.presets),
            ("recipes", kit_recipes, kit.recipes),
            ("reviews", kit_reviews, kit.reviews),
        ):
            for spec_id, spec in theirs.items():
                if spec_id not in mine:
                    mine[spec_id] = spec
                    origin[f"{kind}/{spec_id}.yaml"] = kit.id
    project = None if raw is None else _validate(raw, "project.yaml", ProjectSpec, issues)
    presets = _own(
        kit_presets, _load_dir(root / "presets", root, PresetSpec, issues), "presets", origin
    )
    recipes = _own(
        kit_recipes, _load_dir(root / "recipes", root, RecipeSpec, issues), "recipes", origin
    )
    reviews = _own(
        kit_reviews, _load_dir(root / "reviews", root, ReviewSchemaSpec, issues), "reviews", origin
    )
    recipes = _apply_examples(root, recipes, issues)
    base = load_base_presets()
    checks = _check_presets(presets, base)
    if project is None:
        raise PackValidationError(root, list(dict.fromkeys(issues + _attribute(checks, origin))))
    pack = Pack(root, project, presets, recipes, reviews, base)
    checks += _check_project(project)
    for recipe in recipes.values():
        checks += _check_recipe(recipe, pack)
    for review in reviews.values():
        for i, grid in enumerate(review.grids):
            asset = project.assets.get(grid.asset)
            if asset is None or asset.kind not in ("image", "segmentation"):
                checks.append(
                    f"reviews/{review.id}.yaml: grids[{i}]: '{grid.asset}' is not an image "
                    "or segmentation asset"
                )
    issues = list(
        dict.fromkeys(issues + _attribute(checks, origin))
    )  # kit notes repeat per include
    if issues:
        raise PackValidationError(root, issues)
    return pack


def _own(
    from_kits: dict[str, _M], own: dict[str, _M], kind: str, origin: dict[str, str]
) -> dict[str, _M]:
    """Combine kit files with the pack's own, which replace kit files of the same id.

    Parameters
    ----------
    from_kits : dict
        Specs from kits.
    own : dict
        The pack's specs.
    kind : str
        Folder name (``presets``, ``recipes``, ``reviews``).
    origin : dict
        File -> kit id; the pack's own files are removed from it.

    Returns
    -------
    dict
        Combined specs.
    """
    for spec_id in own:
        origin.pop(f"{kind}/{spec_id}.yaml", None)
    return {**from_kits, **own}


def _attribute(checks: list[str], origin: dict[str, str]) -> list[str]:
    """Name the kit in issues about files a kit provided.

    Parameters
    ----------
    checks : list[str]
        Issues, each starting with a file such as ``recipes/cell.yaml``.
    origin : dict
        File -> kit id.

    Returns
    -------
    list[str]
        Issues, with ``kit <id>: `` before those from kit files.
    """
    out = []
    for issue in checks:
        match = _FILE_PREFIX.match(issue)
        where = match.group(0) if match else ""
        out.append(f"kit {origin[where]}: {issue}" if where in origin else issue)
    return out


# --- file loading ------------------------------------------------------------------------


def _read_yaml(path: Path, root: Path, issues: list[str]) -> dict[str, Any] | None:
    """Read a YAML mapping, recording problems instead of raising.

    Parameters
    ----------
    path : Path
        File to read.
    root : Path
        Directory used to shorten file names in messages.
    issues : list[str]
        Problems are appended here.

    Returns
    -------
    dict or None
        The mapping, or None if the file is missing or invalid.
    """
    where = path.relative_to(root).as_posix()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        issues.append(f"{where}: file not found")
        return None
    except yaml.YAMLError as err:
        issues.append(f"{where}: invalid YAML: {err}")
        return None
    if not isinstance(data, dict):
        issues.append(f"{where}: expected a mapping at the top level")
        return None
    return data


def _validate(data: dict[str, Any], where: str, model: type[_M], issues: list[str]) -> _M | None:
    """Validate a mapping against a model, recording problems instead of raising.

    Parameters
    ----------
    data : dict
        Parsed YAML.
    where : str
        File name for messages.
    model : type
        Pydantic model.
    issues : list[str]
        Problems are appended here.

    Returns
    -------
    BaseModel or None
        The model, or None if invalid.
    """
    try:
        return model.model_validate(data)
    except ValidationError as err:
        for e in err.errors():
            loc = ".".join(str(part) for part in e["loc"]) or "(top level)"
            issues.append(f"{where}: {loc}: {e['msg']}")
        return None


def _parse(path: Path, root: Path, model: type[_M], issues: list[str]) -> _M | None:
    """Read one YAML file into a model, recording problems instead of raising.

    Parameters
    ----------
    path : Path
        File to read.
    root : Path
        Pack directory, used to shorten file names in messages.
    model : type
        Pydantic model to validate against.
    issues : list[str]
        Problems are appended here.

    Returns
    -------
    BaseModel or None
        The model, or None if the file is missing or invalid.
    """
    data = _read_yaml(path, root, issues)
    return (
        None if data is None else _validate(data, path.relative_to(root).as_posix(), model, issues)
    )


# --- kits --------------------------------------------------------------------------------


@dataclass
class _Kit:
    """A loaded kit: project sections to merge, plus presets, recipes and review schemas."""

    id: str
    data: dict[str, Any]
    presets: dict[str, PresetSpec]
    recipes: dict[str, RecipeSpec]
    reviews: dict[str, ReviewSchemaSpec]


def available_kits(issues: list[str] | None = None) -> dict[str, Path]:
    """Kits shipped with the engine, by id; unreadable or duplicate kits are skipped.

    Parameters
    ----------
    issues : list[str] or None
        Gets a note for each kit skipped.

    Returns
    -------
    dict[str, Path]
        Kit id (from its ``kit.yaml``) -> directory.
    """
    out: dict[str, Path] = {}
    problems: list[str] = []
    for path in sorted(KITS_DIR.glob("*/kit.yaml")):
        data = _read_yaml(path, KITS_DIR, problems)
        if data is None:
            continue
        kit_id = str(data.get("id", path.parent.name))
        if kit_id in out:
            problems.append(f"{path.parent.name}/kit.yaml: kit id '{kit_id}' is used twice")
            continue
        out[kit_id] = path.parent
    if issues is not None:
        issues += [f"kits: {p}" for p in problems]
    return out


def _load_kit(entry: Any, project: dict[str, Any], issues: list[str]) -> _Kit | None:  # noqa: ANN401
    """Load one ``include`` entry and check the pack meets the kit's requirements.

    Parameters
    ----------
    entry : Any
        ``"<kit id>"`` or ``{kit: <id>, recipes: [...]}`` (recipes to take; default all).
    project : dict
        The pack's raw ``project.yaml``.
    issues : list[str]
        Problems are appended here.

    Returns
    -------
    _Kit or None
        The kit, or None if it can't be used.
    """
    spec = entry if isinstance(entry, dict) else {"kit": entry}
    kit_id, wanted = str(spec.get("kit", "")), spec.get("recipes")
    if set(spec) - {"kit", "recipes"}:
        issues.append(
            f"project.yaml: include: unknown key(s) {sorted(set(spec) - {'kit', 'recipes'})}"
        )
        return None
    if wanted is not None and (
        not isinstance(wanted, list) or not all(isinstance(w, str) for w in wanted)
    ):
        issues.append(f"project.yaml: include {kit_id}: recipes must be a list of recipe ids")
        return None
    kits = available_kits(issues)
    if kit_id not in kits:
        issues.append(f"project.yaml: include: unknown kit '{kit_id}'; kits are {sorted(kits)}")
        return None
    folder = kits[kit_id]
    kit_issues: list[str] = []
    data = _read_yaml(folder / "kit.yaml", folder, kit_issues) or {}
    extra = set(data) - set(KIT_SECTIONS) - {"id", "description", "requires"}
    kit_issues += [f"kit.yaml: '{k}' can't be set by a kit" for k in sorted(extra)]
    presets = _load_dir(folder / "presets", folder, PresetSpec, kit_issues)
    recipes = _load_dir(folder / "recipes", folder, RecipeSpec, kit_issues)
    reviews = _load_dir(folder / "reviews", folder, ReviewSchemaSpec, kit_issues)
    if wanted is not None:
        unknown = sorted(set(wanted) - set(recipes))
        if unknown:
            issues.append(f"project.yaml: include {kit_id}: no recipe(s) {unknown} in the kit")
        recipes = {k: v for k, v in recipes.items() if k in wanted}
    needs = data.get("requires") or {}
    discovery = project.get("discovery") if isinstance(project.get("discovery"), dict) else {}
    if needs.get("key") and discovery.get("key") != needs["key"]:
        issues.append(
            f"project.yaml: include {kit_id}: the kit needs discovery.key '{needs['key']}'"
        )
    have = discovery.get("fields") if isinstance(discovery.get("fields"), list) else []
    missing = sorted(set(needs.get("fields", [])) - set(have))
    if missing:
        issues.append(f"project.yaml: include {kit_id}: the kit needs discovery.fields {missing}")
    issues += [f"kit {kit_id}: {issue}" for issue in kit_issues]
    return _Kit(kit_id, data, presets, recipes, reviews)


def _merge_kit(project: dict[str, Any], kit: dict[str, Any]) -> dict[str, Any]:
    """Merge a kit's project sections under a pack's; the pack's (and earlier kits') entries win.

    A pack section of the wrong type is left as it is, for validation to report.

    Parameters
    ----------
    project : dict
        The pack's raw ``project.yaml`` (with earlier kits merged).
    kit : dict
        The kit's ``kit.yaml``.

    Returns
    -------
    dict
        The merged mapping.
    """
    out = dict(project)
    for key in KIT_SECTIONS:
        if key not in kit:
            continue
        mine = project.get(key)
        if key == "variables":
            if mine is None or isinstance(mine, list):
                out[key] = list(dict.fromkeys([*kit[key], *(mine or [])]))
        elif key == "coordinates":
            out.setdefault(key, kit[key])
        elif mine is None or isinstance(mine, dict):
            out[key] = {**kit[key], **(mine or {})}
    return out


def _apply_examples(
    root: Path, recipes: dict[str, RecipeSpec], issues: list[str]
) -> dict[str, RecipeSpec]:
    """Give recipes the examples listed in the pack's ``examples.yaml`` (for kit recipes).

    Parameters
    ----------
    root : Path
        Pack directory.
    recipes : dict[str, RecipeSpec]
        Recipes by id.
    issues : list[str]
        Problems are appended here.

    Returns
    -------
    dict[str, RecipeSpec]
        Recipes, with listed examples replacing their own.
    """
    path = root / "examples.yaml"
    if not path.is_file():
        return recipes
    data = _read_yaml(path, root, issues) or {}
    out = dict(recipes)
    for recipe_id, examples in data.items():
        if recipe_id not in out:
            issues.append(f"examples.yaml: no recipe '{recipe_id}'")
        elif not isinstance(examples, list) or not all(isinstance(e, dict) for e in examples):
            issues.append(f"examples.yaml: {recipe_id}: expected a list of parameter mappings")
        else:
            out[recipe_id] = out[recipe_id].model_copy(update={"examples": examples})
    return out


def _load_dir(directory: Path, root: Path, model: type[_M], issues: list[str]) -> dict[str, _M]:
    """Load every ``*.yaml`` in a directory; each file's ``id`` must match its name.

    Parameters
    ----------
    directory : Path
        Directory to scan; a missing directory yields nothing.
    root : Path
        Pack directory, used to shorten file names in messages.
    model : type
        Pydantic model each file must satisfy.
    issues : list[str]
        Problems are appended here.

    Returns
    -------
    dict[str, BaseModel]
        Valid models by id.
    """
    out: dict[str, _M] = {}
    for path in sorted(directory.glob("*.yaml")):
        spec = _parse(path, root, model, issues)
        if spec is None:
            continue
        if spec.id != path.stem:
            issues.append(
                f"{path.relative_to(root).as_posix()}: id '{spec.id}' must match the file name"
            )
            continue
        out[spec.id] = spec
    return out


# --- presets -----------------------------------------------------------------------------


def _lookup_preset(
    ref: str, local: dict[str, PresetSpec], base: dict[str, PresetSpec]
) -> PresetSpec | None:
    """Find a preset by local id or ``base.<id>``.

    Parameters
    ----------
    ref : str
        Preset reference.
    local : dict[str, PresetSpec]
        Pack presets.
    base : dict[str, PresetSpec]
        Engine presets.

    Returns
    -------
    PresetSpec or None
        The preset, if it exists.
    """
    if ref.startswith(BASE_PREFIX):
        return base.get(ref[len(BASE_PREFIX) :])
    return local.get(ref)


def _preset_chain(
    ref: str, local: dict[str, PresetSpec], base: dict[str, PresetSpec]
) -> list[PresetSpec]:
    """Follow ``extends`` from a preset to its root.

    Parameters
    ----------
    ref : str
        Starting preset reference.
    local : dict[str, PresetSpec]
        Pack presets.
    base : dict[str, PresetSpec]
        Engine presets.

    Returns
    -------
    list[PresetSpec]
        The preset first, then its ancestors.

    Raises
    ------
    KeyError
        If a preset in the chain does not exist.
    ValueError
        If the chain loops.
    """
    chain: list[PresetSpec] = []
    seen: set[str] = set()
    current: str | None = ref
    while current is not None:
        if current in seen:
            raise ValueError(f"preset inheritance loops through {current!r}")
        seen.add(current)
        preset = _lookup_preset(current, local, base)
        if preset is None:
            raise KeyError(f"unknown preset {current!r}")
        chain.append(preset)
        current = preset.extends
    return chain


def _check_presets(local: dict[str, PresetSpec], base: dict[str, PresetSpec]) -> list[str]:
    """Check that every pack preset's inheritance chain resolves.

    Parameters
    ----------
    local : dict[str, PresetSpec]
        Pack presets.
    base : dict[str, PresetSpec]
        Engine presets.

    Returns
    -------
    list[str]
        Problems found.
    """
    issues = []
    for preset in local.values():
        where = f"presets/{preset.id}.yaml"
        if preset.id.startswith(BASE_PREFIX):
            issues.append(
                f"{where}: ids starting with '{BASE_PREFIX}' are reserved for engine presets"
            )
            continue
        try:
            chain = _preset_chain(preset.id, local, base)
        except (KeyError, ValueError) as err:
            issues.append(f"{where}: {err.args[0]}")
            continue
        kinds = {p.kind for p in chain}
        if len(kinds) > 1:
            issues.append(f"{where}: extends a preset of a different kind ({sorted(kinds)})")
    return issues


# --- project -----------------------------------------------------------------------------


def _check_template(where: str, template: str, allowed: set[str], indexes: set[str]) -> list[str]:
    """Check a template's fields and indexes against what is defined.

    Parameters
    ----------
    where : str
        Location for messages.
    template : str
        Template string.
    allowed : set[str]
        Root names that may appear.
    indexes : set[str]
        Names that may be used as indexes.

    Returns
    -------
    list[str]
        Problems found.
    """
    try:
        roots = template_roots(template)
    except ValueError as err:
        return [f"{where}: {err}"]
    issues = []
    if roots - allowed:
        issues.append(f"{where}: unknown template field(s) {sorted(roots - allowed)}")
    if index_names(template) - indexes:
        issues.append(
            f"{where}: unknown index variable(s) {sorted(index_names(template) - indexes)}"
        )
    return issues


def _asset_cycles(deps: dict[str, set[str]]) -> list[str]:
    """Find assets whose path templates refer back to themselves.

    Parameters
    ----------
    deps : dict[str, set[str]]
        For each asset, the other assets its path references.

    Returns
    -------
    list[str]
        Names of assets that are part of a reference cycle.
    """
    cyclic = []
    for start in deps:
        stack, seen = list(deps[start]), set()
        while stack:
            node = stack.pop()
            if node == start:
                cyclic.append(start)
                break
            if node not in seen:
                seen.add(node)
                stack.extend(deps.get(node, ()))
    return sorted(cyclic)


def _check_project(p: ProjectSpec) -> list[str]:
    """Check references within ``project.yaml``.

    Parameters
    ----------
    p : ProjectSpec
        The parsed project.

    Returns
    -------
    list[str]
        Problems found.
    """
    issues: list[str] = []
    variables = set(p.variables) | {p.discovery.key}
    allowed = variables | set(p.discovery.fields) | set(p.assets)
    deps = {}
    for name, asset in p.assets.items():
        issues += _check_template(
            f"project.yaml: assets.{name}.path", asset.path, allowed, variables
        )
        try:
            deps[name] = template_roots(asset.path) & set(p.assets)
        except ValueError:
            deps[name] = set()
        if asset.voxel_size and set(asset.voxel_size) - set(p.coordinates.axes):
            issues.append(f"project.yaml: assets.{name}.voxel_size: axes not in coordinates.axes")
    issues += [f"project.yaml: assets.{n}.path: refers back to itself" for n in _asset_cycles(deps)]
    issues += _check_grids(p)
    issues += _check_domains(p)
    if p.discovery.adapter not in ADAPTERS:
        issues.append(
            f"project.yaml: discovery.adapter: unknown adapter '{p.discovery.adapter}' "
            f"(known: {sorted(ADAPTERS)})"
        )
    if set(p.defaults) - set(p.variables):
        issues.append(
            f"project.yaml: defaults: {sorted(set(p.defaults) - set(p.variables))} not in variables"
        )
    for name, label in p.labels.items():
        asset = p.assets.get(label.asset)
        if asset is None or asset.kind != "json":
            issues.append(f"project.yaml: labels.{name}.asset: '{label.asset}' is not a json asset")
        issues += _check_template(
            f"project.yaml: labels.{name}.json_path", label.json_path, variables, variables
        )
    if p.coordinates.voxel_size and set(p.coordinates.voxel_size) - set(p.coordinates.axes):
        issues.append("project.yaml: coordinates.voxel_size: axes not in coordinates.axes")
    located: dict[str, TableSpec | TransformSpec] = {
        **{f"tables.{k}": v for k, v in p.tables.items()},
        **{f"transforms.{k}": v for k, v in p.transforms.items()},
    }
    for name, item in located.items():
        if item.path:
            issues += _check_template(f"project.yaml: {name}.path", item.path, allowed, variables)
    for name, table in p.tables.items():
        if table.sql:
            issues += _check_sql_table(name, table, p)
    for name, entity in p.entities.items():
        issues += _check_entity(name, entity, p)
    return issues


def sql_references(sql: str, tables: list[str]) -> list[str]:
    """Tables a derived table's SQL refers to, by whole-word name.

    Parameters
    ----------
    sql : str
        DuckDB query.
    tables : list[str]
        Names of the pack's tables.

    Returns
    -------
    list[str]
        Referenced names, in pack order.
    """
    return [t for t in tables if re.search(rf"(?<![\w.]){re.escape(t)}(?!\w)", sql)]


def _check_sql_table(name: str, table: TableSpec, p: ProjectSpec) -> list[str]:
    """Check a derived table's references: file tables only, at least one.

    Parameters
    ----------
    name : str
        Table name.
    table : TableSpec
        Its spec.
    p : ProjectSpec
        The project.

    Returns
    -------
    list[str]
        Problems found.
    """
    where = f"project.yaml: tables.{name}.sql"
    refs = sql_references(table.sql or "", [t for t in p.tables if t != name])
    if not refs:
        return [f"{where}: refers to no other table of the pack"]
    derived = [r for r in refs if p.tables[r].sql]
    if derived:
        return [f"{where}: refers to derived table(s) {derived}; derive from file tables only"]
    return []


def _check_domains(p: ProjectSpec) -> list[str]:
    """Check that each domain belongs to a variable and reads from a valid source.

    Parameters
    ----------
    p : ProjectSpec
        The parsed project.

    Returns
    -------
    list[str]
        Problems found.
    """
    issues = []
    variables = set(p.variables) | {p.discovery.key}
    for name, domain in p.domains.items():
        where = f"project.yaml: domains.{name}"
        if name not in p.variables:
            issues.append(f"{where}: '{name}' is not a declared variable")
        if domain.discovery and domain.discovery not in p.discovery.fields:
            issues.append(f"{where}.discovery: '{domain.discovery}' is not a discovery field")
        if domain.asset:
            asset = p.assets.get(domain.asset)
            if asset is None or asset.kind != "json":
                issues.append(f"{where}.asset: '{domain.asset}' is not a json asset")
            issues += _check_template(f"{where}.json_path", domain.json_path, variables, variables)
    return issues


def _check_grids(p: ProjectSpec) -> list[str]:
    """Check that grid references point at another image or segmentation asset.

    Parameters
    ----------
    p : ProjectSpec
        The parsed project.

    Returns
    -------
    list[str]
        Problems found.
    """
    refs = [(f"assets.{n}.grid", a.grid, n) for n, a in p.assets.items() if a.grid]
    refs += [
        (f"tables.{n}.coordinates.grid", t.coordinates.grid, None)
        for n, t in p.tables.items()
        if t.coordinates and t.coordinates.grid
    ]
    issues = []
    for where, grid, owner in refs:
        target = p.assets.get(grid.asset)
        if target is None or target.kind not in ("image", "segmentation") or grid.asset == owner:
            issues.append(
                f"project.yaml: {where}: '{grid.asset}' is not another image or segmentation asset"
            )
    for name, asset in p.assets.items():
        target = p.assets.get(asset.prefer) if asset.prefer else None
        if asset.prefer and (
            target is None
            or asset.prefer == name
            or target.kind != asset.kind
            or target.format != "precomputed"
        ):
            issues.append(
                f"project.yaml: assets.{name}.prefer: '{asset.prefer}' is not another "
                f"{asset.kind} asset with format 'precomputed'"
            )
        if asset.kind == "segment_properties" and asset.format != "precomputed":
            issues.append(
                f"project.yaml: assets.{name}: segment_properties need format 'precomputed'"
            )
        build = asset.build
        if build and asset.kind != "segment_properties":
            issues.append(
                f"project.yaml: assets.{name}.build: only segment_properties assets are built"
            )
        if build and build.table not in p.tables:
            issues.append(f"project.yaml: assets.{name}.build.table: unknown table '{build.table}'")
        elif build and p.tables[build.table].columns:
            known = set(p.tables[build.table].columns) | set(p.tables[build.table].computed)
            used = [
                build.id_column,
                *([build.label] if build.label else []),
                *build.tags,
                *build.numbers,
            ]
            missing = [c for c in used if c not in known]
            if missing:
                issues.append(
                    f"project.yaml: assets.{name}.build: columns {missing} are not in "
                    f"table '{build.table}'"
                )
    return issues


def _check_entity(name: str, entity: EntitySpec, p: ProjectSpec) -> list[str]:
    """Check an entity's references to tables, assets, columns and other entities.

    Parameters
    ----------
    name : str
        Entity name.
    entity : EntitySpec
        The entity.
    p : ProjectSpec
        The project it belongs to.

    Returns
    -------
    list[str]
        Problems found.
    """
    where = f"project.yaml: entities.{name}"
    issues = []
    table = p.tables.get(entity.table) if entity.table else None
    if entity.table and table is None:
        issues.append(f"{where}.table: unknown table '{entity.table}'")
    if entity.label_asset:
        asset = p.assets.get(entity.label_asset)
        if asset is None or asset.kind != "segmentation":
            issues.append(
                f"{where}.label_asset: '{entity.label_asset}' is not a segmentation asset"
            )
    if entity.members_of and entity.members_of not in p.entities:
        issues.append(f"{where}.members_of: unknown entity '{entity.members_of}'")
    if table is not None and table.columns:
        for field in ("key", "centroid", "member_key"):
            missing = set(getattr(entity, field) or []) - set(table.columns) - set(table.computed)
            if missing:
                table_ref = f"tables.{entity.table}.columns"
                issues.append(f"{where}.{field}: columns {sorted(missing)} not in {table_ref}")
    if entity.centroid and set(entity.centroid_axes) - set(p.coordinates.axes):
        issues.append(f"{where}.centroid_axes: axes not in coordinates.axes")
    return issues


# --- recipes -----------------------------------------------------------------------------


def _is_pending(kind: str, name: str, p: ProjectSpec) -> bool:
    """Whether a required input is not published yet.

    Parameters
    ----------
    kind : str
        ``tables``, ``transforms`` or ``entities``.
    name : str
        Input name.
    p : ProjectSpec
        The project.

    Returns
    -------
    bool
        True if the input, or an entity's table, is marked pending.
    """
    if kind == "entities":
        table = p.tables.get(p.entities[name].table or "")
        return bool(table and table.pending)
    if kind == "tables" and p.tables[name].sql:
        refs = sql_references(p.tables[name].sql or "", [t for t in p.tables if t != name])
        return any(p.tables[r].pending for r in refs)
    return getattr(p, kind)[name].pending


def _ref_exists(kind: str, value: str, pack: Pack) -> bool:
    """Whether a block argument names an existing pack object.

    Parameters
    ----------
    kind : str
        Object kind from the block registry.
    value : str
        Literal name.
    pack : Pack
        The pack.

    Returns
    -------
    bool
        True if the object exists.
    """
    if kind == "preset":
        return _lookup_preset(value, pack.presets, pack.base_presets) is not None
    if kind == "review":
        return value in pack.reviews
    if kind == "segment_properties":
        asset = pack.project.assets.get(value)
        return asset is not None and asset.kind == "segment_properties"
    return value in getattr(pack.project, f"{kind}s")


def _check_recipe(recipe: RecipeSpec, pack: Pack) -> list[str]:
    """Check a recipe's requirements, parameters and build steps.

    Parameters
    ----------
    recipe : RecipeSpec
        The recipe.
    pack : Pack
        The pack it belongs to.

    Returns
    -------
    list[str]
        Problems found.
    """
    where = f"recipes/{recipe.id}.yaml"
    issues = []
    for req in recipe.requires:
        kind, _, name = req.partition(".")
        if kind not in ("tables", "transforms", "entities") or name not in getattr(
            pack.project, kind
        ):
            issues.append(f"{where}: requires: unknown input '{req}'")
        elif recipe.status == "ready" and _is_pending(kind, name, pack.project):
            issues.append(f"{where}: requires '{req}', which is pending; set 'status: pending'")
    for name, param in recipe.params.items():
        if param.choices and not param.required and param.default not in param.choices:
            issues.append(f"{where}: params.{name}: default is not one of the choices")
    key = pack.project.discovery.key
    if key not in recipe.params:
        issues.append(f"{where}: params: needs the dataset parameter '{key}'")
    for i, example in enumerate(recipe.examples):
        issues += _check_example(f"{where}: examples[{i}]", example, recipe)
    scope = set(recipe.params) | {"entity"}
    return issues + _check_steps(recipe.build, f"{where}: build", scope, recipe, pack)


def _check_example(where: str, example: dict[str, Any], recipe: RecipeSpec) -> list[str]:
    """Check an example parameter set against the recipe's parameters.

    Parameters
    ----------
    where : str
        Location for messages.
    example : dict[str, Any]
        Example parameters.
    recipe : RecipeSpec
        The recipe.

    Returns
    -------
    list[str]
        Problems found.
    """
    issues = []
    unknown = set(example) - set(recipe.params)
    missing = {n for n, p in recipe.params.items() if p.required} - set(example)
    if unknown:
        issues.append(f"{where}: unknown parameter(s) {sorted(unknown)}")
    if missing:
        issues.append(f"{where}: missing required parameter(s) {sorted(missing)}")
    for name, value in example.items():
        param = recipe.params.get(name)
        if param and param.choices and value not in param.choices:
            issues.append(f"{where}: {name}: {value!r} is not one of the choices")
    return issues


def _check_steps(
    steps: list[Any], where: str, scope: set[str], recipe: RecipeSpec, pack: Pack
) -> list[str]:
    """Check a list of build steps, recursing into nested steps.

    Parameters
    ----------
    steps : list[Any]
        Steps, each ``{block: <name>, ...}``.
    where : str
        Location prefix for messages.
    scope : set[str]
        Names templates may reference here (params, loop variables, ``entity``).
    recipe : RecipeSpec
        The recipe, for parameter defaults.
    pack : Pack
        The pack.

    Returns
    -------
    list[str]
        Problems found.
    """
    issues: list[str] = []
    for i, step in enumerate(steps):
        loc = f"{where}[{i}]"
        spec = BLOCKS.get(step.get("block")) if isinstance(step, dict) else None
        if spec is None:
            issues.append(f"{loc}: unknown or missing block (known: {sorted(BLOCKS)})")
            continue
        args = {k: v for k, v in step.items() if k != "block"}
        if spec.required - args.keys():
            issues.append(f"{loc}: missing argument(s) {sorted(spec.required - args.keys())}")
        if args.keys() - spec.allowed - {"when"}:
            unknown = sorted(args.keys() - spec.allowed - {"when"})
            issues.append(f"{loc}: unknown argument(s) {unknown}")
        for key, needs in spec.together.items():
            if key in args and needs - args.keys():
                issues.append(f"{loc}: '{key}' needs {sorted(needs - args.keys())}")
        inner = scope
        if "var" in spec.required:
            var = args.get("var")
            if isinstance(var, str) and _PLAIN_NAME.match(var) and var != "entity":
                inner = scope | {var}
            else:
                issues.append(f"{loc}.var: must be a plain name (and not 'entity')")
        for key, value in args.items():
            if key in spec.steps:
                if isinstance(value, list):
                    issues += _check_steps(
                        value, f"{loc}.{key}", inner if key == "do" else scope, recipe, pack
                    )
                else:
                    issues.append(f"{loc}.{key}: expected a list of steps")
            elif key != "var":
                ref = (spec.refs.get(key), spec.preset_kind)
                issues += _check_value(f"{loc}.{key}", value, ref, scope, recipe, pack)
    return issues


def _check_value(
    where: str,
    value: Any,  # noqa: ANN401
    ref: tuple[str | None, str | None],
    scope: set[str],
    recipe: RecipeSpec,
    pack: Pack,
) -> list[str]:
    """Check one block argument: template fields, entities and object references.

    Parameters
    ----------
    where : str
        Location for messages.
    value : Any
        Argument value.
    ref : tuple[str or None, str or None]
        Object kind the argument names (if any), and the preset kind the block needs.
    scope : set[str]
        Names templates may reference.
    recipe : RecipeSpec
        The recipe, for parameters and status.
    pack : Pack
        The pack.

    Returns
    -------
    list[str]
        Problems found.
    """
    issues = []
    for s in iter_strings(value):
        if is_template(s):
            found = _check_template(where, s, scope, scope)
            issues += found or _check_entities(where, s, recipe, pack)
    ref_kind, preset_kind = ref
    literals = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    if ref_kind and not issues:
        for item in [v for v in literals if isinstance(v, str)]:
            for name in _ref_candidates(item, recipe):
                issues += _check_ref(where, ref_kind, name, preset_kind, recipe, pack)
    return issues


def _ref_candidates(value: str, recipe: RecipeSpec) -> list[str]:
    """List the literal names a reference argument can take.

    A literal names itself. A bare ``"{param}"`` can take the parameter's default and any of
    its choices. Other templates can't be resolved before rendering.

    Parameters
    ----------
    value : str
        Argument value.
    recipe : RecipeSpec
        The recipe, for its parameters.

    Returns
    -------
    list[str]
        Names to check, without duplicates.
    """
    if not is_template(value):
        return [value]
    bare = value.startswith("{") and value.endswith("}")
    param = recipe.params.get(value[1:-1]) if bare else None
    if param is None:
        return []
    names = ([] if param.required else [param.default]) + list(param.choices or [])
    return list(dict.fromkeys(n for n in names if isinstance(n, str)))


def _check_ref(
    where: str, kind: str, name: str, preset_kind: str | None, recipe: RecipeSpec, pack: Pack
) -> list[str]:
    """Check that a referenced object exists, fits the block and is usable by the recipe.

    Parameters
    ----------
    where : str
        Location for messages.
    kind : str
        Object kind (``asset``, ``table``, ``transform``, ``preset`` or ``review``).
    name : str
        Literal object name.
    preset_kind : str or None
        Preset kind the block needs.
    recipe : RecipeSpec
        The recipe, for its status.
    pack : Pack
        The pack.

    Returns
    -------
    list[str]
        Problems found.
    """
    if not _ref_exists(kind, name, pack):
        return [f"{where}: unknown {kind} '{name}'"]
    if kind == "preset" and preset_kind and pack.get_preset(name).kind != preset_kind:
        actual = pack.get_preset(name).kind
        return [f"{where}: preset '{name}' has kind '{actual}'; this block needs '{preset_kind}'"]
    if kind == "transform" and pack.project.transforms[name].kind != "affine":
        actual = pack.project.transforms[name].kind
        return [f"{where}: transform '{name}' is {actual}; Neuroglancer layers only apply affine"]
    pending = kind in ("table", "transform") and _is_pending(f"{kind}s", name, pack.project)
    if pending and recipe.status == "ready":
        return [f"{where}: uses pending {kind}s.{name}; set 'status: pending'"]
    return []


def _check_entities(where: str, template: str, recipe: RecipeSpec, pack: Pack) -> list[str]:
    """Check the entities a template refers to exist and are usable by the recipe.

    Parameters
    ----------
    where : str
        Location for messages.
    template : str
        A well-formed template.
    recipe : RecipeSpec
        The recipe, for its status.
    pack : Pack
        The pack.

    Returns
    -------
    list[str]
        Problems found.
    """
    issues = []
    for name in sorted(entity_names(template)):
        if name not in pack.project.entities:
            issues.append(f"{where}: unknown entity '{name}'")
            continue
        if recipe.status == "ready" and _is_pending("entities", name, pack.project):
            issues.append(f"{where}: uses pending entities.{name}; set 'status: pending'")
        missing = set(pack.project.entities[name].key) - set(recipe.params)
        if missing:
            issues.append(f"{where}: entity '{name}' needs parameter(s) {sorted(missing)}")
    return issues
