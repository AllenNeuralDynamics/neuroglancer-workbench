"""Tests for the eval harness: cases, checks, models, runner and the ``ngw eval`` commands."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import anyio
import httpx2
import pytest

import neuroglancer_workbench.evals as evals
from neuroglancer_workbench import cli
from neuroglancer_workbench.cli import main
from neuroglancer_workbench.engine import HttpSource
from neuroglancer_workbench.evals import (
    AnthropicModel,
    CaseError,
    FatalModelError,
    HeadlessViewer,
    Outcome,
    Reply,
    Result,
    ScriptedModel,
    ToolCall,
    cost_usd,
    load_cases,
    load_env_key,
    read_results,
    report_markdown,
    run_case,
    run_checks,
    run_matrix,
    shots,
    summarize_results,
    write_results,
)
from neuroglancer_workbench.evals.runner import _percentile, _tool_result, make_workbench
from neuroglancer_workbench.viewers import ViewerError
from tests.test_workbench import CELL, CELL_4_R2, PROJECTS

CASES = PROJECTS / "hcr_ctl" / "evals"


def _case(**over: Any) -> evals.Case:  # noqa: ANN401
    """Build a one-turn hcr_ctl case.

    Parameters
    ----------
    **over : Any
        Fields to override.

    Returns
    -------
    evals.Case
        The case.
    """
    base = {
        "id": "t",
        "description": "test",
        "project": "hcr_ctl",
        "turns": [{"user": "hi", "script": [{"answer": "hello"}]}],
        "checks": [{"answer": {"contains": ["hello"]}}],
    }
    return evals.Case.model_validate({**base, **over})


def _workbench(tmp_path: Path) -> Any:  # noqa: ANN401
    """Make an offline eval session.

    Parameters
    ----------
    tmp_path : Path
        Review folder.

    Returns
    -------
    Workbench
        Session.
    """
    return make_workbench(PROJECTS, "hcr_ctl", True, tmp_path)


class FixedModel:
    """Returns the same reply every time."""

    name = "fixed"

    def __init__(self, content: list[dict[str, Any]]) -> None:
        """Keep the reply."""
        self.content = content

    async def reply(
        self, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]
    ) -> Reply:  # noqa: ARG002
        """Return the fixed reply.

        Parameters
        ----------
        system : str
            Unused.
        tools : list[dict]
            Unused.
        messages : list[dict]
            Unused.

        Returns
        -------
        Reply
            The reply.
        """
        return Reply(self.content, 10, 5, 2, 0.01)


# --- cases ---------------------------------------------------------------------------------


def test_pack_cases_load() -> None:
    """The hcr_ctl cases load, sorted and tagged with their pack."""
    cases = load_cases([CASES])
    assert len(cases) >= 15
    assert {c.project for c in cases} == {"hcr_ctl"}
    assert [c.id for c in cases] == sorted(c.id for c in cases)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            "id: a\ndescription: d\nchecks: [{x: 1}]\n"
            "turns: [{user: u, script: [{tool: x, answer: y}]}]",
            "either",
        ),
        (
            "id: a\ndescription: d\nturns: [{user: u, script: [{tool: x}]}]\nchecks: [{x: 1}]",
            "end with",
        ),
        ("id: a\ndescription: d\nturns: []\nchecks: [{x: 1}]", "turns"),
        ("id: [unclosed", "hcr_ctl"),
        ("- just a list", "hcr_ctl"),
    ],
)
def test_invalid_cases(tmp_path: Path, text: str, message: str) -> None:
    """Invalid case files name the file and the problem."""
    folder = tmp_path / "hcr_ctl" / "evals"
    folder.mkdir(parents=True)
    (folder / "bad.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(CaseError, match=message):
        load_cases([folder])


def test_duplicate_case_ids(tmp_path: Path) -> None:
    """Two cases with one id in a pack are rejected; a single-case file is accepted."""
    folder = tmp_path / "p" / "evals"
    folder.mkdir(parents=True)
    one = "id: a\ndescription: d\nturns: [{user: u, script: [{answer: y}]}]\nchecks: [{x: 1}]\n"
    (folder / "one.yaml").write_text(one, encoding="utf-8")
    assert load_cases([folder / "one.yaml"])[0].project == "p"
    (folder / "two.yaml").write_text(
        "cases:\n  - {id: a, description: d, checks: [{x: 1}],\n"
        "     turns: [{user: u, script: [{answer: y}]}]}\n",
        encoding="utf-8",
    )
    with pytest.raises(CaseError, match="duplicate"):
        load_cases([folder])


# --- scripted runs prove the cases and the checks ------------------------------------------


def test_every_case_passes_its_script() -> None:
    """Each case's scripted ideal run passes its own checks offline."""
    results = anyio.run(run_matrix, load_cases([CASES]), [ScriptedModel], PROJECTS, 1, True, 8)
    assert [(r.case, r.failures) for r in results if not r.passed] == []


def test_a_lazy_model_fails() -> None:
    """A model that answers without doing anything fails every case that needs an action."""
    lazy = load_cases([CASES])
    seen = []
    results = anyio.run(
        run_matrix,
        lazy,
        [lambda _case: FixedModel([{"type": "text", "text": "Done."}])],
        PROJECTS,
        1,
        True,
        8,
        seen.append,
    )
    assert len(seen) == len(results)
    assert {r.case for r in results if r.passed} == set()
    assert results[0].cost_usd is None


# --- runner --------------------------------------------------------------------------------


def test_run_errors_are_recorded(tmp_path: Path) -> None:
    """Setup failures, endless tool loops and model errors fail the run, not the matrix."""
    setup = _case(
        setup=[{"tool": "describe_dataset", "args": {"project": "hcr_ctl", "dataset": "123456"}}]
    )
    result = anyio.run(run_case, setup, ScriptedModel(setup), _workbench(tmp_path))
    assert "setup describe_dataset failed" in result.failures[0]

    loop = _case(max_steps=2)
    looping = FixedModel([{"type": "tool_use", "id": "t1", "name": "list_projects", "input": {}}])
    result = anyio.run(run_case, loop, looping, _workbench(tmp_path))
    assert "no answer after 2 model calls" in result.failures[0]
    assert result.model_calls == 2 and result.input_tokens == 20 and len(result.tool_calls) == 2

    class Broken(FixedModel):
        """Raises on every call."""

        async def reply(self, *args: Any) -> Reply:  # noqa: ANN401
            """Fail.

            Parameters
            ----------
            *args : Any
                Ignored.

            Raises
            ------
            RuntimeError
                Always.
            """
            raise RuntimeError("API down")

    result = anyio.run(run_case, loop, Broken([]), _workbench(tmp_path))
    assert result.failures == ["run error: RuntimeError: API down"] and not result.passed


def test_tool_errors_and_positions(tmp_path: Path) -> None:
    """Failed tools reach the model as errors; set_position pads non-space dimensions."""
    case = _case(
        setup=[
            {
                "tool": "run_recipe",
                "args": {"project": "hcr_ctl", "recipe": "cell", "params": CELL},
            },
            {"set_position": [1, 2, 3]},
        ],
        turns=[
            {
                "user": "look",
                "script": [
                    {"tool": "screenshot", "args": {}},
                    {"tool": "get_view", "args": {}},
                    {"answer": "ok"},
                ],
            }
        ],
        checks=[{"tool_called": "get_view"}],
    )
    wb = _workbench(tmp_path)
    result = anyio.run(run_case, case, ScriptedModel(case), wb)
    assert result.passed, result.failures
    assert [c["ok"] for c in result.tool_calls] == [False, True]
    assert wb.current_state()["position"][:4] == [1.0, 2.0, 3.0, 0.5]


def test_tool_result_images() -> None:
    """Images pass through as base64 image blocks; text is truncated for the model only."""
    long = "x" * 30_000
    result = SimpleNamespace(
        content=[
            SimpleNamespace(type="image", mime_type="image/png", data="AAAA"),
            SimpleNamespace(type="text", text=long),
        ]
    )
    blocks, text = _tool_result(result)
    assert blocks[0] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"},
    }
    assert len(blocks[1]["text"]) == 20_000 and text == long


def test_online_workbench(tmp_path: Path) -> None:
    """Online runs read through the HTTP source and never write share links to S3."""
    wb = make_workbench(PROJECTS, "hcr_ctl", False, tmp_path)
    assert isinstance(wb.source, HttpSource) and wb.link_store is None


def test_reports(tmp_path: Path) -> None:
    """Summaries, the markdown report, and the JSONL round trip."""
    results = [
        Result(
            "p/a", "m1", 0, True, seconds=1.0, cost_usd=0.01, tool_calls=[{"name": "x", "ok": True}]
        ),
        Result("p/a", "m1", 1, False, ["answer: no"], seconds=3.0, cost_usd=0.03),
        Result("p/b", "m2", 0, True, seconds=2.0),
    ]
    rows = {r["model"]: r for r in summarize_results(results)}
    assert rows["m1"]["pass@1"] == 0.5 and rows["m1"]["pass^k"] == 0.0
    assert rows["m1"]["usd_per_run"] == 0.02 and rows["m2"]["usd_per_run"] is None
    assert rows["m1"]["p95_s"] == 3.0 and rows["m1"]["tool_calls"] == 0.5
    text = report_markdown(results)
    assert "| p/a | 1/2 | 0/0 |" in text and "**p/a** (m1, run 1): answer: no" in text
    jsonl, report = write_results(results, tmp_path / "out")
    assert read_results(jsonl) == results and report.read_text(encoding="utf-8") == text
    assert _percentile([5.0], 95) == 5.0
    assert _percentile([1.0, 2.0], 50) == 1.0
    assert _percentile([float(i) for i in range(1, 21)], 95) == 19.0
    assert "## Failures" not in report_markdown(results[:1])


# --- checks --------------------------------------------------------------------------------


@pytest.fixture
def cell_outcome(tmp_path: Path) -> Outcome:
    """Make an outcome whose view is cell 4 in R2.

    Parameters
    ----------
    tmp_path : Path
        Review folder.

    Returns
    -------
    Outcome
        The outcome.
    """
    wb = _workbench(tmp_path)
    wb.run_recipe("hcr_ctl", "cell", CELL)
    calls = [ToolCall("run_recipe", {"recipe": "cell", "params": CELL}, True, "{}")]
    return Outcome(wb, "hcr_ctl", ["Cell 4 is open."], calls)


@pytest.mark.parametrize(
    ("check", "message"),
    [
        ({"tool_called": ["get_view"]}, "get_view was not called"),
        ({"tool_not_called": "run_recipe"}, "should not have been called"),
        ({"max_tool_calls": 0}, "1 tool calls (limit 0)"),
        (
            {"tool_args": {"tool": "run_recipe", "args": {"params": {"cell_id": 5}}}},
            "no run_recipe call",
        ),
        ({"tool_args": {"tool": "run_recipe", "args": {"params": [1]}}}, "no run_recipe call"),
        ({"recipe": "round_view"}, "from recipe 'cell'"),
        ({"layers": {"contains": ["Vip"]}}, "no layer matches 'Vip'"),
        ({"layers": {"not_contains": ["Tac"]}}, "a layer matches 'Tac'"),
        ({"layers": {"visible": ["405"]}}, "not all visible"),
        ({"layers": {"hidden": ["cells"]}}, "not all hidden"),
        ({"segments": {"layer": "nope", "ids": [4]}}, "no segmentation layer"),
        ({"segments": {"layer": "cells", "ids": [5]}}, "selects"),
        ({"panels": 2}, "1 panels, not 2"),
        (
            {
                "centered_on": {
                    "entity": "cell",
                    "dataset": "800792",
                    "key": {"cell_id": 14},
                    "rounds": ["R2"],
                }
            },
            "µm from",
        ),
        (
            {
                "centered_on": {
                    "entity": "cell",
                    "dataset": "800792",
                    "key": {"cell_id": 99},
                    "rounds": ["R2"],
                }
            },
            "from None",
        ),
        (
            {
                "centered_on": {
                    "entity": "cell",
                    "dataset": "800792",
                    "key": {"cell_id": 4},
                    "rounds": ["R1", "R2"],
                }
            },
            "1 view centres",
        ),
        ({"annotations": {"layer": "cells", "count": 1}}, "no annotation layer"),
        ({"review": {"regions": 1}}, "no review is active"),
        ({"exported": True}, "no CSV"),
        ({"answer": {"contains": ["R3"]}}, "doesn't mention 'R3'"),
        ({"answer": {"contains_any": ["R3", "R4"]}}, "none of"),
        ({"answer": {"matches": [r"\bR3\b"]}}, "doesn't match"),
        ({"answer": {"not_matches": [r"\bcell\b"]}}, "answer matches"),
        ({"answer": {"not_contains": ["cell"]}}, "mentions 'cell'"),
        ({"answer": {"asks": True}}, "doesn't ask"),
        ({"bogus": 1}, "unknown check 'bogus'"),
        ({"segments": {"ids": [4]}}, "check error"),
    ],
)
def test_checks_fail(cell_outcome: Outcome, check: dict[str, Any], message: str) -> None:
    """Each check reports what is wrong."""
    failures = run_checks([check], cell_outcome)
    assert len(failures) == 1 and message in failures[0], failures


def test_checks_pass(cell_outcome: Outcome) -> None:
    """The matching checks pass on the same outcome."""
    checks = [
        {"tool_called": "run_recipe"},
        {
            "tool_args": {
                "tool": "run_recipe",
                "args": {"recipe": "CELL", "params": {"cell_id": "4"}},
            }
        },
        {"layers": {"contains": ["Tac"], "visible": ["Tac"], "hidden": ["405"]}},
        {"panels": 1},
        {
            "centered_on": {
                "entity": "cell",
                "dataset": "800792",
                "key": {"cell_id": 4},
                "rounds": ["R2"],
            }
        },
    ]
    assert run_checks(checks, cell_outcome) == []


def test_review_checks(tmp_path: Path) -> None:
    """Review and annotation checks count regions and labels; empty outcomes are safe."""
    wb = _workbench(tmp_path)
    empty = Outcome(wb, "hcr_ctl")
    assert empty.answer == "" and empty.state() == {}
    assert run_checks([{"recipe": None}], empty) == []
    wb.start_review("hcr_ctl", {"mouse": "800792", "round": "R2"})
    wb.mark_region({"alignment": "bad"}, center_um=CELL_4_R2)
    wb.mark_region({"alignment": "good"}, center_um=[200, 200, 124.5])
    outcome = Outcome(wb, "hcr_ctl")
    assert (
        run_checks(
            [{"review": {"regions": 2, "labels": {"alignment": "bad"}, "matching": 1}}], outcome
        )
        == []
    )
    assert run_checks([{"annotations": {"layer": "review", "count": 2}}], outcome) == []
    failures = run_checks(
        [
            {"review": {"regions": 3, "labels": {"alignment": "bad"}}},
            {"annotations": {"layer": "review", "count": 1}},
        ],
        outcome,
    )
    assert failures == [
        "review: 2 regions, not 3",
        "review: 1 regions labelled {'alignment': 'bad'}, not 2",
        "annotations: R2 review has 2 annotations, not 1",
    ]


def test_linked_panels_count(tmp_path: Path) -> None:
    """Panels that share one position still count as panels."""
    wb = _workbench(tmp_path)
    panel = {"type": "viewer", "layers": [], "layout": "xy"}
    state = {"layers": [], "layout": {"type": "row", "children": [panel, panel]}}
    wb.open_link("https://ng/#!" + json.dumps(state))
    assert run_checks([{"panels": 2}], Outcome(wb, "hcr_ctl")) == []


# --- models --------------------------------------------------------------------------------


def test_cost() -> None:
    """Known models are priced per million tokens; unknown ones aren't."""
    assert cost_usd("claude-haiku-5-5", 1_000_000, 1_000_000, 1_000_000) == pytest.approx(0.61)
    assert cost_usd("scripted", 1, 1, 1) is None


def test_load_env_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key comes from the named variable, else from the .env file."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("NGW_TEST_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("# keys\nOTHER=1\nNGW_TEST_KEY = 'from-file'\n", encoding="utf-8")
    load_env_key(None, "NGW_TEST_KEY")
    load_env_key(tmp_path / "missing", "NGW_TEST_KEY")
    assert "ANTHROPIC_API_KEY" not in __import__("os").environ
    load_env_key(env, "NGW_TEST_KEY")
    assert __import__("os").environ["ANTHROPIC_API_KEY"] == "from-file"
    monkeypatch.setenv("NGW_TEST_KEY", "from-env")
    load_env_key(env, "NGW_TEST_KEY")
    assert __import__("os").environ["ANTHROPIC_API_KEY"] == "from-env"


def test_anthropic_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Requests carry the model, tools and messages; content and usage come back."""
    sent = {}

    class Block:
        """A content block."""

        def model_dump(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ANN401
            """Serialize.

            Parameters
            ----------
            **kwargs : Any
                Dump options.

            Returns
            -------
            dict
                The block.
            """
            sent["dump"] = kwargs
            return {"type": "text", "text": "hi"}

    class Messages:
        """``client.messages``."""

        async def create(self, **kwargs: Any) -> Any:  # noqa: ANN401
            """Record the request.

            Parameters
            ----------
            **kwargs : Any
                Request.

            Returns
            -------
            Any
                A response.
            """
            sent.update(kwargs)
            usage = SimpleNamespace(
                input_tokens=10,
                output_tokens=3,
                cache_read_input_tokens=None,
                cache_creation_input_tokens=5,
            )
            return SimpleNamespace(content=[Block()], usage=usage)

    model = AnthropicModel("haiku", client=SimpleNamespace(messages=Messages()))
    reply = anyio.run(model.reply, "sys", [{"name": "t"}], [{"role": "user", "content": "q"}])
    assert model.name == "claude-haiku-5-5" and sent["model"] == "claude-haiku-5-5"
    assert sent["system"] == "sys" and sent["dump"] == {"mode": "json", "exclude_none": True}
    assert reply.content == [{"type": "text", "text": "hi"}]
    assert (reply.input_tokens, reply.output_tokens, reply.cache_read_tokens) == (15, 3, 0)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    assert AnthropicModel("claude-x").name == "claude-x"


def _api_error(kind: type, message: str) -> Exception:
    """Build an Anthropic API error.

    Parameters
    ----------
    kind : type
        Error class.
    message : str
        Message.

    Returns
    -------
    Exception
        The error.
    """
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return kind(message, response=httpx2.Response(400, request=request), body=None)


@pytest.mark.parametrize(
    ("error", "fatal"),
    [
        (_api_error(anthropic.AuthenticationError, "bad key"), "bad key"),
        (
            _api_error(anthropic.BadRequestError, "Your credit balance is too low"),
            "out of API credit",
        ),
        (_api_error(anthropic.BadRequestError, "tools: invalid schema"), None),
    ],
)
def test_anthropic_errors(error: Exception, fatal: str | None) -> None:
    """Key and credit problems stop the eval; other request errors fail one run."""

    async def create(**kwargs: Any) -> Any:  # noqa: ANN401, ARG001
        """Raise the error under test.

        Parameters
        ----------
        **kwargs : Any
            Request.
        """
        raise error

    model = AnthropicModel("haiku", client=SimpleNamespace(messages=SimpleNamespace(create=create)))
    expected = FatalModelError if fatal else type(error)
    with pytest.raises(expected, match=fatal or "invalid schema"):
        anyio.run(model.reply, "s", [], [])


def test_fatal_errors_stop_the_matrix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A fatal model error ends the run instead of failing every case, and ``ngw eval`` exits 3."""

    class Fatal(FixedModel):
        """Has no credit."""

        async def reply(self, *args: Any) -> Reply:  # noqa: ANN401
            """Fail.

            Parameters
            ----------
            *args : Any
                Ignored.

            Raises
            ------
            FatalModelError
                Always.
            """
            raise FatalModelError("out of API credit")

    with pytest.raises(FatalModelError):
        anyio.run(run_case, _case(), Fatal([]), _workbench(tmp_path))
    monkeypatch.setattr(evals, "AnthropicModel", lambda _name: Fatal([]))
    args = ["eval", "run", str(CASES), "--offline", "--only", "cell_in_round", "--models", "opus"]
    assert main([*args, "--env-file", str(tmp_path / "none")]) == 3
    assert "stopped: out of API credit" in capsys.readouterr().err


def test_missing_ids_warn(tmp_path: Path) -> None:
    """Point layers warn about requested ids that aren't in a round's table."""
    wb = _workbench(tmp_path)
    params = {"mouse": "800792", "rounds": ["R1", "R2"], "cell_ids": [1, 4]}
    warnings = wb.run_recipe("hcr_ctl", "cell_annotations", params)["warnings"]
    assert "R2 cells: cell_id [1] not in table 'cell_centroids'" in warnings
    assert not any(w.startswith("R1 cells") for w in warnings)


def test_headless_viewer() -> None:
    """The headless viewer keeps history, edits copies, and refuses screenshots."""
    viewer = HeadlessViewer()
    assert viewer.undo() is False
    viewer.show({"layers": [{"name": "a"}]})
    viewer.show({"layers": [{"name": "b"}]})
    viewer.state["layers"].clear()
    assert viewer.summary()["layers"][0]["name"] == "b"
    assert viewer.edit(lambda s: {**s, "position": [1, 2, 3]})["position"] == [1, 2, 3]
    assert viewer.undo() is True and viewer.state == {"layers": [{"name": "a"}]}
    viewer.bind_key("alt+digit1", "x", print)
    viewer.on_change(print)
    viewer.set_status("review", "hi")
    assert viewer.status == {"review": "hi"}
    with pytest.raises(ViewerError, match="eval run"):
        viewer.screenshot()


# --- CLI -----------------------------------------------------------------------------------


def test_cli_eval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``ngw eval run`` writes results and exits 0 when all pass; ``report`` re-renders them."""
    monkeypatch.chdir(PROJECTS.parent)
    out = tmp_path / "run"
    code = main([
        "eval",
        "run",
        "--offline",
        "--only",
        "cell_in_round|^session$",
        "--out",
        str(out),
    ])
    text = capsys.readouterr().out
    assert code == 0, text
    assert (
        "PASS scripted" in text and "hcr_ctl/which_cell" in text and (out / "report.md").is_file()
    )
    assert main(["eval", "report", str(out / "results.jsonl")]) == 0
    assert "| hcr_ctl/cell_in_round | 1/1 |" in capsys.readouterr().out
    code = main(["eval", "run", str(CASES), "--offline", "--only", "^nothing$"])
    assert code == 2 and "no cases selected" in capsys.readouterr().err


def test_cli_eval_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Named models read the key and run through AnthropicModel; failures exit 1."""
    made = []

    def fake(name: str) -> FixedModel:
        """Stand in for AnthropicModel.

        Parameters
        ----------
        name : str
            Model name.

        Returns
        -------
        FixedModel
            A model that answers "Done.".
        """
        made.append(name)
        return FixedModel([{"type": "text", "text": "Done."}])

    monkeypatch.setattr(evals, "AnthropicModel", fake)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("MY_KEY=k\n", encoding="utf-8")
    args = ["eval", "run", str(CASES), "--offline", "--only", "cell_in_round", "--models", "haiku"]
    code = main([
        *args,
        "--env-file",
        str(env),
        "--key-env",
        "MY_KEY",
        "--out",
        str(tmp_path / "o"),
    ])
    assert code == 1 and made == ["haiku"] and "FAIL fixed" in capsys.readouterr().out
    assert __import__("os").environ["ANTHROPIC_API_KEY"] == "k"


def test_cli_eval_bad_cases(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Invalid case files exit 2 with the reason."""
    bad = tmp_path / "bad.yaml"
    bad.write_text("id: [", encoding="utf-8")
    assert main(["eval", "run", str(bad)]) == 2
    assert "bad.yaml" in capsys.readouterr().err


def test_results_json_is_plain(tmp_path: Path) -> None:
    """Results serialize to plain JSON (no numpy or pydantic types)."""
    results = anyio.run(run_matrix, [_case()], [ScriptedModel], PROJECTS, 1, True)
    jsonl, _ = write_results(results, tmp_path)
    assert json.loads(jsonl.read_text(encoding="utf-8"))["passed"] is True


# --- screenshots and case details ----------------------------------------------------------


class ShotViewer:
    """Stands in for the live viewer when taking screenshots."""

    url = "http://127.0.0.1:1/v/x/"

    def __init__(self, fail: set[str] | None = None) -> None:
        """Start empty.

        Parameters
        ----------
        fail : set[str] or None
            Layer names whose views fail to capture.
        """
        self.fail = fail or set()
        self.shown: list[dict[str, Any]] = []
        self.timeouts: list[float] = []

    def show(self, state: dict[str, Any]) -> None:
        """Record the view.

        Parameters
        ----------
        state : dict
            State.
        """
        self.shown.append(state)

    def screenshot(self, size: tuple[int, int], timeout: float) -> bytes:
        """Return a fake PNG, or fail for some views.

        Parameters
        ----------
        size : tuple[int, int]
            Size.
        timeout : float
            Timeout.

        Returns
        -------
        bytes
            Image bytes.

        Raises
        ------
        ViewerError
            For views listed in ``fail``.
        """
        self.timeouts.append(timeout)
        if self.shown[-1]["layers"][0]["name"] in self.fail:
            raise ViewerError("no browser")
        return b"png" + bytes(size[0] % 256 for _ in range(1))


def _run(case: str, model: str, passed: bool = True, layer: str | None = "a", **kw: Any) -> Result:  # noqa: ANN401
    """Make a result with an optional final view.

    Parameters
    ----------
    case : str
        Case.
    model : str
        Model.
    passed : bool
        Passed.
    layer : str or None
        Layer name of the final view; None for no view.
    **kw : Any
        Other fields.

    Returns
    -------
    Result
        The result.
    """
    state = {"layers": [{"name": layer}]} if layer else None
    return Result(case, model, 0, passed, final_state=state, **kw)


def test_screenshots(tmp_path: Path) -> None:
    """One passing run with a view per case is captured, preferring a model; misses are skipped."""
    results = [
        _run("p/a", "sonnet", layer="sonnet view"),
        _run("p/a", "haiku", layer="haiku view"),
        _run("p/b", "haiku", passed=False),
        _run("p/b", "sonnet", layer="bad"),
        _run("p/c", "haiku", layer=None),
    ]
    assert list(shots.pick_runs(results)) == ["p/a", "p/b"]
    assert shots.pick_runs(results)["p/a"].model == "sonnet"
    assert shots.pick_runs(results, "haiku")["p/a"].model == "haiku"
    viewer, seen = ShotViewer(fail={"bad"}), []
    index = shots.take_screenshots(
        results,
        tmp_path,
        viewer,
        (10, 5),
        "haiku",
        settle=0,
        on_shot=lambda c, e: seen.append((c, e)),
    )
    assert index == {"p/a": {"file": "shots/p__a.png", "model": "haiku", "repeat": 0}}
    assert seen == [("p/a", None), ("p/b", "no browser")]
    assert viewer.timeouts == [600.0, 120.0, 120.0]
    assert shots.load_shots(tmp_path) == index
    again = ShotViewer()
    assert list(shots.take_screenshots(results, tmp_path, again, settle=0, tries=1)) == [
        "p/a",
        "p/b",
    ]
    assert [s["layers"][0]["name"] for s in again.shown] == ["bad"]
    (tmp_path / "shots" / "p__b.png").unlink()
    (tmp_path / "shots" / "p__a.png").unlink()
    assert shots.load_shots(tmp_path) == {}
    assert shots.load_shots(tmp_path / "none") == {}
    shots.take_screenshots(results[:1], tmp_path / "quiet", ShotViewer(), settle=0)


def test_case_details() -> None:
    """Each case gets its description, prompts, checks, screenshot and per-model runs."""
    calls = [
        {"name": "run_recipe", "ok": True, "turn": 0},
        {"name": "get_view", "ok": False, "turn": 1},
    ]
    turns = [{"user": "go", "answer": "ok"}, {"user": "again", "answer": "a | b\nc"}]
    results = [
        Result(
            "p/a",
            "m1",
            0,
            True,
            tool_calls=calls,
            turns=turns,
            answer="a | b\nc",
            description="Do a.",
            tags=["nav"],
            checks=[{"panels": 2}],
        ),
        Result("p/a", "m1", 1, False, turns=turns),
        Result("p/b", "m2", 0, True, tool_calls=calls[:1], turns=turns[:1], answer="x" * 300),
        Result("p/c", "m1", 0, True, turns=turns[:1]),
    ]
    text = report_markdown(
        results,
        {
            "p/a": {
                "file": "shots/p__a.png",
                "model": "m1",
                "repeat": 0,
                "note": "From the browser.",
            }
        },
    )
    assert "*Final view of m1, run 0. From the browser.*" in text
    assert "### a\n\nDo a. *(nav)*\n\n> **User:** go  \n> **User:** again  " in text
    assert "Checks: `panels: 2`" in text and "![p/a](shots/p__a.png)" in text
    assert "| m1 | 1/2 | T1: run_recipe; T2: get_view ✗ | a \\| b c |" in text
    assert "| m2 | 1/1 | run_recipe | " + "x" * 239 + "… |" in text
    assert "| m1 | 1/1 | (none) |" in text
    broken = Result("p/d", "m1", 0, False, tool_calls=calls, turns=turns[:1])
    assert "T1: run_recipe; T2: get_view ✗" in report_markdown([broken])
    assert "## What was tested" not in report_markdown(results, details=False)


def test_cli_eval_shots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``ngw eval shots`` captures views and rewrites the report; ``report --write`` keeps them."""
    jsonl, _ = write_results([_run("p/a", "haiku", description="Do a.")], tmp_path)
    monkeypatch.setattr(cli, "LiveViewer", lambda bind, port: ShotViewer())
    monkeypatch.setattr(shots.time, "sleep", lambda _s: None)
    opened = []
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    assert main(["eval", "shots", str(jsonl), "--size", "10x5", "--open"]) == 0
    assert opened == [ShotViewer.url] and "shot p/a" in capsys.readouterr().out
    report = tmp_path / "report.md"
    assert "![p/a](shots/p__a.png)" in report.read_text(encoding="utf-8")
    report.unlink()
    assert main(["eval", "report", str(jsonl), "--write"]) == 0
    assert "![p/a](shots/p__a.png)" in report.read_text(encoding="utf-8")
    monkeypatch.setattr(cli, "LiveViewer", lambda bind, port: ShotViewer(fail={"a"}))
    assert main(["eval", "shots", str(jsonl)]) == 0
    assert "shot p/a" not in capsys.readouterr().out
    assert main(["eval", "shots", str(jsonl), "--redo"]) == 1
    assert "FAIL p/a  no browser" in capsys.readouterr().out

    def broken(bind: str, port: int) -> Any:  # noqa: ANN401
        """Fail to start.

        Parameters
        ----------
        bind : str
            Address.
        port : int
            Port.

        Raises
        ------
        ViewerError
            Always.
        """
        raise ViewerError("needs the live extra")

    monkeypatch.setattr(cli, "LiveViewer", broken)
    assert main(["eval", "shots", str(jsonl)]) == 1
    assert "needs the live extra" in capsys.readouterr().err
