# Cell Types & Learning — multi-round HCR: dataset context

Facts for recipe authors (people and coding agents). Each was checked against real assets on
2026-11-25 (mice 800792, 839909, 767022). Re-check with `ngw project inspect --pack hcr_ctl` before relying
on anything new.

## Subject and project

- **DocDB project:** `Learning mFISH-V1omFISH` (82 of 800792's 348 records have no project name).
- **800792 genotype:** `Slc32a1-IRES-Cre/wt;Oi1(TIT2L-jGCaMP8s-WPRE-ICL-IRES-tTA2)/wt`, so GCaMP is in
  inhibitory neurons only. HCR labels every cell by gene regardless.
- **Curated rounds:** DocDB holds 31 processed HCR records for 800792's six rounds. Five rounds have later
  reprocessings than the catalog's choices, so this pack keeps catalog discovery (checked 2026-11-26).

## Datasets and locations

- **Discovery.** The [`ophys-mfish-dataset-catalog`](https://github.com/AllenNeuralDynamics/ophys-mfish-dataset-catalog)
  has one record per mouse, `mice/<mouse>.json`.
  - `rounds` maps `R1…Rn` to processed asset names (3 to 6 rounds).
  - `derived_assets` names downstream assets, e.g. `roi_classifier_3d`.
- **Location.** Processed rounds are public at `s3://aind-open-data/<asset>/`.
- **Contents of each round:**
  - `image_tile_fusing/fused/channel_<wl>.zarr` (405, 488, 514, 561, 594, 638);
  - `cell_body_segmentation/`;
  - `image_spot_spectral_unmixing/`;
  - `processing_manifest.json`;
  - pipeline Neuroglancer states (`fused_ng.json`, …).
- **Not the cross-round transforms:** `image_cross_image_alignment/` holds cross-*channel* (camera) alignment checks.

## Cell identity across rounds (the key fact)

- **Cells are segmented once, in R1.** Only R1's `cell_body_segmentation/` holds cellpose outputs
  (`gradients.zarr`, `pflows.zarr`, …) and `cell_centroids.npy`.
- **Every other round gets R1's masks warped into its own space** by round-to-round registration
  (`processing.json` "Image cross-image alignment": moving = R1 masks, fixed = that round's 405 channel).
  The warped masks are written as that round's `segmentation_mask.zarr` (level 0) and
  `segmentation_mask_orig_res.zarr` (level 2).
- **Older processing (e.g. 767022, 2025)** writes only level 2 in rounds 2+, as
  `segmentation_mask_transformed_level_2.zarr`.
- **So `cell_id` (R1's label) is the same cell in every round.** No separate match table is needed. A cell can be
  missing from a round if it was warped out of that round's field of view.

## Masks: level 0 and level 2

- **Two stores, the same labels:** `segmentation_mask.zarr` is level 0 and `segmentation_mask_orig_res.zarr` is
  level 2 (4× coarser in XY, same Z). Neither is multiscale by itself.
- **Grids:** the masks sit on the grid of the fused channels at the matching pyramid level, which the pack records
  with `grid: {asset: fused_channel, level: N}`.
- **Layout varies:**
  - Level 0 is a zarr v2 group holding a bare uint32 array at `0/` (chunks 128³, `.` separator), with no OME
    metadata.
  - Level 2 is a bare array in R1, and an OME 0.4 group with `0/` in the warped rounds.
- **Voxel sizes vary by mouse and round**, so read them from the fused channel's OME metadata; never hard-code them.
- **Display:** only the level-2 mask is usable in overviews; the level-0 mask hangs the browser beyond about a
  150 µm field of view. Measurements and options (annotations, meshes, precomputed re-encoding):
  [docs/mask-display.md](docs/mask-display.md).

  | Dataset | Level-0 z, y, x (µm) | Level-2 z, y, x (µm) |
  |---|---|---|
  | 800792 R1 | 0.482, 0.2451, 0.2451 | 0.482, 0.9802, 0.9802 |
  | 800792 R2–R6, 839909 R1–R3 | 1.0, 0.2451, 0.2451 | 1.0, 0.9802, 0.9802 |
  | 767022 R1–R5 | 1.0, 0.2466, 0.2466 | 1.0, 0.9865, 0.9865 |

## Centroids

- **Per round:** `image_spot_spectral_unmixing/unmixed_cell_by_gene.csv`. Each row is one (cell, gene) pair, and
  `z, y, x` are the cell's centroid in that round's **level-0 voxels**.
  - Checked: 12/12 sampled cells in R1 and in R2 of 800792 sit inside their own label.
  - **Don't use** `z_centroid / y_centroid / x_centroid` (or `centroid`). They don't index the masks (0/12).
  - Cells with no spots in a round are absent from that round's table. In `cell_passport` that round's panel
    then has no centre, and the render warns. A fallback to `cell_centroids.npy` (R1 only) is not built yet.
- **R1 only:** `cell_body_segmentation/cell_centroids.npy`, int64 `(n_cells, 4)` = `(z, y, x, cell_id)` in R1
  **level-2** voxels (9/12 sampled inside their own label; misses are irregular cells).

## ROI-label asset (3D ROI classifier)

- **Where:** a Code Ocean data asset per mouse (`derived_assets.roi_classifier_3d`), computed on R1 only. It is not
  on public S3.
- **`<mouse>_features_all.parquet`:** 112 columns per R1 cell, keyed by `hcr_id` (= `cell_id`).
  - Volume, shape, sphericity, 405 intensity, neighbours, axis profiles.
  - Computed on the level-2 grid, as `seg_xy_um` / `seg_z_um` in `<mouse>_features_meta.json` show.
- **`<mouse>_roi_quality_proba.parquet`:** `hcr_id, p_bad, p_bad_ok, p_good, p_merged` (145,365 cells for 800792
  in the 2026-08-28 asset; an earlier epoch had 149,301 of 169,756).
  - The pack derives `class`, the most likely class: 800792 has 69,506 good, 21,175 bad_ok (okay), 43,384 bad and
    11,300 merged (checked against pandas `idxmax`, 2026-11-26).
  - Because every round's mask carries R1's ids, the classes apply in every round (`roi_classes` recipe).
  - Read from a local copy of the asset (the shared cache's `data-assets/` folder, or `/data` in a capsule).
    Downloading through the Code Ocean API is not wired up yet.

## Per-cell table (`cells`, `cell_query` recipe)

- **What:** a derived table, one row per cell of a round. Built by `PIVOT` of `unmixed_cell_by_gene.csv` (one
  spot-count column per gene of that round, e.g. R5: `Cck, Npy, Pvalb, Sst, Vip`; R1 has only `GFP, Slc17a7`),
  plus the first `z, y, x, volume`, left-joined to the classifier's `class` and `p_*`.
  - Cells without classifier rows have a blank `class` (grey when coloured).
  - Cells with no spots in a round aren't in that round's table.
- **Cost:** about 1.6 s to build for R1 (257 MB CSV), then cached as Parquet per round.
- **Checked renders (2026-11-26):**
  - R1 `GFP >= 3` coloured by class: 69,740 masks in 4.6 s.
  - R5 `Sst >= 5, class = good` coloured by Vip: 14,195 masks and a 5,000-point sample.
  - Masks and sampled points share one colour range (Vip 1–129 for R5 `Sst >= 5`).
- **Rendering:** masks use level 2 (whole-volume overview). Points draw per-point colours through an `rgb`
  annotation property. Marker sizes in the shader must be float literals (`8.0`); an int fails to compile, and
  Neuroglancer silently falls back to the default yellow.

## Round-to-round registration

- **Capsule:** "HCR R2R bigstream kickoff" (Code Ocean slug 4679548), linked to the
  `aind-mfish-registration-initial-alignment-tools` repo. Its `processing.json` records the code as
  `aind-mfish-registration-utilities`.
- **Method** (run 2025-12-10, 767022):
  1. RANSAC affine on 405 interest points at level 4;
  2. deformable B-spline (control-point spacing 500);
  3. affine refinement at level 2.

  These are composed into a **displacement field**, `transform.zarr` (float64 `[z, y, x, 3]` on a level-4 grid).
- **Where the outputs go:** `transform.zarr` stays in the capsule's results, not in the processed assets. The
  published product is the warped R1 mask in each round.
- **Not usable as a layer transform:** Neuroglancer layer transforms are affine only, so the pack lists this as
  `transforms.r1_to_round` (`pending`, non-affine) and no recipe uses it. An all-rounds overlay in R1 space would
  need warped *images*, which aren't published.

## Display conventions

- **Gene per channel:** `processing_manifest.json` → `gene_dict[<wl>].gene`, which differs per round.
- **Lab palette** (preset `hcr.default`): 488 `#2E8B57`, 514 `#D95F5F`, 561 `#3F78BF`, 594 `#33B5C5`,
  638 `#8A63B8`.
- **Contrast** (preset `hcr.default`, set by the lab 2026-11-26): fixed invlerp windows, 90–500 for spot channels
  and 90–900 for 405.
- **Pipeline styling** (preset `hcr.pipeline`, from `fused_ng.json`):
  - colours 488 `#00ff00`, 514 `#ff0000`, 561 `#0000ff`, 594 `#00ffff`, 638 `#ff00ff`, 405 white;
  - invlerp range 90–1200;
  - layer names `CH_<wl>:<gene>`.

## Neuroglancer encoding (checked in the browser on 800792)

- **Fused channels** are OME-Zarr groups. Load them as a plain `zarr://s3://…` source with no transform:
  Neuroglancer reads the scales and makes the channel axis local (`c'`).
- **Level-0 masks** (`segmentation_mask.zarr/0`) are bare arrays. They need a transform whose
  `inputDimensions` `d0…d4` carry the fused level-0 voxel size. An `outputDimensions`-only transform puts them
  at 1 unit per voxel, far from the images.
- **Level-2 masks** (`segmentation_mask_orig_res.zarr`) are bare in R1 but OME groups in warped rounds. The
  engine probes `.zattrs`.
- **Global dimensions** are `x, y, z` (µm), `c`, `t`, as in the pipeline's own links. Declaring `c'` globally
  makes Neuroglancer drop the position.
- **Cell passport** for cell 59012 (R1 + R2) renders as two panels, each centred on the cell in its own round,
  with the mask highlighted.

## Gotchas

- The catalog can register one processed name under two Code Ocean asset ids (see 839909 R1). S3 paths are
  unaffected.
- Reprocessed mice keep the previous epoch under `<mouse>-old` records. Always resolve through the catalog.
- `co-asset://` paths in `project.yaml` name a file inside a Code Ocean data asset. Resolving them through the
  Code Ocean API is planned. Until then the engine reports these tables, and parquet tables, as unsupported.
