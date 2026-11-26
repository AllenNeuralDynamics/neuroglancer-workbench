# Authoring a project pack

This guide is for **scientists** writing a pack for their project, and for the **coding agent** helping them. Point
your agent at this file and at the pack's `CONTEXT.md`.

## Principles

1. **Facts, not guesses.** Every path, axis, voxel size and column in a pack must be checked against a real
   dataset. Record what you checked, and when, in `CONTEXT.md`. (`ngw project inspect` will automate this.)
   Verify coordinates by sampling the data: a centroid should land inside its own label in the mask.
   Column names alone aren't enough. In the HCR data, `*_centroid` columns look right but don't index the masks.
2. **Resolve through discovery.** Asset paths are templates over a discovery record (e.g. the dataset catalog), so
   they never hard-code dataset names.
3. **Mark what isn't published yet.** A table or transform without a location gets `pending: true`. Recipes that
   need it get `status: pending` and list it in `requires`. Validation enforces this.
4. **Reuse before inventing.** Extend engine presets (`base.image`, `base.segmentation`, `base.annotation_points`,
   `base.view`). Seed display settings from the views the pipeline already writes.
5. **Small, typed recipes.** A recipe's parameters become the tool schema agents see, so name and describe them
   for a reader who doesn't know the project.

## Workflow

```bash
uv run ngw project init my_project --name "My project"
# 1. Fill in project.yaml and CONTEXT.md from real assets (list buckets, read zarr metadata, open tables)
# 2. Add presets/, recipes/ and reviews/
uv run ngw project validate projects/my_project      # repeat until clean
uv run pytest projects/my_project                    # the same checks, as contract tests
```

Then open a PR and ask a project scientist to review it.

## File reference

### `project.yaml`

| Key | Meaning |
|---|---|
| `schema_version` | `"0.1"` |
| `id`, `name`, `description`, `owners` | Identity; `id` is a lowercase slug and the directory name |
| `variables` | Names templates may use besides discovery fields (e.g. `round`, `wavelength`) |
| `defaults` | Default values for variables (e.g. `wavelength: "405"` for grid lookups) |
| `discovery` | `adapter` (how datasets are enumerated), `key` (the dataset parameter, e.g. `mouse`), `fields` (record fields templates may use) |
| `assets` | Name → `{path, kind, format, voxel_size or grid, description}`; a bare string is shorthand for `{path: ...}`. `kind` is one of `image`, `segmentation`, `annotation`, `json`, `table`, `other`. Use `grid: {asset, level}` when a store has no OME metadata and its spacing varies by dataset ("same grid as level N of that asset") |
| `labels` | Display labels read from a `json` asset, e.g. gene names: `{asset, json_path}` |
| `coordinates` | `units`, `axes`, and `voxel_size` or `voxel_size_from: ome_zarr` |
| `entities` | Addressable objects: `key`, `table`, `label_asset` (label value = id), `centroid` columns; group entities add `members_of`, `member_key` |
| `tables` | `{path or pending, format, columns, coordinates, description}`. `coordinates: {units: voxel, grid: {asset, level}}` says the centroid columns are voxel indices on that grid; physical units (`nm`, `um`, `mm`) need no grid. Paths may use `co-asset://<data asset name>/<file>` for Code Ocean data assets |
| `transforms` | `{path or pending, kind, reference, description}`. Layer blocks may only use `affine` transforms; others are documented, not rendered |

**Templates:** paths use `{name}` fields that refer to variables, discovery fields or other assets.
- **Bare-name index:** looked up by that variable's value. `{rounds[round]}` means "the `rounds` entry for the
  current `round`".
- **Dot:** a literal key. `{derived_assets.roi_classifier_3d}` means "the `roi_classifier_3d` entry".

### `presets/<id>.yaml`

`{id, kind, extends, description, settings}`:
- `kind` is `image`, `segmentation`, `annotation` or `view`.
- `extends` names a local preset or `base.<id>`, which must be of the same kind.
- `settings` are deep-merged over the parent's.

### `recipes/<id>.yaml`

`{id, description, status, requires, params, build}`.

- **`params`:** each is `{type, description, default, choices}`. A parameter without `default` is required. Types:
  `str`, `int`, `float`, `bool`, `list[str]`, `list[int]`, `list[float]`.
- **`build`:** a list of steps, each `{block: <name>, ...}`. Arguments may use `{param}`, `{loop_var}` and
  `{entity.<name>...}`.

| Block | Arguments (required in bold) |
|---|---|
| `image_channels` | **`asset`**, `round`, `wavelengths`, `genes`, `preset`, `visible`, `label`, `transform` |
| `segmentation` | **`asset`**, `round`, `select`, `preset`, `visible`, `name`, `transform` |
| `annotations_from_table` | **`table`**, **`name`**, `where`, `centroid`, `color`, `color_by`, `properties`, `preset` |
| `view` | `center`, `zoom_um`, `layout`, `orientation`, `preset` |
| `panel` | **`layers`** (steps), `title`, `view`, `link` |
| `layout` | **`type`**, `max_cols` |
| `for_each` | **`var`**, **`in`**, **`do`** (steps) |
| `review_layer` | **`schema`**, `name` |

### `reviews/<id>.yaml`

`{id, description, geometry, fields}`:
- `geometry` lists the allowed shapes: `point`, `box`, `ellipsoid`, `line`.
- Each field is `{type, values, required, description}`; `enum` fields need `values`.

### `fixtures/`

Small copies of real metadata (manifests, `.zattrs`, `.zarray`, pipeline Neuroglancer JSON) so later contract
tiers can test offline. Never put image or label data here. List each file's source in `fixtures/README.md`.
