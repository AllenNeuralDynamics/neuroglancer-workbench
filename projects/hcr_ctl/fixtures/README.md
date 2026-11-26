# hcr_ctl fixtures

Small, public metadata files copied from real assets so offline tests (tier 2) can render recipes
without network access. No image or label data.

| File | Source (`s3://aind-open-data/HCR_800792_2026-03-18_13-00-00_processed_2026-07-15_23-36-04/…`) |
|---|---|
| `800792_R2/processing_manifest.json` | `processing_manifest.json` |
| `800792_R2/fused_ng.json` | `fused_ng.json` |
| `800792_R2/segmentation_mask.zarr.0.zarray.json` | `cell_body_segmentation/segmentation_mask.zarr/0/.zarray` |
| `800792_R2/segmentation_mask_orig_res.zarr.zattrs.json` | `cell_body_segmentation/segmentation_mask_orig_res.zarr/.zattrs` |

`ngw project inspect` (planned) will regenerate these. The data-contract tier will flag drift between
these files and the live assets.
