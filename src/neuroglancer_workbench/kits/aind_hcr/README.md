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
