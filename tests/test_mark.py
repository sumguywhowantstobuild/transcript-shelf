"""The app mark, books on a shelf (docs/design/2026-12-03-app-mark-design.md): the tile in the program's icon file, the
window and setup, and the tray's unframed drawings in the taskbar's own colours, with the state dot top right."""

import ctypes
import importlib.util
import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QColor, QImage

from study_transcriber import mark, theme, tray

ROOT = Path(__file__).resolve().parents[1]
DRAWN = ROOT / "docs" / "design" / "2026-12-03-app-mark"
PACKAGING = ROOT / "packaging"

ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 256)


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"packaging_{name}", PACKAGING / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rgba(image: QImage, x: int, y: int) -> tuple[int, int, int, int]:
    c = image.pixelColor(x, y)
    return c.red(), c.green(), c.blue(), c.alpha()


def hex_rgba(colour: str) -> tuple[int, int, int, int]:
    c = QColor(colour)
    return c.red(), c.green(), c.blue(), 255


def opaque_colours(image: QImage) -> set[str]:
    return {image.pixelColor(x, y).name() for x in range(image.width()) for y in range(image.height())
            if image.pixelColor(x, y).alpha() == 255}


def read_ico(data: bytes) -> dict[int, QImage]:
    """Each entry of an icon file, decoded: {size: image}. Every entry is a PNG (Windows Vista and later read them)."""
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, kind) == (0, 1)
    found = {}
    for n in range(count):
        width, height, colours, _, planes, bits, length, offset = struct.unpack_from("<BBBBHHII", data, 6 + 16 * n)
        size = width or 256
        assert (height or 256) == size and colours == 0 and planes == 1 and bits == 32
        body = data[offset:offset + length]
        assert body[:8] == b"\x89PNG\r\n\x1a\n" and len(body) == length
        image = QImage.fromData(QByteArray(body), "PNG")
        assert (image.width(), image.height()) == (size, size)
        found[size] = image.convertToFormat(QImage.Format.Format_ARGB32)
    return found


def drawn_tray(size: int, shade: str) -> QImage:
    """The approved tray drawing ``tray-<size>-<shade>.svg``, painted rect by rect on whole pixels."""
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    ns = {"svg": "http://www.w3.org/2000/svg"}
    rects = ET.parse(DRAWN / f"tray-{size}-{shade}.svg").getroot().findall("svg:rect", ns)
    assert len(rects) == 5  # the shelf and four spines
    for rect in rects:
        x, y, w, h = (int(rect.get(k)) for k in ("x", "y", "width", "height"))
        colour = QColor(rect.get("fill"))
        for px in range(x, x + w):
            for py in range(y, y + h):
                image.setPixelColor(px, py, colour)
    return image


def doubled(image: QImage) -> QImage:
    return image.scaled(image.width() * 2, image.height() * 2, Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.FastTransformation).convertToFormat(QImage.Format.Format_ARGB32)


def same(a: QImage, b: QImage) -> list[tuple[int, int]]:
    """The pixels where two pictures differ (both read as non-premultiplied ARGB)."""
    a = a.convertToFormat(QImage.Format.Format_ARGB32)
    b = b.convertToFormat(QImage.Format.Format_ARGB32)
    assert (a.width(), a.height()) == (b.width(), b.height())
    return [(x, y) for x in range(a.width()) for y in range(a.height()) if rgba(a, x, y) != rgba(b, x, y)]


# ---- the program's icon file ------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def app_icon():
    return load("app_icon")


def test_the_icon_holds_every_size_drawn(app_icon, qapp, tmp_path):
    """One entry per size, 16 to 256; the small ones (16, 20, 24) are the hand-drawn tiles, the rest the tile drawing."""
    target = tmp_path / "icon" / "TranscriptShelf.ico"
    assert app_icon.main([str(target)]) == 0
    entries = read_ico(target.read_bytes())
    assert tuple(sorted(entries)) == ICON_SIZES
    for size, image in entries.items():
        assert not same(image, mark.tile_image(size)), size
    for size in mark.SMALL_TILES:  # the small entries are the hand-drawn tiles: nothing half-covered
        image = entries[size]
        assert {image.pixelColor(x, y).alpha() for x in range(size) for y in range(size)} == {0, 255}, size
    assert app_icon.ico_bytes() == target.read_bytes()  # the same bytes each time


def test_the_small_tiles_are_drawn_on_whole_pixels(qapp):
    """At 16, 20 and 24 every pixel is fully there or fully clear, in the tile's own four colours: nothing blurred."""
    for size in mark.SMALL_TILES:
        image = mark.tile_image(size)
        alphas = {image.pixelColor(x, y).alpha() for x in range(size) for y in range(size)}
        assert alphas == {0, 255}, size
        assert opaque_colours(image) == {mark.GRAPHITE.lower(), mark.EDGE.lower(), mark.LIGHT.lower(),
                                         mark.AMBER.lower()}, size
        corner = image.pixelColor(0, 0).alpha()
        assert corner == 0, size  # the corners are rounded
        assert image.pixelColor(size // 2, size // 2).alpha() == 255


def test_the_large_tile_is_the_drawn_tile(qapp):
    """From 32 px up the tile is the 64-unit drawing: graphite ground, amber second spine, light shelf."""
    for size in (32, 48, 256):
        image = mark.tile_image(size)
        assert image.pixelColor(size // 2, size // 8).name() == mark.GRAPHITE.lower()  # above the spines
        amber = image.pixelColor(round(26 * size / 64), round(30 * size / 64))
        assert amber.name() == mark.AMBER.lower(), size
        shelf = image.pixelColor(size // 2, round(48 * size / 64))
        assert shelf.name() == mark.LIGHT.lower(), size
        assert image.pixelColor(0, 0).alpha() == 0  # rounded corners


def test_the_window_icon_is_the_tile_at_every_size(qapp):
    icon = mark.app_icon()
    sizes = sorted(s.width() for s in icon.availableSizes())
    assert sizes == list(ICON_SIZES)


# ---- the tray --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("size", [16, 20, 24])
@pytest.mark.parametrize("light_taskbar", [False, True])
def test_the_tray_mark_follows_the_taskbar_theme(size, light_taskbar, qapp):
    """Idle, the tray is the approved drawing for that size and that taskbar's shade, pixel for pixel."""
    shade = "light" if light_taskbar else "dark"
    image = tray.icon_pixmap("idle", size, light_taskbar).toImage()
    assert not same(image, drawn_tray(size, shade))


@pytest.mark.parametrize("size, base", [(32, 16), (40, 20), (48, 24)])
@pytest.mark.parametrize("light_taskbar", [False, True])
def test_the_larger_tray_sizes_are_the_small_drawings_at_twice_the_size(size, base, light_taskbar, qapp):
    shade = "light" if light_taskbar else "dark"
    image = tray.icon_pixmap("idle", size, light_taskbar).toImage()
    assert not same(image, doubled(drawn_tray(base, shade)))


def test_the_tray_carries_every_size_windows_asks_for(qapp):
    icon = tray.tray_icon("idle", light_taskbar=False, high_contrast=None)
    assert sorted(s.width() for s in icon.availableSizes()) == [16, 20, 24, 32, 40, 48]


def dot_pixels(image: QImage, colour: str, tolerance: int = 4) -> list[tuple[int, int]]:
    want = QColor(colour)
    found = []
    for x in range(image.width()):
        for y in range(image.height()):
            p = image.pixelColor(x, y)
            if p.alpha() > 200 and max(abs(p.red() - want.red()), abs(p.green() - want.green()),
                                       abs(p.blue() - want.blue())) <= tolerance:
                found.append((x, y))
    return found


@pytest.mark.parametrize("size", [16, 20, 24, 32, 40, 48])
@pytest.mark.parametrize("light_taskbar", [False, True])
def test_the_state_dot_sits_top_right_in_the_taskbars_colours(size, light_taskbar, qapp):
    """Working: an amber dot (the light taskbar's darker ``fill``, about 3.9:1 there); needs you: a red one. The dot
    sits in the top-right corner, set off by a clear ring; away from it the picture is the idle one."""
    t = theme.TOKENS["light" if light_taskbar else "dark"]
    amber = t["fill"] if light_taskbar else t["accent"]
    idle = tray.icon_pixmap("idle", size, light_taskbar).toImage()
    left, top, d, ring = mark.dot_box(size)
    assert left + d <= size and top >= 0 and left >= size / 2 and top + d <= size / 2  # the top-right corner
    for state, colour in (("working", amber), ("needs", t["danger"])):
        image = tray.icon_pixmap(state, size, light_taskbar).toImage()
        centre = image.pixelColor(round(left + d / 2 - 0.5), round(top + d / 2 - 0.5))
        assert centre.name() == QColor(colour).name() and centre.alpha() == 255, state
        reach = d / 2 + ring + 1
        cx, cy = left + d / 2, top + d / 2
        for x, y in same(image, idle):
            assert (x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 <= reach ** 2, (state, x, y)  # only the dot changed
    if size not in (16, 20, 24):  # 32, 40, 48: the small picture, dot and ring included, at exactly twice the size
        for state in ("working", "needs"):
            image = tray.icon_pixmap(state, size, light_taskbar).toImage()
            assert not same(image, doubled(tray.icon_pixmap(state, size // 2, light_taskbar).toImage())), state
        return
    # The clear ring: the last spine's pixels just outside the dot are cut out while a dot shows, and there when idle.
    cut = [(x, y) for x in range(size) for y in range(size)
           if d / 2 < ((x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2) ** 0.5 <= d / 2 + ring
           and idle.pixelColor(x, y).alpha() == 255]
    assert cut, "the dot's ring should cross the last spine"
    for state in ("working", "needs"):
        image = tray.icon_pixmap(state, size, light_taskbar).toImage()
        assert all(image.pixelColor(x, y).alpha() == 0 for x, y in cut), state
    needs = tray.icon_pixmap("needs", size, light_taskbar).toImage()
    corner = [(x, y) for x in range(int(left - ring), size) for y in range(0, min(size, int(top + d + ring) + 1))]
    assert not [p for p in corner if needs.pixelColor(*p).name() == QColor(amber).name()]  # red alone in the corner


def test_the_light_taskbar_dot_is_the_darker_amber(qapp):
    light = theme.TOKENS["light"]
    image = tray.icon_pixmap("working", 24, True).toImage()
    assert not dot_pixels(image, light["accent"], 2)  # #E8A23A is about 2:1 on a light taskbar
    assert dot_pixels(image, light["fill"], 2)


@pytest.mark.parametrize("size", [16, 20, 24, 32])
def test_high_contrast_draws_one_colour_and_tells_the_states_by_shape(size, qapp):
    """One colour cannot tell amber from red, so in high contrast the mark is the system's text colour and the states
    differ by shape: working is a ring (clear in the middle), needs you a filled dot."""
    ink = "#FFFF00"
    images = {state: tray.icon_pixmap(state, size, False, high_contrast=ink).toImage()
              for state in ("idle", "working", "needs")}
    for state, image in images.items():
        assert opaque_colours(image) <= {ink.lower()}, state
        assert dot_pixels(image, ink), state
    left, top, d, _ = mark.dot_box(size)
    cx, cy = round(left + d / 2 - 0.5), round(top + d / 2 - 0.5)
    assert images["working"].pixelColor(cx, cy).alpha() < 128  # a ring: clear in the middle
    assert images["needs"].pixelColor(cx, cy).alpha() == 255  # a filled dot
    assert same(images["working"], images["idle"]) and same(images["needs"], images["working"])


def test_high_contrast_is_read_from_windows(qapp, monkeypatch):
    monkeypatch.setattr(tray, "_system_text_colour", lambda: "#00ff00")
    monkeypatch.setattr(tray, "_high_contrast_on", lambda: False)
    assert tray._high_contrast_ink() is None
    monkeypatch.setattr(tray, "_high_contrast_on", lambda: True)
    assert tray._high_contrast_ink() == "#00ff00"


def test_windows_own_settings_are_read(qapp):
    """The real calls, on this machine: high contrast reads as a yes or no, and the text colour is a colour."""
    assert isinstance(tray._high_contrast_on(), bool)
    assert re.fullmatch(r"#[0-9a-f]{6}", tray._system_text_colour())


def test_the_high_contrast_call_reads_the_flag(monkeypatch):
    """``SystemParametersInfoW`` fills the structure; the flag's first bit is the setting."""
    def fill(action, size, pointer, flags, on):
        assert action == 0x0042 and size == ctypes.sizeof(tray._HighContrast)
        pointer._obj.dwFlags = 0x0001 if on else 0x0002  # byref's object: the structure itself
        return 1

    for on in (True, False):
        user32 = SimpleNamespace(SystemParametersInfoW=lambda a, s, p, f, on=on: fill(a, s, p, f, on))
        monkeypatch.setattr(tray.ctypes, "windll", SimpleNamespace(user32=user32))
        assert tray._high_contrast_on() is on
    monkeypatch.setattr(tray.ctypes, "windll", SimpleNamespace(user32=SimpleNamespace(
        SystemParametersInfoW=lambda *args: 0)))
    assert tray._high_contrast_on() is False  # unreadable: drawn in the taskbar's colours


def test_the_tray_redraws_when_high_contrast_turns_on(qtbot, monkeypatch):
    """Windows' change of the setting, as Qt passes it on, redraws the icon at once (not at the next state change)."""
    icon = tray.TrayIcon()
    before = icon.icon().cacheKey()
    monkeypatch.setattr(tray, "_high_contrast_ink", lambda: "#ffffff")
    icon._style_hints.accessibility().contrastPreferenceChanged.emit(Qt.ContrastPreference.HighContrast)
    assert icon.icon().cacheKey() != before
    image = icon.icon().pixmap(16, 16).toImage()
    assert opaque_colours(image) <= {"#ffffff"}


# ---- setup and the installer -----------------------------------------------------------------------------------

def test_the_setup_logo_is_the_picked_mark(qtbot):
    from study_transcriber import setup_screen

    logo = setup_screen._Logo()
    qtbot.addWidget(logo)
    shot = logo.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
    tile = mark.tile_image(shot.width())
    checked = 0
    for x in range(shot.width()):
        for y in range(shot.height()):
            if tile.pixelColor(x, y).alpha() == 255:
                assert shot.pixelColor(x, y).name() == tile.pixelColor(x, y).name(), (x, y)
                checked += 1
    assert checked > shot.width() * shot.height() // 2


def test_installer_art_uses_the_picked_mark(qapp):
    """The installer's brand, bottom left, is the tile (graphite with the amber spine), beside the name; the faint
    picture in the corner is the shelf, not the old waveform."""
    art = load("installer_art")
    assert not hasattr(art, "BARS")
    for mode in ("light", "dark"):
        image = art.draw(mode, (596, 432))
        brand = [(x, y) for x in range(8, 48) for y in range(395, 432)]
        colours = {image.pixelColor(x, y).name() for x, y in brand}
        assert mark.GRAPHITE.lower() in colours and mark.AMBER.lower() in colours, mode
        # The faint shelf: the tallest spine (24-unit x 8 to 11) stands out from the ground beside it.
        unit, right, top = 432 * 0.38 / 17, 596 * 0.93, 432 * 0.46
        spine = image.pixelColor(int(right - (22 - 9.5) * unit), int(top + 6 * unit))
        beside = image.pixelColor(int(right - (22 - 7.5) * unit), int(top + 1 * unit))
        assert abs(spine.red() - beside.red()) + abs(spine.blue() - beside.blue()) > 12, mode
