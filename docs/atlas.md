# Link atlas

The link atlas indexes AIND datasets that have Neuroglancer views and draws them as a map. Each point is a
dataset (one asset), placed by its features. Hovering shows a thumbnail and the key facts; clicking lists every
view of the dataset and opens the best one in Neuroglancer.

```bash
uv sync --extra atlas            # UMAP; without it, layouts fall back to PCA
uv run ngw atlas build           # all stages; reruns only fetch what is new
uv run ngw atlas serve --open    # http://127.0.0.1:8770/
```

The commands `ngw atlas index`, `features` and `embed` run single stages. `--families hcr` restricts to one
family, `--limit N` takes the first N assets per family, `--no-thumbs` skips images, and `--full` redoes
everything. Output goes to `<cache>/ngw-atlas/` (the workspace cache; `--out` to change it).

## Stages

```mermaid
flowchart LR
  A[DocDB aggregate] -->|assets.parquet| B[S3 listing per asset]
  B -->|links.parquet| C[features + thumbnails]
  C -->|features.parquet| D[layouts]
  D -->|atlas.parquet| E[site/index.html]
```

| Stage | Reads | Writes | Incremental by |
|---|---|---|---|
| **catalog** | One DocDB aggregation per family (public `…/v2/metadata_index/data_assets/aggregate`, no credentials), projecting identity, subject, genotype, project and injections | `assets.parquet` | `_last_modified` newer than the newest held (asset names are immutable) |
| **links** | One anonymous `ListObjectsV2` per asset (plus `image_atlas_alignment/` and `image_tile_fusing/fused/` when present) and the best view's state JSON | `links.parquet` | Assets not yet indexed; failures retry |
| **features** | Small files only: OME metadata, SmartSPIM count tables, HCR manifests and summary tables, one 2 KB byte range for HCR cell counts, and one coarse pyramid level per thumbnail channel | `features.parquet`, `site/thumbs/*.png` | Missing rows, rows from an older `VERSION`, rows with errors |
| **embed** | The three tables | `atlas.parquet`, `site/index.html` | Always recomputed (seconds) |

Long stages save every 250 assets, so an interrupted run keeps its work. Metadata reads go through the shared
cache (`.cache/s3/...`). Zarr chunks for thumbnails are not cached; the PNGs are.

## Families

A family is a DocDB name filter with its own S3 layout. Add one in `atlas/catalog.py:FAMILIES`, then give it
features in `atlas/features.py:extract`.

| Family | DocDB filter | Views found on S3 (checked 2026-11-30) |
|---|---|---|
| `smartspim` | `^SmartSPIM_.*_stitched_` (~5,200 assets, 45 projects) | `neuroglancer_config.json` (fused channels) at the root of nearly all; newer ones also have `image_atlas_alignment/neuroglancer_config.json` with the CCF parcellation, which ranks first |
| `hcr` | `^HCR_.*_processed_` (~790 assets, 86 mice) | Mostly QC views: `radially_corrected_neuroglancer.json`, `camera_aligned_neuroglancer.json`, stitching and `cc_ng_*` crosstalk. Only ~135 have fused volumes; those without `fused_ng.json` get a **synthesized** fused view (a layer per channel, named by gene, with contrast from the data) |

Views are ranked: atlas and fused views first, then tile, spot and crosstalk QC views. The best view is the
point's link; the others are listed in the side panel. Raw assets are not indexed (their processed child is the
one to open). The page shows the newest processing of each acquisition by default; unticking the filter shows
reprocessings too.

Not yet included: exaSPIM (no saved views; ~25 assets have `fused.zarr`, so views can be synthesized), MRI
(NIfTI), V1DD EM (volumes outside `aind-open-data`), BARseq and MERFISH (tables only).

## Features

| Block | Fields | Source |
|---|---|---|
| **A · identity** | family, project, labelled class and driver line (from the genotype), injection targets, age at acquisition | DocDB |
| **B · scale** | log voxel size, log imaged volume, channels, labelled cells, spots, segmentation and annotation layers, pipeline stages present, scale tier (synapse → whole brain) | best view, OME metadata, family tables |
| **C · content** | SmartSPIM: fraction of counted cells per CCF major division (Isocortex, OLF, HPF, … ). HCR: genes probed | `image_cell_quantification/*/cell_count_by_region.csv` with the Allen ontology; `processing_manifest.json` |
| **D · appearance** | 12-bin radial power spectrum (texture and scale), 8-bin intensity histogram of tissue, tissue fraction, aspect ratio | the thumbnail's projection |

- **Labelled class** comes from the Cre driver in the genotype: `Slc32a1`, `Gad2`, `Sst`, `Pvalb`, `Vip`, … →
  inhibitory (including striatal `Drd1`, `Drd2`, `Adora2a`); `Slc17a7`, `Rorb`, `Cux2`, `Emx1`, … →
  excitatory; `Dbh`, `Th`, `Slc6a3`, `Chat`, … → neuromodulatory; `Snap25` → pan-neuronal; `Fos` →
  activity-tagged. Transgenes without Cre count too (`VGAT-ChR2-YFP` → inhibitory). Reporters without a driver
  (`Ai14`, `RCL-H2B-GFP`) are `reporter-only`: their cells are labelled by injected Cre. `wt/wt` → wild-type.
  For HCR this separates mice with GFP in inhibitory and in excitatory neurons. The class is derived when
  layouts are computed, so rule changes (`atlas/catalog.py:CLASS_RULES`) need only `ngw atlas embed`.
- **Cells:** SmartSPIM sums the counted cells over quantified channels. HCR uses the highest `cell_id` in
  `unmixed_cell_by_gene.csv` (cells with spots), read from the file's last 2 KB.
- **Spots:** HCR sums `kept_spots` over genes in the unmixing summary tables (`round_-1` is skipped; it repeats
  the round with placeholder gene names).
- **Thumbnails** read the coarsest pyramid level whose longer side is at least 64 px (SmartSPIM level 7, about
  130 KB per channel; HCR level 6, about 1 MB). They show a z maximum projection of up to three channels (405 nm
  is skipped when others exist), in the standard channel palette. Older SmartSPIM fused stores stop at fine
  levels (hundreds of chunks), so their thumbnails come from the CCF-registered pyramid
  (`image_atlas_alignment/<channel>/OMEZarr/image.zarr`; `thumb_space: ccf`).

## Layouts

Each layout standardises its blocks (missing values take the column mean) and weights each block by
`1/sqrt(width)`, then reduces to 2D with UMAP (`[atlas]` extra) or PCA.

| Layout | Blocks |
|---|---|
| all | A + B + C + D |
| content | A + B + C |
| metadata | A |
| appearance | D (datasets with thumbnails only) |
| scale | Not a projection: x = log voxel size, y = log imaged volume |

## Page

`site/index.html` is one file with the atlas inlined (it also opens from `file://`), plus `site/thumbs/`. It has:
layout and colour-by selectors (family, project, labelled cells, driver, scale, best view, mouse, species); a
search box (name, mouse, genes, genotype, injections); filters for the newest processing and for thumbnails; a
clickable legend that hides categories; pan, zoom and double-click to reset.

The same page is the **Atlas tab of the workbench app** (`ngw app`). The app renders it from `site/atlas.json`
with the current template, so page changes need no rebuild. Embedded, *Open in viewer* and the view links send
the link to the app (`postMessage`), which loads it in the live viewer and switches to the Viewer tab.

## Next

- MCP tools are in: `find_datasets` (search, filters, `sort_by`), `similar_datasets` (map neighbours) and
  `open_dataset`; the app's assistant uses them.
- The chat panel beside the viewer and atlas tabs; `open_viewer` could return the app's address.
- More families: exaSPIM (synthesized views), MRI, EM, BARseq/MERFISH points.
- HCR cell-type composition from cell-by-gene tables; a pretrained image model for block D.
- A nightly Code Ocean capsule that runs `ngw atlas build` and captures the tables as a derived asset.
