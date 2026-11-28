# Kit `aind.hcr`: multi-round HCR from the AIND HCR pipeline

Shared by every pack whose data is processed HCR rounds on `s3://aind-open-data` (`hcr_ctl`, `p3`). It
provides the data model (`kit.yaml`), the `hcr.*` presets, seven recipes and the `region_quality` review schema.
Packs add discovery, examples, context tables and project recipes. See the *Kits* section of
[docs/authoring-packs.md](../../../../docs/authoring-packs.md).

**Needs:** discovery `key: mouse` and `fields: [rounds, derived_assets]`. `rounds` maps `R1…Rn` to processed
asset names; `derived_assets.roi_classifier_3d` names the `HCR-ROI-label` asset (read from a local copy).

**Checked facts** (identity across rounds, centroid columns, mask levels, display conventions) are in
[projects/hcr_ctl/CONTEXT.md](../../../../projects/hcr_ctl/CONTEXT.md). They hold for every mouse processed by
the same pipeline version; check `processing.json` when a round's layout differs.

## Display principles

Defaults for every HCR view, in any pack. Apply them where they fit; a recipe that departs from one should say
why in its description. They come from checked views of 839909 and 788406 (2026-11-27/28).

- **Two panels (`xy-3d`):** a 2D slice for the channels and masks, and a 3D panel for the selected cells' meshes.
  The 3D panel turns slices off (`showSlices: false`), so it shows only meshes.
- **Draw a small set, list the rest hidden.** Show a focused selection by default (e.g. the ophys-coregistered
  cells: 316 inhibitory cells in 788406). Put the other cells of the layer in its segment list as hidden (`!id`
  in the state), so one click on the list's eye shows them all.
  - *Why:* meshes and masks of thousands of cells fill Neuroglancer's download queue and starve the 2D data.
    With 8,100 cells drawn, neither the masks nor the fine 405 levels loaded in 150 s; with 316, the view was
    ready in 14 s.
- **Exclude `roi_bad` by default** (3D ROI classifier). Keep `bad_ok` and `merged`, but expect merged ROIs to
  give oversized meshes; offer `#roi_merged` to check them.
- **Masks from the precomputed copy** where published (`mask_l2` ? `mask_precomputed`): a pyramid for overviews
  and meshes for 3D. They are level-2 (~1 ?m), so outlines look blocky when zoomed in; for close-ups add the
  level-0 `mask` as a hidden layer.
- **The 405 channel visible underneath** as the reference. Neuroglancer picks the image level from the zoom, so
  zooming in reaches level 0 (0.25 ?m) by itself.
  - When it seems stuck at a coarse level, too many cells are drawn (see above); the view's coordinate scale
    isn't the cause.
- **View coordinates on the fused level-0 grid** (0.25 ?m in XY), so positions read as level-0 voxels, the same
  units as the cell-by-gene tables' `z, y, x`.
- **Centre on the selection** (`center: selection`), not the volume centre.
- **Cell types:** colour by subclass with the P3 palette: Lamp5 `#DB7B8A`, Vip `#A35BC3`, Sst `#FF9900`,
  Pvalb `#D7303A`, Sncg `#2CA6A4`, Excitatory `#8C8C8C`. One layer per subclass, so number keys toggle them.
  - From MapMyCells results, keep the cortical classes (`06 CTX-CGE GABA`, `07 CTX-MGE GABA` for inhibitory
    cells). Drop calls in classes that don't belong in cortex (cerebellar, striatal, olfactory bulb; 153 of
    8,311 GABA calls in 788406).
- **Long states:** a view listing thousands of ids is 100 KB or more. Share it through the state store (short
  link) or a small HTML page that redirects to it, not by pasting it.

**Where the kit differs today** (to apply as packs settle):
- [ ] `base.view`/`hcr.overview` use a single `xy` panel; switch overviews to `xy-3d` once recipes default to
      small selections.
- [ ] The segmentation block can't list cells hidden yet (a `show_where`-style option that writes `!id`).
- [ ] `roi_bad` exclusion is up to each recipe's `where`; make it a kit default for cell views.
- [ ] Cell-typing (MapMyCells `basic_results.csv`, with `#` header lines) and the CTL coreg id-map aren't kit
      tables yet; they need CSV comment handling and a glob in `co-asset://` paths.
