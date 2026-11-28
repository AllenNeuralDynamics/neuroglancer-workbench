# Meshes for cells

How to show 3D cell shapes in Neuroglancer, and when to generate meshes on the fly versus ahead of time. The
measurements were taken on 2026-11-26 on mouse 839909, R1, level-2 mask. Related:
[mask-display options](../projects/hcr_ctl/docs/mask-display.md) and the speedup table in
[onboarding.md](onboarding.md).

## Why meshes

A mask layer is a raster: every voxel holds a cell id. Selecting a few ids only changes which ones are drawn.
Neuroglancer still downloads every mask chunk in view, so 985 selected cells load as slowly as all 84,000.

Meshes are stored per cell. Neuroglancer fetches only the selected cells' meshes, and with a sharded index that
takes a handful of range requests. Filtering then becomes nearly free.

| | Mask layer | Meshes |
|---|---|---|
| Cost of a selection | Every chunk in view, whatever is selected | Only the selected cells |
| 2D slices | Exact voxels | Outline where the slice cuts the mesh |
| 3D | Not shown (no meshes in the mask) | Yes |
| Per-cell tags | From workbench tables (`color_by`) | Also built in (segment properties: search and filter in Neuroglancer) |
| Must exist beforehand | The mask | The meshes, made from the mask |

Keep masks for exact boundaries and QC at full zoom. Use meshes for anything selection-driven or 3D.

## Tool: mesh-n-bone

[janelia-cellmap/mesh-n-bone](https://github.com/janelia-cellmap/mesh-n-bone) (`pip install mesh-n-bone`):
- reads Zarr, N5 and precomputed volumes, from local paths, `s3://` or HTTP;
- `target_ids` meshes only the listed cells, and skips chunks that contain none of them;
- writes Neuroglancer multi-resolution Draco meshes, sharded so thousands of cells load in a few requests;
- `segment_properties_csv` attaches per-cell tags.

**Prototype: the 985 coregistered P3 cells.**

| Step | Time | Output |
|---|---|---|
| Crop the R1 level-2 mask to the cells' bounding box (+25 µm) and zero other ids (tensorstore + fastremap) | 30 s | 3.9 MB Zarr, 797 × 863 × 912 voxels; all 985 cells kept |
| mesh-n-bone: blocks → assemble → decimate → 3 LODs → shard (4 local workers) | 4 min | 9 MB in 4 shards, plus segment properties (type, subtype, tier, plane, ROI class) |

- **Placement checked:** in a headless screenshot, the mesh of cell 5869 lines up with its mask on the slice
  plane.
- **Scripts** (not committed yet) are in `.cache/ngw-meshes/`: `crop_mask.py`, `run_mnb.py`, the
  `winpatch/sitecustomize.py` patches, and `serve_ranges.py`.

**Gotchas found:**
- **Bare 5D masks:** our level-2 masks are bare `(t, c, z, y, x)` arrays. mesh-n-bone reads them as 3D and plans
  60 million blocks. Crop to a 3D Zarr with OME metadata first; that's also the step that applies the id
  selection cheaply.
- **Windows:**
  - mesh-n-bone assumes Linux: `os.setpgrp` in its log tee, shell `rm`, `ln` and `unlink` calls, and
    `os.replace` on files that are still open.
  - Local paths need `file:///C:/…`.
  - The example `dask-config.yaml` memory thresholds of `0.0` restart every worker on Windows; set them to
    `false`.
  - All of this is patched without editing the package. In a Code Ocean capsule (Linux) only the crop is
    needed. These are worth reporting upstream.
- **Serving locally:** sharded meshes are read by byte range, so a local server must support `Range` and CORS.
  `python -m http.server` doesn't; `serve_ranges.py` does.
- **Shared links** can only read meshes that are on S3.

## Strategies

### 1. On the fly, per request

Meshes are generated when someone asks for a view and cached by selection.

- **A few cells** (cell views, passports): crop each cell's box from the level-2 mask, which is about one
  128³ chunk per cell. Marching cubes (zmesh) takes well under a second per cell. Two ways to show the result:
  - single-resolution meshes written to the cache and served locally;
  - the live viewer's `LocalVolume`, which meshes in-memory arrays itself (not checked yet).

  Either way it takes a few seconds and works only in the live viewer, so links aren't shareable.
- **Hundreds to a few thousand cells:** the prototype above takes about 5 minutes locally. That's acceptable as a
  background job ("meshes are building; I'll add the layer when they're ready"), but not inline.
- **Tens of thousands of cells:** don't.
- **Cache key:** dataset, round, mask level and the sorted id list (as for derived tables). The cache lives under
  `.cache/ngw-meshes/<dataset>/<round>/<level>/<hash>/`.

### 2. Pre-generate everything, then filter (recommended)

Mesh every cell of a round once, then select ids. Because the meshes are sharded, showing any selection (a
type, the coregistered cells, a query) costs only that selection.

- **Estimate for one round of 839909** (84,000 cells, the whole level-2 mask, about 10 times the prototype's
  voxels): roughly 30–60 minutes on 4 local workers, much less on a 32-core capsule. That's about 0.5–1 GB of
  meshes. This is extrapolated, not measured; measure it on the first capsule run.
- **Per round:** every round's mask is R1's mask warped into that round's space, so each round needs its own
  meshes (3 rounds for P3, 6 for 800792).
- **Tags separate from shapes:** shapes change only when segmentation or registration does, but cell types and
  classes change with every analysis. Store segment properties as their own small source next to the meshes, so a
  new typing only rewrites the properties. Neuroglancer layers can take a segment-properties source alongside the
  mesh source, though that is not checked yet. The workbench can also keep colouring from its tables, as it does
  for masks.

### 3. Data assets and pipeline changes

- **Built (2026-11-27):** the [hcr-neuroglancer-precompute](https://github.com/AllenNeuralDynamics/hcr-neuroglancer-precompute)
  capsule reads a processed round's level-2 mask and writes `neuroglancer_precomputed/segmentation_mask_l2/` into
  that asset's S3 prefix: a precomputed pyramid, sharded multires meshes of every cell, and per-cell segment
  properties (gene counts, volume, ROI classifier class). This follows the pattern of the HCR launchers (fusion,
  R2R), which write into the dataset's prefix without capture, and records `DataProcess`es in a
  `processing.json` beside the outputs. 839909 R1 (86,899 cells) took 43 min on 8 cores (1.05 GB). The kit's
  `mask_l2` loads it via `prefer: mask_precomputed` wherever it is published.
- **Pipeline:** add the capsule as a step after segmentation (R1) and after R2R (other rounds). Every new dataset
  then has meshes, and packs need nothing more.
- **Typed properties:** project labels are a separate `segment_properties` asset, built from a pack table by
  `ngw project properties` and added to mask layers with `properties:` (P3: `cell_type_properties`). Where labels
  are made, stored and versioned as they arrive (ROI class, coregistration, cell-type iterations) is planned in
  [labels.md](labels.md).
- **A level-0 mesh set** only if level-2 meshes prove too coarse. At level 2, cells are about 10 voxels across in
  XY, and decimated meshes look smooth. Level 0 has about 16 times the voxels.

### Recommendation

| Need | Do |
|---|---|
| One cell, or a few | On the fly (strategy 1) from level 2, live viewer |
| Selections of any size, shareable links | Pre-generated per-round meshes (strategy 2) on S3, filtered by id |
| Many cells now, before the pipeline step exists | Background build of the selection (strategy 1), cached; publish if it will be shared |

## Planned recipes

- **`cell_3d`:** one cell, or a few, in 3D, using its mesh plus the mask on the slice.
- **`type_query` / `cell_query` with `layout: 3d`:** the selection as meshes coloured by `color_by`. Masks are
  off by default for large selections.
- **`cell_passport_3d`:** the same cell's mesh in each round, side by side, to check that registration preserves
  its shape.
- **`coreg_cells_3d`:** P3 ophys-matched cells as meshes, with ophys planes later.
- **Neighbourhood:** a cell plus every cell within N µm, coloured by type.

## To-dos

- [ ] `ngw mesh` (engine): table query → ids and properties → crop → mesh-n-bone → cache. Background job with
      progress; reuses the cache key.
- [ ] Block support: `layout: 3d` in view presets, so recipes open on the selected cells' meshes.
- [x] Pack assets for published meshes: the kit's `mask_precomputed`, loaded through `mask_l2`'s `prefer`.
- [x] Mesh capsule (Code Ocean): hcr-neuroglancer-precompute; 839909 R1 took 43 min, 1.05 GB.
- [x] Segment properties as a separate source on the layer: works, but Neuroglancer can't query two label sets
      with different ids, so project labels replace the volume's own in that layer (P3's include the same genes
      and ROI class).
- [ ] Try the live viewer's `LocalVolume` meshing for on-the-fly single cells.
- [ ] File upstream issues on mesh-n-bone: Windows support (or document Linux only), and reading bare 5D arrays.
- [ ] Add mesh layers to the eval cases and the onboarding guide's checklist.
