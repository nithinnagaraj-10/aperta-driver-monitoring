"""
build_brand.py - Generates every Aperta brand asset from one geometry definition.

    python scripts/build_brand.py

Writes to web/brand/:
    mark.svg               the symbol (currentColor strokes, iris pupil)
    logo-on-dark.svg       symbol + wordmark for dark backgrounds
    logo-on-light.svg      symbol + wordmark for light backgrounds
    favicon.svg            rounded app tile
    icon-192.png, icon-512.png, apple-touch-icon.png   raster app icons

The mark - "the open-road eye": two eyelids that never meet (an eye that
stays open - aperta, Latin/Italian for "open") framing a road that recedes
in perspective to a vanishing point at the centre of the eye, with a centre
lane line: eyes open, on the road.

The wordmark is converted to outlines with fontTools (a matplotlib
dependency), so the SVG logos need no font installed.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "web" / "brand"
FONT = ROOT / "web" / "fonts" / "BarlowSemiCondensed-SemiBold.ttf"

# --- brand colours (also defined as CSS tokens in web/styles.css) ---------------
NIGHT = "#0B1120"        # deep cabin blue-black
INK = "#EDF2F9"
INK_ON_LIGHT = "#0B1120"
IRIS = "#8DB4FF"         # brand accent on dark
IRIS_DEEP = "#2F5FD0"    # brand accent on light

# --- mark geometry on a 64-unit grid -------------------------------------------
UPPER = ((6.0, 33.0), (17.0, 13.0), (47.0, 13.0), (58.0, 33.0))            # cubic: upper lid
LOWER = ((15.0, 45.0), (21.0, 49.5), (43.0, 49.5), (49.0, 45.0))          # cubic: lower lid
ROAD = ((30.6, 22.5), (33.4, 22.5), (41.5, 47.5), (22.5, 47.5))           # perspective road
LANE = (((32.0, 31.0), (32.0, 35.0)), ((32.0, 39.0), (32.0, 43.5)))       # centre lane dashes
STROKE = 4.8
LANE_W = 1.9


def _c(p):
    return " ".join(f"{x:g} {y:g}" for x, y in p)


def mark_paths(ink: str, iris: str, cut: str) -> str:
    """`cut` = background colour used for the lane dashes."""
    u, l = UPPER, LOWER
    road = "M" + "L".join(f"{x:g} {y:g}" for x, y in ROAD) + "Z"
    lane = "".join(f"M{a[0]:g} {a[1]:g}V{b[1]:g}" for a, b in LANE)
    return (f'<path d="M{_c(u[:1])}C{_c(u[1:])}M{_c(l[:1])}C{_c(l[1:])}" fill="none" stroke="{ink}" '
            f'stroke-width="{STROKE}" stroke-linecap="round"/>'
            f'<path d="{road}" fill="{iris}"/>'
            f'<path d="{lane}" stroke="{cut}" stroke-width="{LANE_W}" stroke-linecap="round"/>')


def wordmark_path(text: str = "aperta", size: float = 44.0, x0: float = 0.0, baseline: float = 0.0,
                  tracking: float = 0.5) -> tuple:
    """SVG path data for `text` in the brand typeface, plus its advance width."""
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.transformPen import TransformPen
    from fontTools.ttLib import TTFont
    font = TTFont(str(FONT))
    glyphs, cmap, hmtx = font.getGlyphSet(), font.getBestCmap(), font["hmtx"]
    scale = size / font["head"].unitsPerEm
    pen = SVGPathPen(glyphs)
    x = x0
    for ch in text:
        name = cmap[ord(ch)]
        glyphs[name].draw(TransformPen(pen, (scale, 0, 0, -scale, x, baseline)))
        x += hmtx[name][0] * scale + tracking
    return pen.getCommands(), x - x0 - tracking


def lockup(ink: str, iris: str, bg: str) -> str:
    d, width = wordmark_path(size=46.0, x0=74.0, baseline=47.0)
    w = 74.0 + width + 4
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.1f} 64" role="img" aria-label="Aperta">'
            f'{mark_paths(ink, iris, bg)}<path d="{d}" fill="{ink}"/></svg>\n')


def build_svgs() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "mark.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="Aperta">'
        + mark_paths(INK, IRIS, NIGHT) + "</svg>\n")
    (OUT / "logo-on-dark.svg").write_text(lockup(INK, IRIS, NIGHT))
    (OUT / "logo-on-light.svg").write_text(lockup(INK_ON_LIGHT, IRIS_DEEP, "#FFFFFF"))
    (OUT / "favicon.svg").write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" '
        f'fill="{NIGHT}"/><g transform="translate(1.6 1.6) scale(.95)">{mark_paths(INK, IRIS, NIGHT)}</g></svg>\n')


def build_pngs() -> None:
    """Raster icons drawn with Pillow (4x supersampled for smooth edges)."""
    from PIL import Image, ImageDraw

    def bez(p, steps=64):
        (x0, y0), (x1, y1), (x2, y2), (x3, y3) = p
        out = []
        for i in range(steps + 1):
            t = i / steps
            u = 1 - t
            out.append((u ** 3 * x0 + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t ** 3 * x3,
                        u ** 3 * y0 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t ** 3 * y3))
        return out

    def hexrgb(h):
        return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))

    for size, name, pad in ((192, "icon-192.png", 0.16), (512, "icon-512.png", 0.16), (180, "apple-touch-icon.png", 0.12)):
        S = size * 4
        img = Image.new("RGB", (S, S), hexrgb(NIGHT))
        dr = ImageDraw.Draw(img)
        k = S * (1 - 2 * pad) / 64.0
        off = S * pad
        P = lambda pt: (off + pt[0] * k, off + pt[1] * k)
        w = STROKE * k
        ink = hexrgb(INK)
        for seg in (bez(UPPER), bez(LOWER)):
            pts = [P(p) for p in seg]
            for (x1, y1), (x2, y2) in zip(pts, pts[1:]):          # stroke as overlapping discs: seamless curve
                for i in range(6):
                    t = i / 6
                    x, y = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
                    dr.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=ink)
        dr.polygon([P(p) for p in ROAD], fill=hexrgb(IRIS))
        lw = LANE_W * k
        for a_, b_ in LANE:
            (x1, y1), (x2, y2) = P(a_), P(b_)
            dr.line([(x1, y1), (x2, y2)], fill=hexrgb(NIGHT), width=int(lw))
            for x, y in ((x1, y1), (x2, y2)):
                dr.ellipse((x - lw / 2, y - lw / 2, x + lw / 2, y + lw / 2), fill=hexrgb(NIGHT))
        img.resize((size, size), Image.LANCZOS).save(OUT / name, optimize=True)


if __name__ == "__main__":
    build_svgs()
    try:
        build_pngs()
    except ImportError as exc:                              # Pillow ships with matplotlib
        print(f"PNG icons skipped: {exc}", file=sys.stderr)
    print("Brand assets written to", OUT)
