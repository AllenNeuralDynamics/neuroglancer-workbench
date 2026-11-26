"""Region-review operations of the workbench session (mixed into :class:`Workbench`)."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from neuroglancer_workbench.engine import EngineError
from neuroglancer_workbench.engine.context import RenderContext
from neuroglancer_workbench.engine.discovery import discover
from neuroglancer_workbench.engine.sources import SourceError
from neuroglancer_workbench.packs import Pack
from neuroglancer_workbench.packs.templates import TemplateError
from neuroglancer_workbench.viewers import summarize

from .regions import ReviewError, check_labels, new_box, write_labels
from .session import Review, cells_in, default_reviewer, write_csv

STATUS_KEY = "ngw-review"
HOTKEY_ACTION = "ngw-review-label-{}"
DEFAULT_DEPTH_UM = 10.0
DEFAULT_SIZE_UM = 50.0


def has_review_layer(steps: Any) -> bool:  # noqa: ANN401
    """Whether recipe steps (at any depth) include a review layer.

    Parameters
    ----------
    steps : Any
        Build steps or any nested value.

    Returns
    -------
    bool
        True if a ``review_layer`` block is found.
    """
    if isinstance(steps, dict):
        return steps.get("block") == "review_layer" or any(map(has_review_layer, steps.values()))
    if isinstance(steps, list):
        return any(map(has_review_layer, steps))
    return False


def _matches(labels: dict[str, Any], where: dict[str, Any]) -> bool:
    """Whether a region's labels match a filter.

    Parameters
    ----------
    labels : dict
        Region labels.
    where : dict
        Field -> value or list of values (case-insensitive).

    Returns
    -------
    bool
        True if every field matches.
    """
    for name, wanted in where.items():
        options = wanted if isinstance(wanted, list) else [wanted]
        if str(labels.get(name)).lower() not in {str(o).lower() for o in options}:
            return False
    return True


class ReviewTools:
    """Review operations; expects the attributes and helpers of :class:`Workbench`."""

    _review: Review | None
    _hooked: Any
    review_dir: Path

    # --- starting ------------------------------------------------------------------------

    def start_review(
        self,
        project: str,
        params: dict[str, Any],
        recipe: str | None = None,
        reviewer: str | None = None,
        show: bool = True,
    ) -> dict[str, Any]:
        """Open a view with a review layer, resuming saved regions for the same review.

        Parameters
        ----------
        project : str
            Pack id.
        params : dict
            Recipe parameters (e.g. mouse and round).
        recipe : str or None
            Recipe with a review layer; defaults to the pack's first one.
        reviewer : str or None
            Who is reviewing; defaults to ``NGW_REVIEWER`` or the login name.
        show : bool
            Show it in the live viewer.

        Returns
        -------
        dict
            Review id, fields, hotkeys, regions resumed, where it's saved, and the view.

        Raises
        ------
        ReviewError
            If the pack has no review recipe or the recipe has no review layer.
        """
        pack = self.pack(project)
        if recipe is None:
            recipe = next((r.id for r in pack.recipes.values() if has_review_layer(r.build)), None)
            if recipe is None:
                raise ReviewError(f"project '{project}' has no recipe with a review layer")
        view = self._render(project, recipe, params)
        if not view.reviews:
            raise ReviewError(f"recipe '{recipe}' has no review layer")
        info = view.reviews[0]
        schema = pack.reviews[info["schema"]]
        variables = info["variables"]
        what = set(pack.project.variables) | {pack.project.discovery.key}
        review = Review(
            project,
            recipe,
            view.ran_with["params"],
            schema,
            info["layer"],
            reviewer or default_reviewer(),
            self.review_dir,
            variables=variables,
            identity={k: variables[k] for k in sorted(what) if k in view.ran_with["params"]},
        )
        warnings: list[str] = []
        review.grids = self._grids(pack, review, warnings)
        resumed = review.restore(review.layer_json(view.state))
        # Select the review layer so Ctrl+click draws with its tool straight away.
        view.state["selectedLayer"] = {"layer": review.layer, "visible": True}
        regions = review.regions(view.state)
        if regions and view.default_camera:
            # Resume where the reviewer left off rather than at the volume's centre.
            extra = len(view.state.get("dimensions", {})) - 3
            view.state["position"] = [*map(float, regions[-1].center), *([0.5] * extra)]
        with self._lock:
            out = self._present(view, show)
            self._review = review  # after _present, which ends any earlier review
            if show and self._live_current:
                self._hook_live()
        out["warnings"] += warnings
        fields = {n: f.values if f.type == "enum" else f.type for n, f in schema.fields.items()}
        out.update({
            "review": review.id,
            "layer": review.layer,
            "fields": fields,
            "hotkeys": {f"Alt+{i}": v for i, v in enumerate(review.hotkey_values(), start=1)},
            "resumed_regions": resumed,
            "saved_to": str(review.path("review.json")),
        })
        return out

    def _grids(
        self, pack: Pack, review: Review, warnings: list[str]
    ) -> dict[str, dict[str, float]]:
        """Look up the voxel size of each export grid of the review.

        Parameters
        ----------
        pack : Pack
            The pack.
        review : Review
            The review.
        warnings : list[str]
            Collects grids that can't be read.

        Returns
        -------
        dict[str, dict[str, float]]
            Grid name (``<asset>_l<level>``) -> µm per axis.
        """
        grids = {}
        for grid in review.schema.grids:
            name = f"{grid.asset}_l{grid.level}"
            try:
                grids[name] = self._review_ctx(pack, review).grid_voxel_size(grid)
            except (EngineError, SourceError, TemplateError) as err:
                warnings.append(f"no voxel bounds for {name}: {err}")
        return grids

    def _review_ctx(self, pack: Pack, review: Review) -> RenderContext:
        """Make a render context with the review's variables (e.g. its round).

        Parameters
        ----------
        pack : Pack
            The pack.
        review : Review
            The review.

        Returns
        -------
        RenderContext
            Context for asset, table and grid lookups.
        """
        spec = pack.project.discovery
        record = discover(self.source, spec, str(review.variables[spec.key]))
        return RenderContext(pack, self.source, record, review.variables)

    # --- editing -------------------------------------------------------------------------

    def _active(self) -> tuple[Review, dict[str, Any]]:
        """Return the active review and the current state.

        Returns
        -------
        tuple[Review, dict]
            Review and state.

        Raises
        ------
        ReviewError
            If no review is active.
        """
        with self._lock:
            if self._review is None:
                raise ReviewError("no review is active; call start_review first")
            return self._review, self.current_state()

    def _edit_review(self, change: Callable[[dict[str, Any], dict[str, Any], Review], Any]) -> Any:  # noqa: ANN401
        """Change the review layer of the current view and save the review.

        Parameters
        ----------
        change : Callable
            ``change(state, layer, review)`` edits ``layer`` in place and returns a result.

        Returns
        -------
        Any
            What ``change`` returned.
        """
        result: list[Any] = []

        def apply(state: dict[str, Any]) -> dict[str, Any]:
            """Apply the change to a state.

            Parameters
            ----------
            state : dict
                Current state.

            Returns
            -------
            dict
                The changed state.
            """
            result.append(change(state, review.layer_json(state), review))
            return state

        with self._lock:
            review, state = self._active()
            if self._live_current and self._viewer is not None:
                state = self._viewer.edit(apply)
                # Edits made from key handlers don't trigger change callbacks, so refresh here.
                self._viewer.set_status(STATUS_KEY, review.status(state))
            else:
                state = apply(copy.deepcopy(state))
                self._view.state = state
            review.save(state)
        return result[0]

    def mark_region(
        self,
        labels: dict[str, Any] | None = None,
        size_um: float | None = None,
        depth_um: float = DEFAULT_DEPTH_UM,
        center_um: list[float] | None = None,
    ) -> dict[str, Any]:
        """Add a box around the current view (or a given centre) and label it.

        Parameters
        ----------
        labels : dict or None
            Field -> value.
        size_um : float or None
            Box width and height; defaults to the current field of view.
        depth_um : float
            Box depth along z.
        center_um : list[float] or None
            ``[x, y, z]`` µm; defaults to the current position.

        Returns
        -------
        dict
            The new region's id and the review summary.

        Raises
        ------
        ReviewError
            If the schema doesn't allow boxes or the view has no position.
        """
        review, state = self._active()
        if "box" not in review.schema.geometry:
            raise ReviewError(f"schema '{review.schema.id}' doesn't allow boxes")
        checked = check_labels(labels or {}, review.schema)
        view = summarize(state)
        center = center_um or view["position_um"]
        if not center:
            raise ReviewError("the view has no position; give center_um")
        size = float(size_um or view.get("field_of_view_um") or DEFAULT_SIZE_UM)
        half = [size / 2, size / 2, depth_um / 2]
        box = new_box([c - h for c, h in zip(center, half)], [c + h for c, h in zip(center, half)])

        def add(_: dict[str, Any], layer: dict[str, Any], r: Review) -> str:
            """Append the labelled box.

            Parameters
            ----------
            _ : dict
                State (unused).
            layer : dict
                Review layer.
            r : Review
                Review.

            Returns
            -------
            str
                The box id.
            """
            write_labels(box, layer, r.schema, checked)
            layer.setdefault("annotations", []).append(box)
            return box["id"]

        region = self._edit_review(add)
        return {"region": region, "summary": self.review_summary()}

    def label_regions(
        self,
        labels: dict[str, Any],
        ids: list[str] | None = None,
        last: int | None = None,
    ) -> dict[str, Any]:
        """Label regions: by id, the last N drawn, or (by default) the one selected in the viewer.

        Parameters
        ----------
        labels : dict
            Field -> value; None clears a field.
        ids : list[str] or None
            Region ids.
        last : int or None
            Label the last N regions.

        Returns
        -------
        dict
            Ids labelled and the review summary.

        Raises
        ------
        ReviewError
            If no labels are given or the regions can't be found.
        """
        review, _ = self._active()
        checked = check_labels(labels, review.schema)
        if not checked:
            raise ReviewError("give at least one label")

        def apply(state: dict[str, Any], layer: dict[str, Any], r: Review) -> list[str]:
            """Label the chosen annotations.

            Parameters
            ----------
            state : dict
                Current state (for the selection).
            layer : dict
                Review layer.
            r : Review
                Review.

            Returns
            -------
            list[str]
                Ids labelled.

            Raises
            ------
            ReviewError
                If the regions can't be found.
            """
            annotations = layer.get("annotations", [])
            if ids:
                targets = [a for a in annotations if str(a["id"]) in set(map(str, ids))]
                missing = set(map(str, ids)) - {str(a["id"]) for a in targets}
                if missing:
                    raise ReviewError(f"no regions {sorted(missing)} in the review")
            elif last:
                targets = annotations[-last:]
            else:
                selection = state.get("selection", {}).get("layers", {}).get(r.layer, {})
                chosen = selection.get("annotationId")
                targets = [a for a in annotations if str(a["id"]) == str(chosen)]
                if not targets:
                    raise ReviewError(
                        "no region is selected in the viewer; give ids or last=N, "
                        "or ask the user to click a region"
                    )
            for annotation in targets:
                write_labels(annotation, layer, r.schema, checked)
            return [str(a["id"]) for a in targets]

        labelled = self._edit_review(apply)
        return {"labelled": labelled, "summary": self.review_summary()}

    # --- reporting -----------------------------------------------------------------------

    def review_summary(self) -> dict[str, Any]:
        """Count the active review's regions by shape and label.

        Returns
        -------
        dict
            See :meth:`Review.summary`.
        """
        review, state = self._active()
        return review.summary(state)

    def export_review(self, path: str | None = None) -> dict[str, Any]:
        """Write one row per region (labels, µm bounds, voxel slices per grid) to CSV.

        A JSON file beside it records the review, its parameters and a link to the view.

        Parameters
        ----------
        path : str or None
            CSV path; defaults to ``<reviews dir>/<project>/<review>.regions.csv``.

        Returns
        -------
        dict
            Files written, region count and columns.
        """
        review, state = self._active()
        rows = review.rows(state)
        columns = list(rows[0]) if rows else ["id", "type", *review.schema.fields]
        target = Path(path) if path else review.path("regions.csv")
        write_csv(target, rows, columns)
        metadata = target.with_suffix(".json")
        record = {**review.metadata(), "regions": len(rows), "view_link": self.share()["url"]}
        metadata.write_text(json.dumps(record, indent=1), encoding="utf-8")
        return {
            "csv": str(target),
            "metadata": str(metadata),
            "regions": len(rows),
            "columns": columns,
        }

    def cells_in_regions(
        self, where: dict[str, Any] | None = None, entity: str | None = None
    ) -> dict[str, Any]:
        """Find the cells whose centroids lie in the review's boxes and ellipsoids.

        Parameters
        ----------
        where : dict or None
            Only regions whose labels match, e.g. ``{"alignment": "bad"}``.
        entity : str or None
            Entity to search; defaults to the pack's first entity with centroids.

        Returns
        -------
        dict
            Per-region counts and samples, the unique total, and a CSV of every match.

        Raises
        ------
        ReviewError
            If there is no entity with centroids or its table can't be read.
        """
        review, state = self._active()
        pack = self.pack(review.project)
        if entity is None:
            entity = next(
                (n for n, e in pack.project.entities.items() if e.centroid and e.table), None
            )
            if entity is None:
                raise ReviewError(f"project '{review.project}' has no entity with centroids")
        elif entity not in pack.project.entities:
            known = sorted(pack.project.entities)
            raise ReviewError(
                f"no entity '{entity}' in project '{review.project}'; entities: {known}"
            )
        regions = [r for r in review.regions(state) if _matches(r.labels, where or {})]
        try:
            keys, points = self._review_ctx(pack, review).entity_points(entity)
        except (EngineError, SourceError, TemplateError) as err:
            raise ReviewError(f"can't read {entity} centroids: {err}") from err
        found = cells_in(regions, keys, points)
        key_name = "-".join(pack.project.entities[entity].key)
        rows = [
            {"region_id": r.id, key_name: key, **r.labels} for r in regions for key in found[r.id]
        ]
        target = write_csv(
            review.path("cells.csv"), rows, ["region_id", key_name, *review.schema.fields]
        )
        unique = {key for ids in found.values() for key in ids}
        per_region = [
            {"id": r.id, "labels": r.labels, "cells": len(found[r.id]), "sample": found[r.id][:10]}
            for r in regions
        ]
        return {
            "entity": entity,
            "searched": len(keys),
            "regions": per_region,
            "cells_total": len(unique),
            "csv": str(target),
        }

    # --- live viewer hooks ---------------------------------------------------------------

    def _hook_live(self) -> None:
        """Bind review hotkeys and autosave on the live viewer (once per viewer)."""
        viewer = self._viewer
        if self._hooked is not viewer:
            for digit in range(10):
                viewer.bind_key(
                    f"alt+digit{digit}", HOTKEY_ACTION.format(digit), self._hotkey(digit)
                )
            viewer.on_change(self._autosave)
            self._hooked = viewer
        self._autosave(viewer.state)

    def _hotkey(self, digit: int) -> Callable[[dict[str, Any]], None]:
        """Make the handler for Alt+``digit``.

        Parameters
        ----------
        digit : int
            0 clears the hotkey field; 1…9 set its values in order.

        Returns
        -------
        Callable[[dict], None]
            Handler receiving the action JSON.
        """

        def handle(action: dict[str, Any]) -> None:
            """Label the hovered (or selected) region.

            Parameters
            ----------
            action : dict
                Neuroglancer action state.
            """
            review = self._review
            if review is None or not self._live_current or not review.schema.hotkeys:
                return
            values = review.hotkey_values()
            if digit > len(values):
                self._viewer.set_status(
                    STATUS_KEY, f"Alt+{digit} isn't bound; {review.status(self._viewer.state)}"
                )
                return
            hovered = action.get("selectedValues", {}).get(review.layer, {}).get("annotationId")
            selection = action.get("viewerState", {}).get("selection", {}).get("layers", {})
            chosen = hovered or selection.get(review.layer, {}).get("annotationId")
            if not chosen:
                self._viewer.set_status(
                    STATUS_KEY, "hover over a region (or click it) before pressing Alt+number"
                )
                return
            value = values[digit - 1] if digit else None
            try:
                self.label_regions({review.schema.hotkeys: value}, ids=[chosen])
            except ReviewError as err:
                self._viewer.set_status(STATUS_KEY, str(err))

        return handle

    def _autosave(self, state: dict[str, Any]) -> None:
        """Save the review and refresh the status line after any change in the viewer.

        Only while the review's view is the one shown: any other render, link or undo ends
        the review (see :meth:`Workbench._present`), so another view is never saved into it.

        Parameters
        ----------
        state : dict
            New state.
        """
        review = self._review
        if review is None or not self._live_current:
            self._viewer.set_status(STATUS_KEY, None)
            return
        try:
            review.save(state)
            self._viewer.set_status(STATUS_KEY, review.status(state))
        except ReviewError:
            self._viewer.set_status(STATUS_KEY, None)
