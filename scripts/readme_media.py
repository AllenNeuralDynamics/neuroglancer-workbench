"""Record the README's screenshots and GIFs from a running app (``ngw app``).

Usage (the chat scenes call the model, so the app needs a key; a few cents with sonnet)::

    uv run ngw app --port 8781 --env-file ../.env --key-env ANTHROPIC_API_KEY_NGWB_DEV
    uv run python scripts/readme_media.py --app http://127.0.0.1:8781 [--scenes hero,atlas,...]

Needs Playwright with Microsoft Edge (a visible window: headless WebGL renders blank tiles), its
recorder (``playwright install ffmpeg``) and an ffmpeg on the PATH or from
``pip install imageio-ffmpeg``.
Writes ``docs/media/*.png`` and ``*.gif``; ``--reencode`` remakes GIFs from the kept recordings.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from playwright.sync_api import Frame, Page, sync_playwright

OUT = Path(__file__).resolve().parents[1] / "docs" / "media"
RAW = (
    OUT / "raw"
)  # recordings and their marks, to re-encode GIFs without recording again (not committed)
SIZE = {"width": 1440, "height": 820}
P3_MOUSE = "839909"  # recipes (P3 pack)
ATLAS_MOUSE = "800792"  # an HCR mouse in the atlas (hcr_ctl pack)
SAGE_VIEW = "s3://aind-scratch-data/neuroglancer-workbench/views/788406/inhibitory_coreg.json"
# Screen position (inside the atlas frame) of the first visible point whose name contains `must`.
ATLAS_POINT = """q => {
  const p = visible.find(p => (!q.search || matches(p)) && p.name.includes(q.must));
  if (!p) return null;
  const [x, y] = toScreen(p.xy[state.layout]);
  const r = canvas.getBoundingClientRect();
  return {x: r.left + x, y: r.top + y, name: p.name};
}"""


def ffmpeg() -> str:
    """Find an ffmpeg executable.

    Returns
    -------
    str
        Path of ffmpeg.
    """
    found = shutil.which("ffmpeg")
    if found:
        return found
    import imageio_ffmpeg  # noqa: PLC0415

    return imageio_ffmpeg.get_ffmpeg_exe()


def to_gif(
    video: Path,
    out: Path,
    start: float,
    end: float,
    width: int = 900,
    fps: int = 6,
    speed: float = 1.0,
    colors: int = 128,
) -> None:
    """Cut ``[start, end]`` seconds from a recording into a looping GIF with its own palette."""
    pts = f"setpts=PTS/{speed}," if speed != 1 else ""
    chain = (
        f"trim=start={start:.2f}:end={end:.2f},setpts=PTS-STARTPTS,{pts}fps={fps},"
        f"scale={width}:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors={colors}:stats_mode=diff[p];"
        "[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle"
    )
    subprocess.run(
        [
            ffmpeg(),
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(video),
            "-filter_complex",
            chain,
            "-loop",
            "0",
            str(out),
        ],
        check=True,
    )
    print(
        f"  {out.name}: {out.stat().st_size / 1e6:.1f} MB ({end - start:.0f} s at {speed}x)",
        flush=True,
    )


class Recorder:
    """One browser window, optionally recording video; ``mark`` notes times since it opened."""

    def __init__(self, play, app: str, video: bool = True) -> None:  # noqa: ANN001
        """Open the window on the app and wait for its first status."""
        self.tmp = Path(tempfile.mkdtemp(prefix="ngw-media-"))
        self.browser = play.chromium.launch(channel="msedge", headless=False)
        options: dict = {"viewport": SIZE, "device_scale_factor": 1}
        if video:
            options |= {"record_video_dir": str(self.tmp), "record_video_size": SIZE}
        self.context = self.browser.new_context(**options)
        self.t0 = time.time()
        self.page = self.context.new_page()
        self.page.goto(app)
        self.page.wait_for_function(
            "() => typeof status !== 'undefined' && status !== null", timeout=60000
        )
        self.marks: dict[str, float] = {}

    def mark(self, name: str) -> None:
        """Note a time."""
        self.marks[name] = time.time() - self.t0

    def close(self, scene: str | None = None) -> Path | None:
        """Close the window.

        Parameters
        ----------
        scene : str or None
            Keep the recording as ``raw/<scene>.webm``, with its marks.

        Returns
        -------
        Path or None
            The recording (None without video).
        """
        video = self.page.video
        self.context.close()
        self.browser.close()
        if not video:
            return None
        path = Path(video.path())
        if scene:
            RAW.mkdir(parents=True, exist_ok=True)
            path = Path(shutil.copy(path, RAW / f"{scene}.webm"))
            (RAW / f"{scene}.json").write_text(json.dumps(self.marks, indent=1), "utf-8")
        return path


def atlas(page: Page) -> Frame:
    """Show the atlas tab.

    Returns
    -------
    Frame
        The atlas frame, once its points are drawn.

    Raises
    ------
    RuntimeError
        If the frame doesn't appear.
    """
    page.click("button.tab[data-tab=atlas]")
    page.wait_for_selector("#pane-atlas iframe")
    for _ in range(100):
        frame = next((f for f in page.frames if "/atlas/" in f.url), None)
        if frame:
            frame.wait_for_function(
                "() => typeof visible !== 'undefined' && visible.length > 100", timeout=60000
            )
            return frame
        time.sleep(0.2)
    raise RuntimeError("atlas frame not found")


def at(page: Page, frame: Frame, point: dict) -> tuple[float, float]:
    """Convert a point of the atlas frame to page coordinates.

    Returns
    -------
    tuple[float, float]
        Page x and y.
    """
    box = page.locator("#pane-atlas iframe").bounding_box()
    return box["x"] + point["x"], box["y"] + point["y"]


def pick(page: Page, frame: Frame, query: str, must: str) -> str:
    """Search the atlas, hover the matching point, select it and open it in the viewer.

    Returns
    -------
    str
        The dataset's name.

    Raises
    ------
    RuntimeError
        If no point matches.
    """
    frame.click("#search")
    frame.type("#search", query, delay=120)
    time.sleep(1.0)
    point = frame.evaluate(ATLAS_POINT, {"must": must, "search": True})
    if point is None:
        raise RuntimeError(f"no atlas point for {query}/{must}")
    page.mouse.move(*at(page, frame, point), steps=25)
    time.sleep(1.5)  # the hover card
    page.mouse.down()
    page.mouse.up()
    time.sleep(1.5)
    frame.click("#openApp")
    return point["name"]


def wait_viewer(page: Page, seconds: float) -> None:
    """Wait on the viewer tab while data streams in."""
    page.wait_for_selector("#pane-viewer.on iframe", timeout=30000)
    time.sleep(seconds)


def chat(page: Page, text: str, timeout: float = 240) -> None:
    """Type a request, send it and wait until the reply ends."""
    page.click("#input")
    page.type("#input", text, delay=35)
    time.sleep(0.6)
    page.click("#send")
    page.wait_for_function("() => running", timeout=10000)
    page.wait_for_function(
        "() => !running && $('send').textContent.trim() === 'Send'", timeout=timeout * 1000
    )
    time.sleep(1)
    page.wait_for_function(
        "() => !running && $('send').textContent.trim() === 'Send'", timeout=timeout * 1000
    )


def set_model(page: Page, model: str) -> None:
    """Pick the chat model in the settings drawer (opened and closed again)."""
    page.click("#setBtn")
    page.select_option("#model", model)
    time.sleep(0.5)
    page.click("#setBtn")


def scene_hero(play, app: str) -> None:  # noqa: ANN001
    """Atlas -> pick an HCR round of the P3 mouse -> it opens in the viewer -> one chat edit."""
    rec = Recorder(play, app)
    page = rec.page
    set_model(page, "sonnet")
    page.click("#newBtn")
    frame = atlas(page)
    time.sleep(1)
    rec.mark("start")
    pick(page, frame, ATLAS_MOUSE, f"HCR_{ATLAS_MOUSE}")
    wait_viewer(page, 5)
    chat(
        page,
        "Show this mouse's round R1 cells coloured by ROI quality class, "
        "zoom to a 300 µm field of view "
        "and turn on the good and bad classes",
    )
    time.sleep(14)
    rec.mark("end")
    encode_hero(rec.close("hero"), rec.marks)


def encode_hero(video: Path, marks: dict) -> None:
    """Encode the hero GIF."""
    to_gif(video, OUT / "hero.gif", marks["start"], marks["end"], width=800, fps=5, speed=2.4)


def scene_atlas(play, app: str) -> None:  # noqa: ANN001
    """Take the atlas stills: the map with a dataset selected, and the scale layout."""
    rec = Recorder(play, app, video=False)
    page = rec.page
    page.click("#chatToggle")  # more room for the map
    frame = atlas(page)
    time.sleep(1.5)
    box = page.locator("#pane-atlas iframe").bounding_box()
    point = frame.evaluate(ATLAS_POINT, {"must": f"HCR_{ATLAS_MOUSE}"})
    if point:
        x, y = at(page, frame, point)
        page.mouse.move(x, y, steps=5)
        page.mouse.down()
        page.mouse.up()
        page.mouse.wheel(0, -150)  # zoom one step around the selected dataset
        time.sleep(0.5)
        page.mouse.move(box["x"] + 20, box["y"] + box["height"] - 20)  # no hover card in the still
    time.sleep(2)
    page.screenshot(path=str(OUT / "atlas.png"))
    frame.select_option("#layout", "scale")
    time.sleep(2)
    point = frame.evaluate(ATLAS_POINT, {"must": "exaSPIM"}) or frame.evaluate(
        ATLAS_POINT, {"must": "HCR_"}
    )
    if point:
        page.mouse.move(*at(page, frame, point), steps=5)
        time.sleep(1.5)
    page.screenshot(path=str(OUT / "atlas_scale.png"))
    rec.close()


def scene_chat(play, app: str) -> None:  # noqa: ANN001
    """Record the chat driving the view: a P3 recipe (cell types as masks), then edits."""
    rec = Recorder(play, app)
    page = rec.page
    set_model(page, "sonnet")
    page.click("#newBtn")
    page.click("button.tab[data-tab=viewer]")
    time.sleep(1)
    rec.mark("start")
    chat(
        page,
        f"Show the Pvalb and Sst cells of mouse {P3_MOUSE} in round R1 as masks, "
        "coloured by cell type",
    )
    time.sleep(12)
    page.screenshot(path=str(OUT / "segmentation.png"))
    chat(
        page,
        "Zoom to a 300 µm field of view "
        "and drop a point annotation at the centre labelled 'look here'",
    )
    time.sleep(8)
    rec.mark("end")
    page.screenshot(path=str(OUT / "chat.png"))
    encode_chat(rec.close("chat"), rec.marks)


def encode_chat(video: Path, marks: dict) -> None:
    """Encode the chat GIF."""
    to_gif(video, OUT / "chat.gif", marks["start"], marks["end"], width=860, fps=5, speed=2.4)


def scene_link_meshes(play, app: str) -> None:  # noqa: ANN001
    """Record pasting a shared view (with meshes), copying it, and turning the 3D panel."""
    rec = Recorder(play, app)
    page = rec.page
    page.click("#chatToggle")  # the whole width for the viewer
    page.click("button.tab[data-tab=viewer]")
    time.sleep(2)
    rec.mark("start")
    page.click("#linkBtn")
    time.sleep(0.8)
    page.click("#linkIn")
    page.type("#linkIn", SAGE_VIEW, delay=12)
    time.sleep(0.8)
    page.click("#linkOpen")
    wait_viewer(page, 6)
    page.click("#linkBtn")
    time.sleep(1.2)
    page.click("#linkCopy")
    time.sleep(2.5)
    rec.mark("link_end")
    page.click("#linkBtn")
    time.sleep(70)  # the coregistered cells' meshes over the network
    box = page.locator("#pane-viewer iframe").bounding_box()
    cx, cy = box["x"] + box["width"] * 0.75, box["y"] + box["height"] * 0.5  # the 3D panel of xy-3d
    rec.mark("rotate")
    page.mouse.move(cx - 150, cy)
    page.mouse.down()
    page.mouse.move(cx + 150, cy + 30, steps=90)
    page.mouse.move(cx - 60, cy - 20, steps=60)
    page.mouse.up()
    time.sleep(1)
    rec.mark("end")
    page.screenshot(path=str(OUT / "meshes.png"))
    encode_link(rec.close("link"), rec.marks)


def encode_link(video: Path, marks: dict) -> None:
    """Encode the link-panel and meshes GIFs."""
    to_gif(video, OUT / "link.gif", marks["start"], marks["link_end"], width=900, fps=6)
    to_gif(video, OUT / "meshes.gif", marks["rotate"], marks["end"], width=860, fps=8)


def scene_projects(play, app: str) -> None:  # noqa: ANN001
    """Stills: the recipe cards, and the sources window of the P3 pack."""
    rec = Recorder(play, app, video=False)
    page = rec.page
    page.click("button.tab[data-tab=projects]")
    page.wait_for_selector(".card[data-id]")
    time.sleep(1)
    page.screenshot(path=str(OUT / "projects.png"))
    page.click(".card[data-id=p3] [data-sources]")
    page.wait_for_selector("#srcModal:not([hidden])")
    time.sleep(1)
    page.screenshot(path=str(OUT / "projects_sources.png"))
    rec.close()


ENCODERS: dict[str, Callable] = {"hero": encode_hero, "chat": encode_chat, "link": encode_link}
SCENES: dict[str, Callable] = {
    "hero": scene_hero,
    "atlas": scene_atlas,
    "chat": scene_chat,
    "link": scene_link_meshes,
    "projects": scene_projects,
}


def main() -> None:
    """Record the chosen scenes."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--app", default="http://127.0.0.1:8781/")
    parser.add_argument("--scenes", default=",".join(SCENES))
    parser.add_argument(
        "--reencode", action="store_true", help="only re-encode GIFs from the kept recordings"
    )
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if args.reencode:
        for name in args.scenes.split(","):
            if name in ENCODERS and (RAW / f"{name}.webm").exists():
                ENCODERS[name](
                    RAW / f"{name}.webm", json.loads((RAW / f"{name}.json").read_text("utf-8"))
                )
        return
    with sync_playwright() as play:
        for name in args.scenes.split(","):
            print(f"scene {name}", flush=True)
            SCENES[name](play, args.app)


if __name__ == "__main__":
    main()
