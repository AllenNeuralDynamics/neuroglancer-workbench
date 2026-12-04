# neuroglancer-workbench

*Neural Dynamics data to shareable 3D views the easy(ish) way.*

![Version](https://img.shields.io/badge/version-0.0.0-black)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
![Interrogate](https://img.shields.io/badge/interrogate-100.0%25-brightgreen)
![Coverage](https://img.shields.io/badge/coverage-100%25-brightgreen)
[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
![Python](https://img.shields.io/badge/python->=3.11,<3.14-blue?logo=python)
![support](https://img.shields.io/badge/support-supported-brightgreen) 

![Pick an HCR dataset in the atlas, open it, and ask the assistant to show its cells by ROI quality](docs/media/hero.gif)

AIND-aware Neuroglancer toolkit. Each project describes its data once, in a tested **project pack**. The pack's
**view recipes** then turn a one-line request ("cell 74330 in R3", "this cell across all rounds") into a correct,
consistently styled Neuroglancer view. Coding agents (over MCP), notebooks and the app's own chat assistant all drive
the same recipes.

> **Status:** phase 1, under construction. The pack format, the recipe engine (recipes → Neuroglancer links,
> checked in the browser on real HCR data), tier-1 and tier-2 contract tests, short links, the live viewer, region
> review, the MCP server, the `ngw` CLI and the agent eval harness work. Tracking: #3. Successor to
> [neuroglancer-chat](https://github.com/AllenNeuralDynamics/neuroglancer-chat).

## Install

Both routes need [uv](https://docs.astral.sh/uv/). On Windows, run `git config --global core.longpaths true` once
(deep test fixture paths).

> **Best with Neural Dynamics org access.** The workbench is public; the project packs
> ([neuroglancer-workbench-packs](https://github.com/AllenNeuralDynamics/neuroglancer-workbench-packs)) are private
> to the AllenNeuralDynamics GitHub org. Without them you still get views, links, sharing, DocDB search and the
> app, but not the project recipes ("Pvalb cells in round 1") that make the workbench most useful.

### 1. MCP server only (no clone)

For using the workbench from a coding agent (VS Code Copilot, Claude Code, any MCP client).

- **You get:** the agent tools. Open, edit and share Neuroglancer views, search DocDB, region reviews, and (with the
  packs) project recipes.
- **Missing:** the app and its chat, atlas search (needs a locally built atlas), and the dev tools (tests, evals).
- **Project recipes** (org access): `git clone https://github.com/AllenNeuralDynamics/neuroglancer-workbench-packs`
  and set `NGW_PACKS_DIR` to its `projects/` folder. Without them, no projects are listed.

**VS Code:** *MCP: Open User Configuration*, then add:

```json
{
  "servers": {
    "neuroglancer-workbench": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "neuroglancer-workbench[mcp,live,s3] @ git+https://github.com/AllenNeuralDynamics/neuroglancer-workbench@main", "ngw", "mcp"],
      "env": { "NGW_PACKS_DIR": "C:/path/to/neuroglancer-workbench-packs/projects" }
    }
  }
}
```

**Claude Code:**

```bash
claude mcp add neuroglancer-workbench --scope user -e NGW_PACKS_DIR=/path/to/neuroglancer-workbench-packs/projects \
  -- uvx --from "neuroglancer-workbench[mcp,live,s3] @ git+https://github.com/AllenNeuralDynamics/neuroglancer-workbench@main" ngw mcp
```

The first start takes about 30 s. Replace `@main` with a [tag](https://github.com/AllenNeuralDynamics/neuroglancer-workbench/tags)
to pin a version.

### 2. Full clone

For everything: the app, the atlas, pack authoring and development.

```bash
git clone https://github.com/AllenNeuralDynamics/neuroglancer-workbench
git clone https://github.com/AllenNeuralDynamics/neuroglancer-workbench-packs   # org access; beside it, found automatically
cd neuroglancer-workbench
uv sync --all-extras
uv run ngw app --open
```

- **You get:** everything in route 1, plus
  - the [app](#workbench-app) (viewer, atlas and projects tabs, and the chat);
  - the [link atlas](#link-atlas);
  - recipes from notebooks and the CLI;
  - [contract tests](#contract-tests) and [agent evals](#agent-evals).
- **MCP:** VS Code and Claude Code pick up the server from [`.mcp.json`](.mcp.json) automatically.

## Tour

![Overview: a/ND data and project packs go into the workbench (atlas, assistant, recipes); scientists ask in plain language and coding agents use the same tools through the MCP server; the workbench builds a live 3D view you can share](docs/media/overview.png)

```bash
uv run ngw app --open    # Viewer, Atlas and Projects tabs, with the chat (add an Anthropic key in its settings)
```

**Chat that drives the viewer.** Ask in plain language; the assistant calls the workbench's tools (recipes, view
edits, annotations, dataset search) and every call shows in the chat with its arguments and timing. Here it shows
the Pvalb and Sst cells of P3 mouse 839909 with a pack recipe, then zooms to 300 µm and drops a labelled point.

![The assistant runs a P3 recipe, then zooms and adds an annotation](docs/media/chat.gif)

**Segmentation from a recipe.** Cell masks by type over the structural channel, one layer per type, with counts.

![P3 mouse 839909, R1: Pvalb and Sst cells as masks](docs/media/segmentation.png)

**Atlas of AIND datasets.** About 5,800 AIND assets with Neuroglancer views, from DocDB and S3, mapped by
metadata, scale and appearance. Click a point for its thumbnail, metadata and every view; *Open in viewer* loads it in
the live viewer. The *scale* layout places each dataset by voxel size and imaged volume, from synapses to whole
brains. See [docs/atlas.md](docs/atlas.md).

| Map, coloured by project | Scale: voxel size × imaged volume |
|---|---|
| ![Atlas map with a selected HCR dataset](docs/media/atlas.png) | ![Scale layout with an exaSPIM hover card](docs/media/atlas_scale.png) |

**Bring your own link, and share the result.** Paste a Neuroglancer URL, an `s3://` state file or state JSON
(Ctrl+V anywhere works), then copy a link to the current view, edits included, or download it as `.ng.json`.

![Paste a shared view, open it, copy the link](docs/media/link.gif)

**Meshes in 3D.** A shared view of HCR mouse 788406: the inhibitory types' coregistered cells as precomputed meshes
next to the 405 channel.

![Inhibitory cell types as 3D meshes, rotating](docs/media/meshes.gif)

**Projects and their recipes.** A card per project pack: what its recipes use, example calls and prompts (click
one to ask the assistant), and the recipe author. *View full recipe and context* shows every source file and
exactly what the assistant is told about the project.

| Recipe cards | Everything the assistant sees |
|---|---|
| ![Project cards](docs/media/projects.png) | ![Sources of the P3 pack](docs/media/projects_sources.png) |

The media are recorded by [scripts/readme_media.py](scripts/readme_media.py) from a running app (the chat clips
call the model; about $0.06 in total).

## Project packs

A pack is everything project-specific, and nothing else. Packs and kits live in their own repo,
[neuroglancer-workbench-packs](https://github.com/AllenNeuralDynamics/neuroglancer-workbench-packs); clone it next to this one and `ngw` finds its `projects/` folder
(or set `NGW_PACKS_DIR`, or pass `--dir`/`--packs`).

```
projects/<id>/
  project.yaml   # data model: discovery, asset templates, coordinates, entities, tables, transforms; kits to include
  examples.yaml  # example parameters for recipes that come from kits
  CONTEXT.md     # checked dataset facts and gotchas, for people and agents
  presets/       # display presets, extending engine presets (base.image, base.segmentation, ...)
  recipes/       # declarative view recipes with typed parameters
  reviews/       # region-review annotation schemas
  fixtures/      # small metadata copies for offline tests
  evals/         # agent eval cases for this project
```

The first pack, [`projects/hcr_ctl`](https://github.com/AllenNeuralDynamics/neuroglancer-workbench-packs/tree/main/projects/hcr_ctl), covers multi-round HCR for Cell Types & Learning. Its
HCR data model, presets and recipes come from the `aind.hcr` kit
([`kits/aind_hcr`](https://github.com/AllenNeuralDynamics/neuroglancer-workbench-packs/tree/main/kits/aind_hcr)), which other HCR
projects include too. [`projects/p3`](https://github.com/AllenNeuralDynamics/neuroglancer-workbench-packs/tree/main/projects/p3) (OpenScope P3, mouse 839909) includes the same kit and adds
cell types, gene counts and ophys matches from the project's public HCR release (`cell_types`, `type_query`).
To onboard another project, start with [docs/onboarding.md](docs/onboarding.md) (AIND metadata, what a pack holds,
caching), then [docs/authoring-packs.md](docs/authoring-packs.md) for the file format.

```bash
uv run ngw project inspect --project-name OpenScope --subject 839909   # DocDB inventory: subjects, genotypes, assets
uv run ngw project init my_project --name "My project"   # skeleton that already validates
uv run ngw project validate                              # contract tier 1 for every pack
uv run ngw project list                                  # packs, recipes and their status

# Render a recipe to a Neuroglancer link (reads public S3, cached locally)
uv run ngw recipe render hcr_ctl cell_passport -p mouse=800792 -p cell_id=59012 -p rounds=R1,R2
uv run ngw recipe render hcr_ctl round_view -p mouse=800792 -p round=R2 --offline --json   # from fixtures
```

## Links and the live viewer

- **Short links:** `ngw recipe render … --share` saves the state as JSON in a public-read bucket and returns
  `<viewer>#!s3://bucket/key.json`, which any Neuroglancer viewer loads.
  - The store is set with `NGW_LINK_STORE`, e.g. `s3://aind-scratch-data/neuroglancer-workbench/`. It needs the
    `s3` extra and write credentials (e.g. a Code Ocean capsule role).
  - Keys are the hash of the state, so the same view always gets the same link.
  - Without a store, or if saving fails, the link carries the state inline and the command says why.
- **Live viewer:** `ngw view` serves Neuroglancer's own Python viewer from your machine (`live` extra).
  - Python and the browser share one state, so browser edits (moving, selecting, drawing review boxes) are visible
    to code and agents.
  - It also takes screenshots of what's on screen and supports undo.
  - On a remote machine, use `--bind 0.0.0.0 --port <p>` and forward the port.
- **Expanding links:** `ngw link expand <link>` prints a compact summary of any link's state (layers, position,
  panels); `--json` prints the full state.
- **Headless screenshots:** `ngw shot` renders a recipe or `--link` in headless Chrome (or `--browser msedge`) and
  writes a PNG. It waits at most `--timeout` seconds for the data, then captures anyway and exits 4, so a slow or
  hung view never blocks a script or agent. It needs `pip install playwright` (the dev group has it) and an
  installed Chrome or Edge; no browser download.

```bash
uv sync --extra live --extra s3
uv run ngw view hcr_ctl cell_passport -p mouse=800792 -p cell_id=59012 -p rounds=R1,R2 --open
uv run ngw view --link "https://neuroglancer-demo.appspot.com/#!s3://aind-open-data/<asset>/fused_ng.json"
uv run ngw shot hcr_ctl cell_query -p mouse=800792 -p round=R5 -p "where=Sst >= 5" -p color_by=Vip --out sst.png --timeout 60
NGW_LINK_STORE=s3://aind-scratch-data/neuroglancer-workbench/ uv run ngw recipe render hcr_ctl cell -p mouse=800792 -p cell_id=4 -p round=R2 --share
```

From Python, `LiveViewer().show(view.state)`, `.summary()`, `.screenshot(size=(1200, 600))`, `.undo()` and
`.on_change(callback)` are the same operations the MCP server exposes.

## MCP server (coding agents)

`ngw mcp` serves the workbench to coding agents over MCP (stdio).

Install: [route 1](#1-mcp-server-only-no-clone) (no clone) or [route 2](#2-full-clone) (from a clone, via
[`.mcp.json`](.mcp.json), which runs `uv run --extra mcp --extra live --extra s3 python -m neuroglancer_workbench.cli mcp`;
`python -m` keeps Windows from locking `ngw.exe` while the server runs). Packs are read from `NGW_PACKS_DIR`,
`./projects`, or a `neuroglancer-workbench-packs` checkout beside this one.

### Tools

| Tool | What it does |
|---|---|
| `list_projects`, `describe_project` | Packs, their dataset key, entities, tables and recipes with parameters |
| `describe_dataset` | What one dataset holds, e.g. the rounds of a mouse and the gene in each channel per round |
| `run_recipe` | Builds a view and opens it in the live viewer; returns a compact summary, warnings and `viewer_url` |
| `open_link` | Loads an existing Neuroglancer link (inline or `#!s3://…`) as the current view |
| `get_view` | Summarizes the current view, including what the user changed in the browser |
| `screenshot` | Returns the live view as an image (the viewer must be open in a browser) |
| `share_link` | A link to the current view: short with `NGW_LINK_STORE`, otherwise inline |
| `open_viewer`, `undo` | Start the live viewer; go back one view |
| `start_review` | Opens a view with a review layer (e.g. one round); resumes regions saved earlier for the same review |
| `mark_region`, `label_regions` | "Mark this view as bad alignment"; "label the last five boxes weak Vip" |
| `review_summary`, `export_review` | Counts by label; CSV with µm bounds and voxel slices per grid |
| `cells_in_regions` | Cells whose centroids fall in the (filtered) regions, with a CSV of every match |

- **Small responses:** tools return summaries and links, never whole states.
- **Catalog up front:** the server's instructions list each pack's recipes and parameters, so agents can usually call
  `run_recipe` straight away.
- **Errors:** expected failures come back as readable tool errors, e.g. an unknown project lists the known ones.
- **Pack location:** `--packs` or `NGW_PACKS_DIR` (default `./projects`).
- **Shared core:** the tools are thin wrappers over `neuroglancer_workbench.workbench.Workbench`, which notebooks
  can also use directly.

## Region review

Region review lets you sweep a volume and record judgements as data. For example: "alignment is bad here", or
"Vip expression looks weak in this box".

- **Starting:** ask an agent to start a review, or call `Workbench().start_review("hcr_ctl", {"mouse": "800792",
  "round": "R2"})`. Running a recipe with a review layer does the same. The view opens with a review layer
  selected.
- **Drawing:** in the viewer, Ctrl+click twice to draw a box.
- **Labelling:** hover over a box and press **Alt+1…9** to set the schema's main field (Alt+0 clears it). For
  `hcr_ctl`, Alt+1/2/3 mean good/marginal/bad alignment.
  - Other fields can be set by the agent (`label_regions`).
  - Text fields can also be typed in the annotation's description as `gene: Vip`; other text goes to `note`.
- **Progress:** the status line shows how many regions are labelled.
- **Saving:** every change is saved to `~/.neuroglancer-workbench/reviews/<project>/<review>.review.json`
  (`NGW_REVIEW_DIR` to change it).
  - A review is identified by what is reviewed (e.g. mouse and round), the schema and the reviewer. Starting it
    again resumes it, even with other channels shown.
  - Labels are saved by name, so later schema changes don't shift them.
  - Showing another view, opening a link or undoing ends the review; `start_review` resumes it.
- **Export:** `export_review` writes one row per region. Each row has the labels, µm bounds, and zarr `start`/`stop`
  slices on each grid the schema lists (for `hcr_ctl`, fused level 0 and level 2), plus a JSON file with the
  review's parameters and a link to the view.
- **Cells in regions:** `cells_in_regions({"alignment": "bad"})` lists the cells whose centroids fall inside, e.g.
  to drop them before cell typing.

## Contract tests

Installing this package registers a pytest plugin that turns every `project.yaml` under a collected path into
contract tests, so `pytest projects/` in the packs repo tests every pack. This repo's own tests use a frozen
copy of the packs in `tests/packs/`.

| Tier | Status | Checks |
|---|---|---|
| 1 · schema | ✅ | Files validate; templates, presets, assets, tables, entities, blocks and parameters cross-reference correctly |
| 2 · render | ✅ | Every recipe example renders offline from `fixtures/data` and matches its golden snapshot (`--ngw-update-golden` refreshes) |
| 3 · data contract | planned | Assets exist and match fixtures; tables have declared columns (`-m network`) |
| 4 · agent evals | ✅ scripted / on demand | Every pack's `evals/` scripts pass in `pytest`; real models run with `ngw eval run` |

## Agent evals

`ngw eval run` drives models through the same MCP tools a coding agent uses (in-process, with a headless viewer),
then checks the resulting view, review and answer. Cases live in each pack's `evals/` folder (format:
[docs/authoring-packs.md](docs/authoring-packs.md#evalsyaml)).

```bash
uv sync --extra evals
uv run ngw eval run --offline                                   # scripted ideal runs (what CI checks)
uv run ngw eval run --offline --models haiku,sonnet,opus,fable --repeat 3 \
    --env-file ../.env --key-env ANTHROPIC_API_KEY_NGWB_DEV     # the model matrix
uv run ngw eval run --offline --models haiku --only review      # regex on case id or tag
uv run ngw eval report evals/results/<run>/results.jsonl
uv run ngw eval shots evals/results/<run>/results.jsonl --prefer haiku   # open the printed viewer URL in a browser
```

- **Output:** `evals/results/<time>/results.jsonl` (one record per run, with each turn's prompt and answer, tool
  calls, tokens, timings, failures and the final view state) and `report.md`.
- **Report:** per model pass@1, pass^k (every repeat passed), tool calls, p50/p95 seconds (split into model and tool
  time), tokens and USD per task; then a case × model matrix, the failures, and a section per case with its
  description, prompt, checks and each model's tool calls and answer.
- **Screenshots:** `ngw eval shots` replays one passing run's final view per case in a live viewer and captures it
  for the report. Keep the browser tab visible; a rerun captures only missing cases (`--redo` for all).
- **Example:** [docs/evals/2026-11-26-haiku-sonnet/report.md](docs/evals/2026-11-26-haiku-sonnet/report.md).
- **Stopping early:** a rejected key or an empty account stops the matrix (exit 3) instead of failing every case.
- **Offline vs online:** `--offline` reads the pack fixtures (fast, deterministic; renders note fallback contrast).
  Without it, tools read public S3 through the shared cache.

## Link atlas

`ngw atlas` indexes every SmartSPIM, HCR and exaSPIM dataset, MRI scan and CCF template that has (or can be given) a
Neuroglancer view and draws them as a map, placed by
metadata, scale, content and image features. Clicking a point opens its view. Design and features:
[docs/atlas.md](docs/atlas.md).

```bash
uv sync --extra atlas                        # UMAP (without it, layouts use PCA)
uv run ngw atlas build                       # DocDB + S3 -> <cache>/ngw-atlas/; reruns only fetch new assets
uv run ngw atlas build --limit 20 --no-thumbs --out ../.cache/ngw-atlas-try   # quick try
uv run ngw atlas serve --open                # http://127.0.0.1:8770/
```

## Workbench app

Full guide: [docs/app.md](docs/app.md) (tools, speed, panel, tests).

`ngw app` serves one local page: a **Viewer** tab (the live Neuroglancer viewer), an **Atlas** tab, and an
**assistant** chat beside them. Picking a dataset in the atlas and pressing *Open in viewer* loads its view in the
live viewer; the header shows what is open, with a link to open it in a new tab.

```bash
uv sync --extra app                          # live viewer, MCP and the Anthropic client
uv run ngw app --open                        # http://127.0.0.1:8771/
uv run ngw app --env-file ../.env --key-env ANTHROPIC_API_KEY_NGWB_DEV   # key from a .env file
uv run ngw mcp --app                         # MCP server plus the app, sharing one viewer with the agent
uv run ngw app --export _site                # static site (Atlas, Projects, public viewer) for GitHub Pages
```

A static build (no chat; links open in the public viewer) is published to GitHub Pages on pushes to `dev` and `main`;
see [Static site](docs/app.md#static-site-github-pages). Where each part can run, and the plan for a shared org
server: [docs/deployment.md](docs/deployment.md).

**The assistant** is Claude (haiku by default) driving the same MCP tools coding agents use, in-process:
- **Datasets:** `find_datasets` / `similar_datasets` / `open_dataset` over the link atlas; `find_assets` over DocDB
  (any modality, with counts by modality).
- **The view:** `set_view` (go to a point in µm, zoom, layout), `set_layer` (contrast/LUT, colour, opacity,
  visibility, shader), `add_annotations` (points, boxes, lines, ellipsoids), `select_segments`, `add_layer`,
  `remove_layer`, and `edit_state` for anything else in the state. Plus the pack recipes and reviews.
- **Fast:** replies stream; the system prompt and tools are prompt-cached (90–98% of prompt tokens are cache
  reads), and the conversation's tail is a moving cache breakpoint. The MCP client and API connection are warmed at
  start, so a warm turn shows its first tool call in about 0.5 s. Each message carries a short `<app_context>`
  (layers, position, open dataset, atlas selection), which saves a `get_view` call.
- **Panel:** ⚙ holds the API key (memory only, or remembered in the browser), the model (haiku, sonnet, opus) and a
  session budget. 📊 shows cost against the budget, model and tool calls, prompt and output tokens, cache hit rate,
  latency, and a per-turn table. Each reply's footer shows its model, tools, time, tokens and cost.
- **Keys:** Enter sends, Shift+Enter adds a line, ↑ recalls the last message, Esc stops, Ctrl+/ toggles the chat.
  Dataset names and Neuroglancer links in replies open in the viewer.

With `ngw mcp --app`, views the agent builds (`run_recipe`, `open_link`) appear in the app's Viewer tab, and
datasets picked in the atlas are what `get_view` and `screenshot` see. The app's address is printed to stderr.

## Development
Please test your changes using linting and testing:
```bash
uv run interrogate --verbose # Checks docstring coverage
uv run ruff check # Runs format checks
uv run pytest # Check tests and test coverage 
```

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## Template

Generated from [python-templates](https://github.com/AllenNeuralDynamics/python-templates) (`library-template` @ `4346961`).
The template version is also recorded in `.copier-answers.yml`. To pull in template changes, run `uvx copier update`.
