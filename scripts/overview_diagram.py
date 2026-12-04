"""Draw the workbench's one-slide overview (``docs/media/overview.svg`` and ``overview.png``).

A visual abstract for non-technical audiences: AIND data and project packs go in, the workbench (atlas, assistant,
recipes) turns a plain-language request into a Neuroglancer view, and the view can be shared. Thumbnails are cropped
from the README media, so run ``scripts/readme_media.py`` first::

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
INK, DIM, LINE = "#1f2937", "#6b7280", "#d1d5db"
TEAL, BLUE, AMBER, VIOLET = "#0f766e", "#2563eb", "#c2410c", "#7c3aed"
FONT = "Segoe UI, Inter, Helvetica Neue, Arial, sans-serif"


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


def card(x: int, y: int, w: int, h: int, accent: str, title: str, sub: str = "") -> str:
    """Draw a rounded card with a coloured top edge, a title and an optional subtitle.

    Returns
    -------
    str
        SVG.
    """
    out = (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="18" fill="#fff" stroke="{LINE}"/>'
        f'<rect x="{x}" y="{y}" width="{w}" height="6" rx="3" fill="{accent}"/>'
        f'<text x="{x + 24}" y="{y + 44}" font-size="26" font-weight="650" fill="{INK}">{title}</text>'
    )
    if sub:
        out += f'<text x="{x + 24}" y="{y + 74}" font-size="17" fill="{DIM}">{sub}</text>'
    return out


def image(x: int, y: int, w: int, h: int, uri: str, r: int = 10) -> str:
    """Draw a rounded image.

    Returns
    -------
    str
        SVG.
    """
    cid = f"c{x}_{y}"
    return (
        f'<clipPath id="{cid}"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}"/></clipPath>'
        f'<image href="{uri}" x="{x}" y="{y}" width="{w}" height="{h}" clip-path="url(#{cid})" '
        'preserveAspectRatio="xMidYMid slice"/>'
    )


def arrow(
    x1: int, y1: int, x2: int, y2: int, label: str = "", color: str = DIM, dy: int = -12
) -> str:
    """Draw a straight arrow with an optional label above its middle.

    Returns
    -------
    str
        SVG.
    """
    out = (
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="3" '
        'marker-end="url(#head)"/>'
    )
    if label:
        out += (
            f'<text x="{(x1 + x2) / 2}" y="{(y1 + y2) / 2 + dy}" font-size="18" fill="{DIM}" '
            f'text-anchor="middle" font-style="italic">{label}</text>'
        )
    return out


def icon_data(cx: int, cy: int) -> str:
    """Draw a small database cylinder.

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<g fill="none" stroke="{TEAL}" stroke-width="3">'
        f'<ellipse cx="{cx}" cy="{cy - 14}" rx="22" ry="8"/>'
        f'<path d="M{cx - 22},{cy - 14} v28 a22,8 0 0 0 44,0 v-28"/>'
        f'<path d="M{cx - 22},{cy} a22,8 0 0 0 44,0"/></g>'
    )


def icon_book(cx: int, cy: int) -> str:
    """Draw a small open book (recipes).

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<g fill="none" stroke="{AMBER}" stroke-width="3" stroke-linejoin="round">'
        f'<path d="M{cx},{cy - 14} q-12,-8 -26,-4 v30 q14,-4 26,4 q12,-8 26,-4 v-30 q-14,-4 -26,4 z"/>'
        f'<line x1="{cx}" y1="{cy - 14}" x2="{cx}" y2="{cy + 16}"/></g>'
    )


def icon_person(cx: int, cy: int, color: str) -> str:
    """Draw a simple person.

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<circle cx="{cx}" cy="{cy - 14}" r="11" fill="{color}"/>'
        f'<path d="M{cx - 20},{cy + 22} q0,-24 20,-24 q20,0 20,24 z" fill="{color}"/>'
    )


def icon_link(cx: int, cy: int) -> str:
    """Draw a chain link.

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<g fill="none" stroke="{VIOLET}" stroke-width="3.5">'
        f'<rect x="{cx - 26}" y="{cy - 9}" width="30" height="18" rx="9" transform="rotate(-30 {cx} {cy})"/>'
        f'<rect x="{cx - 4}" y="{cy - 9}" width="30" height="18" rx="9" transform="rotate(-30 {cx} {cy})"/></g>'
    )


def chat_mock(x: int, y: int, w: int, h: int) -> str:
    """Draw a chat: a question, a tool call with a tick, and the start of a reply.

    Returns
    -------
    str
        SVG.
    """
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="#111827"/>'
        f'<rect x="{x + 34}" y="{y + 18}" width="{w - 46}" height="58" rx="10" fill="#1e3a5f"/>'
        f'<text x="{x + 46}" y="{y + 42}" font-size="14" fill="#e5e7eb">Show the Pvalb</text>'
        f'<text x="{x + 46}" y="{y + 62}" font-size="14" fill="#e5e7eb">cells in round 1</text>'
        f'<rect x="{x + 12}" y="{y + 92}" width="{w - 24}" height="30" rx="8" fill="#1f2937" stroke="#374151"/>'
        f'<text x="{x + 22}" y="{y + 112}" font-size="13" fill="#34d399">\u2713</text>'
        f'<text x="{x + 38}" y="{y + 112}" font-size="13" fill="#e5e7eb" '
        'font-family="Consolas, monospace">run_recipe</text>'
        f'<rect x="{x + 12}" y="{y + 130}" width="{w - 24}" height="30" rx="8" fill="#1f2937" stroke="#374151"/>'
        f'<text x="{x + 22}" y="{y + 150}" font-size="13" fill="#34d399">\u2713</text>'
        f'<text x="{x + 38}" y="{y + 150}" font-size="13" fill="#e5e7eb" '
        'font-family="Consolas, monospace">set_view</text>'
        + "".join(
            f'<rect x="{x + 12}" y="{y + 178 + i * 18}" width="{w - 24 - (i % 2) * 30 - (i == 3) * 40}" '
            f'height="8" rx="4" fill="#4b5563"/>'
            for i in range(4)
        )
    )


def build() -> str:
    """Compose the overview.

    Returns
    -------
    str
        The SVG document.
    """
    atlas = thumb("atlas.png", (330, 60, 1100, 760), (300, 272))
    seg = thumb("segmentation.png", (40, 120, 980, 800), (290, 210))
    mesh = thumb("meshes.gif", (440, 70, 840, 470), (200, 210), frame=40)

    parts = [
        f'<rect width="{W}" height="{H}" fill="#f8fafc"/>',
        '<defs><marker id="head" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" '
        f'orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{DIM}"/></marker></defs>',
        # title
        f'<text x="60" y="78" font-size="40" font-weight="700" fill="{INK}">Neuroglancer Workbench</text>',
        f'<text x="60" y="114" font-size="21" fill="{DIM}">From AIND data to a shareable 3D view, by asking</text>',
        # people
        icon_person(800, 116, BLUE),
        f'<text x="840" y="112" font-size="20" fill="{INK}" font-weight="600">Scientists</text>',
        f'<text x="840" y="136" font-size="17" fill="{DIM}">and coding agents</text>',
        arrow(800, 150, 800, 200, "", BLUE),
        f'<text x="816" y="186" font-size="18" fill="{DIM}" font-style="italic">ask in plain language</text>',
        # inputs
        card(60, 230, 360, 250, TEAL, "AIND data"),
        icon_data(380, 274),
        f'<text x="84" y="320" font-size="19" fill="{DIM}">metadata (DocDB)</text>',
        f'<text x="84" y="350" font-size="19" fill="{DIM}">imaging volumes (S3)</text>',
        f'<text x="84" y="380" font-size="19" fill="{DIM}">~5,800 datasets</text>',
        f'<text x="84" y="410" font-size="19" fill="{DIM}">HCR · SmartSPIM · exaSPIM · MRI</text>',
        card(60, 530, 360, 250, AMBER, "Project packs"),
        icon_book(378, 572),
        f'<text x="84" y="620" font-size="19" fill="{DIM}">written once per project</text>',
        f'<text x="84" y="650" font-size="19" fill="{DIM}">where the data live</text>',
        f'<text x="84" y="680" font-size="19" fill="{DIM}">how to show it: recipes</text>',
        f'<text x="84" y="710" font-size="19" fill="{DIM}">tested, reviewed, shared</text>',
        # workbench
        '<rect x="520" y="210" width="580" height="600" rx="26" fill="#eef2ff" stroke="#c7d2fe" stroke-width="2"/>',
        f'<text x="548" y="256" font-size="28" font-weight="700" fill="{INK}">Workbench</text>',
        image(548, 280, 300, 272, atlas),
        f'<text x="548" y="584" font-size="21" font-weight="650" fill="{INK}">Atlas</text>',
        f'<text x="548" y="610" font-size="17" fill="{DIM}">find any dataset</text>',
        chat_mock(902, 280, 170, 272),
        f'<text x="902" y="584" font-size="21" font-weight="650" fill="{INK}">Assistant</text>',
        f'<text x="902" y="610" font-size="17" fill="{DIM}">AI uses the tools</text>',
        '<rect x="548" y="650" width="524" height="128" rx="16" fill="#fff" stroke="#c7d2fe"/>',
        f'<text x="572" y="700" font-size="21" font-weight="650" fill="{INK}">Recipes → views</text>',
        f'<text x="572" y="732" font-size="17" fill="{DIM}">\u201cPvalb cells in round 1\u201d becomes a correct,</text>',
        f'<text x="572" y="756" font-size="17" fill="{DIM}">consistent Neuroglancer view</text>',
        # outputs
        card(1200, 230, 340, 400, BLUE, "Live 3D viewer"),
        image(1224, 300, 292, 152, seg),
        image(1224, 466, 292, 140, mesh),
        card(1200, 680, 340, 130, VIOLET, "Share a link"),
        icon_link(1500, 724),
        f'<text x="1224" y="770" font-size="17" fill="{DIM}">open anywhere, edits included</text>',
        # flows
        arrow(424, 355, 512, 355, "search"),
        arrow(424, 655, 512, 655, "recipes"),
        arrow(1104, 430, 1192, 430, "build"),
        arrow(1370, 634, 1370, 674, "", DIM),
        f'<text x="1384" y="660" font-size="18" fill="{DIM}" font-style="italic">share</text>',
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
