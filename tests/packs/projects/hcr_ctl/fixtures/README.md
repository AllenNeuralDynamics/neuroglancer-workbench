# hcr_ctl fixtures

Small copies of real metadata so tier-2 contract tests render every recipe example offline. They include no
image or label data.

- **`data/`** uses the same layout as the shared cache: `s3/<bucket>/<key>` and `https/<host>/<path>`. A
  recipe reads exactly the files it would read online.
- **`golden/<recipe>-<n>.json`** is the rendered state and warnings of example `n`. Review changes to these
  files like code.

| File under `data/` | What it is |
|---|---|
| `https/raw.githubusercontent.com/…/mice/800792.json` | Catalog record of mouse 800792 (rounds, derived assets) |
| `s3/aind-open-data/HCR_800792_2026-03-12_…/processing_manifest.json` | R1 manifest (wavelength → gene) |
| `s3/aind-open-data/HCR_800792_2026-03-18_…/processing_manifest.json` | R2 manifest |
| `s3/…/image_tile_fusing/fused/channel_405.zarr/.zattrs` (R1, R2) | OME metadata of the 405 channel; gives each round's grid |
| `s3/…/image_tile_fusing/fused/channel_405.zarr/0/.zarray` (R1, R2) | Level-0 shape; centres views that set no camera on the volume |
| `s3/…/cell_body_segmentation/segmentation_mask_orig_res.zarr/.zattrs` (R2) | Level-2 mask OME metadata (R1's level-2 mask is a bare array, so it has none) |
| `co-asset/HCR_800792_…_HCR-ROI-label_…/800792_roi_quality_proba.parquet` | ROI-classifier probabilities cut to 10 cells (at least two of each class, plus cells 14 and 59012) |
| `s3/…/image_spot_spectral_unmixing/unmixed_cell_by_gene.csv` (R1, R2) | Cell-by-gene tables cut to cells 1, 4, 6, 14 and 59012 |

The other channels' metadata and chunks are left out on purpose. The hcr presets use fixed contrast windows, so
renders need no chunks; a preset with percentile auto-contrast would fall back to its `fallback_range`, with a
warning.

To refresh or extend the fixtures, run this from the repository root:

```bash
uv run ngw project fetch-fixture hcr_ctl <s3:// or https:// URL>... [--rows cell_id=1,4,6,14,59012]
uv run pytest projects/hcr_ctl --ngw-update-golden   # then review the golden diff
```
