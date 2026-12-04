"""The link atlas: an index of a/ND datasets with Neuroglancer views, placed by their features.

Stages, each writing a Parquet table under ``<cache>/ngw-atlas/``:

1. ``catalog`` (S0): candidate assets from DocDB, updated incrementally.
2. ``links`` (S1–S2): Neuroglancer state files found on S3, the best one per asset, and
   synthesized views where only the volumes exist.
3. ``features`` (S3): metadata, scale and content features; ``thumbs`` adds images.
4. ``embed`` (S4): 2D layouts of the feature blocks.

The page in ``neuroglancer_workbench.app`` draws the result.
"""
