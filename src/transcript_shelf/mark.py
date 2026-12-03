"""The app mark, books on a shelf (docs/design/2026-12-03-app-mark-design.md): four book spines on a shelf, the second
amber. One home for its drawings, so the program's icon file (packaging/app_icon.py), the window, setup, the installer's
pictures and the tray can never drift apart.

- The tile: graphite with the light shelf and spines. From 32 px up it is the 64-unit drawing (``tile.svg``); at 16, 20
  and 24 px (title bars, Explorer's lists, the taskbar button) it is a hand-drawn tile on whole pixels, since the
  64-unit drawing blurs at that size.
- The tray: no tile, the shelf and spines alone in the taskbar's own colours (``tray-<size>-<shade>.svg``), drawn on
  whole pixels at 16, 20 and 24 px and at exactly twice the size for 32, 40 and 48 px. A state dot sits top right."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap, QTransform

GRAPHITE = "#1C1F24"  # the tile's ground
EDGE = "#30343B"  # its 1-unit edge
LIGHT = "#E4E6EA"  # the shelf and the light spines (the dark theme's text)
AMBER = "#F2A93B"  # the second spine (the dark theme's accent)

ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 256)  # the program's icon file and the window's icon
SMALL_TILES = (16, 20, 24)
TRAY_SIZES = (16, 20, 24, 32, 40, 48)  # 100% to 300% display scaling

# The 64-unit tile (tile.svg): x, y, width, height, colour; the fourth spine leans 14 degrees about its foot.
_TILE_SHELF = (12, 46, 40, 4)
_TILE_SPINES = ((15, 22, 6, 22, LIGHT), (23, 13, 6, 31, AMBER), (31, 26, 6, 18, LIGHT))
_TILE_LEAN = (39, 18, 6, 26, LIGHT)
_TILE_BANDS = ((15, 27, 6, 2), (23, 18, 6, 2))  # the graphite band across the first two spines

# The small tiles, on whole pixels: (corner radius, shelf, spines); every spine is 1 px above the shelf, the second
# amber. No band and no lean: at this size they would be a blur.
_SMALL = {
    16: (3, (2, 12, 12, 1), ((2, 6, 2, 5), (5, 3, 2, 8), (8, 7, 2, 4), (11, 5, 2, 6))),
    20: (4, (3, 15, 14, 1), ((4, 8, 2, 6), (7, 4, 2, 10), (10, 9, 2, 5), (13, 6, 2, 8))),
    24: (5, (4, 18, 16, 2), ((5, 9, 2, 8), (9, 5, 2, 12), (13, 11, 2, 6), (17, 7, 2, 10))),
}

# The tray drawings, on whole pixels (tray-16/20/24-*.svg): shelf, then the four spines; the second is amber.
_TRAY = {
    16: ((1, 13, 14, 2), ((2, 6, 2, 6), (5, 2, 2, 10), (8, 7, 2, 5), (11, 4, 2, 8))),
    20: ((2, 16, 16, 2), ((4, 8, 2, 7), (7, 3, 2, 12), (10, 9, 2, 6), (13, 5, 2, 10))),
    24: ((2, 19, 20, 2), ((4, 9, 3, 9), (8, 4, 3, 14), (12, 11, 3, 7), (16, 6, 3, 12))),
}


def tray_rects(size: int) -> tuple[tuple[int, int, int, int], tuple[tuple[int, int, int, int], ...]]:
    """The tray drawing at 16, 20 or 24 px as rectangles: the shelf, then the four spines (the second is amber)."""
    return _TRAY[size]


def _image(size: int) -> QImage:
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    return image


def _fill(image: QImage, rect: tuple[int, int, int, int], colour: str) -> None:
    painter = QPainter(image)
    painter.fillRect(*rect, QColor(colour))
    painter.end()


def _small_tile(size: int) -> QImage:
    """A hand-drawn tile: a rounded square cut on whole pixels (a pixel is in when its centre is), its outer ring of
    pixels the edge colour, then the shelf and spines."""
    radius, shelf, spines = _SMALL[size]
    image = _image(size)

    def inside(x: int, y: int) -> bool:
        if not (0 <= x < size and 0 <= y < size):
            return False
        cx = min(max(x + 0.5, radius), size - radius)
        cy = min(max(y + 0.5, radius), size - radius)
        return (x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 <= radius ** 2

    graphite, edge = QColor(GRAPHITE), QColor(EDGE)
    for x in range(size):
        for y in range(size):
            if inside(x, y):
                rim = not all(inside(x + dx, y + dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
                image.setPixelColor(x, y, edge if rim else graphite)
    _fill(image, shelf, LIGHT)
    for n, spine in enumerate(spines):
        _fill(image, spine, AMBER if n == 1 else LIGHT)
    return image


def _snap(rect: tuple[float, float, float, float], scale: float) -> QRectF:
    """A 64-unit rectangle at ``scale``, its edges moved to whole pixels: the 64-unit drawing's odd coordinates land on
    half pixels at 32 px and blur. (``int(v + 0.5)``, not ``round``, which rounds halves to even and loses a column.)"""
    x, y, w, h = rect
    left, top = int(x * scale + 0.5), int(y * scale + 0.5)
    right, bottom = int((x + w) * scale + 0.5), int((y + h) * scale + 0.5)
    return QRectF(left, top, max(1, right - left), max(1, bottom - top))


def _drawn_tile(size: int) -> QImage:
    """The 64-unit tile at ``size`` px, its upright spines, shelf and bands on whole pixels; only the corners and the
    leaning spine are smoothed. The edge is at least one pixel wide, so it shows at 32 px."""
    scale = size / 64
    image = _image(size)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    edge = max(1.0, scale)
    painter.setPen(QPen(QColor(EDGE), edge))
    painter.setBrush(QColor(GRAPHITE))
    painter.drawRoundedRect(QRectF(edge / 2, edge / 2, size - edge, size - edge), 14 * scale, 14 * scale)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(LIGHT))
    painter.drawRoundedRect(_snap(_TILE_SHELF, scale), 2 * scale, 2 * scale)
    for x, y, w, h, colour in _TILE_SPINES:
        painter.setBrush(QColor(colour))
        painter.drawRoundedRect(_snap((x, y, w, h), scale), 1.5 * scale, 1.5 * scale)
    for band in _TILE_BANDS:
        painter.fillRect(_snap(band, scale), QColor(GRAPHITE))
    x, y, w, h, colour = _TILE_LEAN
    painter.scale(scale, scale)
    painter.setTransform(QTransform().translate(x, y + h).rotate(14).translate(-x, -(y + h)), combine=True)
    painter.setBrush(QColor(colour))
    painter.drawRoundedRect(QRectF(x, y, w, h), 1.5, 1.5)
    painter.end()
    return image


def tile_image(size: int) -> QImage:
    """The tile at ``size`` px: hand-drawn at 16, 20 and 24, the 64-unit drawing from there up."""
    return _small_tile(size) if size in _SMALL else _drawn_tile(size)


def tile_pixmap(size: int, ratio: float = 1.0) -> QPixmap:
    """The tile for a widget ``size`` px wide on a screen at ``ratio`` (display scaling), drawn at the device's pixels."""
    pixmap = QPixmap.fromImage(tile_image(int(size * ratio + 0.5)))  # halves up: 42.5 at 125% is 43, not 42
    pixmap.setDevicePixelRatio(ratio)
    return pixmap


def app_icon() -> QIcon:
    """The window's icon (its title bar and taskbar button): the tile at every size of the program's icon file."""
    icon = QIcon()
    for size in ICON_SIZES:
        icon.addPixmap(QPixmap.fromImage(tile_image(size)))
    return icon


# ---- the tray --------------------------------------------------------------------------------------------------

_DOT = {16: 5, 20: 6, 24: 7}  # the dot's diameter in the 16, 20 and 24 px drawings


def dot_box(size: int) -> tuple[int, int, int, int]:
    """The state dot in a ``size`` px tray icon: left, top, diameter and the clear ring around it, in whole pixels.
    Top right, the least full corner (the shelf runs along the bottom), over the top of the last spine, which the clear
    ring cuts back. 5, 6 and 7 px at 16, 20 and 24 px with a 1 px ring; twice that at 32, 40 and 48."""
    base = size if size in _TRAY else size // 2
    scale = size // base
    d = _DOT[base]
    return (base - d) * scale, 0, d * scale, scale


def tray_image(size: int, ink: str, amber: str, dot: tuple[str, str] | None = None) -> QImage:
    """The tray drawing at ``size`` px: the shelf and spines in ``ink``, the second spine in ``amber``. ``dot`` is
    ``("fill", colour)`` for a filled dot or ``("ring", colour)`` for a ring 1 px wide, set off from the drawing by a
    clear ring. Everything is on whole pixels (a pixel is in a circle when its centre is): 32, 40 and 48 are the 16, 20
    and 24 drawings at exactly twice the size, so they stay sharp."""
    if size not in _TRAY:
        half = tray_image(size // 2, ink, amber, dot)
        return half.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
    shelf, spines = _TRAY[size]
    image = _image(size)
    for n, rect in enumerate((shelf, *spines)):
        _fill(image, rect, amber if n == 2 else ink)
    if dot is not None:
        kind, colour = dot
        left, top, d, ring = dot_box(size)
        cx, cy, r = left + d / 2, top + d / 2, d / 2
        paint = QColor(colour)
        clear = QColor(0, 0, 0, 0)
        for x in range(size):
            for y in range(size):
                reach = ((x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2) ** 0.5
                if reach <= r and (kind == "fill" or reach > r - 1):
                    image.setPixelColor(x, y, paint)
                elif reach <= r + ring:
                    image.setPixelColor(x, y, clear)
    return image
