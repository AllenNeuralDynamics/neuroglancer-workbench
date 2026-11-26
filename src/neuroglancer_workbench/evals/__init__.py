"""Agent evals: run scripted or real models through the workbench's MCP tools and check results."""

from .cases import Case, CaseError, load_cases
from .checks import CHECKS, Outcome, ToolCall, run_checks
from .headless import HeadlessViewer
from .models import (
    ALIASES,
    PRICES,
    AnthropicModel,
    FatalModelError,
    Reply,
    ScriptedModel,
    cost_usd,
    load_env_key,
)
from .runner import (
    Result,
    read_results,
    report_markdown,
    run_case,
    run_matrix,
    summarize_results,
    write_results,
)

__all__ = [
    "ALIASES",
    "CHECKS",
    "PRICES",
    "AnthropicModel",
    "Case",
    "CaseError",
    "FatalModelError",
    "HeadlessViewer",
    "Outcome",
    "Reply",
    "Result",
    "ScriptedModel",
    "ToolCall",
    "cost_usd",
    "load_cases",
    "load_env_key",
    "read_results",
    "report_markdown",
    "run_case",
    "run_checks",
    "run_matrix",
    "summarize_results",
    "write_results",
]
