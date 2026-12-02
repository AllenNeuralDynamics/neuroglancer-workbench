# Displaying cell masks (hcr_ctl)

How the cell masks are stored, why they blink in Neuroglancer, what the pack does about it today, and the options
for faster display later. Measured on mouse 800792 R2 (2026-11-26).

## How the masks are stored

| | Level 0 (`segmentation_mask.zarr/0`) | Level 2 (`segmentation_mask_orig_res.zarr`) |
|---|---|---|
| Shape (z, y, x), R2 | 1205 × 9268 × 9255 | 1205 × 2317 × 2313 |
| Voxel (z, y, x) | 1.0 × 0.245 × 0.245 µm | 1.0 × 0.98 × 0.98 µm |
| Resolution levels | one | one |
| Chunks | 128³ voxels, uint32, blosc-lz4, ≈ 8.4 MB decompressed | the same |
| One chunk covers | 31 × 31 × 128 µm | 125 × 125 × 128 µm |
| Layout | bare array, no OME metadata | R1: bare array; R2–R6: OME 0.4 group with one level |

All six 800792 rounds have both stores. R1's z voxel is 0.482 µm, so its chunks are 62 µm deep.

## Why they blink

- **No pyramid.** The fused channels have seven resolution levels; each mask has one. When you zoom out,
  Neuroglancer has no coarser data, so it must load every full-resolution chunk on screen.
- **Chunks are deep in z.** A 2D slice shows one z-plane but every chunk holds 128, so about 99% of each
  download is never drawn.
- **A fixed memory budget.** Neuroglancer keeps decoded chunks within a GPU budget (1 GB by default) and a system
  budget (2 GB). When a view needs more, it evicts chunks and reloads them: the blinking.
- **Generic compression.** blosc-lz4 doesn't exploit label structure the way Neuroglancer's own
  `compressed_segmentation` encoding does (which is also decoded on the GPU, so it uses far less GPU memory).

Chunks needed for one xy slice, by field of view:

| Field of view | Level-0 chunks | Level-2 chunks |
|---|---|---|
| 150 µm (a few cells) | ~36 | ~4 |
| 300 µm | ~110 (≈ the 1 GB budget) | ~9 |
| 1 mm | ~1,100 (≈ 9 GB) | ~81 (≈ 0.7 GB) |
| Whole round (2.3 mm) | ~5,300 (≈ 45 GB) | ~360 (≈ 3 GB) |

## What we measured

In a live viewer with only the mask visible (one xy panel, 1000 × 700 px, 2 GB GPU budget):

- **Level 2 at 300 µm and 1 mm:** complete in under a second once cached; every cell drawn.
- **Level 2, whole round:** nearly complete; a strip at one edge never loaded within 45 s, matching the ~3 GB
  estimate against a 2 GB budget.
- **Level 0 at 150 µm:** fine.
- **Level 0 at 300 µm and beyond: not feasible.** The browser tab stopped responding (even to reloads) while it
  decoded chunks, and had to be abandoned. Do not show the level-0 mask in overview views.

![Level-2 mask, 1 mm field of view](figs/mask-l2-1mm.png)

*Level-2 mask at 1 mm: every cell, loaded at once.*

![Level-2 mask, whole round](figs/mask-l2-whole-round.png)

*Level-2 mask at 2.3 mm, the whole round. A strip at the left edge is missing: the view needs ~3 GB against a
2 GB budget.*

![Level-0 mask, 150 µm field of view](figs/mask-l0-150um.png)

*Level-0 mask at 150 µm: fine. At 300 µm and beyond it hangs the tab.*

## What the pack does now (option 1)

- **Overviews use level 2.** `round_view` and `review_round` load the level-2 mask (`mask_l2`) as a hidden
  `"{round} cells"` layer. Toggle it on to see every cell; it stays usable up to about a 1–2 mm field of view.
- **Close-ups use level 0.** `cell` and `cell_passport` show the full-resolution mask with one cell selected, at a
  40 µm field of view (about 4–9 chunks per panel).
- **Larger budgets for overviews.** The `hcr.overview` view preset sets Neuroglancer's GPU budget to 2 GB and the
  system budget to 4 GB (`gpu_memory_limit_gb`, `system_memory_limit_gb`). These travel with shared links. On
  machines with little GPU memory (integrated graphics), lower them in Neuroglancer's settings panel.

Limits of option 1: two separate stores can't be switched by zoom in one layer, the whole round still doesn't
quite fit, and the 99% z-waste remains. Fixing those needs new data (options 3–4).

## Options for later

Mesh strategies (selected cells, per-round published meshes, a 985-cell prototype) are in
[docs/meshes.md](../../../docs/meshes.md).

1. **Done:** level-2 mask for overviews, level 0 for close-ups, larger budgets (above).
2. **Cells as precomputed annotations.** One point per cell at its per-round centroid, with properties (cell_id,
   gene counts, cell type, classifier scores), written in Neuroglancer's precomputed annotation format with a
   spatial index (`neuroglancer.write_annotations.AnnotationWriter`).
   - A whole-round view loads a sample of points, not all of them; 100–200k points is a few MB per round.
   - Shaders can colour or size points by property; clicking a point gives the cell id.
   - Points can be related to segment ids, so selecting a point selects its mask.
   - Best fit for "where are the Vip cells across the volume?". The existing `cell_annotations` recipe embeds
     points in the state, which only scales to a handful of cells.
3. **Meshes.** One surface mesh per cell (multi-resolution, sharded precomputed meshes), e.g. from the level-2
   mask with the existing meshify code. Selected cells appear in the 3D panel without loading any volume. Meshes
   don't draw in 2D slices, so outlines still need a mask. Rounds are deformably registered, so each round needs
   its own meshes (the warped per-round masks already exist).
4. **Re-encode the masks as a multi-resolution segmentation** (the real fix). Per round, write a derived asset:
   - **Neuroglancer precomputed** (tensorstore or igneous): a pyramid downsampled by majority label,
     `compressed_segmentation` encoding, sharding, flatter chunks (e.g. 128 × 128 × 16), plus segment properties
     (searchable cell attributes) and meshes in the same dataset; or
   - **OME-Zarr 0.5** (zarr v3 + sharding): stays in AIND's standard format with a pyramid and flat chunks, but no
     label compression, meshes or segment properties; or
   - **both**: an OME-Zarr pyramid for the volume plus a precomputed folder for meshes and properties, combined in
     one Neuroglancer layer.

   This is a capsule producing one derived asset per round, following the AIND metadata rules.

**Suggested order:** 2 next (cheap, no capsule, the biggest gain for overviews), then 4 with meshes (3) when we
publish derived assets.
