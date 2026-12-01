"""
build_brand.py - Generates every Aperta brand asset from one geometry definition.

    python scripts/build_brand.py

Writes the same files to web/brand/ (desktop app) and live/brand/ (web app):
    mark.svg               the symbol on dark
    logo-on-dark.svg       symbol + wordmark for dark backgrounds
    logo-on-light.svg      symbol + wordmark for light backgrounds
    favicon.svg            rounded app tile
    icon-192.png, icon-512.png, apple-touch-icon.png   raster app icons

The mark - "a-eye": a lowercase a, set in the same weight as the wordmark,
whose round bowl is an open eye with a pupil at its centre. One ring, one
stem, one dot: it reads at 16 px, works in one colour, and the letter ties it
to the name (aperta, Latin/Italian for "open").

The wordmark is converted to outlines with fontTools (a matplotlib
dependency), so the SVG logos need no font installed.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTS = [ROOT / "web" / "brand", ROOT / "live" / "brand"]
FONT = ROOT / "web" / "fonts" / "BarlowSemiCondensed-SemiBold.ttf"

# --- brand colours (also CSS tokens in the app stylesheets) ---------------------
NIGHT = "#121314"        # graphite background
INK = "#EDEDEA"          # mark and text on dark
INK_ON_LIGHT = "#121314"
IRIS = "#9DB7DA"         # pupil on dark
IRIS_DEEP = "#3D6299"    # pupil on light, and on the app tile
TILE = "#E9EDF3"         # app-icon tile

# --- mark geometry on a 64-unit grid --------------------------------------------
RING_C = (29.75, 32.0)   # centre of the bowl (the eye)
RING_R = 15.5            # centre-line radius of the ring
STROKE = 9.0             # ring and stem weight
STEM_X = 49.75           # stem centre line
STEM_Y = (16.5, 47.5)    # stem centre-line ends (round caps add STROKE/2)
PUPIL_R = 5.2


def mark_paths(ink: str, pupil: str, k: float = 1.0, dx: float = 0.0, dy: float = 0.0) -> str:
    cx, cy = RING_C
    T = lambda x, y: (dx + x * k, dy + y * k)
    (rx, ry), (sx, s0), (_, s1) = T(cx, cy), T(STEM_X, STEM_Y[0]), T(STEM_X, STEM_Y[1])
    return (f'<circle cx="{rx:g}" cy="{ry:g}" r="{RING_R * k:g}" fill="none" stroke="{ink}" stroke-width="{STROKE * k:g}"/>'
            f'<path d="M{sx:g} {s0:g}V{s1:g}" stroke="{ink}" stroke-width="{STROKE * k:g}" stroke-linecap="round"/>'
            f'<circle cx="{rx:g}" cy="{ry:g}" r="{PUPIL_R * k:g}" fill="{pupil}"/>')


def wordmark_path(text: str = "aperta", size: float = 44.0, x0: float = 0.0, baseline: float = 0.0,
                  tracking: float = 0.0) -> tuple:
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


def lockup(ink: str, pupil: str) -> str:
    d, width = wordmark_path(size=50.0, x0=72.0, baseline=48.0, tracking=-0.4)
    w = 72.0 + width + 2
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.1f} 64" role="img" aria-label="Aperta">'
            f'{mark_paths(ink, pupil)}<path d="{d}" fill="{ink}"/></svg>\n')


def tile_svg() -> str:
    # mark at 70 % on the tile, optically centred
    k, off = 0.7, 64 * 0.15
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="15" fill="{TILE}"/>'
            f'{mark_paths(INK_ON_LIGHT, IRIS_DEEP, k, off - 0.5, off)}</svg>\n')


def build_svgs(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "mark.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="Aperta">'
                                  + mark_paths(INK, IRIS) + "</svg>\n")
    (out / "logo-on-dark.svg").write_text(lockup(INK, IRIS))
    (out / "logo-on-light.svg").write_text(lockup(INK_ON_LIGHT, IRIS_DEEP))
    (out / "favicon.svg").write_text(tile_svg())


def build_pngs(out: Path) -> None:
    """Raster app icons drawn with Pillow (4x supersampled for smooth edges)."""
    from PIL import Image, ImageDraw

    def rgb(h):
        return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))

    for size, name, pad in ((192, "icon-192.png", 0.17), (512, "icon-512.png", 0.17), (180, "apple-touch-icon.png", 0.15)):
        S = size * 4
        img = Image.new("RGB", (S, S), rgb(TILE))
        dr = ImageDraw.Draw(img)
        k = S * (1 - 2 * pad) / 64.0
        ox, oy = S * pad - 0.5 * k, S * pad
        P = lambda x, y: (ox + x * k, oy + y * k)
        cx, cy = P(*RING_C)
        ro, ri = (RING_R + STROKE / 2) * k, (RING_R - STROKE / 2) * k
        dr.ellipse((cx - ro, cy - ro, cx + ro, cy + ro), fill=rgb(INK_ON_LIGHT))
        dr.ellipse((cx - ri, cy - ri, cx + ri, cy + ri), fill=rgb(TILE))
        sx, s0 = P(STEM_X, STEM_Y[0]); _, s1 = P(STEM_X, STEM_Y[1]); hw = STROKE / 2 * k
        dr.rounded_rectangle((sx - hw, s0 - hw, sx + hw, s1 + hw), radius=hw, fill=rgb(INK_ON_LIGHT))
        pr = PUPIL_R * k
        dr.ellipse((cx - pr, cy - pr, cx + pr, cy + pr), fill=rgb(IRIS_DEEP))
        img.resize((size, size), Image.LANCZOS).save(out / name, optimize=True)


if __name__ == "__main__":
    for out in OUTS:
        build_svgs(out)
        try:
            build_pngs(out)
        except ImportError as exc:                          # Pillow ships with matplotlib
            print(f"PNG icons skipped: {exc}", file=sys.stderr)
        print("Brand assets written to", out)
