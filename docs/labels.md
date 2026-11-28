# Cell labels for Neuroglancer: where they are made, stored and versioned

Status: plan (2026-11-28). Covers the [hcr-neuroglancer-precompute](https://github.com/AllenNeuralDynamics/hcr-neuroglancer-precompute)
capsule, the label-producing capsules (ROI classifier, cell typing, coregistration), the
[hcr-data-packaging](https://github.com/AllenNeuralDynamics/hcr-data-packaging) release, and this workbench.

## The problem

A round's cell masks exist from segmentation, but its labels arrive over weeks:

| When | Label | Producer (asset) |
|---|---|---|
| With segmentation | spot counts per gene, volume | HCR pipeline (processed round) |
| Days later | ROI class (`good`, `bad_ok`, `bad`, `merged`) | 3D ROI classifier (`*_HCR-ROI-label_*`) |
| Weeks later | z-stack and ophys coregistration ids, match tier | CTL coreg id-map, FOV-direct (`*_fov-direct-coreg_*`) |
| Months later, revised | class, subclass, subtype; MapMyCells types | cell typing (`*_cell-typing_*`), several iterations |

Neuroglancer filters cells through **segment properties**: a `neuroglancer_segment_properties` JSON listing ids
with labels, tags and numbers. It has two constraints:
- **One queryable property map per layer.** Two maps with different id sets give 0 matches. Several sources
  must be merged into one file before display (checked headless, 2026-11-27).
- **The browser must read it by URL.** Public S3 works; Code Ocean's internal bucket and local files don't.
  Local files work only through a local server, such as the live viewer.

## Principles

1. **Tables are the source of truth; properties are a view.** Each producer keeps its per-cell table in its
   own captured asset, with `processing.json`. A properties file is derived from tables in seconds, so it is
   never the only copy of a label.
2. **Never mutate an asset after the fact.** Labels that arrive later don't get written into the processed
   round. A new iteration is a new asset: nothing is overwritten, every version stays reproducible, and
   provenance is honest. The capsule's role can't delete anyway.
3. **Key everything by R1 `cell_id`.** Masks in every round carry R1's ids, so one label file applies to every
   round's layer.
4. **Packs choose versions, by pin.** Discovery and pins in a pack decide which ROI-label, typing and coreg
   assets a view uses. Showing an older typing means changing a pin, not overwriting data.
5. **Merge at the edge.** Because of the one-map limit, the file a layer shows is a *bundle*: the base labels
   plus the chosen producers' labels, merged over the union of ids. Bundles are cheap and content-addressed
   (named by a hash of their inputs), so iterations coexist and none are overwritten.

## Three tiers

```mermaid
flowchart LR
  S[Segmentation] --> G["Tier 0: geometry + base labels<br/>processed round /neuroglancer_precomputed/"]
  R[ROI classifier asset] --> P1["Tier 1: producer tables<br/>(+ optional properties file)"]
  T[Cell-typing asset v1, v2…] --> P1
  C[Coreg / FOV-direct assets] --> P1
  G --> B["Tier 2: bundle = base + pinned producers<br/>one property map, content-hashed"]
  P1 --> B
  B --> L[Live viewer: served locally]
  B --> X[Release asset: published, public]
```

### Tier 0: geometry and base labels (immutable, in the processed round)

- **What:** the precomputed volume (pyramid), meshes of every cell, and base properties from data *inside* the
  processed round only: spot counts per gene and `volume_l0_vox`.
- **Where:** `<round>/neuroglancer_precomputed/segmentation_mask_l2/`, written by hcr-neuroglancer-precompute.
  Like `cell_body_segmentation/`, it derives only from the round, so it never needs updating. A new
  segmentation means a new processed asset anyway.
- **When:** a pipeline step right after segmentation for R1, and after R2R for warped rounds. Until then, run
  the capsule by hand.
- **Change from today:** the capsule's `--roi_labels` (ROI tags in the base labels) and `--properties_only`
  (rewriting a published round's labels) break principle 2. Keep them only to bootstrap rounds that predate
  the pipeline step (839909, 788406 R1 were made this way). New rounds get base labels only.

### Tier 1: producer labels (immutable, one asset per iteration)

- **What:** each producer's own per-cell table, already in its asset today (`*_roi_quality_proba.parquet`,
  `cell_typing_table.csv`, MapMyCells `basic_results.csv`, `*_coreg_id_mapping_table.csv`, FOV-direct
  `*_hcr_cells.csv`).
- **Optional:** the producer also writes `neuroglancer/segment_properties/info` from that table with a shared
  helper (the capsule's `properties.build` moved into a small library), with property ids prefixed by
  producer (`roi_*`, `type_*`, `ophys_*`). It's useful when the asset is public; otherwise the bundle builder
  reads the table directly.
- **Versions:** a new typing run is a new `*_cell-typing_<ts>` asset. Nothing downstream is rewritten until a
  pack or release pins it.

### Tier 2: bundles (derived views, content-addressed)

- **What:** one `neuroglancer_segment_properties` file: tier-0 base labels plus the pinned tier-1 labels,
  merged over the union of R1 ids. Its id is a hash of its inputs (asset names and builder version), and a
  `provenance.json` next to it lists them.
- **Built by:** the workbench (`ngw project properties`, extended to merge sources) for working views, and
  hcr-data-packaging for releases.
- **Where:**
  - **Working views:** the local cache (`.cache/ngw-properties/<pack>/<hash>/info`), served by the live
    viewer. Nothing is published, and iterating is free.
  - **Shared views:** the release. hcr-data-packaging already joins every label source per cell, versions
    the result as `openscope_hcr-release_<ts>` on public `aind-open-data`, and records its inputs. It should
    also write `neuroglancer/segment_properties/info` from its per-cell annotation table. A shared link then
    pins a release, and older releases keep working.
  - **Between releases** (sharing a draft): a scratch prefix such as `s3://aind-scratch-data/ngw-bundles/<hash>/`
    (needs a write role). It's disposable and never the source of truth.
- **In a view:** the bundle is the layer's only property map. The volume's own `properties` subsource is turned
  off, which the workbench's segmentation block already does for `properties:` assets.

## What this means for current work

| Item | Today | Plan |
|---|---|---|
| 839909, 788406 R1 precompute | base + ROI tags in the round | Keep (bootstrap). Don't relabel in place |
| P3 `cell_type_properties` | planned under `<R1>/neuroglancer_precomputed/properties/p3/` | Point it at the release bundle (`{derived_assets.hcr_release}/neuroglancer/segment_properties`); build locally until the release writes it |
| Capsule `--roi_labels`, `--properties_only` | in the capsule | Mark as bootstrap-only in the README; default new runs to base labels |
| Release (hcr-data-packaging) | AnnData + CSVs | Add the bundle writer (same helper), one property per annotation column |
| Typing iterations | overwrite risk | New asset per run; packs and releases pin |
| Sage (788406) | typing and coreg in internal assets | Local bundle from tables (cache); public once a release exists |

## Development steps

- [ ] Move `properties.build` into a small shared library (e.g. `aind-ng-properties`): table → properties, a
      merge of several maps over the union of ids, prefixing, and a content hash. Use it in the capsule, the
      workbench and hcr-data-packaging.
- [ ] Workbench: a `bundle` spec on a `segment_properties` asset, listing its sources (tables or published
      properties) and how to label them; build into the cache and serve it from the live viewer; `--upload`
      only to a configured scratch or release location.
- [ ] hcr-data-packaging: write `neuroglancer/segment_properties/info` (plus `provenance.json`) from the per-cell
      annotation table.
- [ ] P3 pack: point `cell_type_properties` at the release bundle; keep the local build as the fallback.
- [ ] Capsule: document `--roi_labels` and `--properties_only` as bootstrap-only; add the capsule to the HCR
      pipeline after segmentation (R1) and R2R (other rounds).
- [ ] Pipeline-produced assets (ROI classifier, typing): optional tier-1 properties once the library exists.

## Open questions

- **A public home for draft bundles** (`aind-scratch-data`, or a small captured asset per bundle); and which role
  writes it.
- **DocDB:** should releases tag the bundle so `ngw project inspect` can find it?
- **Ids not in R1:** if segmentation is ever redone per round, labels need a round key.
