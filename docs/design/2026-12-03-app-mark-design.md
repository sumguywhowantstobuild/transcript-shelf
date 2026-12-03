# Transcript Shelf: the app mark

Date: 2026-12-03. Ariel picked direction A, "Books on a shelf", from three directions drawn in a design round: Ariel's
word, "A". This settles plan 3's decision 1 for the mark, beside the name picked in Task 0a (Transcript Shelf). Putting
the mark into the app, the installer and the tray is Task 0d; this document is what that task draws from.

## Why

Today's mark is a placeholder: the tray icon's five waveform bars with an amber dot (`tray.icon_pixmap`, also drawn as
the setup screen's `_Logo`), drawn for the tray and never designed as the product's mark. With the new name the mark
should say "Transcript Shelf".

## What it says

Four book spines standing on a shelf: transcripts kept like books, ready to pull down. The spines are uneven, so the
row also reads as a sound wave (the old mark's idea, kept). One spine is amber, the app's accent. The two other
directions (B, the transcript page; C, speech to text) were not picked.

## The drawn files

All in `docs/design/2026-12-03-app-mark/`, beside this document.

| File | Grid | Used for |
|---|---|---|
| `tile.svg` | 64 | the program's and installer's icon from 32 px up: the Start menu, Explorer's larger views, the installer, the window's logo |
| `tray-24-dark.svg`, `tray-24-light.svg` | 24 | the tray at 24 px (150 % display scaling), and at 48 px drawn twice the size (300 %) |
| `tray-20-dark.svg`, `tray-20-light.svg` | 20 | the tray at 20 px (125 %) |
| `tray-16-dark.svg`, `tray-16-light.svg` | 16 | the tray at 16 px (100 %), and at 32 px drawn twice the size (200 %) |

- **The tile** is graphite (`#1C1F24`, a 1 px `#30343B` edge, corner radius 14 of 64), the shelf and three spines in
  `#E4E6EA`, the second spine amber (`#F2A93B`), a 2 px band across the first two spines and the fourth spine leaning
  right 14°. On a dark ground the tile itself barely separates (the edge is about 1.3:1 on `#202020`), so there the
  light spines carry the shape; Task 0d judges it at 32 and 48 px.
- **The tray drawings** have no tile: the shelf and spines alone, in the taskbar's own colours, like the icons beside
  them, at every tray size. They are their own simpler drawings on whole pixels (no bands, no lean); 32 and 48 are the
  16 and 24 drawings at exactly twice the size, so they stay sharp. A spine and the shelf are 1 px apart; the spines are
  1 px apart.

## Colours by place

The taskbar colours below are assumed (Windows 11's taskbar is translucent and can take the accent colour); the theme's
tokens are not.

| Place | Shelf and spines | Amber spine | Contrast of the amber spine |
|---|---|---|---|
| Tile (any ground) | `#E4E6EA` | `#F2A93B` | on the tile `#1C1F24`: about 8:1 |
| Dark taskbar (assumed `#202020`) | `#E4E6EA` (theme `text`, dark) | `#F2A93B` (theme `accent`, dark) | about 8:1 |
| Light taskbar (assumed `#F3F3F3`) | `#16181D` (theme `text`, light) | `#B06A00` (theme `fill`, light) | about 3.9:1 (3:1 is the bar for graphics) |
| Windows high contrast | the system's text colour | the same text colour | one colour; the 1 px gaps keep the spines apart |

The light taskbar's amber is the light theme's darker `fill` (`#B06A00`), not its `accent` (`#E8A23A`), which is about
2:1 on a light taskbar and fails the 3:1 bar for graphics.

## For Task 0d (not decided here)

- **The program's icon file (`.ico`).** A file or window icon is shown on grounds the app does not choose (Explorer and
  a title bar in light mode, a light taskbar button), so every size in it needs its own ground: 32, 40, 48, 64 and 256
  come from `tile.svg`; 16, 20 and 24 (title bars, Explorer's lists, the taskbar button) are small tiles Task 0d draws
  with a simplified glyph on whole pixels, checked on light and dark grounds. The unframed drawings are for the tray
  only, where the app picks the colour for the taskbar it is on.
- **The tray's state dots.** Today an amber dot (working) or a red one (needs you) sits at the bottom right, cut out by a
  clear ring. On this mark the shelf runs along the bottom, so the dot moves to the top right, the least full corner. At
  the dot sizes `dot_diameter` gives (4 px at 16, 7 px at 24, plus the ring), the dot may overlap the top of the tallest
  right-hand spine; Task 0d settles the dot's size and ring at 16, 20 and 24 px beside the neighbours, or shortens that
  spine in the tray drawings.
- **The dot's amber on a light taskbar** is `fill` (`#B06A00`), as for the spine; today's code uses `accent`
  (`tray.py`, `icon_pixmap`), which is about 2:1 there.
- **The working state's amber.** With an amber spine and an amber dot, "working" may read weakly. Task 0d checks it at
  16 px; if it does, the dot keeps amber and the spine shows in the plain text colour while working.
- **High contrast.** `_taskbar_is_light` reads only `SystemUsesLightTheme`, which says nothing about high contrast.
  Task 0d detects high contrast (Windows' high-contrast setting), draws the tray in the system text colour, and shows the
  working and needs-you states by shape (for example a ring for working, a filled dot for needs you), since one colour
  cannot tell amber from red.

## What stays the same

The app's colours, type (IBM Plex Sans) and window look; the name in the window and the installer changes with the
rename (Task 0c), not here.

## Out of scope

The web page's design (Task 5); placing the mark in the app, the tray, the installer and the program file (Task 0d);
the rename (Task 0c).
