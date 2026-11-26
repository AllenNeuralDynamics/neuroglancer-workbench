"""Eval cases: what the user asks, what state to start from, and how to judge the result.

A case file is YAML holding one case, or ``cases: [...]``. Each case belongs to the pack whose
``evals/`` folder holds it, and carries a scripted ideal run that the scripted model replays,
so CI proves every case is solvable and every check is right without calling a model.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Step(BaseModel):
    """One scripted step: a tool call, or the final answer of a turn.

    Attributes
    ----------
    tool : str or None
        Tool to call.
    args : dict
        Tool arguments.
    answer : str or None
        Final answer text.
    """

    model_config = ConfigDict(extra="forbid")

    tool: str | None = None
    args: dict[str, Any] = {}
    answer: str | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> Step:
        """Require exactly one of ``tool`` and ``answer``.

        Returns
        -------
        Step
            The validated step.

        Raises
        ------
        ValueError
            If both or neither are given.
        """
        if (self.tool is None) == (self.answer is None):
            raise ValueError("a step is either a tool call or an answer")
        return self


class SetupStep(BaseModel):
    """State to establish before the user speaks.

    Attributes
    ----------
    tool : str or None
        Tool to call (must succeed).
    args : dict
        Tool arguments.
    set_position : list[float] or None
        Move the view to ``[x, y, z]`` µm, as if the user navigated there.
    """

    model_config = ConfigDict(extra="forbid")

    tool: str | None = None
    args: dict[str, Any] = {}
    set_position: list[float] | None = None


class Turn(BaseModel):
    """One user message and the scripted ideal response.

    Attributes
    ----------
    user : str
        What the user says.
    script : list[Step]
        Tool calls then a final answer.
    """

    model_config = ConfigDict(extra="forbid")

    user: str
    script: list[Step] = Field(min_length=1)

    @model_validator(mode="after")
    def _ends_with_answer(self) -> Turn:
        """Require the script to end with an answer.

        Returns
        -------
        Turn
            The validated turn.

        Raises
        ------
        ValueError
            If the last step is not an answer.
        """
        if self.script[-1].answer is None:
            raise ValueError("a turn's script must end with an answer")
        return self


class Case(BaseModel):
    """One eval case.

    Attributes
    ----------
    id : str
        Case id, unique within its pack.
    description : str
        What the case tests.
    tags : list[str]
        Categories (navigation, review, ambiguity, ...).
    setup : list[SetupStep]
        State before the first turn.
    turns : list[Turn]
        Conversation.
    checks : list[dict]
        Deterministic checks (see :mod:`neuroglancer_workbench.evals.checks`).
    max_steps : int
        Model calls allowed per turn.
    project : str
        Pack the case belongs to (set when loading).
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    description: str
    tags: list[str] = []
    setup: list[SetupStep] = []
    turns: list[Turn] = Field(min_length=1)
    checks: list[dict[str, Any]] = Field(min_length=1)
    max_steps: int = 10
    project: str = ""


class CaseError(Exception):
    """A case file is invalid; the message says where."""


def load_cases(paths: list[Path]) -> list[Case]:
    """Load cases from files or directories (``*.yaml`` inside them).

    A case's pack is the directory above its ``evals/`` folder.

    Parameters
    ----------
    paths : list[Path]
        Case files or folders.

    Returns
    -------
    list[Case]
        Cases, sorted by pack and id.

    Raises
    ------
    CaseError
        If a file can't be read or a case is invalid or duplicated.
    """
    files = []
    for path in map(Path, paths):
        files += sorted(path.glob("*.yaml")) if path.is_dir() else [path]
    cases: dict[tuple[str, str], Case] = {}
    for file in files:
        try:
            doc = yaml.safe_load(file.read_text(encoding="utf-8"))
            items = doc["cases"] if isinstance(doc, dict) and "cases" in doc else [doc]
            project = file.resolve().parent.parent.name
            for item in items:
                case = Case.model_validate({**item, "project": project})
                if (project, case.id) in cases:
                    raise CaseError(f"{file}: duplicate case id '{case.id}'")
                cases[(project, case.id)] = case
        except (OSError, yaml.YAMLError, TypeError, ValueError) as err:
            raise CaseError(f"{file}: {err}") from err
    return [cases[k] for k in sorted(cases)]
