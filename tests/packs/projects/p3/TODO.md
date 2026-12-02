# P3 pack: next recipes and ideas

Recipes and features discussed during onboarding (2026-11-26) and not built yet, roughly in priority order.

- [ ] **`ophys_roi`: take me to the HCR cell of an ophys ROI.** Params: session (date), plane, fov_id. Read
      `HCR_<mouse>_ophys_hcr_coreg.csv` from the release, look up `hcr_id`, and show it in every round
      (like `cell_passport`) with its type and tier. The join is `fov_id` = the ROI's row in `dff.h5`.
- [ ] **`coreg_cells`: all ophys-matched cells**, coloured by subclass or match tier, with a per-plane filter and
      points. `type_query` with `ophys_tier in high|medium` covers most of this today.
- [ ] **Type-aware `cell_passport`:** one cell across R1–R3, with its type, subtype, gene counts and ophys
      ROIs in the legend.
- [ ] **Ophys planes in Neuroglancer:** convert the session's mean images and ROI masks (HDF5) to Zarr in a
      captured asset, registered into HCR space with the FOV-direct transforms, so an ophys plane can sit
      beside its HCR slab.
- [ ] **Cortical z-stack layers:** show the registered z-stack (TIFF → Zarr asset) with `czstack_id` links.
- [ ] **Response-coloured cells:** colour matched cells by an analysis result (e.g. omission Δ dF/F) from a
      table written by `p3_dev` analyses.
- [ ] **More mice:** 843000, 842971 and 853137 have FOV-direct assets but no typed release yet; the DocDB
      discovery here works for them once they have one.
- [ ] **Coregistered cells as meshes:** the 985 high/medium matches were meshed locally in 5 min (R1, level 2).
      The plan for published per-round meshes and 3D recipes is in [docs/meshes.md](../../docs/meshes.md).
- [ ] **Kit `cell_query` camera:** use `center: selection` there too (changes `hcr_ctl` goldens).
