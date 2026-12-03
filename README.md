# neuroglancer-workbench

![Version](https://img.shields.io/badge/version-0.0.0-black)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
![Interrogate](https://img.shields.io/badge/interrogate-100.0%25-brightgreen)
![Coverage](https://img.shields.io/badge/coverage-100%25-brightgreen)
[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
![Python](https://img.shields.io/badge/python->=3.11,<=3.13-blue?logo=python)
![support](https://img.shields.io/badge/support-supported-brightgreen) 


AIND-aware Neuroglancer toolkit. Each project describes its data once, in a tested **project pack**. The pack's
**view recipes** then turn a one-line request ("cell 74330 in R3", "this cell across all rounds") into a correct,
consistently styled Neuroglancer view. Coding agents (over MCP), notebooks and, later, a light in-app agent all drive
the same recipes.

> **Status:** phase 1, under construction. The pack format, the recipe engine (recipes → Neuroglancer links,
> checked in the browser on real HCR data), tier-1 and tier-2 contract tests, short links, the live viewer, region
> review, the MCP server, the `ngw` CLI and the agent eval harness work. Design:
> [docs/proposal.md](docs/proposal.md). Tracking: #3. Next: QC review with LLM triage,
> [docs/qc-review.md](docs/qc-review.md) (#34). Successor to
> [neuroglancer-chat](https://github.com/AllenNeuralDynamics/neuroglancer-chat).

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

`ngw mcp` serves the workbench to coding agents over MCP (stdio). VS Code (Copilot) and Claude Code both register
it from [`.mcp.json`](.mcp.json) at the repository root, which runs
`uv run --extra mcp --extra live --extra s3 python -m neuroglancer_workbench.cli mcp` (the same as `ngw mcp`; going through `python -m` keeps Windows from locking `ngw.exe`, which would block `uv sync` while the server runs).
The server runs from the repository root: `uv` finds the project there, and packs are read from `./projects`
(or `NGW_PACKS_DIR`).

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

## Installation

If you choose to clone the repository, you can install the package by running the following command from the root directory of the repository:

```bash
uv sync
```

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
