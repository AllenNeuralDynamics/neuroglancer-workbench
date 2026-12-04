"""The workbench session: packs, data, the live viewer and the current view, behind plain methods.

The MCP server, the Python SDK and (later) the in-app agent all call these methods, so they
behave the same everywhere. Methods return small JSON-friendly dicts: summaries and
references, not whole states, so agents don't spend tokens on large blobs.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from neuroglancer_workbench.atlas.query import AtlasIndex, brief, find_assets
from neuroglancer_workbench.engine import (
    EngineError,
    HttpSource,
    View,
    default_cache_dir,
    nifti,
    render_recipe,
)
from neuroglancer_workbench.engine.context import RenderContext
from neuroglancer_workbench.engine.discovery import discover
from neuroglancer_workbench.engine.nifti import NIFTI, NiftiError
from neuroglancer_workbench.engine.sources import DataSource, SourceError
from neuroglancer_workbench.engine.state import PANEL_PIXELS, layer_url
from neuroglancer_workbench.engine.zarr import extent_um
from neuroglancer_workbench.packs import Pack, PackValidationError, cards, discover_packs, load_pack
from neuroglancer_workbench.packs.templates import TemplateError
from neuroglancer_workbench.review.session import default_review_dir
from neuroglancer_workbench.review.tools import ReviewTools, has_review_layer
from neuroglancer_workbench.viewers import (
    LinkError,
    LinkStore,
    LiveViewer,
    ViewerError,
    expand_link,
    share_link,
    store_from_env,
    summarize,
)
from neuroglancer_workbench.viewtools import ViewError, ViewTools, um_per_unit, um_to_position

PACKS_ENV = "NGW_PACKS_DIR"


class WorkbenchError(Exception):
    """A request can't be carried out; the message says why and what to do."""


PACKS_REPO = "neuroglancer-workbench-packs"  # AllenNeuralDynamics/neuroglancer-workbench-packs


def default_packs_dir(start: Path | None = None) -> Path:
    """Pick the packs directory.

    Order: ``NGW_PACKS_DIR``; ``./projects``; ``projects/`` in a checkout of the packs repository
    beside the working directory or one of its parents (e.g. both repos cloned side by side).

    Parameters
    ----------
    start : Path or None
        Directory to search from; defaults to the working directory.

    Returns
    -------
    Path
        Directory holding pack folders (``./projects`` when nothing is found).
    """
    if os.environ.get(PACKS_ENV):
        return Path(os.environ[PACKS_ENV])
    here = (start or Path.cwd()).resolve()
    if (here / "projects").is_dir():
        return here / "projects"
    for folder in (here, *here.parents):
        candidate = folder.parent / PACKS_REPO / "projects"
        if candidate.is_dir():
            return candidate
    return here / "projects"


class Workbench(ReviewTools, ViewTools):
    """One user's session.

    Parameters
    ----------
    packs_dir : Path or None
        Directory holding packs; see :func:`default_packs_dir`.
    source : DataSource or None
        Where data is read from; defaults to public S3 through the shared cache.
    link_store : LinkStore or None
        Where shared states are saved; defaults to ``NGW_LINK_STORE``.
    viewer_factory : Callable or None
        Makes the live viewer (for tests); defaults to :class:`LiveViewer`.
    viewer_url : str or None
        Neuroglancer viewer used in links.
    review_dir : Path or None
        Where reviews are saved; defaults to ``NGW_REVIEW_DIR`` or
        ``~/.neuroglancer-workbench/reviews``.
    atlas_dir : Path or None
        Link atlas folder (``atlas.parquet``); defaults to ``<cache>/ngw-atlas``.
    """

    def __init__(
        self,
        packs_dir: Path | None = None,
        source: DataSource | None = None,
        link_store: LinkStore | None = None,
        viewer_factory: Callable[[], Any] | None = None,
        viewer_url: str | None = None,
        review_dir: Path | None = None,
        atlas_dir: Path | None = None,
    ) -> None:
        """Set up the session; packs load on first use."""
        self.packs_dir = Path(packs_dir or default_packs_dir())
        self.source = source or HttpSource(default_cache_dir())
        self.link_store = link_store if link_store is not None else store_from_env()
        self.viewer_url = viewer_url
        self.review_dir = Path(review_dir or default_review_dir())
        self._viewer_factory = viewer_factory or LiveViewer
        self._viewer: Any = None
        self._view: View | None = None
        self._review = None
        self._hooked = None
        self._lock = threading.RLock()
        # True when the live viewer shows the current view; False after a render or link
        # loaded with show=False, which then is the current view instead.
        self._live_current = False
        self._packs: dict[str, Pack] = {}
        self.atlas = AtlasIndex(atlas_dir or default_cache_dir() / "ngw-atlas")

    # --- projects ------------------------------------------------------------------------

    def pack(self, project: str) -> Pack:
        """Load a pack by id (cached).

        Parameters
        ----------
        project : str
            Pack id.

        Returns
        -------
        Pack
            The pack.

        Raises
        ------
        WorkbenchError
            If the pack doesn't exist or is invalid.
        """
        if project not in self._packs:
            root = self.packs_dir / project
            if not (root / "project.yaml").is_file():
                known = [p.name for p in discover_packs(self.packs_dir)]
                raise WorkbenchError(f"no project '{project}'; known projects: {known}")
            try:
                self._packs[project] = load_pack(root)
            except PackValidationError as err:
                raise WorkbenchError(str(err)) from err
        return self._packs[project]

    def list_projects(self) -> list[dict[str, Any]]:
        """List the project packs.

        Returns
        -------
        list[dict]
            Id, name, description and recipe count; invalid packs show their problems.
        """
        out = []
        for root in discover_packs(self.packs_dir):
            try:
                pack = self.pack(root.name)
            except WorkbenchError as err:
                out.append({"id": root.name, "error": str(err)})
                continue
            p = pack.project
            out.append({
                "id": p.id,
                "name": p.name,
                "description": " ".join(p.description.split()),
                "dataset_key": p.discovery.key,
                "recipes": len(pack.recipes),
            })
        return out

    def project_cards(self) -> list[dict[str, Any]]:
        """Summarise every valid pack for the app's Projects tab.

        Returns
        -------
        list[dict]
            One card per pack (see :func:`neuroglancer_workbench.packs.cards.card`); invalid
            packs give ``{"id", "error"}``.
        """
        out = []
        for root in discover_packs(self.packs_dir):
            try:
                out.append(cards.card(self.pack(root.name)))
            except WorkbenchError as err:
                out.append({"id": root.name, "error": str(err)})
        return out

    def project_sources(self, project: str) -> list[dict[str, str]]:
        """Return a pack's files and what the assistant is told about it, for reading in full.

        Parameters
        ----------
        project : str
            Pack id.

        Returns
        -------
        list[dict]
            See :func:`neuroglancer_workbench.packs.cards.sources`.
        """
        return cards.sources(self.pack(project), self.describe_project(project))

    def describe_project(self, project: str) -> dict[str, Any]:
        """Describe what a project holds and which recipes it offers.

        Parameters
        ----------
        project : str
            Pack id.

        Returns
        -------
        dict
            Dataset key, variables, entities, tables and recipes with their parameters.
        """
        pack = self.pack(project)
        p = pack.project
        return {
            "id": p.id,
            "name": p.name,
            "description": " ".join(p.description.split()),
            "dataset_key": p.discovery.key,
            "variables": p.variables,
            "entities": {
                name: {"key": e.key, "has_centroid": bool(e.centroid and e.table)}
                for name, e in p.entities.items()
            },
            "tables": {
                name: {"columns": [*t.columns, *t.computed], "available": not t.pending}
                for name, t in p.tables.items()
            },
            "recipes": [self._recipe_info(pack, rid) for rid in pack.recipes],
        }

    @staticmethod
    def _recipe_info(pack: Pack, recipe_id: str) -> dict[str, Any]:
        """Describe one recipe for an agent.

        Parameters
        ----------
        pack : Pack
            The pack.
        recipe_id : str
            Recipe id.

        Returns
        -------
        dict
            Id, description, status, parameters and one example.
        """
        r = pack.recipes[recipe_id]
        params = {}
        for name, spec in r.params.items():
            info: dict[str, Any] = {"type": spec.type, "required": spec.required}
            if not spec.required:
                info["default"] = spec.default
            if spec.choices:
                info["choices"] = spec.choices
            if spec.description:
                info["description"] = spec.description
            params[name] = info
        info = {"id": r.id, "description": " ".join(r.description.split()), "status": r.status}
        info["params"] = params
        if r.examples:
            info["example"] = r.examples[0]
        return info

    def describe_dataset(self, project: str, dataset: str) -> dict[str, Any]:
        """List a dataset's values for each project variable, e.g. its rounds and genes per round.

        Parameters
        ----------
        project : str
            Pack id.
        dataset : str
            Dataset key (e.g. a mouse id).

        Returns
        -------
        dict
            ``domains``: values of record-backed variables, and per value of the first of
            those, the values (with labels) of the other variables.

        Raises
        ------
        WorkbenchError
            If the dataset can't be found.
        """
        pack = self.pack(project)
        p = pack.project
        try:
            record = discover(self.source, p.discovery, dataset)
        except SourceError as err:
            raise WorkbenchError(f"{project}: no dataset '{dataset}' ({err})") from err
        ctx = RenderContext(pack, self.source, record, {**p.defaults, p.discovery.key: dataset})
        outer = [v for v, d in p.domains.items() if d.discovery]
        inner = [v for v, d in p.domains.items() if not d.discovery]
        try:
            domains: dict[str, Any] = {v: ctx.domain(v) for v in outer}
        except EngineError as err:
            raise WorkbenchError(f"{project}: {err}") from err
        for var in inner:
            if outer:
                domains[var] = {
                    value: self._values(ctx.with_vars(**{outer[0]: value}), var)
                    for value in domains[outer[0]]
                }
            else:
                domains[var] = self._values(ctx, var)
        return {"project": project, p.discovery.key: dataset, "domains": domains}

    @staticmethod
    def _values(ctx: RenderContext, var: str) -> dict[str, Any] | list[Any] | str:
        """List a variable's values, labelled where the project defines a label for them.

        Parameters
        ----------
        ctx : RenderContext
            Context with the outer variables set.
        var : str
            Variable.

        Returns
        -------
        dict, list or str
            ``{value: {label: text}}``, a plain list, or an error message.
        """
        try:
            values = ctx.domain(var)
            labels = [n for n, spec in ctx.project.labels.items() if f"{{{var}}}" in spec.json_path]
            if not labels:
                return values
            return {
                str(v): {n: ctx.with_vars(**{var: str(v)}).label(n) for n in labels} for v in values
            }
        except (EngineError, SourceError, TemplateError) as err:
            return f"unavailable: {err}"

    # --- recipes and the current view ----------------------------------------------------

    def run_recipe(
        self, project: str, recipe: str, params: dict[str, Any], show: bool = True
    ) -> dict[str, Any]:
        """Render a recipe; show it in the live viewer when asked.

        A recipe with a review layer starts (or resumes) a review, as :meth:`start_review`.

        Parameters
        ----------
        project : str
            Pack id.
        recipe : str
            Recipe id.
        params : dict
            Recipe parameters.
        show : bool
            Show the view in the live viewer (starting it if needed).

        Returns
        -------
        dict
            View summary, warnings, provenance and where to see it; raises
            ``WorkbenchError`` if the recipe can't be rendered.
        """
        spec = self.pack(project).recipes.get(recipe)
        if spec is not None and has_review_layer(spec.build):
            return self.start_review(project, params, recipe, show=show)
        return self._present(self._render(project, recipe, params), show)

    def _render(self, project: str, recipe: str, params: dict[str, Any]) -> View:
        """Render a recipe without showing it.

        Parameters
        ----------
        project : str
            Pack id.
        recipe : str
            Recipe id.
        params : dict
            Recipe parameters.

        Returns
        -------
        View
            The rendered view.

        Raises
        ------
        WorkbenchError
            If the recipe can't be rendered.
        """
        pack = self.pack(project)
        try:
            return render_recipe(pack, recipe, params, self.source, self.viewer_url)
        except EngineError as err:
            raise WorkbenchError(str(err)) from err

    def _present(self, view: View, show: bool) -> dict[str, Any]:
        """Make a rendered view current and (optionally) show it.

        Parameters
        ----------
        view : View
            Rendered view.
        show : bool
            Show it in the live viewer.

        Returns
        -------
        dict
            Summary, warnings, provenance and where to see it.
        """
        with self._lock:
            self._view = view
            self._review = None  # a new view ends any review (start_review sets it afterwards)
            out = {"summary": summarize(view.state), "warnings": list(view.warnings)}
            if view.notes:
                out["notes"] = list(view.notes)
            out["ran_with"] = view.ran_with
            out.update(self._show(view.state) if show else self._hold())
        return out

    def _show(self, state: dict[str, Any]) -> dict[str, Any]:
        """Show a state in the live viewer, starting it if needed.

        Parameters
        ----------
        state : dict
            Neuroglancer state.

        Returns
        -------
        dict
            ``viewer_url``, or a warning if the live viewer isn't available.
        """
        try:
            viewer = self._live()
        except ViewerError as err:
            self._live_current = False
            return {"viewer_warning": f"{err}; use share_link for a link instead"}
        viewer.show(state)
        self._live_current = True
        return {"viewer_url": viewer.url}

    def _hold(self) -> dict[str, Any]:
        """Make the latest render the current view without showing it.

        Returns
        -------
        dict
            Nothing to add to the response.
        """
        self._live_current = False
        return {}

    def _live(self) -> Any:  # noqa: ANN401
        """Return the live viewer, starting it on first use.

        Returns
        -------
        Any
            The viewer.
        """
        if self._viewer is None:
            self._viewer = self._viewer_factory()
        return self._viewer

    def open_viewer(self) -> dict[str, Any]:
        """Start the live viewer (if needed) and return its address.

        Returns
        -------
        dict
            ``viewer_url``.

        Raises
        ------
        WorkbenchError
            If the live viewer isn't available.
        """
        with self._lock:
            try:
                return {"viewer_url": self._live().url}
            except ViewerError as err:
                raise WorkbenchError(str(err)) from err

    def current_state(self) -> dict[str, Any]:
        """Return the view being worked on: the live state (with user edits) or the last render.

        Returns
        -------
        dict
            Neuroglancer state; raises ``WorkbenchError`` if there is no view yet.
        """
        return self._current()[0]

    def _current(self) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Return the current state and its provenance, read together.

        Returns
        -------
        tuple[dict, dict or None]
            State, and the recipe or link it came from (None after an undo).

        Raises
        ------
        WorkbenchError
            If there is no view yet.
        """
        with self._lock:
            provenance = self._view.ran_with if self._view is not None else None
            if self._live_current and self._viewer is not None:
                return self._viewer.state, provenance
            if self._view is not None:
                return self._view.state, provenance
        raise WorkbenchError("there is no view yet; run a recipe or open a link first")

    def get_view(self) -> dict[str, Any]:
        """Summarize the current view, including what the user changed in the browser.

        Returns
        -------
        dict
            Compact summary.
        """
        return summarize(self.current_state())

    def share(self) -> dict[str, Any]:
        """Make a shareable link to the current view.

        Returns
        -------
        dict
            ``url``, ``short`` and any warnings.
        """
        state, provenance = self._current()
        link = share_link(state, self.link_store, self.viewer_url, provenance)
        return {"url": link.url, "short": link.pointer is not None, "warnings": link.warnings}

    def open_link(self, url: str, show: bool = True) -> dict[str, Any]:
        """Load an existing Neuroglancer link as the current view.

        Parameters
        ----------
        url : str
            Link with an inline state or an ``s3://``/``gs://``/``https://`` pointer.
        show : bool
            Show it in the live viewer.

        Returns
        -------
        dict
            Summary, the pointer it came from and where to see it.

        Raises
        ------
        WorkbenchError
            If the link can't be read.
        """
        try:
            state, pointer = expand_link(url, self.source)
        except LinkError as err:
            raise WorkbenchError(str(err)) from err
        self._place_camera(state)
        with self._lock:
            self._view = View(state, url, [], {"link": pointer or "inline"})
            self._review = None
            out = {"summary": summarize(state), "pointer": pointer}
            out.update(self._show(state) if show else self._hold())
        return out

    def _place_camera(self, state: dict[str, Any]) -> None:
        """Centre a state without a position on its first image volume, in place.

        Saved pipeline states often leave the camera to the browser, so agents (and
        summaries) wouldn't know where the view is. Any failure leaves the state as it was.

        Parameters
        ----------
        state : dict
            Neuroglancer state.
        """
        if state.get("position") or not all(a in (state.get("dimensions") or {}) for a in "xyz"):
            return
        for layer in state.get("layers") or []:
            if not isinstance(layer, dict) or layer.get("type") != "image":
                continue
            url = layer_url(layer.get("source"))
            if not url or not (".zarr" in url or NIFTI.search(url)):
                continue
            try:
                if NIFTI.search(url):
                    center, size = nifti.world_box_um(nifti.read_header(self.source, url))
                    bounds = {a: (c - s / 2, c + s / 2) for a, c, s in zip("xyz", center, size)}
                else:
                    bounds = extent_um(self.source, url.rstrip("/"))
                center = [(bounds[a][0] + bounds[a][1]) / 2 for a in ("x", "y", "z")]
                state["position"] = um_to_position(state, center)
            except (SourceError, KeyError, ViewError, NiftiError):
                continue  # try the next image layer
            if not state.get("crossSectionScale"):
                width = (bounds["x"][1] - bounds["x"][0]) / um_per_unit(state)
                state["crossSectionScale"] = width / PANEL_PIXELS
            return

    def undo(self) -> dict[str, Any]:
        """Go back to the previous view in the live viewer.

        Returns
        -------
        dict
            Whether it went back, and the summary of the view now shown.

        Raises
        ------
        WorkbenchError
            If the live viewer isn't running.
        """
        with self._lock:
            if self._viewer is None:
                raise WorkbenchError("the live viewer isn't running, so there is nothing to undo")
            done = self._viewer.undo()
            if done:
                # The restored view isn't the last render, so its provenance is unknown, and
                # it isn't the active review's view.
                self._view = None
                self._review = None
                self._live_current = True
            return {"undone": done, "summary": summarize(self._viewer.state)}

    def screenshot(self, width: int = 1200, height: int = 800, timeout: float = 30.0) -> bytes:
        """Capture the live view as PNG (a browser must have the viewer open).

        Parameters
        ----------
        width : int
            Pixels.
        height : int
            Pixels.
        timeout : float
            Seconds to wait for the browser.

        Returns
        -------
        bytes
            PNG image.

        Raises
        ------
        WorkbenchError
            If the viewer isn't running or no browser answers.
        """
        if self._viewer is None:
            raise WorkbenchError("the live viewer isn't running; call open_viewer first")
        try:
            return self._viewer.screenshot(size=(width, height), timeout=timeout)
        except ViewerError as err:
            raise WorkbenchError(str(err)) from err

    # --- datasets (link atlas and DocDB) -------------------------------------------------

    def find_datasets(
        self,
        query: str = "",
        family: str | None = None,
        labelled: str | None = None,
        latest_only: bool = True,
        limit: int = 10,
        sort_by: str | None = None,
    ) -> dict[str, Any]:
        """Search the link atlas for datasets with Neuroglancer views.

        Parameters
        ----------
        query : str
            Words that must all appear (name, mouse, project, genotype, genes, injections).
        family : str or None
            ``hcr``, ``smartspim``, ``exaspim``, ``mri`` or ``template``.
        labelled : str or None
            Labelled class from the genotype, e.g. ``inhibitory``.
        latest_only : bool
            Only the newest processing of each acquisition.
        limit : int
            Most datasets returned.
        sort_by : str or None
            ``cells``, ``spots``, ``acquired`` or ``name``.

        Returns
        -------
        dict
            ``total`` and ``datasets``.
        """
        return self.atlas.search(query, family, labelled, latest_only, limit, sort_by)

    def similar_datasets(self, name: str, k: int = 5, layout: str = "all") -> dict[str, Any]:
        """Find the datasets nearest to one on the atlas map.

        Parameters
        ----------
        name : str
            Dataset name (or a unique part).
        k : int
            How many.
        layout : str
            Map layout to measure in.

        Returns
        -------
        dict
            The dataset and its neighbours.
        """
        return self.atlas.similar(name, k, layout)

    def open_dataset(self, name: str, view: str | None = None) -> dict[str, Any]:
        """Open a dataset's Neuroglancer view from the atlas in the live viewer.

        Parameters
        ----------
        name : str
            Dataset name (or a unique part).
        view : str or None
            View kind (``fused``, ``atlas``, ``tiles``, ``spots``); the best one by default.

        Returns
        -------
        dict
            The dataset, its link (``url``), the view summary and where to see it.
        """
        row, url = self.atlas.view_url(name, view)
        out = {"dataset": brief(row), "url": url, **self.open_link(url)}
        with self._lock:
            if self._view is not None:
                self._view.ran_with["dataset"] = row["name"]
        return out

    def view_label(self) -> str | None:
        """Name what the current view shows: an atlas dataset or a recipe.

        Returns
        -------
        str or None
            Dataset name, ``<recipe>`` id, or None.
        """
        with self._lock:
            ran_with = self._view.ran_with if self._view is not None else None
        if not ran_with:
            return None
        return ran_with.get("dataset") or ran_with.get("recipe")

    def find_assets(self, **filters: Any) -> dict[str, Any]:  # noqa: ANN401
        """Look up a/ND data assets in DocDB (any modality, with or without views).

        Parameters
        ----------
        **filters : Any
            ``subject_id``, ``project_name``, ``name_contains``, ``modality``, ``data_level``,
            ``limit``.

        Returns
        -------
        dict
            ``total`` and ``assets``.

        Raises
        ------
        WorkbenchError
            If DocDB can't be reached.
        """
        try:
            return find_assets(**filters)
        except SourceError as err:
            raise WorkbenchError(str(err)) from err
