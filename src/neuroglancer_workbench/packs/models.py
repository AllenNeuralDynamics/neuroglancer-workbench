"""Pydantic models for the files that make up a project pack."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = "0.1"
SLUG_PATTERN = r"^[a-z][a-z0-9_]*$"
PRESET_ID_PATTERN = r"^[a-z][a-z0-9_.-]*$"

AssetKind = Literal[
    "image", "segmentation", "segment_properties", "annotation", "json", "table", "other"
]
ParamType = Literal["str", "int", "float", "bool", "list[str]", "list[int]", "list[float]"]


class StrictModel(BaseModel):
    """Base model that rejects unknown keys, so typos in pack YAML are reported."""

    model_config = ConfigDict(extra="forbid")


class DiscoverySpec(StrictModel):
    """How the engine enumerates a project's datasets.

    Attributes
    ----------
    adapter : str
        Name of the discovery adapter (e.g. ``ophys_mfish_catalog``).
    key : str
        Parameter that identifies one dataset record (e.g. ``mouse``).
    fields : list[str]
        Record fields that asset templates may reference (e.g. ``rounds``).
    options : dict[str, Any]
        Adapter settings (e.g. a catalog URL template with ``{key}``).
    """

    adapter: str
    key: str
    fields: list[str] = []
    options: dict[str, Any] = {}


class DomainSpec(StrictModel):
    """Where a variable's possible values come from (e.g. all rounds, all wavelengths).

    Attributes
    ----------
    discovery : str or None
        A discovery record field; its keys (or items) are the values.
    asset : str or None
        A ``json`` asset to read instead.
    json_path : str or None
        Dotted path template into that asset; its keys (or items) are the values.
    """

    discovery: str | None = None
    asset: str | None = None
    json_path: str | None = None

    @model_validator(mode="after")
    def _one_source(self) -> DomainSpec:
        """Require either ``discovery`` or ``asset`` with ``json_path``.

        Returns
        -------
        DomainSpec
            The validated model.

        Raises
        ------
        ValueError
            If both or neither source is given.
        """
        if bool(self.discovery) == bool(self.asset and self.json_path):
            raise ValueError("give either 'discovery', or 'asset' with 'json_path'")
        return self


class GridRef(StrictModel):
    """Points at the voxel grid of another asset at a pyramid level.

    Attributes
    ----------
    asset : str
        An image or segmentation asset with OME-Zarr scale metadata.
    level : int
        Pyramid level whose voxel size applies.
    """

    asset: str
    level: int = Field(default=0, ge=0)


class PropertiesBuild(StrictModel):
    """How ``ngw project properties`` builds a ``segment_properties`` asset from a table.

    Attributes
    ----------
    table : str
        Table with one row per segment (the first row of a repeated id wins).
    id_column : str
        Column holding the segment id.
    variables : dict[str, str]
        Variable values to read the table with, e.g. ``{round: R1}``.
    label : str or None
        Column shown as each segment's label.
    tags : dict[str, str]
        Column -> tag prefix. Each value becomes a tag (``prefix + value``, spaces as ``_``),
        so ``#Sst`` or ``#ophys_high`` selects segments in Neuroglancer.
    numbers : list[str]
        Numeric columns, for filters such as ``Sst>=10`` and sorting.
    """

    table: str
    id_column: str
    variables: dict[str, str] = Field(default_factory=dict)
    label: str | None = None
    tags: dict[str, str] = Field(default_factory=dict)
    numbers: list[str] = Field(default_factory=list)


class AssetSpec(StrictModel):
    """A data location, as a template over discovery fields, variables and other assets.

    Attributes
    ----------
    path : str
        URL template, e.g. ``"{round_root}/image_tile_fusing/fused/channel_{wavelength}.zarr"``.
    kind : str
        What the asset holds; recipes use it to pick layer types.
    format : str or None
        Storage format hint (``ome_zarr``, ``zarr``, ``json``, ...).
    voxel_size : dict[str, float] or None
        Explicit voxel size per axis, when it is the same for every dataset.
    grid : GridRef or None
        Take the voxel size from another asset's level instead (for stores without OME
        metadata whose spacing varies by dataset).
    prefer : str or None
        Another asset (format ``precomputed``) to load instead whenever it is published, e.g.
        a precomputed copy with a pyramid and meshes. The engine probes it per dataset and
        falls back to this asset.
    build : PropertiesBuild or None
        For ``segment_properties`` assets the workbench publishes: the table it is built from.
    description : str or None
        Free text for people and agents.
    """

    path: str
    kind: AssetKind = "other"
    format: str | None = None
    voxel_size: dict[str, float] | None = None
    grid: GridRef | None = None
    prefer: str | None = None
    build: PropertiesBuild | None = None
    description: str | None = None

    @model_validator(mode="after")
    def _one_size_source(self) -> AssetSpec:
        """Allow at most one of ``voxel_size`` and ``grid``.

        Returns
        -------
        AssetSpec
            The validated model.

        Raises
        ------
        ValueError
            If both are given.
        """
        if self.voxel_size and self.grid:
            raise ValueError("give either voxel_size or grid, not both")
        return self


class LabelSpec(StrictModel):
    """A display label (e.g. a gene name) read from a JSON asset.

    Attributes
    ----------
    asset : str
        Name of a ``kind: json`` asset.
    json_path : str
        Dotted path template into the JSON document, e.g. ``"gene_dict.{wavelength}.gene"``.
    """

    asset: str
    json_path: str


class CoordinatesSpec(StrictModel):
    """Physical coordinate conventions for the project.

    Attributes
    ----------
    units : str
        Unit for positions and centroids in tables.
    axes : list[str]
        Axis order of the image stores.
    voxel_size : dict[str, float] or None
        Default voxel size per axis; required when ``voxel_size_from`` is ``explicit``.
    voxel_size_from : str
        Where voxel sizes come from by default.
    """

    units: Literal["nm", "um", "mm"]
    axes: list[str]
    voxel_size: dict[str, float] | None = None
    voxel_size_from: Literal["explicit", "ome_zarr"] = "explicit"

    @model_validator(mode="after")
    def _explicit_needs_size(self) -> CoordinatesSpec:
        """Require ``voxel_size`` when sizes are explicit.

        Returns
        -------
        CoordinatesSpec
            The validated model.

        Raises
        ------
        ValueError
            If ``voxel_size_from`` is ``explicit`` and no ``voxel_size`` is given.
        """
        if self.voxel_size_from == "explicit" and not self.voxel_size:
            raise ValueError("voxel_size is required when voxel_size_from is 'explicit'")
        return self


class _Locatable(StrictModel):
    """Shared shape for inputs that may not be published yet."""

    path: str | None = None
    pending: bool = False
    description: str | None = None

    @model_validator(mode="after")
    def _path_unless_pending(self) -> _Locatable:
        """Require a path unless the input is marked ``pending``.

        Returns
        -------
        _Locatable
            The validated model.

        Raises
        ------
        ValueError
            If neither ``path`` nor ``pending: true`` is given.
        """
        if not self.path and not self.pending:
            raise ValueError("give a path, or mark the input 'pending: true' until it is published")
        return self


class TableCoordinates(StrictModel):
    """How a table's coordinate columns map to space.

    Attributes
    ----------
    units : str
        ``voxel`` for array indices, otherwise a physical unit.
    grid : GridRef or None
        The grid voxel indices refer to; required for ``voxel`` units.
    """

    units: Literal["voxel", "nm", "um", "mm"]
    grid: GridRef | None = None

    @model_validator(mode="after")
    def _voxel_needs_grid(self) -> TableCoordinates:
        """Require a grid for voxel coordinates.

        Returns
        -------
        TableCoordinates
            The validated model.

        Raises
        ------
        ValueError
            If ``units`` is ``voxel`` and no grid is given.
        """
        if self.units == "voxel" and not self.grid:
            raise ValueError("voxel coordinates need a 'grid'")
        return self


class TableSpec(_Locatable):
    """A tabular input (cell features, matches, spots).

    Attributes
    ----------
    format : str or None
        File format of the table; required with ``path`` (unused for ``sql`` tables).
    sql : str or None
        Derive the table from other tables with a DuckDB query instead of reading a file,
        e.g. one row per cell with a spot-count column per gene. Other tables are referenced
        by name; the result is cached as Parquet.
    columns : list[str]
        Columns the pack relies on; checked against the real table by the data-contract tier.
    computed : dict[str, str]
        Extra columns as DuckDB SQL expressions over the table's columns, e.g. a class
        label from probability columns. They can be filtered on like real columns.
    coordinates : TableCoordinates or None
        Units and grid of the table's coordinate columns.
    """

    format: Literal["parquet", "csv"] | None = None
    sql: str | None = None
    columns: list[str] = []
    computed: dict[str, str] = {}
    coordinates: TableCoordinates | None = None

    @model_validator(mode="after")
    def _path_unless_pending(self) -> TableSpec:
        """Require exactly one of ``path`` and ``sql`` unless pending, and a format with a path.

        Returns
        -------
        TableSpec
            The validated model.

        Raises
        ------
        ValueError
            If neither or both are given, or a path has no format.
        """
        if self.path and not self.format:
            raise ValueError("give the table's format (parquet or csv)")
        if self.pending:
            return self
        if not self.path and not self.sql:
            raise ValueError("give a path or sql, or mark the table 'pending: true'")
        if self.path and self.sql:
            raise ValueError("give a path or sql, not both")
        return self

    @field_validator("computed")
    @classmethod
    def _column_names(cls, value: dict[str, str]) -> dict[str, str]:
        """Require plain identifiers as computed column names.

        Parameters
        ----------
        value : dict[str, str]
            Name -> SQL expression.

        Returns
        -------
        dict[str, str]
            The value.

        Raises
        ------
        ValueError
            If a name isn't an identifier.
        """
        bad = [name for name in value if not name.isidentifier()]
        if bad:
            raise ValueError(f"computed column names must be identifiers: {bad}")
        return value


class TransformSpec(_Locatable):
    """A spatial transform between datasets (e.g. round to reference round).

    Attributes
    ----------
    kind : str
        Transform family; Neuroglancer layer transforms can only express ``affine``.
    reference : str
        Name of the reference space (e.g. ``R1``).
    """

    kind: Literal["affine", "displacement_field", "affine+displacement_field"]
    reference: str


class EntitySpec(StrictModel):
    """An addressable object recipes can target (a cell, a cross-round match).

    Attributes
    ----------
    key : list[str]
        Columns that identify one entity.
    table : str or None
        Table holding the entity rows.
    label_asset : str or None
        Segmentation asset whose label values are the entity ids.
    centroid : list[str] or None
        Three centroid columns in ``table``.
    centroid_axes : list[str]
        Axis of each centroid column, in order.
    members_of : str or None
        For group entities (e.g. matches): the member entity type.
    member_key : list[str] or None
        Columns in ``table`` that identify a member.
    description : str or None
        Free text for people and agents.
    """

    key: list[str] = Field(min_length=1)
    table: str | None = None
    label_asset: str | None = None
    centroid: list[str] | None = Field(default=None, min_length=3, max_length=3)
    centroid_axes: list[str] = Field(default=["z", "y", "x"], min_length=3, max_length=3)
    members_of: str | None = None
    member_key: list[str] | None = None
    description: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> EntitySpec:
        """Check that column-based fields come with a table and members with a key.

        Returns
        -------
        EntitySpec
            The validated model.

        Raises
        ------
        ValueError
            If centroid columns have no table, or ``members_of`` has no ``member_key``.
        """
        if self.centroid and not self.table:
            raise ValueError("centroid columns need a 'table'")
        if self.members_of and not self.member_key:
            raise ValueError("members_of needs a 'member_key'")
        return self


class AindSpec(StrictModel):
    """The project's place in AIND metadata.

    Attributes
    ----------
    project_names : list[str]
        ``data_description.project_name`` values of its assets in DocDB (e.g. ``OpenScope``).
    subjects : list[str]
        Subject ids the pack covers.
    modalities : list[str]
        Modality abbreviations it displays (e.g. ``SPIM``, ``pophys``).
    """

    project_names: list[str] = []
    subjects: list[str] = []
    modalities: list[str] = []


class ProjectSpec(StrictModel):
    """The ``project.yaml`` of a pack: the data model recipes rely on.

    Attributes
    ----------
    schema_version : str
        Pack format version.
    id : str
        Pack id (lowercase slug).
    name : str
        Human-readable name.
    description : str
        What the project and its data are.
    owners : list[str]
        GitHub handles of the scientists who maintain the pack.
    variables : list[str]
        Names templates may use besides discovery fields (e.g. ``round``, ``wavelength``).
    defaults : dict[str, str]
        Default values for variables, used when a recipe doesn't set them (e.g. a reference
        wavelength for grid lookups).
    discovery : DiscoverySpec
        How datasets are enumerated.
    domains : dict[str, DomainSpec]
        Where each variable's values come from; an empty list parameter or ``for_each``
        over an empty list means "all values in the domain".
    assets : dict[str, AssetSpec]
        Data locations; a bare string is shorthand for ``{path: ...}``.
    labels : dict[str, LabelSpec]
        Display labels read from JSON assets.
    coordinates : CoordinatesSpec
        Physical coordinate conventions.
    entities : dict[str, EntitySpec]
        Addressable objects (cells, matches).
    tables : dict[str, TableSpec]
        Tabular inputs.
    transforms : dict[str, TransformSpec]
        Spatial transforms.
    aind : AindSpec
        Where the project sits in AIND's metadata (DocDB project names, subjects), for
        ``ngw project inspect --pack``.
    include : list
        Modality kits whose data model, presets, recipes and review schemas the pack takes
        (``"<kit id>"`` or ``{kit, recipes}``); already merged in when the pack is loaded.
    """

    schema_version: Literal["0.1"]
    id: str = Field(pattern=SLUG_PATTERN)
    name: str
    description: str
    owners: list[str] = []
    variables: list[str] = []
    defaults: dict[str, str] = {}
    discovery: DiscoverySpec
    domains: dict[str, DomainSpec] = {}
    assets: dict[str, AssetSpec] = {}
    labels: dict[str, LabelSpec] = {}
    coordinates: CoordinatesSpec
    entities: dict[str, EntitySpec] = {}
    tables: dict[str, TableSpec] = {}
    transforms: dict[str, TransformSpec] = {}
    aind: AindSpec = AindSpec()
    include: list[str | dict[str, Any]] = []

    @field_validator("assets", mode="before")
    @classmethod
    def _expand_shorthand(cls, value: Any) -> Any:  # noqa: ANN401
        """Allow ``name: "template"`` as shorthand for ``name: {path: "template"}``.

        Parameters
        ----------
        value : Any
            Raw ``assets`` mapping from YAML.

        Returns
        -------
        Any
            The mapping with string values expanded.
        """
        if isinstance(value, dict):
            return {k: {"path": v} if isinstance(v, str) else v for k, v in value.items()}
        return value


class PresetSpec(StrictModel):
    """A display preset: reusable layer or view settings.

    Attributes
    ----------
    id : str
        Preset id; must match the file name.
    kind : str
        What the preset styles.
    extends : str or None
        Parent preset: a local id, or ``base.<id>`` for presets shipped with the engine.
    description : str or None
        Free text for people and agents.
    settings : dict[str, Any]
        Settings, deep-merged over the parent's.
    """

    id: str = Field(pattern=PRESET_ID_PATTERN)
    kind: Literal["image", "segmentation", "annotation", "view"]
    extends: str | None = None
    description: str | None = None
    settings: dict[str, Any] = {}


class ParamSpec(StrictModel):
    """A typed recipe parameter; recipes' params become the agent-facing tool schema.

    Attributes
    ----------
    type : str
        Parameter type.
    description : str or None
        Shown to agents and people.
    default : Any
        Default value; a parameter without one is required.
    choices : list[Any] or None
        Allowed values.
    """

    type: ParamType
    description: str | None = None
    default: Any = None
    choices: list[Any] | None = None

    @property
    def required(self) -> bool:
        """Whether the parameter must be given.

        Returns
        -------
        bool
            True when the YAML gave no ``default``.
        """
        return "default" not in self.model_fields_set


class RecipeSpec(StrictModel):
    """A declarative view recipe.

    Attributes
    ----------
    id : str
        Recipe id; must match the file name.
    description : str
        What view the recipe builds; shown to agents.
    status : str
        ``ready``, ``draft``, or ``pending`` (waiting on an unpublished input).
    requires : list[str]
        Inputs the recipe needs, as ``tables.<name>``, ``transforms.<name>`` or ``entities.<name>``.
    params : dict[str, ParamSpec]
        Typed parameters.
    build : list[dict[str, Any]]
        Building-block steps, each ``{block: <name>, ...arguments}``.
    examples : list[dict[str, Any]]
        Example parameter sets; each one is rendered from fixtures by the contract tests.
    """

    id: str = Field(pattern=SLUG_PATTERN)
    description: str
    status: Literal["ready", "draft", "pending"] = "ready"
    requires: list[str] = []
    params: dict[str, ParamSpec] = {}
    build: list[dict[str, Any]] = Field(min_length=1)
    examples: list[dict[str, Any]] = []


class ReviewFieldSpec(StrictModel):
    """One labelled field on a review annotation.

    Attributes
    ----------
    type : str
        Field type.
    values : list[str] or None
        Allowed values; required for ``enum``.
    required : bool
        Whether every annotation must set the field.
    description : str or None
        Shown to reviewers and agents.
    """

    type: Literal["enum", "str", "int", "float", "bool"]
    values: list[str] | None = None
    required: bool = False
    description: str | None = None

    @model_validator(mode="after")
    def _enum_values(self) -> ReviewFieldSpec:
        """Require ``values`` for enum fields.

        Returns
        -------
        ReviewFieldSpec
            The validated model.

        Raises
        ------
        ValueError
            If an enum field lists no values.
        """
        if self.type == "enum" and not self.values:
            raise ValueError("enum fields need 'values'")
        return self


class ReviewSchemaSpec(StrictModel):
    """A region-review schema: which shapes reviewers draw and which labels they set.

    Attributes
    ----------
    id : str
        Schema id; must match the file name.
    description : str
        What the review is for.
    geometry : list[str]
        Allowed annotation shapes.
    fields : dict[str, ReviewFieldSpec]
        Labelled fields.
    grids : list[GridRef]
        Image grids to give voxel bounds for in exports (e.g. level 0 and level 2), so regions
        can be sliced straight out of the zarr stores.
    hotkeys : str or None
        Enum field that Alt+1…9 label in the live viewer (Alt+0 clears it); defaults to the
        first enum field.
    """

    id: str = Field(pattern=SLUG_PATTERN)
    description: str
    geometry: list[Literal["point", "box", "ellipsoid", "line"]] = Field(min_length=1)
    fields: dict[str, ReviewFieldSpec] = Field(min_length=1)
    grids: list[GridRef] = []
    hotkeys: str | None = None

    @model_validator(mode="after")
    def _hotkey_field(self) -> ReviewSchemaSpec:
        """Pick the hotkey field and check it is an enum.

        Returns
        -------
        ReviewSchemaSpec
            The validated model.

        Raises
        ------
        ValueError
            If ``hotkeys`` names a field that isn't an enum.
        """
        if self.hotkeys is None:
            self.hotkeys = next((n for n, f in self.fields.items() if f.type == "enum"), None)
        elif self.hotkeys not in self.fields or self.fields[self.hotkeys].type != "enum":
            raise ValueError(f"hotkeys: '{self.hotkeys}' is not an enum field")
        return self
