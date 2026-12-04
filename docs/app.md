# Workbench app

`ngw app` serves one local page with four parts:
- a **Viewer** tab (the live Neuroglancer viewer);
- an **Atlas** tab (the link atlas, see [atlas.md](atlas.md));
- a **Projects** tab: a card per project pack with recipes built for its data;
- an **assistant** chat panel beside them.

The page, the assistant and Python share one live viewer.

```bash
uv sync --extra app                          # live viewer, MCP and the Anthropic client
uv run ngw app --open                        # http://127.0.0.1:8771/
uv run ngw app --env-file ../.env --key-env ANTHROPIC_API_KEY_NGWB_DEV   # API key from a .env file
uv run ngw mcp --app                         # MCP server plus the app, sharing one viewer with a coding agent
```

The API key comes from `--key-env` (default `ANTHROPIC_API_KEY`) in the environment or `--env-file`, or from the
settings panel. With `ngw mcp --app`, views a coding agent builds appear in the Viewer tab, and datasets picked in
the atlas are what `get_view` and `screenshot` see; the app's address is printed to stderr.

## Architecture

```mermaid
flowchart LR
  P[app.html: tabs + chat panel] -- POST /api/chat/send --> S[AppServer]
  S -- SSE events --> P
  S --> C[ChatAgent: own event loop]
  C -- streamed messages --> A[Anthropic API]
  C -- in-process MCP client --> M[MCP server: build_server]
  M --> W[Workbench]
  W --> V[Live Neuroglancer viewer]
  P -- iframe --> V
```

- **`app/server.py`** (`AppServer`) serves the shell, the atlas page and a JSON API:

  | Route | Does |
  |---|---|
  | `GET /api/status` | Viewer URL, atlas availability, what is open, a view summary |
  | `POST /api/open` | Open a Neuroglancer link in the live viewer (also a bare `s3://`/`gs://` state file, or the state JSON) |
  | `GET /api/export` | A link to the current view, with the user's edits (short when `NGW_LINK_STORE` is set), its length and the state JSON |
  | `GET /api/projects` | A card per project pack (`packs/cards.py`) |
  | `GET /api/projects/<id>/sources` | The pack's files (project, docs, recipes, presets, kit) and its `describe_project` output |
  | `POST /api/dataset` | Open an atlas dataset by name |
  | `GET /api/chat` | Transcript, per-turn stats, totals, settings |
  | `POST /api/chat/send` | Run a turn; events stream back as server-sent events |
  | `POST /api/chat/stop`, `/reset`, `/settings` | Stop the reply, start a new conversation, change key/model/budget |
  | `GET /login`, `POST /api/login`, `/api/logout` | With `--login` only: the name form, logging in (sets the `ngw_user` cookie) and out |

  With `--login`, every route except the atlas files and project cards needs the cookie (pages redirect to
  `/login`, the API answers 401), and each name gets its own `Session` (workbench, live viewer, chat).

- **`app/chat.py`** (`ChatAgent`) holds the conversation and runs turns on its own asyncio loop. A long-lived task
  owns the in-process MCP client, because its task group must be entered and exited in one task. Turns send
  requests through it.
- **The tools are the MCP server's** (`server.build_server`), the same ones coding agents use, minus
  `open_viewer` (the page already shows the viewer). They call the `Workbench`; view edits live in
  `viewtools.py` and dataset lookups in `atlas/query.py`.

## What the assistant can do

**Datasets and AIND assets**

| Tool | Does |
|---|---|
| `find_datasets` | Search the atlas: every word must match the name, mouse, project, genotype, genes or injections. Filters: `family` (hcr, smartspim, exaspim, mri, template), `labelled` (cells labelled by the genotype), `latest_only`. `sort_by` cells, spots, acquired or name. Each result lists its view kinds, location, cells, spots and spots per gene |
| `similar_datasets` | Nearest datasets on the atlas map (`layout` all, metadata, appearance, scale) |
| `open_dataset` | Open a dataset's best view, or a given kind (fused, atlas, tiles, spots), in the viewer |
| `find_assets` | Any AIND asset in DocDB, any modality, raw or derived. Filters: mouse, project, name, modality, data level. Returns counts by modality and level plus the newest assets |
| `list_projects`, `describe_project`, `describe_dataset`, `run_recipe`, `start_review`, … | The pack recipes and region reviews, as before |

**The view** (coordinates in µm; `layer` may be part of a name, e.g. `488`)

| Tool | Does |
|---|---|
| `set_view` | Go to `[x, y, z]`, set the field of view (zoom) and the layout (xy, xz, yz, 3d, 4panel, xy-3d, …) |
| `set_layer` | Contrast (the LUT display range), colour, opacity, visibility, shader, blend. A grayscale image gains a colour/LUT shader when needed; segmentation opacity sets the selected-segment alpha; annotation colour sets the layer colour |
| `describe_layer` | One layer's full JSON (shader, controls, source), before editing a shader |
| `add_annotations` | Points, boxes, lines and ellipsoids, with a colour and description, on a new or existing local annotation layer |
| `select_segments` | Replace, add or remove selected segments (cells) |
| `add_layer`, `remove_layer` | Add an OME-Zarr, precomputed, N5 or NIfTI source from S3 or HTTPS, or remove a layer |
| `edit_state` | Raw set/delete/append edits by path (layer names allowed, e.g. `layers/CH_488/opacity`), for anything else Neuroglancer's state can express. All ops apply or none do |
| `get_view`, `screenshot`, `share_link`, `undo` | See, capture, share and step back |

**Behaviour**
- **Context:** each user message ends with a short `<app_context>`: visible and hidden layers, position, field of
  view, layout, the open dataset and the atlas selection. The agent rarely needs `get_view`.
- **Answers:** it acts, then answers in one to three sentences of markdown. It never sends the viewer URL, since
  the user already sees the viewer.
- **Errors:** expected errors (an unknown layer, a bad colour) come back as readable tool errors. Unexpected ones
  include their type and message, so the agent can retry with other arguments.
- **Views without a camera:** opening a saved view with no camera position centres it on its first readable
  image volume, so "the centre" exists.

## Speed

| Measure | How |
|---|---|
| Streaming | Text deltas and tool events reach the page as they happen (SSE), and the page paints them once per frame |
| Prompt caching | The system prompt and tool definitions are cached, and the conversation's tail is a moving cache breakpoint. In practice 90–98% of prompt tokens are cache reads |
| Warm start | At app start the MCP client connects, and the `anthropic` client is imported in a worker thread (it takes seconds, so not on the event loop). The API connection is opened with a free `models.list` call |
| Small tool results | Summaries, not states. `open_dataset` drops its long link before replying to the agent. Results are capped at 8,000 characters in the conversation |
| Context per message | `<app_context>` saves a `get_view` round trip on most turns |
| Fast DocDB | Subject lookups use the indexed `subject.subject_id` (~0.3–0.8 s), falling back to `data_description.subject_id` only when nothing is found (that field, or an `$or` of both, takes 7–12 s) |
| Bounded history | Past 300,000 characters, the oldest whole turns are dropped |

Measured on 2026-11-30 with haiku:

| Turn | Time |
|---|---|
| Warm turn, first tool call | ~0.5 s |
| Search + open + answer (3 model calls, 2 tools) | ~2.1 s to the answer's first text |
| Single view edit (contrast, go to, box, axis lines) | 1.2–1.6 s |
| Six edits in one request (hide channels, colour, contrast, zoom, annotate) | 3.1 s |
| First turn after start (cache being written) | ~5 s to first text |
| Model call | 0.6–0.9 s each |
| View tools | ≤ 0.01 s; atlas search ~0.5 s cold, then faster |

## Panel

- **Projects tab:** one card per pack (currently `hcr_ctl` and `p3`).
  - **Tags:** *Recipe author* (the pack's `authors`, linked to GitHub), the kits it includes, its mice,
    modalities and DocDB project.
  - **What the recipes use:** the description and the tables (with their descriptions), entities and presets.
  - **Recipes:** project-specific ones first, each marked *project* or with the kit it comes from. Expanding one
    shows its description, parameters (`?` = optional) and example calls such as
    `run_recipe("p3", "cell_types", {"mouse": "839909"})`, each with a Copy button.
  - **Try asking the assistant:** the pack's `prompts`; a click opens the chat with the prompt in the input.
  - **View full recipe and context:** every file the pack is built from (project.yaml, CONTEXT.md, examples,
    each recipe and preset, the kit's files) and *What the assistant sees*, the `describe_project` output.
- **Link button (header):** bring your own view, and take the current one with you.
  - **Open:** paste a Neuroglancer URL, an `s3://`/`gs://` state file or state JSON (Ctrl+Enter), or load a
    `.json` file. Pasting a link anywhere outside a text box (Ctrl+V) also opens it. The view then becomes the
    current one, so the assistant can change it.
  - **Current view:** *Copy link* puts a link on the clipboard. The link includes edits made in the viewer and is
    short (state saved to S3) when `NGW_LINK_STORE=s3://bucket/prefix/` is set; otherwise it carries the whole
    state. *Download .json* saves the state as `<name>.ng.json`. *Open in new tab* opens it in Neuroglancer.
  - Pasted NIfTI and zarr layers without a camera are centred on the first image volume and zoomed to fit.
- **Chat header:** the model selector; 📊 stats; ⚙ settings; ＋ new conversation.
- **Messages:**
  - User messages appear as bubbles.
  - Each tool call is a chip with a spinner, then ✓ or ✗, its arguments and its time. Click a chip for the full
    arguments and the start of the result.
  - Replies render as streaming markdown, including tables, lists and code. Dataset names (`HCR_…`,
    `SmartSPIM_…`, `exaSPIM_…`, processed MRI and `KimLab-DevCCF-…`) and Neuroglancer links in replies open in
    the viewer.
  - Each reply's footer shows the model, tool count, time, time to first text, prompt tokens (% cached), output
    tokens and cost.
- **⚙ Settings:**
  - API key: kept in the app's memory, or remembered in the browser if ticked; "Forget key" clears it.
  - Model: haiku, sonnet or opus, with prices per million tokens.
  - Session budget: once reached, turns stop with a message.
  - A toggle for showing tool arguments.
- **📊 Stats:**
  - Spend against the budget (with a bar), model calls, tool calls (and errors), prompt and output tokens, % of
    the prompt cached.
  - Average time to first text, average turn time, tool time.
  - A table per turn: model, tools, prompt tokens, % cached, output, time, cost.
- **Keys:** Enter sends, Shift+Enter adds a line, ↑ recalls the last message, Esc stops the reply, Ctrl+/ shows or
  hides the chat.
- **Layout:**
  - The panel can be resized by dragging and hidden; its width and visibility are remembered.
  - When a tool opens something, the Viewer tab comes forward, and the atlas highlights a dataset the assistant
    opened.
  - The atlas tab tells the assistant what is selected.

## Testing

| Check | Result (2026-11-30) |
|---|---|
| **Unit and integration tests** (`uv run pytest`). `test_viewtools.py`: every view tool, the atlas and DocDB queries, workbench dataset methods, each new MCP tool over the protocol. `test_chat.py`: the agent with a scripted streaming client (tool calls, images, caching, context, stop mid-stream and between tools, budget, step limit, no key, broken MCP server, compaction, warm-up). `test_app.py`: routes, SSE, settings, datasets | 336 passed, 100% coverage; ruff and interrogate clean |
| **Offline eval suite** (`ngw eval run --offline --models haiku`), 25 pack cases | haiku 25/25, $0.0032 per run (the harness doesn't cache prompts yet) |
| **State-graded chat tasks** (live, one conversation) | haiku 8/8, $0.007 total, 31 s; sonnet 8/8, $0.083, 40 s |
| **Headless-Chrome runs of the app** (Playwright, the real page and viewer) | No page errors; the views were correct in screenshots |

The 8 tasks, each graded on the resulting viewer state rather than the reply text:
1. Open HCR mouse 790322's round with a fused view.
2. Show only the 561 channel.
3. Set its display range to 50–500.
4. Go to x=1500, y=1600, z=600 µm with a 150 µm field of view.
5. Draw a 40 µm box there on a layer called `roi`.
6. Turn off the axis lines and the scale bar.
7. List the round's genes and spots per gene.
8. Count the mouse's other AIND assets by modality.

The headless-Chrome runs:
1. Open the newest SmartSPIM brain with an Sst driver.
2. Make 488 magenta with contrast 0–400 and switch to the 4panel layout.
3. Open the inhibitory HCR round with the most cells.
4. Show only 488 and 561, with 561 magenta at 100–800; zoom to 300 µm at the centre; mark the centre with a
   yellow point. This ran as six tool calls, 3.1 s, $0.0008.

The checks spent about $0.20 of API credit in total.

**Rules for testing with models:**
- Scripted and offline checks are free.
- Live model runs need the owner's agreement first.
- Haiku is the default for development; sonnet only for small comparisons.

## Static site (GitHub Pages)

`ngw app --export DIR` writes the app as a static site, and `.github/workflows/pages.yml` publishes it to GitHub
Pages on pushes to `dev` or `main` (or by hand). The org's Pages are private: only AllenNeuralDynamics members can
open it.

| Part | On the static site |
|---|---|
| **Atlas** | Loads `atlas.json` and thumbnails at runtime from the atlas published by the `hcr-neuroglancer-views` capsule (`--atlas-url`, default `https://aind-scratch-data.s3.amazonaws.com/neuroglancer-workbench/atlas/`), so a new atlas shows without redeploying |
| **Projects** | Cards and source files baked at build time from the packs repo (checked out with the org release-bot app's token) |
| **Viewer and Link** | Links (pasted, loaded from `.json`, or picked in the atlas) open in the public Neuroglancer viewer in the Viewer tab; *Copy link* / *Download .json* give the view as opened |
| **Assistant** | Not available. Prompts are copied instead, to paste into the local app (`uv run ngw app`) |

Without a server, the page answers its own `api/` calls in the browser (`installStaticApi` in `app.html`). Edits made
in the viewer stay in Neuroglancer's own URL, because the page can't read a cross-origin viewer. Options for chat
outside the local app (in the browser, or a shared server for the org) are in [deployment.md](deployment.md).

## Known limits

- **Screenshots** need a browser showing the viewer: the app's Viewer tab, or `ngw shot` for headless checks.
- **Server-side state:** the API key, conversation and totals live in the app process and reset when it restarts.
  Browser-remembered keys are re-sent on load.
- **One turn per session:** a second send while a reply runs gets HTTP 409. Without `--login` everyone on the
  app shares one session; with it, each name has its own. Login names aren't verified, and idle sessions stay
  until a restart.
- **Atlas limits:** spot counts per gene come from the atlas (HCR rounds with unmixing summaries only). Datasets
  without fused volumes open with their QC (tile) views.
