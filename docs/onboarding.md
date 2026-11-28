# Onboarding a project

How to turn an AIND project into a pack: what to learn about the data first, what a pack must hold, and where
caching or a different strategy buys large speedups. For the file format itself, see
[authoring-packs.md](authoring-packs.md).

## AIND scientific computing in one page

- **Data assets.** Every dataset is an immutable *data asset* in Code Ocean.
  - **Raw** assets are what came off a rig. **Derived** assets are made from others by a capsule or pipeline,
    and list them in `data_description.source_data`.
  - **Names** follow `<platform>_<subject>_<acquired>[_<process>_<processed>]`, e.g.
    `HCR_839909_2026-07-23_13-00-00_processed_2026-07-30_21-17-42`. Derived assets of several acquisitions use
    `<project>_<process>_<time>` (e.g. `openscope_hcr-release_2026-11-17_23-44-43`); their subject is in the
    metadata, not the name.
  - **Ids and names:** one name can be registered under two Code Ocean ids (same S3 prefix). Pin ids when it
    matters.
- **Storage.** Most assets live in `s3://aind-open-data/<asset name>/`, readable without credentials. Neuroglancer
  reads Zarr and precomputed volumes from there directly. Some derived assets exist only inside Code Ocean; packs
  read them from a local copy (`co-asset://<asset name>/<file>`).
- **DocDB** indexes the metadata of every asset: one record per asset, the same content as the asset's
  `metadata.nd.json`. Its REST API is public, so `ngw project inspect` and the `aind_docdb` discovery adapter need
  no credentials. **Gaps:**
  - Not every Code Ocean asset is indexed (e.g. some ROI-label assets).
  - Records follow schema 1 or 2, with different field names (below).
  - Some records have no `project_name`, and a few derived assets carry another mouse's id in their name.
- **Projects.** `data_description.project_name` groups assets (P3's are `OpenScope`; the HCR mice of Cell Types &
  Learning are `Learning mFISH-V1omFISH`). It is the natural starting query for a new project.

### Metadata files

Every asset carries these JSON files at its root. They are what DocDB indexes.

| File | Holds | Packs use it for |
|---|---|---|
| `data_description.json` | Identity: `name`, `subject_id`, `project_name`, `modalities`, `data_level` (raw/derived), `creation_time`, `source_data`, investigators | Finding a project's assets; tracing a derived asset to its inputs |
| `subject.json` | The animal: `subject_id`, species, sex, date of birth, **genotype**, source, housing (schema 2 nests these under `subject_details`) | Which cells are labelled and express the indicator; age at acquisition |
| `procedures.json` | Surgeries (craniotomies, injections with coordinates and virus) and specimen procedures (perfusion, clearing, expansion, HCR hybridization rounds) | Region, labelling and tissue processing facts for CONTEXT.md |
| `acquisition.json` (schema 1 physiology: `session.json`) | When and how data was taken: streams, channels, tiles, axes, stimulus epochs | Channels, voxel size, round dates |
| `instrument.json` (schema 1 physiology: `rig.json`) | Hardware: objectives, lasers, filters, detectors | Channel wavelengths and optics |
| `processing.json` | Each processing step (`DataProcess`): software, code URL and version, parameters, times | Which pipeline version made which folder, and so which layout to expect |
| `quality_control.json` | QC evaluations and metrics, pass/fail per stage | Skipping failed rounds; review layers |
| `model.json` (schema 2) | Trained model assets | Classifier provenance |
| `metadata.nd.json` | All of the above in one file: the DocDB record | One fetch for everything |

**Genotype matters most for interpretation.** It names the Cre driver and reporter, which decide what is labelled.
P3 mice are `Snap25-IRES2-Cre;Oi4(TIT2L-jGCaMP8s-RiboL1…)`, so GCaMP is pan-neuronal and ribosome-tethered. The
`hcr_ctl` mouse 800792 is `Slc32a1-IRES-Cre;Oi1(…jGCaMP8s…)`, so only inhibitory neurons express GCaMP. Write the
genotype and what it implies into CONTEXT.md.

Modality-specific files sit beside these. HCR rounds have `processing_manifest.json` (wavelength → gene) and
`fused_ng.json` (the pipeline's Neuroglancer state). Multiplane-ophys sessions hold per-plane folders
(`<plane>/dff/`, `extraction/`).

### Modalities and what Neuroglancer can show

| Modality (abbreviation) | Typical assets | In Neuroglancer |
|---|---|---|
| Light-sheet: HCR, SmartSPIM, exaSPIM (`SPIM`) | Fused OME-Zarr per channel, label masks (Zarr), spot and cell tables | Directly: images, segmentations, table-driven points |
| Multiplane 2-photon (`pophys`) | Motion-corrected planes and ROI masks in HDF5, dF/F traces, NWB | Not directly: HDF5/TIFF must be converted (to Zarr or precomputed) and stored |
| Cortical z-stacks (`pophys`) | 450-plane TIFF stacks, registration and segmentation outputs | After conversion; registration TIFFs likewise |
| Intrinsic signal imaging (`ISI`) | 2D maps | Rarely useful |
| Behavior, video (`behavior`, `behavior-videos`) | NWB, video | No |

Tables (cell types, coregistration maps, features) are never displayed themselves; they choose, colour and place
what is displayed.

## What a pack holds

Assets fall into three roles. Onboarding is mostly deciding which assets play which role and how they join.

```mermaid
flowchart LR
    D[DocDB / catalog] -->|discovery| R[record: rounds, sessions, derived assets]
    R --> V[Display assets: volumes, masks]
    R --> C[Context assets: tables]
    C -->|ids, classes, colours, positions| V
    M[Metadata JSONs] -->|facts| X[CONTEXT.md]
```

- **Display assets** (`kind: image | segmentation | annotation`): what Neuroglancer draws, with each one's grid,
  voxel size and pyramid levels.
- **Context assets** (`tables`): what picks, colours and places things. Cell-by-gene counts, classifier classes,
  cell types, coregistration maps.
- **Entities and the identity chain**: how a row of one table finds a label in a mask. Write the chain down
  explicitly. For P3: ophys ROI (`session, plane, fov_id`) → HCR `hcr_id` = R1 `cell_id` = mask label in every
  round.
- **Facts** (CONTEXT.md): subject and genotype, coordinates, units and grids, which columns *not* to use, known
  gaps.

## Onboarding steps

1. **Inventory.** `ngw project inspect --project-name <name>` (or `--subject <id>` per mouse) lists subjects with
   their genotypes, and asset kinds by platform and process. Add `--names` for every asset.
2. **Pick the datasets and how to find them.**
   - **Curated:** the [ophys-mFISH dataset catalog](https://github.com/AllenNeuralDynamics/ophys-mfish-dataset-catalog)
     (`ophys_mfish_catalog`) when the project's mice are in it.
   - **From DocDB:** `aind_docdb` builds the record from asset names with regex rules (e.g. rounds `R1..Rn` by
     acquisition time, newest processing per round). **The newest processing isn't always the right one:** on
     800792 five of six rounds have later reprocessings than the curated ones. Check the choice and `pin` where
     needed.
3. **Open real files.** List each asset's S3 prefix and read the Zarr metadata (`.zattrs`/`.zarray`: axes, units,
   levels, chunks). Read table headers and a few rows. Confirm coordinates against the masks: a centroid should sit
   inside its own label (the HCR `*_centroid` columns don't).
4. **Write `project.yaml`**, with the `aind` block (`project_names`, `subjects`, `modalities`). Then write
   CONTEXT.md with only the facts you checked.
5. **Plan caches and speedups** (next section) before writing recipes; they decide which assets recipes use.
6. **Presets and recipes** for the questions scientists actually ask. Start with two or three.
7. **Fixtures and goldens.** Use `ngw project fetch-fixture <pack> <urls> --rows cell_id=…` for small table slices
   and `--discover <key>` to record the discovery queries. Each recipe example renders offline against them.
8. **Evals.** Add a few cases per recipe, replay them scripted, and try a cheap model (haiku) live.

### Checklist for every pack (new and existing)

- [ ] `aind` block: DocDB project names, subjects, modalities.
- [ ] CONTEXT.md sections: datasets and locations; subject and genotype; identity chain; coordinates and grids;
      display conventions; caches; gotchas.
- [ ] Every table: format, the columns relied on, coordinate units and grid.
- [ ] Every display asset: grid or voxel size, and which pyramid level suits overviews; a `prefer:` precomputed
      copy where one is published.
- [ ] Labels: which per-cell columns (types, classes, counts) belong in a `segment_properties` asset.
- [ ] HCR packs: recipes follow the kit's display principles (two panels, small drawn set with the rest listed
      hidden, `roi_bad` excluded, level-0 coordinates); see the
      [`aind.hcr` README](../src/neuroglancer_workbench/kits/aind_hcr/README.md#display-principles).
- [ ] A cache plan (below) noting what is built, where, and how long it takes.
- [ ] Recipe examples with goldens, and eval cases.

## Caches and speedups

### Where caches go

| Cache | When | Where |
|---|---|---|
| Downloaded files (tables, JSON) | Always, automatically | Workspace cache: `.cache/s3/<bucket>/<key>`, `.cache/data-assets/<asset>/<file>` |
| Derived tables (`sql:` in `project.yaml`) | Cheap to rebuild (seconds) and needed per dataset | `.cache/ngw-derived/<table>-<hash>.parquet`, built on first use |
| Shared derived products: converted volumes, precomputed annotations or meshes, large tables | Expensive (minutes to hours), needed by others, or Neuroglancer must read them remotely | A captured Code Ocean derived asset (with `processing.json`, so it's in DocDB), published to S3 |
| Scratch | Experiments | `s3://aind-scratch-data/…` (needs a write role) |

Rule of thumb: keep caches local when they rebuild in under a minute; publish a derived asset when they don't.
Neuroglancer in a shared link can only read what's on S3, so anything a link displays must be published.

### Speedup review

Do this during onboarding, and again whenever a request is slow. Each item is a real case from these packs.

| Symptom | Check | Fix |
|---|---|---|
| Masks blink or the tab hangs when zoomed out | Does the volume have a pyramid? Chunk size versus field of view | Publish a precomputed copy with a pyramid and give the zarr asset `prefer:` (HCR rounds: the [hcr-neuroglancer-precompute](https://github.com/AllenNeuralDynamics/hcr-neuroglancer-precompute) capsule, `mask_l2` → `mask_precomputed`). Until then, use a coarser level for overviews (`mask_l2`: level 0 hangs the tab beyond ~150 µm) |
| A render takes many seconds | Table size and format | Convert big CSVs to Parquet, and derive per-cell tables once (`cells`: 257 MB CSV, pivot in 1.6 s, then cached) |
| Selecting a few cells is as slow as showing all of them | Selection only changes which ids are drawn; Neuroglancer still fetches every mask chunk in view | With a precomputed copy, zoomed-out views read the coarse scales and the 3D panel loads only the selected cells' meshes. Otherwise big selections start hidden with a warning (`max_visible_segments`): show points or meshes. See [meshes.md](meshes.md) |
| Scientists can't find cells of a type in a shared link | Do the masks carry segment properties? | Publish labels as a `segment_properties` asset (`ngw project properties … --upload`) and add it to the mask layers with `properties:`; the segment list then searches `#Sst` and filters `Sst>=10` |
| The same query repeats per request | Is the filter pushed into DuckDB? | `where` conditions and `fields`, not Python loops |
| Links are huge or slow to open | Inline annotation count, segment lists | `limit` samples points (5,000 default). For whole-volume points, precomputed annotations. Short links |
| Views run out of memory | Many segments or channels | Raise memory budgets in a view preset (`hcr.overview`: GPU 2 GB, system 4 GB), only where needed |
| Large remote files | e.g. NWB at 3.6–4 GB | Read remotely and cache extracts; never download whole |
| Agents check views slowly or hang | Browser waits | `ngw shot` with `--timeout` (headless, separate process) |

When a scientist's request is slow, the agent should say so, name the likely cause from this table and propose
the fix (a cache, a coarser level, a derived asset) rather than silently waiting.

## Sharing across packs: modality kits

Projects on the same modality and pipeline share most of their data model. For example, P3's HCR rounds have the
same layout as `hcr_ctl`'s. A **kit** holds that shared part: data-model sections, presets, recipes and review
schemas. Packs `include` it and add only project context: discovery, context tables, extra recipes and examples.

- **Shipped kits** live in `src/neuroglancer_workbench/kits/`. `aind.hcr` is the AIND HCR pipeline (fused
  channels, level-0 and level-2 masks, cell-by-gene tables, ROI classifier, the per-cell `cells` table) with seven
  recipes.
- **Write a kit** when a second project shares a modality's layout. Move the shared parts out of the first pack,
  and check that its goldens don't change.
