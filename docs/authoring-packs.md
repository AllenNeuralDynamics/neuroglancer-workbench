# Authoring a project pack

This guide is for **scientists** writing a pack for their project, and for the **coding agent** helping them. Point
your agent at this file and at the pack's `CONTEXT.md`. Start with [onboarding.md](onboarding.md): AIND metadata,
what a pack must hold, and where caching pays off.

## Principles

1. **Facts, not guesses.** Every path, axis, voxel size and column in a pack must be checked against a real
   dataset. Record what you checked, and when, in `CONTEXT.md`. `ngw project inspect` lists what DocDB holds.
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
uv run ngw project inspect --project-name OpenScope --subject 839909   # what DocDB holds (see onboarding.md)
uv run ngw project init my_project --name "My project"
# 1. Fill in project.yaml and CONTEXT.md from real assets (list buckets, read zarr metadata, open tables)
# 2. Add presets/, recipes/ and reviews/
uv run ngw project validate projects/my_project      # repeat until clean
uv run ngw recipe render my_project overview -p dataset=...   # open the link and check it
uv run pytest projects/my_project                    # the same checks, as contract tests
# 3. Add evals/ cases for what scientists will ask, then try them with a real model
uv run ngw eval run projects/my_project/evals --offline --models haiku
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
| `discovery` | `adapter` (how datasets are enumerated: `ophys_mfish_catalog`, `aind_docdb` or `static`), `key` (the dataset parameter, e.g. `mouse`), `fields` (record fields templates may use), `options` (adapter settings, e.g. `url` or `static` `records`). `aind_docdb` options: `fields` maps each record field to `{pattern, number_by, label}` (a regex over the subject's DocDB asset names, `{key}` = subject; with `number_by` a named group, matches are numbered in order, e.g. `label: "R{n}"`; the name that sorts last, i.e. the newest processing, wins), `pin` (field → name, or field → {label: name}; also covers assets DocDB doesn't index) and `filter` (an extra DocDB filter, combined with the subject). A dotted field name (`derived_assets.hcr_release`) sets a nested key |
| `aind` | `project_names` (DocDB `data_description.project_name`), `subjects`, `modalities`: where the project sits in AIND metadata; `ngw project inspect --pack <id>` rereads it |
| `include` | Modality kits to take, e.g. `[aind.hcr]`, or `{kit, recipes}` to take only some recipes. See [Kits](#kits) |
| `domains` | Variable → where its values come from, so recipes can say "all rounds" or "all channels": `{discovery: <field>}` (keys of a record field) or `{asset: <json asset>, json_path}` (keys of a JSON object) |
| `assets` | Name → `{path, kind, format, voxel_size or grid, prefer, build, description}`; a bare string is shorthand for `{path: ...}`. `kind` is one of `image`, `segmentation`, `segment_properties`, `annotation`, `json`, `table`, `other`. Use `grid: {asset, level}` when a store has no OME metadata and its spacing varies by dataset ("same grid as level N of that asset"). `format: precomputed` layers load as `precomputed://` (pyramid, meshes and segment properties read from the store's `info`). `prefer: <asset>` names a `precomputed` copy to load instead whenever it is published for the dataset (the engine probes its `info`, else falls back), e.g. the kit's `mask_l2` → `mask_precomputed`. A `segment_properties` asset (format `precomputed`) holds per-segment labels; with `build: {table, id_column, variables, label, tags, numbers}` it is built from a table by `ngw project properties` (`tags` maps column → tag prefix, e.g. `{ophys_tier: "ophys_"}`) |
| `labels` | Display labels read from a `json` asset, e.g. gene names: `{asset, json_path}` |
| `coordinates` | `units`, `axes`, and `voxel_size` or `voxel_size_from: ome_zarr` |
| `entities` | Addressable objects: `key`, `table`, `label_asset` (label value = id), `centroid` columns and their `centroid_axes` (default `[z, y, x]`); group entities add `members_of`, `member_key` |
| `tables` | `{path, sql or pending, format, columns, computed, coordinates, description}`. File tables need `format` (`parquet` or `csv`). `coordinates: {units: voxel, grid: {asset, level}}` says the centroid columns are voxel indices on that grid; physical units (`nm`, `um`, `mm`) need no grid. `computed` adds columns as DuckDB SQL expressions over the table (e.g. a class label from probability columns); they can be filtered on and used as entity columns. Parquet tables, and tables with computed columns, are queried with DuckDB. Paths may use `co-asset://<data asset name>/<file>` for Code Ocean data assets: they are read from a local copy, `<cache>/co-asset/<name>/<file>`, `<cache>/data-assets/<name>/<file>`, `/data/<name>/<file>` (in a capsule), or `<cache>/data-assets/<asset id>/<file>` when that folder's `data_description.json` names the asset. **Derived tables** give `sql` instead of `path`: a DuckDB query over other (file) tables by name, e.g. a `PIVOT` to one row per cell with a column per gene joined to classifier classes. It runs once per dataset and is cached as Parquet under `<cache>/ngw-derived/`; it is pending while any input is |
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
- Image presets set `colors` and `channel_contrast` per channel (keyed by the channel variable, e.g. wavelength);
  channels without an entry use `color` and `contrast`. `contrast` is `{method: fixed, range}` or
  `{method: percentile, low, high, from_level, fallback_range}` (sampled from one chunk, so slower to render).
- View presets may set Neuroglancer's chunk budgets, `gpu_memory_limit_gb` and `system_memory_limit_gb` (defaults
  1 and 2). They travel with shared links, so raise them only for views that need it (e.g. whole-volume masks).

### `recipes/<id>.yaml`

`{id, description, status, requires, params, build, examples}`.

- **`params`:** each is `{type, description, default, choices}`. A parameter without `default` is required. Types:
  `str`, `int`, `float`, `bool`, `list[str]`, `list[int]`, `list[float]`. Every recipe takes the discovery key
  (e.g. `mouse`), plus the key columns of any entity it uses (e.g. `cell_id`).
- **`build`:** a list of steps, each `{block: <name>, ...}`. Arguments may use `{param}`, `{loop_var}` and
  `{entity.<name>.centroid}` (the entity's centroid in µm for the current variables, e.g. per round).
- **`examples`:** parameter sets that should render. Tier 2 renders each from the fixtures and compares it with a
  golden snapshot. They also show agents how the recipe is meant to be called.
- **Empty lists mean "all":** `for_each` over an empty list iterates the variable's `domain`;
  `image_channels` with no `wavelengths` or `genes` shows every channel.
- **`when`:** any step may set `when: "{param}"`; it is skipped when that renders false, `"no"`, `"0"`, `""` or
  an empty list (e.g. `masks`/`points` switches).
- **Conditions (`where`):** a condition or list of them, each `<column> <op> <value>` with op `=`, `!=`, `<`,
  `<=`, `>`, `>=`, `in` or `not in` (`in` values separated by `|` or `,`). Numbers compare numerically, other values
  as text, and column names match case-insensitively. An unknown column is an error that lists the columns.
- **Colouring (`color_by`):** a numeric column gets a colour map (`colormap`: `viridis`, `magma`, `coolwarm`) over
  `color_range`, by default the 2nd–98th percentile of all matching rows. A text column gets one colour per value,
  from the preset's `colors` when named there, else Tableau 10. Blanks are grey. Each coloured layer adds a legend
  to the render's **notes**, which agents relay to the user.

| Block | Arguments (required in bold) |
|---|---|
| `image_channels` | **`asset`**, `round`, `wavelengths`, `genes`, `preset`, `visible`, `label`, `transform`, `channel_var` (default `wavelength`), `channel_label` (default `gene`) |
| `segmentation` | **`asset`**, `round`, `select` (ids), `select_table` + `select_column` + `select_where` (ids from a table query, e.g. every cell of one class) and `where` (conditions), `color_by` + `colormap` + `color_range` (per-segment colours; need `select_table`), `centroid` + `centroid_axes` (the table's position columns, so `view` `center: selection` can centre on the selected cells), `max_visible` (above this many selected segments the layer starts hidden, with a warning; default from the preset's `max_visible_segments`, 5,000 in `base.segmentation`), `properties` (`segment_properties` assets added to the layer as label sources, so the segment list can search `#Sst`, filter `Sst>=10` and sort; unpublished ones are skipped with a warning; Neuroglancer can't query two label sets with different ids, so they replace a precomputed volume's own labels in that layer), `color` or `color_key` (a key into the preset's `colors`), `preset`, `visible`, `name`, `transform` |
| `annotations_from_table` | **`table`**, **`name`**, **`centroid`**, `filter` (column → value or list; an empty list keeps all), `where` (conditions), `limit` (a fixed sample, with a note), `unique_by`, `centroid_axes`, `color`, `color_by` + `colormap` + `color_range` (per-point colours), `properties` (numeric columns), `preset`. Rows with a blank position are skipped, with a note |
| `view` | `center` (µm, or `selection`: the median position of the cells selected by earlier blocks), `zoom_um`, `layout`, `orientation`, `preset` |
| `panel` | **`layers`** (steps), `title`, `view`, `link` |
| `layout` | **`type`**, `max_cols` |
| `for_each` | **`var`**, **`in`**, **`do`** (steps) |
| `review_layer` | **`schema`**, `name` |

### `reviews/<id>.yaml`

`{id, description, geometry, fields, grids, hotkeys}`:
- `geometry` lists the allowed shapes: `point`, `box`, `ellipsoid`, `line`. The first is the drawing tool.
- Each field is `{type, values, required, description}`; `enum` fields need `values`.
  - `enum` and `bool` become annotation properties, where value 0 means "unset".
  - `str`, `int` and `float` live in the annotation description as `field: value` lines, so unset stays unset;
    numbers are also shown as properties. Free text goes to a field named `note`.
- `grids` (optional): `[{asset, level}]` image grids. Exports give zarr voxel `start`/`stop` on each.
- `hotkeys` (optional): the enum field that Alt+1…9 set in the live viewer. It defaults to the first enum
  field.
- A recipe adds a review with the `review_layer` block; `start_review` uses the pack's first such recipe.

### `fixtures/`

- **`fixtures/data/`:** small copies of real metadata (catalog records, manifests, `.zattrs`, tables cut to a few
  rows). They use the cache layout, `s3/<bucket>/<key>` and `https/<host>/<path>`. Never put image or label
  data here. List each file's source in `fixtures/README.md`.
- **`fixtures/golden/`:** snapshots written by `pytest --ngw-update-golden`. Review their diffs like code.

```bash
uv run ngw project fetch-fixture my_project s3://bucket/key.json https://host/record.json
uv run ngw project fetch-fixture my_project s3://bucket/cells.csv --rows cell_id=1,2,3   # keep a few rows
uv run ngw project fetch-fixture my_project --discover 839909   # record discovery reads (e.g. DocDB queries)
uv run ngw recipe render my_project overview -p dataset=... --offline   # what tier 2 will see
```

URLs with a query string (DocDB queries) are stored with `@q-<hash>` appended to the file name.

A file missing from the fixtures fails the render, and the message names the URL to fetch. The exception is
auto-contrast: a channel without fixture chunks falls back to the preset's `fallback_range`, with a warning.

### `evals/*.yaml`

Agent eval cases: what a scientist asks, and how to tell that an agent driving the MCP tools got it right. A file
holds one case or `cases: [...]`; cases run offline against `fixtures/data`, so use datasets and ids the fixtures
cover.

```yaml
cases:
  - id: cell_in_round                 # unique in the pack
    description: Go to one cell in one round.
    tags: [navigation]
    setup:                            # optional starting state; each tool call must succeed
      - tool: start_review
        args: {project: hcr_ctl, params: {mouse: "800792", round: R2}}
      - set_position: [283.4, 189.8, 124.5]   # as if the user navigated here (µm)
    turns:
      - user: Take me to cell 4 in round 2 of mouse 800792.
        script:                       # the ideal run: tool calls, then the answer
          - tool: run_recipe
            args: {project: hcr_ctl, recipe: cell, params: {mouse: "800792", round: R2, cell_id: 4}}
          - answer: Cell 4 in R2 is open.
    checks:
      - recipe: cell
      - segments: {layer: "cells$", ids: [4]}
      - centered_on: {entity: cell, dataset: "800792", key: {cell_id: 4}, rounds: [R2], tolerance_um: 2}
      - max_tool_calls: 5
```

- **Scripts:** `pytest` replays every script through the real tools and runs the checks. This proves each case is
  solvable and each check is right, without calling a model.
- **Checks:**
  - tools: `tool_called`, `tool_not_called`, `tool_args` (subset match), `max_tool_calls`;
  - the resulting view: `recipe`, `layers` (`contains`, `not_contains`, `visible`, `hidden`; regexes), `segments`,
    `panels`, `annotations`, `centered_on`;
  - the review: `review` (`regions`, `labels`, `matching`), `exported`;
  - the answer: `answer` (`contains`, `contains_any`, `matches` and `not_matches` (regexes), `not_contains`,
    `asks`). Prefer regexes for numbers and ids: `contains: ["2"]` would also match "R2", and `not_contains: ["14"]`
    would also match a temp path such as `tmp7oqs014x`.
- **Write checks on outcomes, not paths.** A model may call `describe_project` first or pass a different but valid
  parameter; check the view it ends with. Keep `max_tool_calls` generous, since it is a budget, not the ideal.

## Kits

A kit is the shared part of packs on one modality and pipeline: a `kit.yaml` with data-model sections
(`variables`, `defaults`, `domains`, `assets`, `labels`, `coordinates`, `entities`, `tables`, `transforms`), plus
`presets/`, `recipes/` and `reviews/`. Kits ship in `src/neuroglancer_workbench/kits/<name>/`.

- **Including:** `include: [aind.hcr]` in `project.yaml`. On load, each kit's sections merge under the pack's (the
  pack's entries win by name, then earlier kits over later ones; `variables` are combined; `coordinates` come from
  the pack if it sets them). The kit's presets, recipes and review schemas join the pack's (earlier kits first),
  and a pack file with the same id replaces the kit's. Issues found in kit files are prefixed `kit <id>:`.
  `{kit: aind.hcr, recipes: [round_view, cell]}` takes only some recipes.
- **Requirements:** `kit.yaml` `requires: {key, fields}` names the discovery key and record fields its templates
  use. `aind.hcr` needs `key: mouse` and `fields: [rounds, derived_assets]` (`rounds` maps `R1…Rn` to processed
  assets; `derived_assets.roi_classifier_3d` names the classifier asset).
- **Examples:** kit recipes carry no examples, since examples depend on a pack's fixtures. The pack lists them in
  `examples.yaml` (recipe id → list of parameter sets), and they are golden-tested like its own.
- **What stays in the pack:** identity and `aind`, discovery, CONTEXT.md, project tables and recipes, fixtures,
  goldens and evals.

## How rendering works

- **Sources:** online renders read public S3 over HTTPS, cached under the shared cache (`NGW_CACHE_DIR`,
  `BIRD_CACHE_ROOT` or `.cache/` beside `bird.code-workspace`). Offline renders read `fixtures/data/`.
  - `s3://` objects are processed assets and don't change, so they're cached for good.
  - Other URLs, such as catalog records, are fetched every time; the cached copy is used only when offline.
  - `--refresh` re-fetches everything.
- **Coordinates:** the state uses global `x, y, z` in µm, plus the stores' other axes. OME-Zarr stores are
  loaded as plain `zarr://` sources, and Neuroglancer reads their scales. Bare arrays (no OME metadata, e.g.
  masks) get a transform from their `grid` or `voxel_size`.
- **Table coordinates:** voxel indices are converted to the centre of the voxel, `(i + 0.5) × size`.
- **Camera:** a view's position comes from its `view` block's `center`, else the first annotation point, else the
  centre of the first OME-Zarr image volume (read from level 0's `.zarray`; add it to fixtures). States always carry
  a position, because a live viewer switching to a state without one keeps a scrambled earlier position
  ([google/neuroglancer#885](https://github.com/google/neuroglancer/issues/885)).
- **Per-panel positions:** a panel with `link: {position: unlinked}` is written with Neuroglancer's `relative` link.
  With three or more `unlinked` panels, Neuroglancer gives all but the last the global position while layers load,
  in live viewers and fresh links alike; `relative` panels keep their own. Panels still pan independently.
- **Output:** `ngw recipe render --json` prints the state, the warnings and the resolved parameters.
