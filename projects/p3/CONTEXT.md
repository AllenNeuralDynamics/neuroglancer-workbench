# P3 (OpenScope): dataset context

Facts for recipe authors (people and coding agents), checked on 2026-11-26 against mouse 839909. Rerun
`ngw project inspect --pack p3` before relying on anything new. The HCR data model (rounds, masks, centroids,
grids) is the `aind.hcr` kit's; its checked facts are in [../hcr_ctl/CONTEXT.md](../hcr_ctl/CONTEXT.md). The
project's own analysis guide is `projects/p3/AGENTS.md` in the workstation repository.

## Subject and project

- **DocDB project:** `OpenScope` (all 73 of 839909's records). P3 mice are the OpenScope mice of Cell Types &
  Learning; the earlier panel and unmixing test mice are 837568-01/-02.
- **Genotype:** `Snap25-IRES2-Cre/wt;Oi4(TIT2L-jGCaMP8s-RiboL1-WPRE-ICL-IRES-tTA2-WPRE)/wt`, the same for every
  P3 mouse. GCaMP is pan-neuronal and ribosome-tethered, so every neuron in the ophys FOV can be imaged; cell types
  come only from HCR.
- **Modalities:** multiplane 2-photon ophys (9 sessions, 2026-02-20 → 04-29, planes VISp_0–3 and VISl_4–7), and
  HCR (3 rounds, 8 genes) of the same tissue.

## Datasets and discovery

- **Discovery:** `aind_docdb`, filtered to project `OpenScope`. It finds the three processed HCR rounds (they
  match the dataset catalog's) and the newest HCR release.
  - **The ROI-label asset is pinned:** it isn't tagged `OpenScope` in DocDB. The pin is the catalog's choice
    (`…_HCR-ROI-label_2026-08-26_07-02-47`).
  - **The release:** DocDB has three `openscope_hcr-release_*` assets; the newest (2026-11-17) is the first with
    FOV-direct ophys matches.
- **Rounds:** R1 GFP (488), Slc17a7 (561); R2 Calb2 (488), Npy (561), Pvalb (638); R3 Gad2 (488), Vip (561),
  Sst (638). 405 is Rn28s in every round. Same pipeline layout as `hcr_ctl`: fused channels, level-0 and level-2
  masks, `unmixed_cell_by_gene.csv`.

## The HCR release (`derived_assets.hcr_release`)

Public at `s3://aind-open-data/<release>/`; `HCR_<mouse>_cell_by_gene.h5ad` is its intended entry point. The pack
reads two CSVs:
- **`HCR_<mouse>_cell_metadata.csv`:** one row per HCR cell (84,278).
  - `roi_quality` + `roi_p_*`: the 3D ROI classifier (58,810 good, 9,384 bad_ok, 13,096 bad, 2,988 merged).
  - `cell_class` (59,892 Excitatory, 8,201 Inhibitory, 16,185 Unassigned), `cell_subclass` (Pvalb 2,895, Other
    2,150, Vip 1,586, Sst 1,570), `cell_subtype` and its silhouette: the inhibitory-GMM cell typing.
  - `ophys_tier` (high 579, medium 406, low 201), `ophys_plane`, `ophys_n_sessions`: FOV-direct matches to ophys
    ROIs. Use high and medium.
  - `czstack_id`: cortical z-stack co-registration (10,929 cells).
  - **`z/y/x_centroid` are not used:** they look like level-2 voxels and haven't been checked against the masks.
    Positions come from each round's `cell_centroids` (level-0, checked).
- **`HCR_<mouse>_cell_by_gene.csv`:** mixed (pre-unmixing) counts of all 8 genes, the counts the types were
  called on. Not the same as a round's unmixed counts.
- **`HCR_<mouse>_ophys_hcr_coreg.csv`** (not read yet): one row per ophys ROI and session (`session, plane,
  fov_id, hcr_id, tier, iou, …`); the join for "take me to the HCR cell of this ROI".

## The `typed_cells` table

A derived table per round: release metadata LEFT JOIN gene counts LEFT JOIN this round's first centroid per
cell. It is about 1 s to build, then cached as Parquet.
- **`subclass` and `cell_type` rename `Other` to `Lamp5`.** This is a project assumption: the panel has no Lamp5
  probe, and `Other` cells are inhibitory cells positive for none of Pvalb, Sst or Vip. `subtype` keeps the
  pipeline's names (`Other`, `Other_Npy`).
- **Blank positions:** cells with no spots in a round have no centroid there (3 of the 985 high/medium matched
  cells in R2). Masks still show them; points skip them with a note.

## Display conventions

- **Colours:** Lamp5 `#DB7B8A`, Vip `#A35BC3`, Sst `#FF9900`, Pvalb `#D7303A` (p3_dev `plot_subtypes`).
  Excitatory `#8C8C8C` and Unassigned `#D9D9D9` are lighter than the plots' greys (0.3, 0.7), which disappear on
  Neuroglancer's black.
- **Camera:** `cell_types` and `type_query` centre on the median position of the selected cells
  (`center: selection`). For ophys matches this is the imaged FOV region, near the top of the HCR section; the
  volume centre would show almost none of them.
- **Masks:** the level-2 mask (`mask_l2`), as for every overview (see the kit and `hcr_ctl` mask notes). Where
  the round has a precomputed copy (R1, from 2026-11-27), it loads that instead: a pyramid plus meshes.
- **Labels:** mask layers carry `cell_type_properties`: in the layer's segment list, `#Sst_Calb2`,
  `#ophys_high`, `#roi_good` or `Calb2>=20` find cells, and the label column shows the subtype.

## Checked renders (2026-11-26, live data)

- `cell_types` R1: Lamp5 2,150, Vip 1,586, Sst 1,570, Pvalb 2,895 masks in 4 s, matching the release counts.
- `type_query` R1 `subtype = Sst_Calb2, Calb2 >= 20` coloured by Calb2: 662 cells.
- `type_query` R2 `ophys_tier in high|medium` with points: 985 masks, 982 points. In a headless screenshot,
  points sit on their masks.
