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
> checked in the browser on real HCR data), tier-1 and tier-2 contract tests and the `ngw` CLI work. Viewers and
> the MCP server are next. Design: [docs/proposal.md](docs/proposal.md). Tracking: #3.
> Successor to [neuroglancer-chat](https://github.com/AllenNeuralDynamics/neuroglancer-chat).

## Project packs

A pack is everything project-specific, and nothing else:

```
projects/<id>/
  project.yaml   # data model: discovery, asset templates, coordinates, entities, tables, transforms
  CONTEXT.md     # checked dataset facts and gotchas, for people and agents
  presets/       # display presets, extending engine presets (base.image, base.segmentation, ...)
  recipes/       # declarative view recipes with typed parameters
  reviews/       # region-review annotation schemas
  fixtures/      # small metadata copies for offline tests
  evals/         # agent eval cases for this project
```

The first pack, [`projects/hcr_ctl`](projects/hcr_ctl), covers multi-round HCR for Cell Types & Learning.
To write a pack for another project, see [docs/authoring-packs.md](docs/authoring-packs.md).

```bash
uv run ngw project init my_project --name "My project"   # skeleton that already validates
uv run ngw project validate                              # contract tier 1 for every pack
uv run ngw project list                                  # packs, recipes and their status

# Render a recipe to a Neuroglancer link (reads public S3, cached locally)
uv run ngw recipe render hcr_ctl cell_passport -p mouse=800792 -p cell_id=59012 -p rounds=R1,R2
uv run ngw recipe render hcr_ctl round_view -p mouse=800792 -p round=R2 --offline --json   # from fixtures
```

## Contract tests

Installing this package registers a pytest plugin that turns every `project.yaml` under a collected path into
contract tests, so `pytest projects/` tests every pack.

| Tier | Status | Checks |
|---|---|---|
| 1 · schema | ✅ | Files validate; templates, presets, assets, tables, entities, blocks and parameters cross-reference correctly |
| 2 · render | ✅ | Every recipe example renders offline from `fixtures/data` and matches its golden snapshot (`--ngw-update-golden` refreshes) |
| 3 · data contract | planned | Assets exist and match fixtures; tables have declared columns (`-m network`) |
| 4 · agent evals | planned | The pack's `evals/` cases through the eval harness |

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
