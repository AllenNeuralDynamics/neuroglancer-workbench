# Agent guide: neuroglancer-workbench

The design is in [docs/proposal.md](docs/proposal.md); read it before changing architecture. To write or edit a
project pack, follow [docs/authoring-packs.md](docs/authoring-packs.md).

## Layout

- `src/neuroglancer_workbench/packs/`: pack models, loader + tier-1 validation, building-block registry, template
  helpers, engine presets (`base_presets/`).
- `src/neuroglancer_workbench/testkit/plugin.py`: the pytest plugin that turns each `project.yaml` into contract
  tests.
- `src/neuroglancer_workbench/cli.py`: the `ngw` command.
- `src/neuroglancer_workbench/evals/`: agent eval harness (cases, checks, models, runner); `ngw eval run`.
- `src/neuroglancer_workbench/atlas/`: the link atlas (DocDB catalog, S3 view discovery, features, thumbnails,
  layouts, and its page: `page.py`, `page.html`); `ngw atlas`. See [docs/atlas.md](docs/atlas.md).
- `src/neuroglancer_workbench/app/`: the workbench app (`ngw app`): `server.py` (HTTP + SSE), `chat.py` (the
  in-app agent over the MCP tools), `static.py` (the GitHub Pages export) and `app.html`. See
  [docs/app.md](docs/app.md); keep its tool, speed and testing tables current when these change.
- `src/neuroglancer_workbench/llm.py`: Claude model aliases, prices and API-key loading, shared by the app and evals.
- **Import direction:** `packs` ← `engine` ← `atlas`, `viewers`, `viewtools` ← `review` ← `workbench` ← `app`,
  `evals`. Lower layers never import higher ones; the atlas must not import the app, nor the app the evals.
- `src/neuroglancer_workbench/viewtools.py`: direct view edits (`set_view`, `set_layer`, annotations, segments,
  layers, `edit_state`), mixed into `Workbench`.
- `projects/<id>/`: project packs. The engine must never hard-code a project.
- `tests/`: engine tests. `tests/conftest.py` holds a minimal pack that tests mutate.

## Commands

```bash
uv sync
uv run ruff format && uv run ruff check   # numpy docstrings, type annotations required
uv run interrogate                        # 100% docstring coverage
uv run pytest                             # engine tests + every pack's contract tests, 100% coverage
uv run ngw project validate
```

## Conventions

- **Block changes:** adding or changing a building block means updating `packs/blocks.py`, the block table in
  `docs/authoring-packs.md`, and (once the engine exists) its renderer, together.
- **New validation:** each rule gets a case in `tests/test_loader.py::CASES` with the message it must produce.
- **Pack facts:** pack facts must be verified against real assets and recorded in that pack's `CONTEXT.md`.
  Unpublished inputs are `pending: true`.
- **Tool or instruction changes:** after changing MCP tool descriptions, server instructions or recipes, rerun
  `ngw eval run --offline --models haiku` (cheap) and compare with the last report before merging.
- **Branches:** work branches from `dev`. PRs go to `dev` and reference the tracking issue (`Part of #3`).
