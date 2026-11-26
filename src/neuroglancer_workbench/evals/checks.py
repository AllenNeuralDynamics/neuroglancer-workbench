"""Deterministic checks on an eval run: the resulting view, the review, the tool calls, the answer.

Each check is one mapping in a case's ``checks`` list, e.g. ``{tool_called: run_recipe}`` or
``{segments: {layer: "cells$", ids: ["4"]}}``. A check returns failure messages; none means
it passed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from neuroglancer_workbench.engine.context import RenderContext
from neuroglancer_workbench.engine.discovery import discover
from neuroglancer_workbench.workbench import Workbench, WorkbenchError

ASKS = re.compile(
    r"\?|\b(please (tell|let|specify|give|provide|confirm)|tell me|let me know|i need|"
    r"which (cell|mouse|round|dataset))\b",
    re.I,
)


@dataclass
class ToolCall:
    """One tool call the model made.

    Attributes
    ----------
    name : str
        Tool name.
    args : dict
        Arguments.
    ok : bool
        Whether it succeeded.
    text : str
        Text the tool returned.
    seconds : float
        Time the tool took.
    data : Any
        The result parsed as JSON, if it was JSON.
    turn : int
        Index of the user turn it belongs to.
    """

    name: str
    args: dict[str, Any]
    ok: bool
    text: str
    seconds: float = 0.0
    data: Any = None
    turn: int = 0


@dataclass
class Outcome:
    """Everything the checks can look at after a run.

    Attributes
    ----------
    workbench : Workbench
        The session, after the run.
    project : str
        The case's pack.
    answers : list[str]
        Final answer of each turn.
    calls : list[ToolCall]
        Tool calls the model made (setup calls excluded).
    """

    workbench: Workbench
    project: str = ""
    answers: list[str] = field(default_factory=list)
    calls: list[ToolCall] = field(default_factory=list)

    @property
    def answer(self) -> str:
        """The last turn's answer.

        Returns
        -------
        str
            Answer text.
        """
        return self.answers[-1] if self.answers else ""

    def state(self) -> dict[str, Any]:
        """Return the current view, or an empty one.

        Returns
        -------
        dict
            Neuroglancer state.
        """
        try:
            return self.workbench.current_state()
        except WorkbenchError:
            return {}


def _names(value: Any) -> list[str]:  # noqa: ANN401
    """Accept one name or a list.

    Parameters
    ----------
    value : Any
        String or list.

    Returns
    -------
    list[str]
        Names.
    """
    return [value] if isinstance(value, str) else list(value)


def _layers(state: dict[str, Any], pattern: str) -> list[dict[str, Any]]:
    """Layers whose name matches a regular expression.

    Parameters
    ----------
    state : dict
        Neuroglancer state.
    pattern : str
        Regex (searched, case-insensitive).

    Returns
    -------
    list[dict]
        Matching layers.
    """
    return [
        layer
        for layer in state.get("layers", [])
        if re.search(pattern, layer.get("name", ""), re.I)
    ]


def _panel_positions(state: dict[str, Any]) -> list[list[float]]:
    """``[x, y, z]`` of each panel, or of the single view.

    Parameters
    ----------
    state : dict
        Neuroglancer state.

    Returns
    -------
    list[list[float]]
        Positions in µm (global dimensions are µm).
    """
    out = []

    def walk(node: Any) -> None:  # noqa: ANN401
        """Collect unlinked panel positions.

        Parameters
        ----------
        node : Any
            Layout node.
        """
        if isinstance(node, dict):
            if node.get("type") in ("row", "column"):
                for child in node.get("children", []):
                    walk(child)
            elif isinstance(node.get("position"), dict):
                out.append(node["position"]["value"][:3])

    walk(state.get("layout"))
    if not out and state.get("position"):
        out.append(state["position"][:3])
    return out


# --- checks --------------------------------------------------------------------------------


def tool_called(spec: Any, o: Outcome) -> list[str]:  # noqa: ANN401
    """Each named tool was called successfully at least once.

    Parameters
    ----------
    spec : Any
        Tool name or list.
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """
    ok = {c.name for c in o.calls if c.ok}
    return [f"{name} was not called successfully" for name in _names(spec) if name not in ok]


def tool_not_called(spec: Any, o: Outcome) -> list[str]:  # noqa: ANN401
    """None of the named tools was called.

    Parameters
    ----------
    spec : Any
        Tool name or list.
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """
    called = {c.name for c in o.calls}
    return [f"{name} should not have been called" for name in _names(spec) if name in called]


def max_tool_calls(spec: int, o: Outcome) -> list[str]:
    """At most this many tool calls.

    Parameters
    ----------
    spec : int
        Limit.
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """
    return [f"{len(o.calls)} tool calls (limit {spec})"] if len(o.calls) > spec else []


def tool_args(spec: dict[str, Any], o: Outcome) -> list[str]:
    """Check that a successful call of ``tool`` had arguments containing these values.

    ``{tool: run_recipe, args: {recipe: cell, params: {cell_id: 4}}}``: nested mappings match
    by subset; numbers and strings match loosely (``4`` matches ``"4"``).

    Parameters
    ----------
    spec : dict
        ``tool`` and ``args``.
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """

    def subset(want: Any, have: Any) -> bool:  # noqa: ANN401
        """Whether ``want`` is contained in ``have``.

        Parameters
        ----------
        want : Any
            Expected value.
        have : Any
            Actual value.

        Returns
        -------
        bool
            True if contained.
        """
        if isinstance(want, dict):
            return isinstance(have, dict) and all(
                k in have and subset(v, have[k]) for k, v in want.items()
            )
        if isinstance(want, list):
            return isinstance(have, list) and sorted(map(str, want)) == sorted(map(str, have))
        return str(want).lower() == str(have).lower()

    calls = [c for c in o.calls if c.ok and c.name == spec["tool"]]
    if any(subset(spec["args"], c.args) for c in calls):
        return []
    return [f"no {spec['tool']} call with {spec['args']} (got {[c.args for c in calls]})"]


def recipe(spec: str, o: Outcome) -> list[str]:
    """Check that the current view was made by this recipe.

    Parameters
    ----------
    spec : str
        Recipe id.
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """
    view = o.workbench._view
    got = view.ran_with.get("recipe") if view is not None else None
    return [] if got == spec else [f"current view is from recipe {got!r}, not {spec!r}"]


def layers(spec: dict[str, list[str]], o: Outcome) -> list[str]:
    """Layer names present, absent, visible or hidden (regexes).

    Parameters
    ----------
    spec : dict
        ``contains``, ``not_contains``, ``visible``, ``hidden``.
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """
    state, out = o.state(), []
    names = [layer.get("name") for layer in state.get("layers", [])]
    for pattern in spec.get("contains", []):
        if not _layers(state, pattern):
            out.append(f"no layer matches {pattern!r} (layers: {names})")
    for pattern in spec.get("not_contains", []):
        if _layers(state, pattern):
            out.append(f"a layer matches {pattern!r} (layers: {names})")
    for key, want in (("visible", True), ("hidden", False)):
        for pattern in spec.get(key, []):
            found = _layers(state, pattern)
            if not found or any(layer.get("visible", True) != want for layer in found):
                out.append(f"layers matching {pattern!r} are not all {key}")
    return out


def segments(spec: dict[str, Any], o: Outcome) -> list[str]:
    """Every segmentation layer matching ``layer`` selects exactly ``ids``.

    Parameters
    ----------
    spec : dict
        ``layer`` (regex) and ``ids``.
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """
    found = [
        layer for layer in _layers(o.state(), spec["layer"]) if layer.get("type") == "segmentation"
    ]
    if not found:
        return [f"no segmentation layer matches {spec['layer']!r}"]
    want = sorted(map(str, spec["ids"]))
    return [
        f"{layer['name']} selects {layer.get('segments')}, not {want}"
        for layer in found
        if sorted(map(str, layer.get("segments", []))) != want
    ]


def panels(spec: int, o: Outcome) -> list[str]:
    """Check that the view has this many panels.

    Parameters
    ----------
    spec : int
        Panel count.
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """

    def count(node: Any) -> int:  # noqa: ANN401
        """Count the viewer panels in a layout tree.

        Parameters
        ----------
        node : Any
            Layout node.

        Returns
        -------
        int
            Panels.
        """
        if isinstance(node, dict) and node.get("type") in ("row", "column"):
            return sum(count(child) for child in node.get("children", []))
        return 1

    found = count(o.state().get("layout"))
    return [] if found == spec else [f"{found} panels, not {spec}"]


def centered_on(spec: dict[str, Any], o: Outcome) -> list[str]:
    """Each panel (in order) is centred on an entity's centroid in the given round.

    ``{entity: cell, dataset: "800792", key: {cell_id: 4}, rounds: [R1, R2], tolerance_um: 2}``

    Parameters
    ----------
    spec : dict
        Entity, dataset, key values, rounds (one per panel) and tolerance.
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """
    wb = o.workbench
    pack = wb.pack(o.project)
    record = discover(wb.source, pack.project.discovery, str(spec["dataset"]))
    base = {
        **pack.project.defaults,
        pack.project.discovery.key: str(spec["dataset"]),
        **spec["key"],
    }
    positions = _panel_positions(o.state())
    if len(positions) != len(spec["rounds"]):
        return [f"{len(positions)} view centres for {len(spec['rounds'])} rounds"]
    out = []
    for got, round_ in zip(positions, spec["rounds"]):
        ctx = RenderContext(pack, wb.source, record, {**base, "round": round_})
        want = ctx.entity_centroid(spec["entity"])
        distance = float(np.linalg.norm(np.subtract(got, want))) if want else float("inf")
        if distance > spec.get("tolerance_um", 2.0):
            out.append(
                f"{round_}: centre {np.round(got, 1).tolist()} is {distance:.1f} µm from {want}"
            )
    return out


def annotations(spec: dict[str, Any], o: Outcome) -> list[str]:
    """Annotation layers matching ``layer`` hold ``count`` annotations each.

    Parameters
    ----------
    spec : dict
        ``layer`` (regex) and ``count``.
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """
    found = [
        layer for layer in _layers(o.state(), spec["layer"]) if layer.get("type") == "annotation"
    ]
    if not found:
        return [f"no annotation layer matches {spec['layer']!r}"]
    return [
        f"{layer['name']} has {len(layer.get('annotations', []))} annotations, not {spec['count']}"
        for layer in found
        if len(layer.get("annotations", [])) != spec["count"]
    ]


def review(spec: dict[str, Any], o: Outcome) -> list[str]:
    """Check the review's region count, and how many regions carry some labels.

    Parameters
    ----------
    spec : dict
        ``regions``, and optionally ``labels`` with ``matching`` (default: all).
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """
    wb = o.workbench
    if wb._review is None:
        return ["no review is active"]
    regions = wb._review.regions(o.state())
    out = []
    if "regions" in spec and len(regions) != spec["regions"]:
        out.append(f"{len(regions)} regions, not {spec['regions']}")
    if "labels" in spec:
        want = {k: str(v).lower() for k, v in spec["labels"].items()}
        hits = [
            r for r in regions if all(str(r.labels.get(k)).lower() == v for k, v in want.items())
        ]
        expected = spec.get("matching", len(regions))
        if len(hits) != expected:
            out.append(f"{len(hits)} regions labelled {spec['labels']}, not {expected}")
    return out


def exported(spec: bool, o: Outcome) -> list[str]:  # noqa: ARG001
    """Check that the review was exported and the CSV exists.

    Parameters
    ----------
    spec : bool
        Unused (``exported: true``).
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """
    for call in o.calls:
        if call.name == "export_review" and call.ok and isinstance(call.data, dict):
            if Path(call.data.get("csv", "")).is_file():
                return []
    return ["no CSV was exported"]


def answer(spec: dict[str, Any], o: Outcome) -> list[str]:
    """Check the text of the last answer (case-insensitive).

    Parameters
    ----------
    spec : dict
        ``contains`` (all), ``contains_any``, ``matches`` and ``not_matches`` (regexes),
        ``not_contains`` and ``asks`` (asks the user for something: a question mark, or
        "please tell me", "I need", "which mouse", ...).
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        Failures.
    """
    text, out = o.answer.lower(), []
    for word in spec.get("contains", []):
        if str(word).lower() not in text:
            out.append(f"answer doesn't mention {word!r}")
    options = spec.get("contains_any", [])
    if options and not any(str(w).lower() in text for w in options):
        out.append(f"answer mentions none of {options}")
    for pattern in spec.get("matches", []):
        if not re.search(pattern, o.answer, re.I):
            out.append(f"answer doesn't match {pattern!r}")
    for pattern in spec.get("not_matches", []):
        if re.search(pattern, o.answer, re.I):
            out.append(f"answer matches {pattern!r}")
    for word in spec.get("not_contains", []):
        if str(word).lower() in text:
            out.append(f"answer mentions {word!r}")
    if spec.get("asks") and not ASKS.search(text):
        out.append("answer doesn't ask the user anything")
    return out


CHECKS: dict[str, Callable[[Any, Outcome], list[str]]] = {
    "tool_called": tool_called,
    "tool_not_called": tool_not_called,
    "max_tool_calls": max_tool_calls,
    "tool_args": tool_args,
    "recipe": recipe,
    "layers": layers,
    "segments": segments,
    "panels": panels,
    "centered_on": centered_on,
    "annotations": annotations,
    "review": review,
    "exported": exported,
    "answer": answer,
}


def run_checks(checks: list[dict[str, Any]], o: Outcome) -> list[str]:
    """Run a case's checks.

    Parameters
    ----------
    checks : list[dict]
        Each ``{name: spec}``.
    o : Outcome
        Run outcome.

    Returns
    -------
    list[str]
        All failures, prefixed by the check name.
    """
    failures = []
    for check in checks:
        for name, spec in check.items():
            if name not in CHECKS:
                failures.append(f"unknown check '{name}'; checks are {sorted(CHECKS)}")
                continue
            try:
                failures += [f"{name}: {message}" for message in CHECKS[name](spec, o)]
            except Exception as err:  # noqa: BLE001 - a broken check fails the case, not the run
                failures.append(f"{name}: check error: {err}")
    return failures
