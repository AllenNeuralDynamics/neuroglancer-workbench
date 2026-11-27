# p3 fixtures

Small copies of real metadata so tier-2 contract tests render every recipe example offline. They hold no image
or label data. The layout is the shared cache's: `s3/<bucket>/<key>` and `https/<host>/<path>`.

| File under `data/` | What it is |
|---|---|
| `https/api.allenneuraldynamics.org/v1/metadata_index/data_assets@q-…` | DocDB names of 839909's OpenScope assets (the discovery query) |
| `s3/aind-open-data/HCR_839909_…/processing_manifest.json` (R1, R2) | Round manifests (wavelength → gene) |
| `s3/…/image_tile_fusing/fused/channel_405.zarr/.zattrs`, `0/.zarray` (R1, R2) | 405 OME metadata and level-0 shape: each round's grid |
| `s3/…/cell_body_segmentation/segmentation_mask_orig_res.zarr/.zattrs` (R2) | Level-2 mask OME metadata |
| `s3/…/image_spot_spectral_unmixing/unmixed_cell_by_gene.csv` (R1, R2) | Cell-by-gene tables cut to the fixture cells |
| `s3/aind-open-data/openscope_hcr-release_2026-11-17_23-44-43/HCR_839909_cell_{metadata,by_gene}.csv` | Release tables cut to the fixture cells |

**Fixture cells:** 84, 124, 2312, 2471, 3836, 4253, 5303, 5388, 5413, 5672, 5869, 7225, 9251, 32671, 35524, 80767
and 81156. That is one or two of every subtype, Excitatory and Unassigned, with and without an ophys match. 81156
(Sst_only) has no spots, so no position, in R2.

To refresh:

```bash
uv run ngw project fetch-fixture p3 --discover 839909
uv run ngw project fetch-fixture p3 <round or release CSV URLs> --rows cell_id=84,124,2312,2471,3836,4253,5303,5388,5413,5672,5869,7225,9251,32671,35524,80767,81156
uv run pytest projects/p3 --ngw-update-golden   # then review the golden diff
```
