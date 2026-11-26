# Cell Types & Learning — multi-round HCR: dataset context

Facts for recipe authors (people and coding agents). Each one was checked against real assets
on 2026-11-25. Re-check with `ngw project inspect` (planned) before relying on anything new.

## Datasets and locations

- **Discovery.** The [`ophys-mfish-dataset-catalog`](https://github.com/AllenNeuralDynamics/ophys-mfish-dataset-catalog)
  has one record per mouse, `mice/<mouse>.json`.
  - `rounds` maps `R1…Rn` to processed asset names. n varies by mouse: 3 for 839909, 5 for 747667, 6 for 800792.
  - `derived_assets` holds downstream assets (cell typing, spot parquet, coregistration).
- **Location.** Every processed round is public at `s3://aind-open-data/<asset>/` (anonymous reads).
- **Contents of one round** (checked on `HCR_800792_2026-03-18_13-00-00_processed_2026-07-15_23-36-04`):
  - `image_tile_fusing/fused/channel_<wl>.zarr` holds wavelengths 405, 488, 514, 561, 594 and 638.
  - `cell_body_segmentation/segmentation_mask.zarr` and `segmentation_mask_orig_res.zarr`.
  - `processing_manifest.json`.
  - Pipeline Neuroglancer states: `fused_ng.json`, `multichannel_spot_annotation_ng_link.json`,
    `camera_aligned_neuroglancer.json` and `radially_corrected_neuroglancer.json`.
- **Not the cross-round transforms:** `image_cross_image_alignment/` holds cross-*channel* (camera) alignment
  checks (`cc_ng_CH_488_CH_514*.json`).

## Formats and coordinates

- **Fused channels:** OME-Zarr with pyramid levels 0–6 and axes `t, c, z, y, x`.
  - Voxel size is 0.24505557964997545 µm in XY and 1.0 µm in Z.
  - The pipeline's Neuroglancer dimensions are `x, y, z, c', t`.
- **`segmentation_mask.zarr` (fused grid):**
  - A zarr v2 group holding only `0/`, with **no OME metadata**.
  - The array is uint32 with shape `(1, 1, Z, Y, X)` (800792 R2: `(1, 1, 1205, 9268, 9255)`), chunks
    `(1, 1, 128, 128, 128)`, blosc-lz4 and the `.` separator.
  - It is **single scale**. The same holds for 839909 R1.
- **`segmentation_mask_orig_res.zarr` (native segmentation grid):** OME 0.4, about 0.98 µm in XY and 1 µm in Z.
  It is also **single scale** in the rounds checked.
- **Implication:** whole-volume mask views at low zoom are slow until multiscale masks exist. Prefer `mask` for
  close-ups and `mask_orig_res` for overviews. This is tracked in the phase-1 issue: where do the multiscale masks
  live?
- **Cell ids:** the label value is the `cell_id`, which is only unique **within** a round. Cross-round identity is
  `match_id`.

## Entities and tables

- **Per-round centroids:** available, location to be published (`tables.cell_centroids`).
- **Cross-round match table:** long format, `match_id, round, cell_id, x_um, y_um, z_um, score`.
  Location to be published (`tables.round_matches`).
- **Per-round transforms into R1:** to be published (`transforms.round_to_reference`).
  - Neuroglancer can only apply **affine** layer transforms.

## Display conventions

- **Gene per channel:** `processing_manifest.json` → `gene_dict[<wl>].gene`. It differs per round; e.g. 800792 R2
  has 488 Ndnf, 514 Hpse, 561 Pthlh, 594 Chat, 638 Tac and 405 Rn28s.
- **Lab palette** (preset `hcr.default`): 488 `#2E8B57`, 514 `#D95F5F`, 561 `#3F78BF`, 594 `#33B5C5`,
  638 `#8A63B8`.
- **Pipeline styling** (preset `hcr.pipeline`, from `fused_ng.json`):
  - colours 488 `#00ff00`, 514 `#ff0000`, 561 `#0000ff`, 594 `#00ffff`, 638 `#ff00ff`, 405 white;
  - shader `emitRGB(color * normalized())` with invlerp range 90–1200;
  - layer names `CH_<wl>:<gene>`.

## Gotchas

- The catalog can register one processed name under two Code Ocean asset ids (see 839909 R1). S3 paths are
  unaffected.
- Reprocessed mice keep the previous epoch under `<mouse>-old` records. Always resolve through the catalog, never
  hard-code asset names.
