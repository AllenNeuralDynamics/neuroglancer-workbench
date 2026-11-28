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
- [ ] **Coregistered cells in 3D:** R1's precomputed meshes are published (2026-11-27), so `type_query` with
      `ophys_tier in high|medium` shows their meshes in a 3D panel. Left: a `layout: 3d` view preset and a
      `coreg_cells_3d` example ([docs/meshes.md](../../docs/meshes.md)).
- [ ] **Publish `cell_type_properties` for each new release:** `ngw project properties p3 cell_type_properties
      --key <mouse> --upload` (needs write access to `aind-open-data`); rerun when the typing changes.
- [ ] **Kit `cell_query` camera:** use `center: selection` there too (changes `hcr_ctl` goldens).
