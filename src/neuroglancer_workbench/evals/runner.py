"""Run eval cases: drive a model through the workbench's MCP tools, then check the result."""

from __future__ import annotations

import asyncio
import json
import math
import statistics
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from neuroglancer_workbench.engine import DirSource, HttpSource, default_cache_dir
from neuroglancer_workbench.server import build_server, instructions
from neuroglancer_workbench.workbench import Workbench

from .cases import Case
from .checks import Outcome, ToolCall, run_checks
from .headless import HeadlessViewer
from .models import FatalModelError, Model, cost_usd

# Added to the server's own instructions, which MCP clients pass to the model.
CONTEXT = (
    "You are helping a neuroscientist from their coding agent. The live viewer is already "
    "open in their browser, so new views appear there by themselves. Keep answers short."
)
TOOL_TEXT_LIMIT = 20_000
STATE_LIMIT = 1_000_000  # characters of final-state JSON kept per run (for screenshots)


@dataclass
class Result:
    """One run of one case by one model.

    Attributes
    ----------
    case : str
        ``<pack>/<case id>``.
    model : str
        Model id.
    repeat : int
        Repeat index.
    passed : bool
        All checks passed and the run finished.
    failures : list[str]
        Failed checks or the error that stopped the run.
    tool_calls : list[dict]
        Name, success, seconds and response size of each call.
    answer : str
        Last answer (truncated).
    model_calls : int
        Model requests made.
    input_tokens, output_tokens, cache_read_tokens : int
        Token usage.
    model_seconds, tool_seconds, seconds : float
        Time in the model, in tools, and in total.
    cost_usd : float or None
        Price of the run, when the model's price is known.
    description : str
        What the case tests.
    tags : list[str]
        Case tags.
    turns : list[dict]
        ``user`` and ``answer`` of each turn.
    checks : list[dict]
        The case's checks.
    final_state : dict or None
        The view the run ended with (None when there was none, or it was too large).
    """

    case: str
    model: str
    repeat: int
    passed: bool = False
    failures: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    answer: str = ""
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    model_seconds: float = 0.0
    tool_seconds: float = 0.0
    seconds: float = 0.0
    cost_usd: float | None = None
    description: str = ""
    tags: list[str] = field(default_factory=list)
    turns: list[dict[str, str]] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    final_state: dict[str, Any] | None = None


def _tool_result(result: Any) -> tuple[list[dict[str, Any]], str]:  # noqa: ANN401
    """Turn an MCP tool result into Anthropic ``tool_result`` content.

    Parameters
    ----------
    result : Any
        ``CallToolResult``.

    Returns
    -------
    tuple[list[dict], str]
        Content blocks, and the text (for checks and size).
    """
    blocks, texts = [], []
    for item in result.content:
        if item.type == "image":
            source = {"type": "base64", "media_type": item.mime_type, "data": item.data}
            blocks.append({"type": "image", "source": source})
        else:
            texts.append(item.text)
            blocks.append({"type": "text", "text": item.text[:TOOL_TEXT_LIMIT]})
    return blocks, "\n".join(texts)


def _set_position(wb: Workbench, xyz: list[float]) -> None:
    """Move the view as if the user navigated.

    Parameters
    ----------
    wb : Workbench
        Session.
    xyz : list[float]
        ``[x, y, z]`` µm.
    """

    def move(state: dict[str, Any]) -> dict[str, Any]:
        """Set the position, padding non-space dimensions.

        Parameters
        ----------
        state : dict
            State.

        Returns
        -------
        dict
            New state.
        """
        extra = len(state.get("dimensions", {})) - 3
        return {**state, "position": [*map(float, xyz), *([0.5] * max(extra, 0))]}

    wb._viewer.edit(move)


async def _setup(case: Case, wb: Workbench, client: Any) -> str | None:  # noqa: ANN401
    """Establish the case's starting state.

    Parameters
    ----------
    case : Case
        The case.
    wb : Workbench
        Session.
    client : Any
        MCP client.

    Returns
    -------
    str or None
        Why setup failed, or None.
    """
    for step in case.setup:
        if step.set_position is not None:
            _set_position(wb, step.set_position)
        if step.tool:
            called = await client.call_tool(step.tool, step.args)
            if called.is_error:
                return f"setup {step.tool} failed: {_tool_result(called)[1]}"
    return None


async def run_case(case: Case, model: Model, wb: Workbench, repeat: int = 0) -> Result:
    """Run one case: setup, conversation, checks.

    Parameters
    ----------
    case : Case
        The case.
    model : Model
        Model to drive.
    wb : Workbench
        Fresh session (with a headless viewer).
    repeat : int
        Repeat index, for the record.

    Returns
    -------
    Result
        Outcome and measurements. A ``FatalModelError`` (the model can't be used at all)
        propagates; other errors fail only this run.
    """
    from mcp import Client  # noqa: PLC0415 - optional dependency

    result = Result(
        f"{case.project}/{case.id}",
        model.name,
        repeat,
        description=case.description,
        tags=case.tags,
        checks=case.checks,
    )
    outcome = Outcome(wb, case.project)
    start = time.perf_counter()
    try:
        system = instructions(wb) + CONTEXT
        async with Client(build_server(wb)) as client:
            listed = (await client.list_tools()).tools
            tools = [
                {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
                for t in listed
            ]
            failed = await _setup(case, wb, client)
            if failed:
                result.failures.append(failed)
            messages: list[dict[str, Any]] = []
            for turn in [] if failed else case.turns:
                messages.append({"role": "user", "content": turn.user})
                outcome.answers.append(
                    await _turn(case, model, system, client, tools, messages, outcome, result)
                )
    except Exception as err:  # noqa: BLE001 - one broken run must not stop the matrix
        # Errors inside the MCP client's task group arrive wrapped; report the cause.
        while isinstance(err, BaseExceptionGroup) and len(err.exceptions) == 1:
            err = err.exceptions[0]  # noqa: PLW2901
        if isinstance(err, FatalModelError):
            raise err from None
        result.failures.append(f"run error: {type(err).__name__}: {err}")
    result.seconds = time.perf_counter() - start
    if not result.failures:
        result.failures = run_checks(case.checks, outcome)
        result.passed = not result.failures
    result.answer = outcome.answer[:2000]
    result.turns = [
        {"user": turn.user, "answer": answer[:2000]}
        for turn, answer in zip(case.turns, outcome.answers)
    ]
    state = outcome.state()
    if state.get("layers") and len(json.dumps(state)) <= STATE_LIMIT:
        result.final_state = state
    result.tool_calls = [
        {
            "name": c.name,
            "args": c.args,
            "ok": c.ok,
            "turn": c.turn,
            "seconds": round(c.seconds, 3),
            "chars": len(c.text),
            **({} if c.ok else {"error": c.text[:500]}),
        }
        for c in outcome.calls
    ]
    result.cost_usd = cost_usd(
        model.name, result.input_tokens, result.output_tokens, result.cache_read_tokens
    )
    return result


async def _turn(
    case: Case,
    model: Model,
    system: str,
    client: Any,  # noqa: ANN401
    tools: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    outcome: Outcome,
    result: Result,
) -> str:
    """Run one user turn until the model answers without calling tools.

    Parameters
    ----------
    case : Case
        The case (for its step limit).
    model : Model
        Model.
    system : str
        System prompt.
    client : Any
        MCP client.
    tools : list[dict]
        Tool definitions.
    messages : list[dict]
        Conversation, extended in place.
    outcome : Outcome
        Collects tool calls.
    result : Result
        Collects usage.

    Returns
    -------
    str
        The model's answer.

    Raises
    ------
    RuntimeError
        If the model keeps calling tools past the step limit.
    """
    for _ in range(case.max_steps):
        reply = await model.reply(system, tools, messages)
        result.model_calls += 1
        result.input_tokens += reply.input_tokens
        result.output_tokens += reply.output_tokens
        result.cache_read_tokens += reply.cache_read_tokens
        result.model_seconds += reply.seconds
        messages.append({"role": "assistant", "content": reply.content})
        uses = [b for b in reply.content if b.get("type") == "tool_use"]
        if not uses:
            return "\n".join(b["text"] for b in reply.content if b.get("type") == "text").strip()
        results = []
        for use in uses:
            start = time.perf_counter()
            called = await client.call_tool(use["name"], use.get("input") or {})
            seconds = time.perf_counter() - start
            result.tool_seconds += seconds
            blocks, text = _tool_result(called)
            try:
                data = json.loads(text)
            except ValueError:
                data = None
            outcome.calls.append(
                ToolCall(
                    use["name"],
                    use.get("input") or {},
                    not called.is_error,
                    text,
                    seconds,
                    data,
                    turn=len(outcome.answers),
                )
            )
            results.append({
                "type": "tool_result",
                "tool_use_id": use["id"],
                "content": blocks,
                "is_error": bool(called.is_error),
            })
        messages.append({"role": "user", "content": results})
    raise RuntimeError(f"no answer after {case.max_steps} model calls")


def make_workbench(packs_dir: Path, project: str, offline: bool, review_dir: Path) -> Workbench:
    """Make a fresh session for one run.

    Parameters
    ----------
    packs_dir : Path
        Packs directory.
    project : str
        The case's pack (its fixtures are used offline).
    offline : bool
        Read the pack's fixtures instead of public S3.
    review_dir : Path
        Where reviews are saved (a temporary folder).

    Returns
    -------
    Workbench
        Session with a headless viewer.
    """
    source = (
        DirSource(packs_dir / project / "fixtures" / "data")
        if offline
        else HttpSource(default_cache_dir())
    )
    wb = Workbench(packs_dir, source, viewer_factory=HeadlessViewer, review_dir=review_dir)
    wb.link_store = None  # links stay inline: runs must not write to S3
    return wb


async def run_matrix(
    cases: list[Case],
    models: list[Callable[[Case], Model]],
    packs_dir: Path,
    repeat: int = 1,
    offline: bool = False,
    concurrency: int = 4,
    on_result: Callable[[Result], None] | None = None,
) -> list[Result]:
    """Run every case with every model, ``repeat`` times.

    Parameters
    ----------
    cases : list[Case]
        Cases.
    models : list[Callable[[Case], Model]]
        Model factories (called per case, so scripted models get their case).
    packs_dir : Path
        Packs directory.
    repeat : int
        Runs per case and model.
    offline : bool
        Use pack fixtures instead of public S3.
    concurrency : int
        Runs in flight at once.
    on_result : Callable or None
        Called after each run (e.g. to print progress).

    Returns
    -------
    list[Result]
        Results in submission order.
    """
    gate = asyncio.Semaphore(concurrency)

    async def one(case: Case, factory: Callable[[Case], Model], index: int) -> Result:
        """Run one case once.

        Parameters
        ----------
        case : Case
            Case.
        factory : Callable
            Model factory.
        index : int
            Repeat index.

        Returns
        -------
        Result
            The result.
        """
        async with gate:
            with tempfile.TemporaryDirectory() as tmp:
                wb = make_workbench(packs_dir, case.project, offline, Path(tmp))
                result = await run_case(case, factory(case), wb, index)
        if on_result:
            on_result(result)
        return result

    jobs = [one(c, f, i) for f in models for c in cases for i in range(repeat)]
    return list(await asyncio.gather(*jobs))


# --- reporting -----------------------------------------------------------------------------


def _percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile.

    Parameters
    ----------
    values : list[float]
        Values.
    q : float
        Percentile, 0–100.

    Returns
    -------
    float
        The value.
    """
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(q / 100 * len(ordered)) - 1))]


def summarize_results(results: list[Result]) -> list[dict[str, Any]]:
    """Per-model metrics.

    Parameters
    ----------
    results : list[Result]
        Results.

    Returns
    -------
    list[dict]
        One row per model: pass@1, pass^k, tool calls, latency, tokens and cost per run.
    """
    rows = []
    for model in dict.fromkeys(r.model for r in results):
        mine = [r for r in results if r.model == model]
        by_case: dict[str, list[bool]] = {}
        for r in mine:
            by_case.setdefault(r.case, []).append(r.passed)
        costs = [r.cost_usd for r in mine if r.cost_usd is not None]
        seconds = [r.seconds for r in mine]
        rows.append({
            "model": model,
            "runs": len(mine),
            "pass@1": round(sum(r.passed for r in mine) / len(mine), 3),
            "pass^k": round(sum(all(v) for v in by_case.values()) / len(by_case), 3),
            "tool_calls": round(statistics.mean(len(r.tool_calls) for r in mine), 2),
            "p50_s": round(_percentile(seconds, 50), 2),
            "p95_s": round(_percentile(seconds, 95), 2),
            "model_s": round(statistics.mean(r.model_seconds for r in mine), 2),
            "tool_s": round(statistics.mean(r.tool_seconds for r in mine), 2),
            "in_tokens": round(statistics.mean(r.input_tokens for r in mine)),
            "out_tokens": round(statistics.mean(r.output_tokens for r in mine)),
            "usd_per_run": round(statistics.mean(costs), 5) if costs else None,
        })
    return rows


def _one_line(text: str, limit: int = 240) -> str:
    """Squeeze text into one markdown table cell.

    Parameters
    ----------
    text : str
        Text.
    limit : int
        Maximum characters.

    Returns
    -------
    str
        Single-line text with pipes escaped.
    """
    flat = " ".join(text.split()).replace("|", "\\|")
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _tool_path(run: Result) -> str:
    """Summarize a run's tool calls, per turn; failed calls are marked ✗.

    Parameters
    ----------
    run : Result
        A run.

    Returns
    -------
    str
        E.g. ``run_recipe → get_view`` or ``T1: run_recipe; T2: run_recipe``.
    """
    turns: dict[int, list[str]] = {}
    for call in run.tool_calls:
        turns.setdefault(call.get("turn", 0), []).append(
            call["name"] + ("" if call["ok"] else " ✗")
        )
    if not turns:
        return "(none)"
    if len(run.turns) <= 1 and set(turns) == {0}:
        return " → ".join(turns[0])
    return "; ".join(f"T{t + 1}: {' → '.join(names)}" for t, names in sorted(turns.items()))


def _case_details(
    results: list[Result], models: list[str], shots: dict[str, dict[str, Any]]
) -> list[str]:
    """Render one section per case: what it tests, the prompt, a screenshot, each model's run.

    Parameters
    ----------
    results : list[Result]
        Results.
    models : list[str]
        Models, in table order.
    shots : dict[str, dict]
        Case -> screenshot file, model and repeat.

    Returns
    -------
    list[str]
        Markdown lines.
    """
    lines = [
        "",
        "## What was tested",
        "",
        "Each case is a request a scientist might make. A run passes when the checks on the",
        "resulting view, review or answer all hold. Screenshots show the view a passing run ended",
        "with, re-rendered on the real data (offline runs use fallback contrast).",
    ]
    for case in dict.fromkeys(r.case for r in results):
        runs = [r for r in results if r.case == case]
        first = runs[0]
        tags = f" *({', '.join(first.tags)})*" if first.tags else ""
        lines += ["", f"### {case.split('/', 1)[-1]}", "", f"{first.description}{tags}", ""]
        for turn in first.turns:
            lines.append(f"> **User:** {turn['user']}  ")
        if first.checks:
            checks = " · ".join(
                f"`{name}: {json.dumps(spec, separators=(',', ':'))}`"
                for check in first.checks
                for name, spec in check.items()
            )
            lines += ["", f"Checks: {checks}"]
        if case in shots:
            shot = shots[case]
            note = f" {shot['note']}" if shot.get("note") else ""
            lines += [
                "",
                f"![{case}]({shot['file']})",
                "",
                f"*Final view of {shot['model']}, run {shot['repeat']}.{note}*",
            ]
        lines += [
            "",
            "| model | passed | tool calls (run 0) | answer (run 0) |",
            "|---|---|---|---|",
        ]
        for model in models:
            mine = [r for r in runs if r.model == model]
            if not mine:
                continue
            run = mine[0]
            lines.append(
                f"| {model} | {sum(r.passed for r in mine)}/{len(mine)} | {_tool_path(run)} | "
                f"{_one_line(run.answer)} |"
            )
    return lines


def report_markdown(
    results: list[Result], shots: dict[str, dict[str, Any]] | None = None, details: bool = True
) -> str:
    """Render results as markdown: the model table, a pass matrix, failures, and case details.

    Parameters
    ----------
    results : list[Result]
        Results.
    shots : dict[str, dict] or None
        Screenshots per case (see :func:`~neuroglancer_workbench.evals.shots.load_shots`).
    details : bool
        Add a section per case (description, prompt, screenshot, each model's run).

    Returns
    -------
    str
        Markdown.
    """
    summary = summarize_results(results)
    lines = [
        "# Eval report",
        "",
        f"{len(results)} runs, {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC",
        "",
    ]
    columns = list(summary[0]) if summary else []
    lines += ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    lines += [
        "| " + " | ".join("" if v is None else str(v) for v in row.values()) + " |"
        for row in summary
    ]
    models = [row["model"] for row in summary]
    lines += [
        "",
        "## Cases",
        "",
        "| case | " + " | ".join(models) + " |",
        "|---|" + "---|" * len(models),
    ]
    for case in dict.fromkeys(r.case for r in results):
        cells = []
        for model in models:
            runs = [r for r in results if r.case == case and r.model == model]
            cells.append(f"{sum(r.passed for r in runs)}/{len(runs)}")
        lines.append(f"| {case} | " + " | ".join(cells) + " |")
    failed = [r for r in results if not r.passed]
    if failed:
        lines += ["", "## Failures", ""]
        for r in failed:
            lines.append(f"- **{r.case}** ({r.model}, run {r.repeat}): " + "; ".join(r.failures))
    if details:
        lines += _case_details(results, models, shots or {})
    return "\n".join(lines) + "\n"


def write_results(
    results: list[Result], out_dir: Path, shots: dict[str, dict[str, Any]] | None = None
) -> tuple[Path, Path]:
    """Write ``results.jsonl`` and ``report.md``.

    Parameters
    ----------
    results : list[Result]
        Results.
    out_dir : Path
        Output folder (created).
    shots : dict[str, dict] or None
        Screenshots per case, for the report.

    Returns
    -------
    tuple[Path, Path]
        The two files.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl = out_dir / "results.jsonl"
    jsonl.write_text("".join(json.dumps(asdict(r)) + "\n" for r in results), encoding="utf-8")
    report = out_dir / "report.md"
    report.write_text(report_markdown(results, shots), encoding="utf-8")
    return jsonl, report


def read_results(path: Path) -> list[Result]:
    """Read results written by :func:`write_results`.

    Parameters
    ----------
    path : Path
        ``results.jsonl``.

    Returns
    -------
    list[Result]
        Results.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    return [Result(**json.loads(line)) for line in lines if line.strip()]
