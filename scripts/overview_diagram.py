"""Draw the workbench's one-slide overview (``docs/media/overview.svg`` and ``overview.png``).

A visual abstract for non-technical audiences, styled after the Allen Institute brand (Arial, Page 1 background,
primary colours as accents). a/ND data and project packs go in, the workbench (atlas, assistant, recipes) turns a
plain-language request into a Neuroglancer view, coding agents use the same tools through the MCP server, and the
view can be shared. Thumbnails are cropped from the README media, so run ``scripts/readme_media.py`` first::

    uv run python scripts/overview_diagram.py
"""

# ruff: noqa: E501, W505  (SVG markup reads better on one line)
from __future__ import annotations

import base64
import io
from pathlib import Path

from PIL import Image

MEDIA = Path(__file__).resolve().parents[1] / "docs" / "media"
W, H = 1600, 900
BLACK, WHITE, PAGE1, PAGE2, GRAY2 = "#000000", "#FFFFFF", "#F3F0E8", "#DED9D1", "#737373"
BLUE, VIOLET, MAROON, TEAL = "#6464FF", "#8246E1", "#CD0F55", "#00A59B"
GREEN, ORANGE, OCHRE = "#CDEB05", "#FF6E00", "#DC9600"
FONT = "Arial, Helvetica, sans-serif"


def thumb(name: str, box: tuple[int, int, int, int], size: tuple[int, int], frame: int = 0) -> str:
    """Crop a README image (or a GIF frame) and return it as a data URI.

    Parameters
    ----------
    name : str
        File in ``docs/media``.
    box : tuple
        Crop box (left, top, right, bottom) in pixels.
    size : tuple
        Output width and height.
    frame : int
        GIF frame.

    Returns
    -------
    str
        ``data:image/jpeg;base64,...``.
    """
    img = Image.open(MEDIA / name)
    if frame:
        img.seek(frame)
    img = img.convert("RGB").crop(box).resize(size, Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def text(
    x: float,
    y: float,
    s: str,
    size: int = 18,
    color: str = BLACK,
    bold: bool = False,
    anchor: str = "start",
) -> str:
    """Draw a line of text.

    Returns
    -------
    str
        SVG.
    """
    weight = ' font-weight="700"' if bold else ""
    return f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}"{weight} text-anchor="{anchor}">{s}</text>'


def image(x: int, y: int, w: int, h: int, uri: str) -> str:
    """Draw an image, cropped to fill its box.

    Returns
    -------
    str
        SVG.
    """
    return f'<image href="{uri}" x="{x}" y="{y}" width="{w}" height="{h}" preserveAspectRatio="xMidYMid slice"/>'


def arrow(x1: int, y1: int, x2: int, y2: int, label: str = "", dy: int = -12) -> str:
    """Draw a straight black arrow with an optional label above its middle.

    Returns
    -------
    str
        SVG.
    """
    out = f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{BLACK}" stroke-width="3" marker-end="url(#head)"/>'
    if label:
        out += text((x1 + x2) / 2, (y1 + y2) / 2 + dy, label, 17, GRAY2, anchor="middle")
    return out


def card(x: int, y: int, w: int, h: int, accent: str, title: str) -> str:
    """Draw a square white card with a coloured bar on its left and a bold title.

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{WHITE}"/>'
        f'<rect x="{x}" y="{y}" width="8" height="{h}" fill="{accent}"/>'
        + text(x + 30, y + 44, title, 26, bold=True)
    )


def icon_data(cx: int, cy: int, color: str) -> str:
    """Draw a database cylinder.

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<g fill="none" stroke="{color}" stroke-width="3"><ellipse cx="{cx}" cy="{cy - 14}" rx="22" ry="8"/>'
        f'<path d="M{cx - 22},{cy - 14} v28 a22,8 0 0 0 44,0 v-28"/><path d="M{cx - 22},{cy} a22,8 0 0 0 44,0"/></g>'
    )


def icon_book(cx: int, cy: int, color: str) -> str:
    """Draw an open book (recipes).

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<g fill="none" stroke="{color}" stroke-width="3" stroke-linejoin="round">'
        f'<path d="M{cx},{cy - 14} l-26,-6 v30 l26,6 l26,-6 v-30 z"/>'
        f'<line x1="{cx}" y1="{cy - 14}" x2="{cx}" y2="{cy + 16}"/></g>'
    )


def icon_person(cx: int, cy: int, color: str) -> str:
    """Draw an outlined person.

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<g fill="none" stroke="{color}" stroke-width="3"><circle cx="{cx}" cy="{cy - 14}" r="10"/>'
        f'<path d="M{cx - 18},{cy + 20} v-6 a18,14 0 0 1 36,0 v6"/></g>'
    )


def icon_bot(cx: int, cy: int, color: str) -> str:
    """Draw an outlined robot (coding agent).

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<g fill="none" stroke="{color}" stroke-width="3"><rect x="{cx - 18}" y="{cy - 20}" width="36" height="30"/>'
        f'<line x1="{cx}" y1="{cy - 20}" x2="{cx}" y2="{cy - 28}"/>'
        f'<circle cx="{cx - 7}" cy="{cy - 6}" r="3"/><circle cx="{cx + 7}" cy="{cy - 6}" r="3"/>'
        f'<line x1="{cx - 24}" y1="{cy + 18}" x2="{cx + 24}" y2="{cy + 18}"/></g>'
    )


def icon_link(cx: int, cy: int, color: str) -> str:
    """Draw a chain link.

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<g fill="none" stroke="{color}" stroke-width="3.5">'
        f'<rect x="{cx - 26}" y="{cy - 9}" width="30" height="18" rx="9" transform="rotate(-30 {cx} {cy})"/>'
        f'<rect x="{cx - 4}" y="{cy - 9}" width="30" height="18" rx="9" transform="rotate(-30 {cx} {cy})"/></g>'
    )


def icon_plug(cx: int, cy: int, color: str) -> str:
    """Draw a plug (MCP server).

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<g fill="none" stroke="{color}" stroke-width="3"><rect x="{cx - 14}" y="{cy - 8}" width="28" height="18"/>'
        f'<line x1="{cx - 7}" y1="{cy - 8}" x2="{cx - 7}" y2="{cy - 20}"/>'
        f'<line x1="{cx + 7}" y1="{cy - 8}" x2="{cx + 7}" y2="{cy - 20}"/>'
        f'<line x1="{cx}" y1="{cy + 10}" x2="{cx}" y2="{cy + 22}"/></g>'
    )


def chat_mock(x: int, y: int, w: int, h: int) -> str:
    """Draw a chat: a question, two tool calls with ticks, and the start of a reply.

    Returns
    -------
    str
        SVG.
    """
    mono = 'font-family="Consolas, monospace"'
    calls = "".join(
        f'<rect x="{x + 12}" y="{y + 92 + k * 38}" width="{w - 24}" height="30" fill="#222" stroke="#444"/>'
        f'<text x="{x + 22}" y="{y + 112 + k * 38}" font-size="13" fill="{GREEN}">\u2713</text>'
        f'<text x="{x + 38}" y="{y + 112 + k * 38}" font-size="13" fill="#eee" {mono}>{name}</text>'
        for k, name in enumerate(("run_recipe", "set_view"))
    )
    reply = "".join(
        f'<rect x="{x + 12}" y="{y + 178 + i * 18}" width="{w - 24 - (i % 2) * 30}" height="8" fill="#555"/>'
        for i in range(3)
    )
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#111111"/>'
        f'<rect x="{x + 34}" y="{y + 18}" width="{w - 46}" height="58" fill="{BLUE}"/>'
        + text(x + 46, y + 42, "Show the Pvalb", 14, WHITE)
        + text(x + 46, y + 62, "cells in round 1", 14, WHITE)
        + calls
        + reply
    )


def build() -> str:
    """Compose the overview.

    Returns
    -------
    str
        The SVG document.
    """
    atlas = thumb("atlas.png", (330, 60, 1100, 760), (300, 250))
    seg = thumb("segmentation.png", (40, 120, 980, 800), (290, 210))
    mesh = thumb("meshes.gif", (440, 70, 840, 470), (200, 210), frame=40)

    parts = [
        f'<rect width="{W}" height="{H}" fill="{PAGE1}"/>',
        '<defs><marker id="head" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" '
        f'orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{BLACK}"/></marker></defs>',
        # title
        text(60, 80, "Neuroglancer-workbench", 44, bold=True),
        text(60, 118, "Neural Dynamics data to shareable 3D views the easy(ish) way", 20, GRAY2),
        f'<rect x="60" y="136" width="90" height="6" fill="{BLUE}"/>',
        # people and agents
        icon_person(700, 92, BLACK),
        text(732, 86, "scientists", 20, bold=True),
        text(732, 110, "ask in plain language", 16, GRAY2),
        arrow(700, 128, 700, 200),
        icon_bot(990, 96, BLACK),
        text(1026, 86, "coding agents", 20, bold=True),
        text(1026, 110, "Copilot, Claude, \u2026", 16, GRAY2),
        # inputs
        card(60, 230, 360, 250, TEAL, "a/ND data"),
        icon_data(376, 272, TEAL),
        text(90, 320, "metadata (DocDB)", 19, GRAY2),
        text(90, 350, "imaging volumes (S3)", 19, GRAY2),
        text(90, 380, "~5,800 datasets", 19, GRAY2),
        text(90, 410, "HCR / SmartSPIM / exaSPIM / MRI", 19, GRAY2),
        card(60, 530, 360, 250, ORANGE, "project packs"),
        icon_book(376, 574, ORANGE),
        text(90, 620, "where the data lives", 19, GRAY2),
        text(90, 650, "project-specific recipes", 19, GRAY2),
        # workbench
        f'<rect x="520" y="210" width="580" height="598" fill="{PAGE2}"/>',
        text(548, 256, "workbench", 28, bold=True),
        image(548, 276, 300, 250, atlas),
        text(548, 556, "atlas", 21, bold=True),
        text(548, 580, "find any dataset", 16, GRAY2),
        chat_mock(902, 276, 170, 250),
        text(902, 556, "assistant", 21, bold=True),
        text(902, 580, "AI uses the tools", 16, GRAY2),
        f'<rect x="548" y="640" width="524" height="140" fill="{WHITE}"/>',
        f'<rect x="548" y="640" width="6" height="140" fill="{OCHRE}"/>',
        text(572, 690, "recipes/views", 24, bold=True),
        text(572, 724, "\u201cPvalb cells in round 1\u201d becomes", 17, GRAY2),
        text(572, 748, "a correct, consistent Neuroglancer view", 17, GRAY2),
        # the MCP server sits on the workbench's edge: the door coding agents come in through
        f'<rect x="880" y="168" width="250" height="78" fill="{WHITE}" stroke="{MAROON}" stroke-width="3"/>',
        icon_plug(1100, 208, MAROON),
        text(898, 202, "mcp server", 21, bold=True),
        text(898, 228, "same tools, any agent", 16, GRAY2),
        arrow(990, 128, 990, 162),
        # outputs
        card(1200, 230, 340, 400, BLUE, "live 3D viewer"),
        image(1230, 296, 286, 154, seg),
        image(1230, 464, 286, 142, mesh),
        card(1200, 680, 340, 150, VIOLET, "share a link"),
        icon_link(1496, 722, VIOLET),
        text(1230, 770, "open anywhere, edits included", 17, GRAY2),
        # flows
        arrow(424, 355, 512, 355, "search"),
        arrow(424, 655, 512, 655, "recipes"),
        arrow(1104, 430, 1192, 430, "build"),
        arrow(1370, 634, 1370, 674),
        text(1384, 660, "share", 17, GRAY2),
    ]
    body = "\n".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        f'font-family="{FONT}">\n{body}\n</svg>\n'
    )


def main() -> None:
    """Write the SVG and a 2x PNG (rendered by Edge through Playwright)."""
    svg = build()
    (MEDIA / "overview.svg").write_text(svg, "utf-8")
    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    with sync_playwright() as play:
        browser = play.chromium.launch(channel="msedge")
        page = browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=2)
        page.set_content(f"<html><body style='margin:0'>{svg}</body></html>")
        page.screenshot(path=str(MEDIA / "overview.png"))
        browser.close()
    for name in ("overview.svg", "overview.png"):
        print(f"{name}: {(MEDIA / name).stat().st_size / 1e3:.0f} kB")


if __name__ == "__main__":
    main()
