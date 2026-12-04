# Neuroglancer Workbench (Neuroglancer Chat 2.0) — proposal

**Status:** accepted for phase 1 · **Date:** 2026-11-25 · **Repo:** `AllenNeuralDynamics/neuroglancer-workbench` (MIT)
· **Replaces:** `AllenNeuralDynamics/neuroglancer-chat` (v1)

Supporting review material is in the appendices: v1 findings (A), neighbouring projects (B), licensing (C).

---

## 1. Summary

Neuroglancer Chat 2.0 is an **AIND-aware Neuroglancer toolkit** that agents, notebooks and (later) a light in-app chat
can all drive. It is **not** a general Neuroglancer controller. Its value is that it knows *our* data: mice, HCR rounds,
genes per channel, segmentation masks, cell tables and lab display conventions. That lets a one-line request become a
correct, well-styled view in one deterministic step.

**The core architectural idea is project packs.** Each AIND project (there are a couple dozen) gets a pack: a small,
tested bundle describing its datasets (locations, formats, entities, coordinate conventions) plus its display presets,
view recipes and review schemas. The core engine stays project-agnostic. Scientists write packs together with a coding
agent that has the dataset context loaded, and a shared contract test kit makes adding a new project routine.

**Order of delivery:**
1. **Engine + project packs + MCP server.** The first pack is multi-round HCR. It's used from VS Code Copilot or
   Claude Code while analysing data ("take me to this cell").
2. **Multi-round HCR views.** The same cell, or a set of cells, across R1…Rn. This is the distinguishing feature.
3. **Region-review annotations.** Scientists mark good and bad regions; agents help capture, export and act on them.
4. **Light in-app agent.** A chat panel beside the viewer for people without a coding agent.
5. **Meshing.** On-demand per-cell meshes, then batch meshes.

**Design stance:**
- **Deterministic recipes do the work; the model only picks and parametrises them.** That's how it stays fast: one tool
  call, no LLM-authored shaders or JSON.
- **References in and out, never large data through tokens.** Table ids, file paths, state versions and short links.
- **One versioned state model,** whether it's shown as a link (stateless) or in a live viewer (driven by the agent).

---

## 2. Users and use cases

| # | Who | Scenario | What they need |
|---|---|---|---|
| U1 | Analyst in VS Code with a coding agent | Working in a notebook on a cell table: *"Take me to cell 74330 in R3"*, *"show the top 10 Sst cells by spot count"* | A live viewer opens or updates in seconds, already styled; click-through lists for many cells |
| U2 | Analyst | *"Show cell 74330 across all five rounds"* | A **cell passport**: one panel per round, each centred on that round's cell, with that round's genes labelled |
| U3 | Analyst | *"Mark these cells in every round, coloured by ROI quality"* | Cell annotation layers in every round, linked by `cell_id` |
| U4 | Scientist reviewing a volume | Browses the whole tissue and marks regions: *good alignment here*, *weak Vip expression there* | Fast labelled region marking, then an export that downstream code can use |
| U5 | Anyone | *"Give me a link to send Ana"* | A short, stable share link; no multi-MB URLs |
| U6 | Lab | Consistent views across people and papers | **Display presets**: channel colours, contrast and layer styles applied the same way every time |
| U7 | Analyst (later) | *"Show me the 3D shape of these 20 cells"* | Per-cell meshes from the segmentation mask |

---

## 3. Distinguishing features

### 3.0 Project packs — the core of the architecture

A **project pack** is everything project-specific, in one directory, and nothing else. The engine (state, viewers,
tables, annotations, adapters) never hard-codes a project.

```
src/neuroglancer_workbench/packs/base_presets/   # engine presets every pack can extend as base.<id>
  image.yaml  segmentation.yaml  annotation_points.yaml  view.yaml
projects/
  hcr_ctl/                     # e.g. Cell Types & Learning multi-round HCR
    project.yaml               # data model (below)
    CONTEXT.md                 # dataset facts + gotchas, for authoring and runtime agents
    presets/*.yaml             # extend base.* presets
    recipes/*.yaml             # declarative view recipes (+ recipes/*.py for complex ones, planned)
    reviews/*.yaml             # region-review schemas
    fixtures/                  # cached metadata + tiny tables for offline tests (no image data)
    evals/*.yaml               # prompt → expected-state cases for this project
```

**`project.yaml`: the data model a recipe can rely on** (excerpt of the real `projects/hcr_ctl/project.yaml`)

```yaml
id: hcr_ctl
variables: [round, wavelength]
defaults: {wavelength: "405"}
discovery:                     # how to enumerate datasets
  adapter: ophys_mfish_catalog # pluggable: catalog repo, S3 prefix listing, DocDB query, static list
  key: mouse
  fields: [rounds, derived_assets]
assets:                        # where things live, as templates over discovery fields
  round_root: "s3://aind-open-data/{rounds[round]}"
  fused_channel: {path: "{round_root}/image_tile_fusing/fused/channel_{wavelength}.zarr", kind: image}
  mask:                        # R1 labels, warped into this round by R2R
    path: "{round_root}/cell_body_segmentation/segmentation_mask.zarr/0"
    kind: segmentation
    grid: {asset: fused_channel, level: 0}   # no OME metadata; spacing varies by round
labels:
  gene: {asset: processing_manifest, json_path: "gene_dict.{wavelength}.gene"}
entities:
  cell: {key: [cell_id], table: cell_centroids, label_asset: mask, centroid: [z, y, x]}
tables:
  cell_centroids:
    path: "{round_root}/image_spot_spectral_unmixing/unmixed_cell_by_gene.csv"
    format: csv
    coordinates: {units: voxel, grid: {asset: fused_channel, level: 0}}
  roi_quality:                 # a Code Ocean data asset; a dot is a literal key
    path: "co-asset://{derived_assets.roi_classifier_3d}/{mouse}_roi_quality_proba.parquet"
    format: parquet
transforms:
  r1_to_round: {pending: true, kind: affine+displacement_field, reference: R1}   # documented, not renderable
```

> Every path and column above was checked against real assets, and the pack's contract tests keep them true.

**View recipes** are declarative compositions of core building blocks, with typed parameters. The parameters become the
tool schema the agent sees.

```yaml
# recipes/cell_passport.yaml
id: cell_passport
description: The same cell across rounds - one panel per round, centred on the cell in that round.
requires: [entities.cell]
params:
  mouse: {type: str}
  cell_id: {type: int}
  rounds: {type: "list[str]", default: []}   # empty = every round
  genes: {type: "list[str]", default: []}
build:
  - block: for_each
    var: round
    in: "{rounds}"
    do:
      - block: panel
        title: "{round}"
        layers:
          - {block: image_channels, asset: fused_channel, round: "{round}", genes: "{genes}", preset: hcr.default}
          - {block: segmentation, asset: mask, round: "{round}", select: "{cell_id}", preset: hcr.mask}
        view: {center: "{entity.cell.centroid[round]}"}
        link: {zoom: linked, orientation: linked, position: unlinked}
  - {block: layout, type: grid, max_cols: 3}
```

- **Building blocks** (core, project-agnostic): every step is `{block: <name>, ...arguments}`.
  - Blocks: `image_channels`, `segmentation`, `annotations_from_table`, `view`, `panel`, `layout`, `for_each` and
    `review_layer`.
  - Layer blocks take an optional `transform`, which must be affine (a Neuroglancer limit the validator enforces).
- **Templates:** `{param}`, `{loop_var}` and `{entity.<name>…}`. An index written as a bare name, like
  `{rounds[round]}`, is looked up by the *value* of that variable; a dot (`{derived_assets.roi_classifier_3d}`) is a
  literal key.
- **Escape to Python** (`recipes/*.py` with a typed signature, planned) for anything a declarative recipe can't
  express.
- **Runtime surface:** every recipe is exposed through MCP and the SDK by `list_recipes(project)` and
  `run_recipe(project, recipe, params)`, with parameters validated before anything runs. Frequently used recipes can
  also be promoted to named tools.
- **Distribution:** packs start in-repo. Later a project can publish its pack as its own Python package, registered
  through an entry point (`neuroglancer_workbench.projects`), so a project team owns its pack without forking the
  engine.

**Authoring a pack with an agent (the scientist's workflow)**

```mermaid
flowchart LR
  I["ngw project init hcr_ctl"] --> P["ngw project inspect<br/>probe assets: OME-Zarr multiscales,<br/>channels, dtypes, value ranges,<br/>table schemas → profile + fixtures"]
  P --> A["Scientist + coding agent<br/>(pack AUTHORING.md skill +<br/>profile + CONTEXT.md in context)<br/>draft project.yaml, presets, recipes"]
  A --> V["ngw recipe preview<br/>→ link + screenshot"]
  V -->|iterate| A
  V --> T["ngw project test<br/>contract test kit"]
  T --> R["PR → review by project scientist"]
```

- **The inspector is what makes agent authoring work.** It turns the real assets into a compact, factual profile
  (paths that exist, channels, voxel sizes, pyramid levels, value percentiles, table columns and dtypes, sample
  ids), so the agent writes recipes against facts rather than guesses. The same profile is cached as `fixtures/` for
  offline tests.
- A short **authoring guide** (`AUTHORING.md`, also exposed as a skill or MCP prompt) tells the coding agent the pack
  format, the building blocks and how to validate.

**Contract test kit** (a shared pytest plugin; every pack gets the same tests for free)

| Tier | Runs | Checks |
|---|---|---|
| 1 · Schema | Offline, every commit | `project.yaml`, presets, recipes and review schemas validate; parameters typed; preset inheritance resolves; templates reference known fields |
| 2 · Render | Offline, every commit | Each recipe renders from `fixtures/` with its example params; output validates against Neuroglancer `viewer_state`; **golden snapshots** of state JSON; semantic assertions (panel count, centred within tolerance, colours, selected segments) |
| 3 · Data contract | Network, nightly or on demand (`-m network`) | Asset templates resolve to existing S3 objects; zarr metadata matches the fixtures (drift detection); tables have declared columns; sampled `cell_id`s exist in masks and their centroids land inside their own labels |
| 4 · Agent evals | On demand | The pack's `evals/*.yaml` run through the eval harness (§6) |

Adding a project = pack + fixtures + passing tiers 1–3. That's the definition of "integrated".

### 3.1 The first pack: multi-round HCR view recipes (U1, U5, U6)

The first pack (`hcr_ctl`) shows what a pack does. Its discovery adapter wraps the
[`ophys-mfish-dataset-catalog`](https://github.com/AllenNeuralDynamics/ophys-mfish-dataset-catalog) (mouse → rounds →
processed assets). Its asset templates follow the layout `aind-hcr-data-loader` already encodes: fused channels,
multiscale masks, and the `processing_manifest` gene map. Through the SDK:

```python
ngw.run_recipe("hcr_ctl", "round_view", mouse="800792", round="R3", genes=["Sst", "Vip"])
ngw.run_recipe("hcr_ctl", "cell", mouse="800792", round="R3", cell_id=74330, context_um=40)
```

**Display presets** are versioned YAML, so they're reviewable and changeable without code:

```yaml
# presets/hcr.default.yaml
image_channel:
  color_by_wavelength: {"488": "#2E8B57", "514": "#D95F5F", "561": "#3F78BF", "594": "#33B5C5", "638": "#8A63B8"}
  contrast: {method: percentile, low: 1, high: 99.5, from_level: coarsest}   # computed once, cached
  blend: additive
  label: "{round} {gene} ({wavelength})"                                       # gene from processing_manifest
segmentation:
  selected_alpha: 0.35
  not_selected_alpha: 0.0
  show_only_selected: true
cell_focus:
  zoom_um: 40
  layout: 4panel
```

- **Seed the presets** from the per-round Neuroglancer JSONs the pipeline already writes (collected by
  `hcr-integrated-qc-capsule`). Codify what's there instead of inventing it.
- The channel palette is the lab standard (488 green, 514 red, 561 blue, 594 cyan, 638 purple).
- **Auto-contrast** is computed from the coarsest pyramid level and cached under the shared cache convention
  (`.cache/s3/<bucket>/<key>` locally, `/scratch/cache` in Code Ocean).

### 3.2 Multi-round views (U2, U3) — the headline feature

HCR rounds image the same tissue in separate sessions with different genes. Each round has its own fused volume and
its own space. 2.0 makes "the same cell across rounds" a first-class object.

**Cross-round identity is already in the data** (verified 2026-11-25; details in `projects/hcr_ctl/CONTEXT.md`):
- **One segmentation.** Cells are segmented once, in R1. Round-to-round registration warps R1's masks into every
  other round (level 0 and level 2), so **a `cell_id` names the same cell in every round**. No separate match table
  is needed.
- **Per-round centroids.** Each round's `unmixed_cell_by_gene.csv` holds the cell centroid in that round's level-0
  voxels (`z, y, x`).
- **Quality.** The ROI-label asset adds per-cell quality (`p_good`, `p_merged`, …) keyed by the same id.

**Two display modes:**

1. **Cell passport** (recipe `cell_passport`, ready). One Neuroglancer viewer with a row or grid layout of **one panel
   per round**. Each panel:
   - shows only that round's layers;
   - has its own **unlinked position** centred on that round's centroid, with linked zoom and orientation;
   - shows the cell highlighted (`segments: [cell_id]`) and that round's genes labelled.

   It's a single shareable link. A "next / previous cell" action steps through a list.

   ```
   ┌──── R1: Sst, Vip, Pvalb ─┬──── R2: Lamp5, Cck … ───┬── … ──┬──── R5 ────┐
   │  ● cell 74330            │  ● cell 74330           │       │  ● cell …  │
   └──────────────────────────┴─────────────────────────┴───────┴────────────┘
          zoom linked · position per round (unlinked) · same cell id in every round
   ```

2. **Registered overlay: not renderable from published data.** The R2R transforms are affine + deformable, composed
   into a displacement field kept in the capsule's results. Neuroglancer layers only apply affine transforms, and the
   validator rejects a recipe that tries. An all-rounds overlay needs **warped images** written by a capsule (the R2R
   capsule already warps masks); revisit if those are published.

**Cross-round annotations (U3, recipe `cell_annotations`).** Each round gets one point layer: cells at their
centroids in that round, either all cells with spots or a chosen list, carrying `cell_id` (and later quality) as
properties. Selecting a cell in one round can highlight it in the others, and cells missing from a round show the
coverage of the registration.

**Why this is distinctive:** generic Neuroglancer agents (Appendix B) have no concept of rounds, per-round identity or
per-round gene maps. For the multi-round HCR programme it's the view people actually need, and it's tedious to build
by hand.

### 3.3 Region-review annotations (U4)

This lets a scientist sweep a volume and record judgements as **structured, exportable data**, not as screenshots or
notes.

```mermaid
flowchart LR
  P[Start a review<br/>schema + mouse/round] --> D[Mark regions in Neuroglancer<br/>box · ellipsoid · point · line]
  D --> L[Label: hotkeys or agent<br/>quality class, gene/round, note]
  L --> S[(Session store<br/>versioned, per reviewer)]
  S --> E[Export<br/>Parquet/CSV + NG layer]
  E --> J[Downstream<br/>cells in region · raw crops · exclusion masks]
```

- **Review schemas** are YAML. Each defines label classes and fields, for example:
  - `alignment: {good, marginal, bad}`;
  - `expression: {strong, weak, absent, artefact}`;
  - plus `round`, `gene`, `confidence` and a free-text note.

  Starting a review creates an annotation layer whose typed properties come from the schema.
- **Fast labelling in the viewer:**
  - Neuroglancer's own drawing tools for geometry.
  - Key bindings on the live viewer (e.g. `1/2/3` = good / marginal / bad on the selected annotation).
  - A status line showing progress.
  - In-app, a small labelling panel.
- **Agent help:**
  - *"Mark this view as bad alignment in R3"* creates a box from the current field of view.
  - *"Label the last five boxes weak Vip"*.
  - *"Summarise what I've marked so far"*.
  - *"Which cells fall inside the bad-alignment regions?"*.
  - *"Write a script that crops raw R3 around each weak-expression region"*.
- **Guided sweep (optional):** the agent tiles the volume (or a slab) into a review grid and steps the camera through it.
  The scientist rates each tile with one key, which gives a **coverage map** of what's been reviewed plus a
  quality heat map.
- **Export is the point.** One row per region, with:
  - id, type and label fields;
  - geometry in physical µm **and** voxel index bounds per round and pyramid level (ready for zarr slicing);
  - reviewer, timestamp and a link back to the exact view.

  Formats are Parquet or CSV for analysis plus a Neuroglancer annotation layer for sharing.
- **Built-in spatial joins:** `cells_in_regions(regions, cell_table)` and `regions_to_mask(...)` turn reviews into
  exclusion lists or masks for downstream analyses (e.g. drop cells in bad-alignment regions before typing).
- **Persistence:**
  - Reviews live in the session store, not only inside the Neuroglancer state.
  - They can be written to a stable S3 prefix per mouse.
  - Later they can be captured as a derived AIND asset with a `processing.json`.

### 3.4 "Take me there" from a coding agent (U1)

In VS Code, the analyst's coding agent calls MCP tools such as `show_cell`, `show_cells` and `show_passport`. A **live
viewer** (VS Code Simple Browser or a browser tab) updates in place: no new tab, no reload.

- **Many cells:** a click-through list in the viewer. Rows are table references, so no rows go through the model.
- **Notebooks:** the same calls are available as a Python SDK, `ngw.show_cell(...)`, so a notebook can drive the same
  viewer without any agent.

### 3.5 Meshes (U7, later phase)

- **Interactive, per cell (first):**
  - Crop the mask around the cell's bounding box from the cell table.
  - Serve it to the live viewer as an in-memory segmentation volume.
  - Neuroglancer's Python package generates meshes on demand (Apache-2.0); no new dependency.
  - Good for "show these 20 cells in 3D".
- **Batch, shareable (later):** mesh selected cells with `zmesh` (LGPL, fine as a dependency) and write
  Neuroglancer precomputed meshes to S3. Meshing the full volume (up to ~217 B voxels for `HCR_800792`) belongs in a
  Code Ocean capsule, not the interactive tool.
- **Tourguide's `meshify` is GPL-3.0** (Appendix C). Don't vendor it into this MIT repo. If we want that exact code,
  ask the author for a permissive licence on that module, or call it as a separate tool.

---

## 4. Architecture

```mermaid
flowchart TB
  subgraph Clients
    CA[Coding agent<br/>Copilot · Claude Code]
    NB[Notebook / script]
    UI[In-app chat panel<br/>phase 4]
  end
  subgraph Adapters
    MCP[MCP server<br/>FastMCP, stdio]
    SDK[Python SDK]
    AG[Light in-app agent<br/>Pydantic AI]
  end
  subgraph Core["neuroglancer_workbench core (pure Python, project-agnostic)"]
    PK[pack loader + registry<br/>discovery adapters · asset templates<br/>entity model · validation]
    REC[recipe engine<br/>building blocks · presets · typed params]
    ST[state<br/>typed ops · versions · undo]
    TB[tables<br/>DuckDB over Parquet/CSV/S3<br/>cell, spot, quality tables]
    AN[annotations<br/>review schemas · export · spatial joins]
    SS[(session store<br/>SQLite + files)]
  end
  subgraph Packs["project packs (YAML + small Python, tested)"]
    P1[hcr_ctl]
    P2[project N …]
    PB[base presets<br/>shipped with the engine]
  end
  Packs --> PK
  subgraph Viewers
    LV[Live viewer<br/>neuroglancer Python server<br/>incremental updates, events, screenshot]
    LK[Link renderer<br/>state JSON → S3 → short link]
  end
  CA --> MCP --> Core
  NB --> SDK --> Core
  UI --> AG --> Core
  Core --> LV
  Core --> LK
  LV -- user edits, selections, annotations --> ST
```

**Key choices and why:**

| Choice | Why |
|---|---|
| **Project packs, engine stays agnostic** | A couple dozen projects can each own their data model, presets and recipes without touching the engine; scientists can author them with agent help; a contract test kit makes integration routine. |
| **Neuroglancer's own Python server** as the live viewer (embed, not a custom web app) | Incremental state transactions, change callbacks for user edits, key bindings, status messages and screenshots, all Apache-2.0 and maintained by Google. No custom web app or Node relay to own. |
| **Server-side, versioned state** in the session store | Undo, reproducibility, multi-user hosting later, and region reviews that outlive a browser tab. |
| **Links as a first-class output** | Works everywhere (Code Ocean, email, papers). State JSON is stored on S3 and linked by pointer, so URLs stay short; v1's pointer expansion is reused. |
| **DuckDB** for tables | Reads Parquet/CSV locally or on S3 and runs SQL, which models write well; no `eval`; handles cell, spot and quality tables at our sizes. |
| **Typed ops + escape hatch** | Recipes and the agent emit `SetView`, `SetLayer`, `AddLayer`, `Annotate…`. A raw JSON Patch op covers the long tail. All of it is validated against Neuroglancer's `viewer_state`. |
| **One op contract, three adapters** | MCP, SDK and in-app agent call the same core functions with the same schemas, generated from Python type hints. |
| **Pydantic AI for the in-app agent** (phase 4) | Thin; any provider through a config string (needed for the eval); typed tools; MCP toolsets; streaming. |

---

## 5. Tool surface (MCP v1, ~20 semantic tools)

| Group | Tools | Notes |
|---|---|---|
| Viewer | `open_viewer`, `get_view`, `screenshot`, `share_link` | `get_view` returns a compact summary: layers, rounds shown, position, selection, active review |
| Projects | `list_projects`, `describe_project`, `list_datasets`, `describe_dataset` | From the pack: datasets (e.g. mice), rounds, genes per channel, masks, tables, derived assets |
| Recipes | `list_recipes`, `run_recipe` | Typed parameters from the recipe definition; frequently used recipes can be promoted to named tools |
| Show | `show_cell`, `show_cells`, `show_passport` | Thin aliases over the pack's standard recipes; `show_cells` takes ids **or a table reference + filter** |
| Display | `apply_preset`, `set_display`, `apply_ops` | `apply_ops` is the batch/escape hatch |
| Tables | `register_table`, `query` | `query` returns schema + ≤20 preview rows + a table reference |
| Review | `start_review`, `label_regions`, `review_summary`, `export_review`, `cells_in_regions` | Schema-driven |

**Response conventions:** every tool returns a compact summary plus references (`table:q7`, `state:v12`,
`file:…/review.parquet`, a short link). It returns `warnings` (e.g. fuzzy-matched names, no centroid for a cell) and
`ran_with` (preset, contrast level, scale used) so the agent can tell the user.

---

## 6. Evaluation

Run from phase 1, on the MCP surface first.

- **Harness:**
  - A Pydantic AI agent connects to the MCP server as a toolset, so any model can drive the *same* tools a coding agent
    uses.
  - Cases are YAML: fixtures (mouse, round, tables), turns and **deterministic state assertions**. Examples: "3 panels,
    each centred within 2 µm of that round's centroid"; "segment 74330 selected in every panel"; "Sst layer uses the 594 colour
    and preset contrast"; "export has 4 rows with voxel bounds".
  - An LLM judge is used only for prose.
- **Case set (seed ~40, grow from real use):**
  - navigation;
  - presets;
  - single cell and cell lists;
  - multi-round passport and annotations;
  - review labelling and export;
  - ambiguity (should ask);
  - robustness (unknown cell, missing round);
  - prompt injection in table cells.
- **Metrics:**
  - pass@1 and pass^3;
  - tool calls per task;
  - p50/p95 latency;
  - tokens per task (the "no blobs through tokens" check);
  - $ per task.
- **Models:** compare a fast/small tier against a strong tier, with reasoning effort as an axis. Phase 4 picks the
  in-app model from this table. Coding-agent users bring their own model; the eval tells us which models the tool
  descriptions work for.
- **Plumbing:** `pydantic-evals`, OpenTelemetry traces, a CI smoke subset on one cheap model, the full matrix on demand.
  - *Built (2026-11):* a small harness (`neuroglancer_workbench.evals`) on the Anthropic SDK and an in-process MCP
    client instead of Pydantic AI and pydantic-evals. The agent loop is ~50 lines, and owning it keeps traces,
    costs and thinking blocks exact. Pydantic AI stays the plan for the multi-provider in-app agent (phase 4).
  - CI replays each case's scripted ideal run instead of calling a model; real models run on demand.
  - *First matrix* (19 cases × 2 repeats, offline): haiku, sonnet, opus and fable each passed 95% of runs. Per task,
    haiku took 3 s p50 for $0.002 and fable 6 s for $0.16. The failures led to three fixes: run_recipe on a review
    recipe starts the review; point layers warn about missing ids; and the recipe catalog moved into the server
    instructions, saving the usual list_projects and describe_project calls.
  - *After the fixes* (haiku and sonnet, 19 × 3): sonnet passed 57/57 and haiku 56/57 (its one failure was a check
    bug). Tool calls per task fell from 2.9 to 1.4 for sonnet and from 2.5 to 1.7 for haiku. Haiku costs $0.0017 a
    task against sonnet's $0.028, so it is the default candidate for the in-app agent. Report with screenshots:
    [evals/2026-11-26-haiku-sonnet](evals/2026-11-26-haiku-sonnet/report.md).
- **Per-pack cases:** engine-level cases live in `evals/`; each pack adds its own `projects/<id>/evals/*.yaml`, so
  integrating a project includes proving agents can drive its recipes.

---

## 7. Plan

| Phase | Deliverable | Done when |
|---|---|---|
| **0 · Foundations** (spikes, ~days) | Check: multi-panel layouts with unlinked positions; local annotation properties; live viewer from a Code Ocean cloud workstation (port forwarding) vs links only; transform format (affine vs deformable) | Each spike gives a short note and a go/no-go |
| **1 · Engine + packs + MCP** | `core`: pack loader, recipe engine + building blocks, state, link renderer, live viewer, tables. **Pack system + contract test kit + `ngw project init/inspect/preview/test`.** `hcr_ctl` pack (presets seeded from pipeline JSONs; `round_view`, `cell`, `cells`). MCP tools for projects, recipes, show, display and tables; SDK; eval v0 | U1, U5 and U6 work from VS Code Copilot; `hcr_ctl` passes tiers 1–3; eval baseline recorded |
| **1b · Second pack** (generality check) | A small second pack for a different AIND project or modality, written by a scientist with the authoring workflow | Built with **no engine changes**, or the needed engine changes are generic building blocks |
| **2 · Multi-round** | Render `cell_passport` and `cell_annotations` (recipes already validated); per-round centroid lookup; ROI-quality colouring via `co-asset://`; optional overlay if warped images are published | U2 and U3 on a real mouse |
| **3 · Region review** | Review schemas, labelling key bindings, agent labelling, export (µm + voxel bounds), `cells_in_regions`, S3 persistence; optional guided sweep | A reviewer marks a volume and the export drives a downstream filter |
| **4 · Light in-app agent** | Chat panel beside the live viewer; Pydantic AI over the same tools; model picked by the eval | A non-coding user can do U1–U5 |
| **5 · Meshes** | Per-cell on-demand meshes; batch meshing capsule | U7 |
| **v1 retirement** | v1 repo frozen (final tag, README pointing to 2.0); port pointer expansion, annotation-schema knowledge and useful tests into the new repo | v1 archived after phase 4 |

**Phase 0 results so far** (checked in the browser on mouse 800792):
- **Multi-panel layouts with unlinked positions: go.**
  - A `row` of layer-group viewers, each with `position: {link: unlinked}`, renders. *(2026-11: with three or more
    panels, all but the last lose their position to the global one, so the engine writes `relative` links.)*
  - `cell_passport` shows the same cell centred in each round.
- **Coordinate encoding:** global `x, y, z` (µm) plus `c`, `t`. Use plain `zarr://` sources for OME-Zarr. Bare
  arrays need `inputDimensions` scales; `outputDimensions`-only transforms are wrong.
- **Transform format: no-go for layer transforms.**
  - Round-to-round registration is a displacement field kept in capsule results.
  - Cross-round views therefore use the warped masks and per-round centroids, with one panel per round.
- **Annotation layers: go.**
  - Local point layers from tables render at their µm positions.
  - Review layers keep their `enum` properties and their bound drawing tool (box).
  - States with only annotation layers declare just `x, y, z`. Neuroglancer drops global dimensions that no
    layer uses, which would invalidate the position.
- **Live viewer (Neuroglancer's Python server): go locally.**
  - Engine states go into `neuroglancer.ViewerState` and come back unchanged, including multi-panel layouts and
    annotation properties.
  - The passport renders in the served viewer; screenshots work through `async_screenshot`, with a timeout.
  - Browser edits reach Python through change callbacks.
- **Short links: go.**
  - Neuroglancer loads `#!s3://bucket/key.json` pointers (checked with the pipeline's `fused_ng.json`).
  - `aind-scratch-data` is public-read with CORS `*`, so `s3://aind-scratch-data/neuroglancer-workbench/` can
    hold states. The local `codeocean-reader` user can't write there; a role with write access is needed.
- **MCP server: go (stdio).**
  - Over a real stdio session, `describe_dataset` → `run_recipe` (cell passport, R1 + R3, live S3) →
    `screenshot` → `get_view` → `share_link` all worked.
  - Responses stay at about 4 KB (summaries, not states).
  - The SDK is `mcp` 2.x (`MCPServer`, formerly FastMCP). Synchronous tools run in worker threads, so slow
    renders don't block the event loop.
- **Still open:** the live viewer from a Code Ocean cloud workstation (`--bind 0.0.0.0` plus port forwarding).
- **Region review (phase 3 core): go.** Checked in the browser on 800792 R2:
  - Ctrl+click boxes and Alt+number labels on the hovered box.
  - Autosave and resume.
  - Agent `mark_region` and `label_regions` show up in the open page.
  - Exports with level-0 and level-2 voxel slices; `cells_in_regions` found cell 59012 in a box around its R2
    centroid, searching 115,632 cells in 1.6 s.
  - Lessons:
    - Neuroglancer gives new annotations property value 0, so enums reserve 0 for "unset".
    - `ViewerState.to_json()` returns the live dict, so edits must copy it, or nothing is pushed.
    - VS Code's built-in browser holds back the last server-sent event, so pushes are followed by a tiny config
      update.
    - Digit keys toggle layers, so review hotkeys use Alt.

**Packaging:**
- **New repo** in the AllenNeuralDynamics org (MIT), started from `aind-library-template` like v1. The 2.0 design
  shares almost no code, dependencies (no Panel or OpenAI-only stack) or purpose framing ("chat") with v1, so a clean
  history and name fit better than a long-lived branch.
- Package layout: `core/`, `mcp/`, `sdk/`, `app/`, `testkit/` (the pytest plugin) and `evals/`. Packs live in a
  top-level `projects/`, later also as external packages via entry points.
- `uv` with a lockfile.
- A project `.mcp.json` / VS Code MCP config so opening the repo registers the server.

---

## 8. How this differs from neighbouring work

| | neuroglancer-chat 2.0 | Tourguide | neuroglancer-mcp |
|---|---|---|---|
| Focus | AIND HCR: rounds, genes, cells, reviews | General microscopy workspace (organelles), agent compute | General Neuroglancer control (connectomics) |
| Live viewer | Neuroglancer Python server, embedded | Custom web app + Node bridge | Neuroglancer Python server, embedded |
| Source of truth | Server-side versioned session | Browser tab | MCP process |
| Domain knowledge | Per-project packs (data model, presets, recipes, reviews) with contract tests | Dataset descriptors | Public dataset metadata |
| Signature features | Multi-round passport, region-review export, view recipes | Measure/mesh recipes, screenshot loop | Segment search, figure styling |
| In-app agent | Light, phase 4 | Removed (deprecated chat mode) | None |
| Licence | MIT | GPL-3.0 | BSD-3 |

Ideas consistent with general good practice are shared: semantic tools, references not blobs, screenshots for
verification. No code is copied.

---

## 9. Decisions and open questions

**Settled (2026-11-25):**
- **Masks:** level 0 (`segmentation_mask.zarr`) and level 2 (`segmentation_mask_orig_res.zarr`) are saved as two
  separate stores, each on the fused grid at that level. Voxel sizes vary by mouse and round, so the pack reads them
  from the fused channel.
- **Identity:** cell ids are R1 labels propagated to every round by R2R, and per-round centroids are in each round's
  cell-by-gene table.
- **Transforms:** R2R is affine + deformable (a displacement field), so overlays need warped images, not layer
  transforms.
- MCP first; a light in-app agent later.
- Project packs are core architecture.

**Still open (none block phase 1):**
1. **Warped images for an overlay view:** worth publishing from the R2R capsule? Phase 2 at the earliest.
2. **Reading `co-asset://` tables** (ROI-label quality and features) needs Code Ocean credentials. Fine for local
   and MCP use; a hosted app needs a service token.
3. **Review storage:** S3 prefix per mouse vs a derived data asset; per-reviewer layers vs shared. Needed by phase 3.
4. **Where people run it:** local VS Code, Code Ocean cloud workstations or both? Phase 0 spike; links work everywhere
   regardless.
5. **Private data:** everything assumed here is on public `aind-open-data`. Private buckets need a credentialed data
   proxy or signed URLs for the browser.
6. **Second pack:** which project, and which scientist, for the phase 1b generality check.

---

## Appendix A — v1 review (condensed)

~6.5k LOC, with two 2k-line monoliths (`backend/main.py`, `panel/panel_app.py`). Main causes of slowness and clunkiness:

1. The default streaming path omits the data context and blocks the event loop with a synchronous OpenAI stream.
2. Up to 15 sequential LLM round-trips over 25 overlapping tools (two are stubs), with hand-written JSON schemas
   duplicating the Pydantic models.
3. A ~4k-token 2024-style prompt plus per-iteration reminder messages.
4. Global singleton state; viewer sync by full-URL round-trip with a 5 s debounce, reloading the viewer.
5. Lossy history: Panel objects stringified, tool calls dropped, plus a separate rolling memory string.
6. `eval()` of model-written Polars with `__builtins__={}`, which is not a sandbox.
7. No behavioural agent tests.

**Worth keeping:**
- `NeuroglancerState` schema knowledge (annotation layer shape, dimension order, 4-D positions);
- JSON-pointer expansion;
- "data to the UI, handle to the model";
- the test prompts in `docs/development-notes.md`.

## Appendix B — neighbouring projects

**Tourguide** (`davidackerman/tourguide`) went from a narration sidecar (Dec 2025) to an in-browser chat agent
(Apr–May 2026, ~40 prompt-patch commits) to "the agent owns reasoning and compute, the app owns visual state" over MCP
(Jun 2026; chat mode deprecated). Its main speed lessons:

- move data by file path instead of through tokens;
- cap preview rows;
- apply links in one step;
- prefer canned recipes;
- verify with screenshots.

**neuroglancer-mcp** (`janelia-cellmap/neuroglancer-mcp`) embeds Neuroglancer's Python viewer in the MCP process. It's
the closest architectural match to 2.0's live viewer and is permissively licensed.

## Appendix C — licensing notes

| Component | Licence | Use in MIT 2.0 |
|---|---|---|
| `neuroglancer` (Python) | Apache-2.0 | ✅ dependency (live viewer, state schema, on-demand meshes) |
| `cloud-volume` | BSD-3 | ✅ dependency if needed |
| `zmesh`, `fastremap` | LGPL-3.0 | ✅ as imported dependencies (not vendored or modified) |
| `neuroglancer-mcp` | BSD-3 | ✅ may reuse code with attribution |
| Tourguide (incl. `meshify`) | GPL-3.0 | ❌ don't copy; ideas only, or ask for a permissive licence on a module |
| `mesh-n-bone`, `igneous` | GPL-3.0 | ❌ don't vendor; OK as separate tools run outside the package (e.g. a capsule) |
