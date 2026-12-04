"""Claude models the workbench uses: aliases, prices and API-key loading (app and evals)."""

from __future__ import annotations

import os
from pathlib import Path

ALIASES = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
    "fable": "claude-fable-5-2",
}
# USD per million tokens: input, output, cache read (platform.claude.com pricing, 2026-11-25).
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-fable-5-2": (8.0, 40.0, 0.20),
}
KEY_ENV = "ANTHROPIC_API_KEY"


def cost_usd(
    model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int
) -> float | None:
    """Price a run.

    Parameters
    ----------
    model : str
        Model id.
    input_tokens : int
        Input tokens.
    output_tokens : int
        Output tokens.
    cache_read_tokens : int
        Cache-read tokens.

    Returns
    -------
    float or None
        USD, or None for models without a known price.
    """
    if model not in PRICES:
        return None
    pin, pout, pcache = PRICES[model]
    return (input_tokens * pin + output_tokens * pout + cache_read_tokens * pcache) / 1e6


def load_env_key(env_file: Path | None, key_env: str) -> None:
    """Put an API key into ``ANTHROPIC_API_KEY`` from the environment or a ``.env`` file.

    Parameters
    ----------
    env_file : Path or None
        ``.env`` file to read when the variable isn't set.
    key_env : str
        Name of the variable holding the key (in the environment or the file).
    """
    if os.environ.get(key_env):
        os.environ[KEY_ENV] = os.environ[key_env]
        return
    if env_file is None or not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() == key_env:
            os.environ[KEY_ENV] = value.strip().strip("'\"")
