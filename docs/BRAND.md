# Aperta — brand guide

**Aperta** (Latin and Italian: *open*) — *Eyes open. Mind on the road.*

The name says what the product protects (open, alert eyes) and how it works:
open about its reasoning (every score is explained) and local (nothing hidden
in a cloud). Formerly "DriveSense".

## Mark — "a-eye"

<img src="brand-preview.png" width="600" alt="Aperta logo on dark and light, mark sizes and app icons">

* A lowercase **a**, in the same weight as the wordmark, whose round bowl is
  an **open eye** with a pupil at its centre: the letter of the name and what
  the product watches, in one shape.
* One ring, one stem, one dot. No gradients, no shields or steering wheels;
  reads at 16 px and works in a single colour.
* On dark the pupil is soft blue (`#9DB7DA`); on light and on the app tile it
  is deep blue (`#3D6299`).

All assets are generated from one geometry definition:

```bash
python scripts/build_brand.py
```

| File (`web/brand/`, `live/brand/`) | Use |
|---|---|
| `mark.svg` | symbol on dark |
| `logo-on-dark.svg`, `logo-on-light.svg` | lockup (wordmark converted to outlines - no font needed) |
| `favicon.svg` | browser tab, app tile |
| `icon-192.png`, `icon-512.png`, `apple-touch-icon.png` | install / home-screen icons (`web/manifest.webmanifest`) |

The PDF report draws the same mark as vectors (`report.draw_mark`).
Keep clear space of one pupil-width (the road's base width) around the mark;
don't recolour the road with a risk colour, rotate the mark or add effects.

## Colour

| Token | Hex | Role |
|---|---|---|
| Night | `#0B1120` | background, app tile |
| Deck / Deck 2 / Rule | `#111A2C` / `#172238` / `#26334D` | surfaces and hairlines |
| Ink / Ink 2 / Ink 3 | `#EDF2F9` / `#B3BFD1` / `#8592A9` | text (Ink 3 ≈ 5:1 on Deck) |
| **Iris** | `#8DB4FF` (on dark) · `#2F5FD0` (on light) | the brand: logo road, navigation, focus, links, data |
| Safe · Caution · Warning · Danger | `#39C2A5` · `#F0B13F` · `#F47B3A` · `#EE4B57` | risk only |

Rule: **the brand colour never signals risk, and risk colours never decorate.**
The live risk level lights the whole cabin (page tint, video frame, gauge) —
that is the product's one signature visual; everything else stays calm.

## Type

* **Barlow Semi Condensed** (SIL Open Font License, bundled in `web/fonts/`) —
  wordmark (lowercase *aperta*), headings, numbers and labels. A road-signage
  family: compact, tabular-friendly and readable at a glance.
* **System UI** for reading text.
* Scale (px): 12 · 13.5 · 15 · 17 · 21 · 28 · 40 · 56.

## Icons

One stroke style: 24-px grid, 1.75 px stroke, round caps and joins
(navigation icons and dashboard telltales share it). Telltales are dark when
off and light in amber or red when on, like a real instrument cluster.

## Voice

Plain, calm, specific. Tell the driver what is happening and what to do
("Eyes on the road", "Plan a break within 15 minutes"), never alarmist copy,
never claims the system cannot back up.
