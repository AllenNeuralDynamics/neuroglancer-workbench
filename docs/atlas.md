# Link atlas

The link atlas indexes a/ND datasets that have Neuroglancer views and draws them as a map. Each point is a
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
| **links** | One anonymous `ListObjectsV2` per asset (plus `image_atlas_alignment/` and `image_tile_fusing/fused/` when present; a recursive listing for MRI and templates), the best view's state JSON, and the NIfTI volumes of synthesized MRI and template views | `links.parquet` | Assets not yet indexed; failures retry |
| **features** | Small files only: OME metadata, SmartSPIM count tables, HCR manifests and summary tables, one 2 KB byte range for HCR cell counts, exaSPIM soma tables (~0.5 MB), and one coarse pyramid level per thumbnail channel (NIfTI volumes come from the cache) | `features.parquet`, `site/thumbs/*.png` | Missing rows, rows from an older `VERSION`, rows with errors |
| **embed** | The three tables | `atlas.parquet`, `site/index.html` | Always recomputed (seconds) |

Long stages save every 250 assets, so an interrupted run keeps its work. Metadata reads go through the shared
cache (`.cache/s3/...`). Zarr chunks for thumbnails are not cached; the PNGs are.

## Families

A family is a DocDB filter (mostly on the name) with its own S3 layout. Add one in
`atlas/catalog.py:FAMILIES`, synthesize its view in `atlas/links.py:_synthesize` if it saves none, then give it
features in `atlas/features.py:extract`.

| Family | DocDB filter | Views found on S3 (checked 2026-11-30) |
|---|---|---|
| `smartspim` | `^SmartSPIM_.*_stitched_` (~5,200 assets, 45 projects) | `neuroglancer_config.json` (fused channels) at the root of nearly all; newer ones also have `image_atlas_alignment/neuroglancer_config.json` with the CCF parcellation, which ranks first |
| `hcr` | `^HCR_.*_processed_` (~790 assets, 86 mice) | Mostly QC views: `radially_corrected_neuroglancer.json`, `camera_aligned_neuroglancer.json`, stitching and `cc_ng_*` crosstalk. Only ~135 have fused volumes; those without `fused_ng.json` get a **synthesized** fused view (a layer per channel, named by gene, with contrast from the data) |
| `exaspim` | `^exaSPIM_.*_fusion_` (78 assets, 65 with a view) | None saved. A **synthesized** view of the top-level `fused.zarr` (else `fused-denoised.zarr`); the rest hold only metadata or an old `octree/` |
| `mri` | `^[0-9]+_.*_processed_` with modality `MRI` (4 assets) | None saved. A **synthesized** 4-panel view of the scans under `NIfTI/` (`nifti://`): the largest scan (the anatomical one, 100 µm) is shown, the others are hidden layers; scout slices (`subvol`) are skipped. Raw scans are scanner files |
| `template` | `^KimLab-DevCCF` (2 assets) | None saved. A **synthesized** view of the coarsest resolution (50 µm): the average template or T2 shown first, other contrasts hidden, integer annotation volumes as segmentation layers |

NIfTI views read each volume whole (Neuroglancer does too), so files over 50 MB are skipped. Their position is the
volume centre from the sform (else qform), as Neuroglancer computes it. Synthesized views of exaSPIM and NIfTI
volumes set contrast from the 10th–99.9th percentile of non-zero values, because their background or tissue fills
the top of the histogram (HCR keeps the 1st–99.5th).

Views are ranked: atlas, fused and volume views first, then tile, spot and crosstalk QC views. The best view is
the point's link; the others are listed in the side panel. Raw assets are not indexed (their processed child is
the one to open). The page shows the newest processing of each acquisition by default; unticking the filter shows
reprocessings too.

Checked and not included (2026-12-01, every MRI, EM, BARseq/MAPseq and MERFISH record in DocDB listed in full;
none has a saved Neuroglancer view):

- **V1DD EM:** the two assets on `aind-open-data` hold materialization tables (Parquet, feather). The volumes
  and segmentation live in the connectomics service their metadata names, `global.em.brain.allentech.org/v1dd`.
- **BARseq / MAPseq:** MATLAB, R data, CSV and reports; no images. Cells could become points if the tables hold
  CCF coordinates.
- **MERFISH:** expression matrices (`h5ad`), plus TIFFs in one asset that would need converting.
- `CCF-templates-resampled`: its label volumes are int64, which Neuroglancer can't show.

## Features

| Block | Fields | Source |
|---|---|---|
| **A · identity** | family, project, labelled class and driver line (from the genotype), injection targets, age at acquisition | DocDB |
| **B · scale** | log voxel size, log imaged volume, channels, labelled cells, spots, segmentation and annotation layers, pipeline stages present, scale tier (synapse → whole brain) | best view, OME metadata, family tables |
| **C · content** | SmartSPIM: fraction of counted cells per CCF major division (Isocortex, OLF, HPF, … ). HCR: genes probed. exaSPIM: detected somas | `image_cell_quantification/*/cell_count_by_region.csv` with the Allen ontology; `processing_manifest.json`; `soma_detection/soma_locations_ccf.csv` |
| **D · appearance** | 12-bin radial power spectrum (texture and scale), 8-bin intensity histogram of tissue, tissue fraction, aspect ratio | the thumbnail's projection |

- **Labelled class** comes from the Cre driver in the genotype: `Slc32a1`, `Gad2`, `Sst`, `Pvalb`, `Vip`, … →
  inhibitory (including striatal `Drd1`, `Drd2`, `Adora2a`); `Slc17a7`, `Rorb`, `Cux2`, `Emx1`, … →
  excitatory; `Dbh`, `Th`, `Slc6a3`, `Chat`, … → neuromodulatory; `Snap25` → pan-neuronal; `Fos` →
  activity-tagged. Transgenes without Cre count too (`VGAT-ChR2-YFP` → inhibitory). Reporters without a driver
  (`Ai14`, `RCL-H2B-GFP`) are `reporter-only`: their cells are labelled by injected Cre. `wt/wt` → wild-type.
  For HCR this separates mice with GFP in inhibitory and in excitatory neurons. The class is derived when
  layouts are computed, so rule changes (`atlas/catalog.py:CLASS_RULES`) need only `ngw atlas embed`.
- **Cells:** SmartSPIM sums the counted cells over quantified channels. HCR uses the highest `cell_id` in
  `unmixed_cell_by_gene.csv` (cells with spots), read from the file's last 2 KB. exaSPIM counts the rows of its
  soma table (sparse labelling: thousands of cells per brain).
- **Spots:** HCR sums `kept_spots` over genes in the unmixing summary tables (`round_-1` is skipped; it repeats
  the round with placeholder gene names).
- **Thumbnails** read the coarsest pyramid level whose longer side is at least 64 px (SmartSPIM level 7, about
  130 KB per channel; HCR level 6, about 1 MB). They show a z maximum projection of up to three channels (405 nm
  is skipped when others exist), in the standard channel palette. Older SmartSPIM fused stores stop at fine
  levels (hundreds of chunks), so their thumbnails come from the CCF-registered pyramid
  (`image_atlas_alignment/<channel>/OMEZarr/image.zarr`; `thumb_space: ccf`). MRI and template thumbnails are
  the central section of the main volume (a projection would show only the skull).

## Layouts

Categorical fields are one-hot groups kept as 0/1 and weighted per group. Any two different values of a group are
then the same distance apart, however rare they are; values held by fewer than 15 datasets share an "other" column.
Numeric blocks (B, D) are standardised (missing values take the column mean) and weighted by `1/sqrt(width)`.
Layouts reduce to 2D with UMAP (`[atlas]` extra) or PCA.

Datasets with identical rows are reduced once and then packed in a small disc around their shared point. This is
common in metadata: 5,768 datasets have only 423 distinct metadata rows.

| Layout | Blocks (weight) | UMAP |
|---|---|---|
| all | family (0.5), metadata, scale, appearance | 100 neighbours, min_dist 0.3 |
| metadata | family (1.5), project, labelled class, driver line, injection targets (0.7) | 100 neighbours, min_dist 0.5 |
| appearance | D (datasets with thumbnails only) | 15 neighbours, min_dist 0.15 |
| scale | Not a projection: x = log voxel size, y = log imaged volume | – |

In `scale`, datasets sharing a voxel size (to 0.01 in log10) spread in x by acquisition date, oldest left. Each band
is `0.02·sqrt(n)` log units wide, up to 0.3: big groups become visible bands, single datasets stay put. The axes are
fixed (`embed.SCALE_AXES`: voxel 1 nm – 300 µm, volume 10³ – 10¹⁴ µm³), so the plot reads as the synapse → whole
brain continuum and keeps its meaning as families are added. The page draws decade ticks, x bands for what a voxel
resolves (synapses, cells and spots, cell bodies, regions) and y bands for the scale tiers (cell, circuit, region,
whole brain, as volumes of cubes with the tier's side).

**PLACE (checked 2026-12-01).** PLACE is 408 HCR-named assets from 20 mice (`HCR_<mouse>[-s<slice>-ls<n>|-r<n>]_…`),
so the `hcr` family already holds them.
- **Views:** 66 have a fused `fused_ng.json`, at 0.23 µm in xy and 0.9 µm in z. The newer ones read
  `image_tile_fusing/fused_rhapso/` and older ones `fusion/ch_*`. 180 have only tile QC views (no fused data on S3),
  and 87 hold only metadata.
- **Saved views:** they have no camera position; opened through the workbench they are centred and fit.
- **Metadata gaps:**
  - The expansion factor isn't recorded, so the atlas hardcodes 16× (`embed.EXPANSION`). Voxel sizes and extents
    are divided by it at embed time (6–15 nm voxels in tissue), which puts PLACE in the synapse band. Changing the
    factor needs only `ngw atlas embed`.
  - Protein targets are placeholders (`gene_0`…).
  - Saved PLACE states end store URLs with `/`; the atlas strips it, since otherwise `…zarr//.zattrs` returns 404
    and the extent is lost.

**How these were chosen (2026-12-01).** The scores are, for each dataset, the share of its 15 nearest map
neighbours that have the same project, labelled class or driver line.

- **Metadata before:** rare categories blown up by standardisation, age as a continuous column, and UMAP over
  thousands of exact duplicates. That scattered it into 116 tiny islands with no global structure.
- **Metadata now:** it forms territories per labelled class, with project sub-clusters inside them.
- **Content dropped:**
  - The CCF fingerprint barely structures the map. Its neighbours share a project 35% of the time, against 22% by
    chance; nearly every brain has the same dominant division.
  - Filling missing fingerprints and gene panels with the mean split SmartSPIM in two.
  - Block C is still computed and shown on the page, just not used in layouts.
- **all:** with family down-weighted it is one connected map. Neighbours share a project 82% of the time (76%
  before) and a labelled class 94% (73% before).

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
- More families: V1DD EM (needs the connectomics service's volume and segmentation addresses, and whether they
  need credentials), BARseq/MAPseq cells as points on the CCF (if the tables hold CCF coordinates), MERFISH.
- exaSPIM somas per CCF division (the soma table is in CCF µm), like the SmartSPIM fingerprint.
- HCR cell-type composition from cell-by-gene tables; a pretrained image model for block D.
- A nightly Code Ocean capsule that runs `ngw atlas build` and captures the tables as a derived asset.
