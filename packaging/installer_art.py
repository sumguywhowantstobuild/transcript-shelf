"""Draws the installer's background pictures (look C, Ariel's pick 2026-11-27) into a folder:
``back-light-<w>x<h>.png`` and ``back-dark-<w>x<h>.png`` at each size Inno Setup 7.1 lists for its background area
(100% to 250% display scaling), so Windows never stretches a picture.

The picture: the app's light or graphite background, a soft amber glow from the bottom-right corner, and a large faint
waveform in that corner, kept clear of where the installer writes its words. The waveform is the tray icon's five bars
and the colours are the app's own (``theme.TOKENS``), so the installer and the app can't drift apart.

Run by ``build.ps1`` from the build environment: ``python installer_art.py <folder>``. Prints the folder."""

import os
import sys
from pathlib import Path

# Inno Setup 7.1.1's help, WizardBackImageFile: the background area at 100, 125, 150, 175, 200, 225 and 250%.
SIZES = ((596, 432), (796, 576), (994, 720), (1193, 864), (1272, 922), (1471, 1066), (1630, 1148))
MODES = ("light", "dark")

# Per mode: the background's two ends (top-left, bottom-right), the glow's colour and strength, the waveform's colour
# and strength. Taken from the approved drawing (designs/2026-11-27-installer-look/look-c.html).
LOOK = {
    "light": {"from": "#FFFFFF", "to": "#F4F5F7", "glow": "#E8A23A", "glow_alpha": 0.16,
              "wave": "#C77D12", "wave_alpha": 0.20},
    "dark": {"from": "#1A1D22", "to": "#121418", "glow": "#F2A93B", "glow_alpha": 0.12,
             "wave": "#F2A93B", "wave_alpha": 0.16},
}

# The tray icon's waveform: x, from y, to y in a 24-unit square (tray._BARS).
BARS = ((5, 10, 14), (9, 7, 17), (13, 4, 20), (17, 8, 16), (21, 11, 13))


def file_name(mode: str, size: tuple[int, int]) -> str:
    return f"back-{mode}-{size[0]}x{size[1]}.png"


def draw(mode: str, size: tuple[int, int]):
    """One background picture as a QImage."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPen, QRadialGradient

    look = LOOK[mode]
    width, height = size
    image = QImage(width, height, QImage.Format.Format_RGB32)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    base = QLinearGradient(QPointF(0, 0), QPointF(width, height))
    base.setColorAt(0.0, QColor(look["from"]))
    base.setColorAt(0.7, QColor(look["to"]))
    base.setColorAt(1.0, QColor(look["to"]))
    painter.fillRect(image.rect(), base)

    glow_colour = QColor(look["glow"])
    glow = QRadialGradient(QPointF(width, height), max(width, height) * 0.75)
    strong = QColor(glow_colour)
    strong.setAlphaF(look["glow_alpha"])
    clear = QColor(glow_colour)
    clear.setAlphaF(0.0)
    glow.setColorAt(0.0, strong)
    glow.setColorAt(1.0, clear)
    painter.fillRect(image.rect(), glow)

    # The waveform in the bottom-right corner, its tallest bar from 46% to 84% of the height: below the page's words
    # and above the row of buttons, so no word or button ever sits on a bar.
    unit = height * 0.38 / 16
    centre_y = height * 0.65
    right = width * 0.93
    wave = QColor(look["wave"])
    wave.setAlphaF(look["wave_alpha"])
    painter.setPen(QPen(wave, 1.5 * unit, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for x, y1, y2 in BARS:
        x_px = right - (21 - x) * unit
        painter.drawLine(QPointF(x_px, centre_y + (y1 - 12) * unit), QPointF(x_px, centre_y + (y2 - 12) * unit))

    draw_brand(painter, mode, width, height)
    painter.end()
    return image


def draw_brand(painter, mode: str, width: int, height: int) -> None:
    """The app's mark (the five bars and the amber dot) and its name, bottom-left on the row of buttons: Windows writes
    every page's title top-left, so the drawing's top-left place would sit under it on all but the first page."""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QFontDatabase, QPen

    from study_transcriber import resources
    from study_transcriber.theme import TOKENS

    tokens = TOKENS[mode]
    scale = width / 596  # 1.0 at 100% display scaling
    row_centre = height * 0.949  # the buttons' row, measured on the built installer (light and dark, 2026-11-27)
    mark = 22 * scale
    left = 16 * scale
    top = row_centre - mark / 2
    unit = mark / 24
    painter.setPen(QPen(QColor(tokens["text"]), 2 * unit, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for x, y1, y2 in BARS:
        painter.drawLine(QPointF(left + x * unit, top + y1 * unit), QPointF(left + x * unit, top + y2 * unit))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(LOOK[mode]["to"]))  # the clear ring that sets the dot off from the bars
    painter.drawEllipse(QPointF(left + 19.6 * unit, top + 18.6 * unit), 4.4 * unit, 4.4 * unit)
    painter.setBrush(QColor(tokens["accent"]))
    painter.drawEllipse(QPointF(left + 19.6 * unit, top + 18.6 * unit), 3.3 * unit, 3.3 * unit)

    font_id = QFontDatabase.addApplicationFont(str(resources.path("fonts/IBMPlexSans-Medium.ttf")))
    families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
    if not families:
        raise OSError("IBM Plex Sans Medium could not be loaded for the installer's name")
    font = QFont(families[0])
    font.setPixelSize(round(16 * scale))
    font.setWeight(QFont.Weight.Medium)
    painter.setFont(font)
    painter.setPen(QColor(tokens["text"]))
    text_left = left + mark + 8 * scale
    painter.drawText(QRectF(text_left, top - mark, 300 * scale, mark * 3),
                     Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "Transcript Shelf")


def write_all(folder: Path) -> list[Path]:
    """Draws every picture into ``folder`` (made if missing) and returns their paths."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841 - painting needs one
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for mode in MODES:
        for size in SIZES:
            target = folder / file_name(mode, size)
            if not draw(mode, size).save(str(target), "PNG"):
                raise OSError(f"could not write {target}")
            written.append(target)
    return written


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: installer_art.py <folder>", file=sys.stderr)
        return 2
    folder = Path(argv[0]).resolve()
    write_all(folder)
    print(folder)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
