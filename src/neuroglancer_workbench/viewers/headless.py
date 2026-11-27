"""Headless screenshots of a Neuroglancer view, time-limited so a slow or hung view can't block.

Uses the installed Chrome (or Edge) through Playwright: ``pip install playwright``; no browser
download is needed. WebGL runs in software (SwiftShader), which is slow but deterministic.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .live import ViewerError

CHROME_ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
_INFO = """() => {
  const v = window.viewer;
  if (!v) return null;
  return {
    ready: v.isReady(),
    layers: v.layerManager.managedLayers.map(l => ({name: l.name, visible: l.visible})),
  };
}"""


def _launch(channel: str) -> tuple[Any, Any]:  # noqa: ANN401
    """Start Playwright and a headless browser.

    Parameters
    ----------
    channel : str
        Installed browser: ``chrome`` or ``msedge``.

    Returns
    -------
    tuple
        The Playwright driver and the browser.

    Raises
    ------
    ViewerError
        If Playwright is missing or the browser can't start.
    """
    try:
        from playwright.sync_api import sync_playwright  # noqa: PLC0415 - optional dependency
    except ImportError:
        raise ViewerError("headless screenshots need: pip install playwright") from None
    driver = sync_playwright().start()
    try:
        return driver, driver.chromium.launch(channel=channel, headless=True, args=CHROME_ARGS)
    except Exception as err:  # noqa: BLE001 - any launch failure is reported the same way
        driver.stop()
        raise ViewerError(f"can't start headless {channel}: {err}") from None


def capture(
    url: str,
    out: Path,
    size: tuple[int, int] = (1200, 800),
    timeout: float = 90.0,
    settle: float = 1.0,
    channel: str = "chrome",
    launch: Callable[[str], tuple[Any, Any]] = _launch,
) -> dict[str, Any]:
    """Open a view headless, wait (up to ``timeout``) for its data, and save a screenshot.

    A view that never finishes loading is still captured when the time is up, with
    ``ready: false``, rather than blocking.

    Parameters
    ----------
    url : str
        Viewer URL (a live viewer or a Neuroglancer link).
    out : Path
        PNG to write.
    size : tuple[int, int]
        Window size in pixels.
    timeout : float
        Seconds to wait for the view to finish loading.
    settle : float
        Seconds to wait after it reports ready (for the final draw).
    channel : str
        Installed browser: ``chrome`` or ``msedge``.
    launch : Callable
        Starts the driver and browser (for tests).

    Returns
    -------
    dict
        ``png``, ``ready``, ``seconds`` (until ready or timeout) and ``layers`` (name,
        visible).

    Raises
    ------
    ViewerError
        If the page never shows a viewer.
    """
    driver, browser = launch(channel)
    try:
        page = browser.new_page(viewport={"width": size[0], "height": size[1]})
        page.set_default_timeout(timeout * 1000)
        start = time.perf_counter()
        page.goto(url)
        info = None
        while time.perf_counter() - start < timeout:
            info = page.evaluate(_INFO)
            if info and info["ready"]:
                break
            page.wait_for_timeout(500)
        if info is None:
            raise ViewerError(f"no Neuroglancer viewer at {url} after {timeout:g} s")
        seconds = time.perf_counter() - start
        if info["ready"]:
            page.wait_for_timeout(settle * 1000)
        out.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(out), timeout=30_000)
        return {
            "png": str(out),
            "ready": info["ready"],
            "seconds": round(seconds, 1),
            "layers": info["layers"],
        }
    finally:
        browser.close()
        driver.stop()


def capture_isolated(
    url: str,
    out: Path,
    size: tuple[int, int] = (1200, 800),
    timeout: float = 90.0,
    channel: str = "chrome",
    run: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    """Run :func:`capture` in a separate process, killed if it overruns.

    A separate process is also needed beside a live viewer: Neuroglancer's server switches
    the event loop to one that can't start the browser on Windows.

    Parameters
    ----------
    url : str
        Viewer URL.
    out : Path
        PNG to write.
    size : tuple[int, int]
        Window size.
    timeout : float
        Seconds to wait for the data; the process is killed after ``timeout + 60``.
    channel : str
        Installed browser.
    run : Callable
        ``subprocess.run`` (for tests).

    Returns
    -------
    dict
        As :func:`capture`.

    Raises
    ------
    ViewerError
        If the process fails or overruns.
    """
    cmd = [
        sys.executable, "-m", __name__, url, str(out),
        f"{size[0]}x{size[1]}", str(timeout), channel,
    ]  # fmt: skip
    try:
        done = run(cmd, capture_output=True, text=True, timeout=timeout + 60)
    except subprocess.TimeoutExpired:
        raise ViewerError(
            f"headless capture of {url} was killed after {timeout + 60:g} s"
        ) from None
    if done.returncode != 0:
        lines = (done.stderr or done.stdout).strip().splitlines()
        raise ViewerError(lines[-1] if lines else f"headless capture failed ({done.returncode})")
    return json.loads(done.stdout)


def main(argv: list[str]) -> int:
    """Capture from the command line: ``URL OUT WIDTHxHEIGHT TIMEOUT CHANNEL``; prints JSON.

    Parameters
    ----------
    argv : list[str]
        Arguments.

    Returns
    -------
    int
        0 on success, 1 on failure (message on stderr).
    """
    url, out, size, timeout, channel = argv
    width, height = (int(v) for v in size.split("x"))
    try:
        info = capture(url, Path(out), (width, height), float(timeout), channel=channel)
    except ViewerError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    print(json.dumps(info))
    return 0


if __name__ == "__main__":  # pragma: no cover - entry point of the isolated process
    sys.exit(main(sys.argv[1:]))
