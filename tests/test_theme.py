"""The look: colour tokens, the bundled fonts, and the palette and style sheet that ``theme.apply`` sets."""

import os
import re
import subprocess
import sys

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

from transcript_shelf import resources, theme

# Every token the design extract (section 1) names, in both themes.
TOKEN_NAMES = {
    "win", "bar", "panel", "hair", "line", "frame", "field", "sel", "text", "muted", "accent", "onAccent",
    "accentText", "accentLine", "danger", "dangerLine", "ok", "warn", "warnLine", "info", "track", "fill", "lead",
    "chip",
}


@pytest.fixture
def app(qapp):
    yield qapp
    theme.apply(qapp, "dark")


def luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_tokens_cover_every_name_in_both_themes():
    assert set(theme.TOKENS) == {"dark", "light"}
    for mode in ("dark", "light"):
        assert set(theme.TOKENS[mode]) == TOKEN_NAMES, mode
        for name, value in theme.TOKENS[mode].items():
            assert re.fullmatch(r"#[0-9A-F]{6}", value), (mode, name, value)


def test_tokens_match_the_approved_values():
    dark, light = theme.TOKENS["dark"], theme.TOKENS["light"]
    assert (dark["win"], dark["bar"], dark["panel"], dark["text"], dark["accent"]) == (
        "#15171B", "#1C1F24", "#1A1D21", "#E4E6EA", "#F2A93B")
    assert (light["win"], light["bar"], light["panel"], light["text"], light["accent"]) == (
        "#FFFFFF", "#F3F4F6", "#F6F7F9", "#16181D", "#E8A23A")
    assert (dark["accentText"], light["accentText"]) == ("#F2B65A", "#8A4B00")
    assert (dark["fill"], light["fill"], dark["lead"], light["lead"]) == ("#F2A93B", "#B06A00", "#E4E6EA", "#16181D")


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_text_colours_pass_four_and_a_half_to_one(mode):
    t = theme.TOKENS[mode]
    pairs = [("text", "win"), ("text", "panel"), ("text", "bar"), ("muted", "win"), ("muted", "panel"),
             ("muted", "bar"), ("accentText", "win"), ("accentText", "panel"), ("accentText", "sel"),
             ("onAccent", "accent"), ("danger", "win"), ("ok", "win"), ("warn", "win"), ("info", "win"),
             ("text", "field")]
    failures = {(a, b): round(contrast(t[a], t[b]), 2) for a, b in pairs if contrast(t[a], t[b]) < 4.5}
    assert not failures, failures
    assert len(pairs) == 15  # the list above is what was checked


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_bar_blocks_show_against_the_empty_blocks_at_three_to_one(mode):
    t = theme.TOKENS[mode]
    # the leading block and the filled blocks against the empty ones (a part that shows state, so 3:1)
    pairs = [("lead", "track"), ("fill", "track")]
    failures = {(a, b): round(contrast(t[a], t[b]), 2) for a, b in pairs if contrast(t[a], t[b]) < 3}
    assert not failures, failures


def test_fonts_load(app, monkeypatch):
    asked: list[str] = []
    real_path = resources.path
    monkeypatch.setattr(resources, "path", lambda name: asked.append(name) or real_path(name))
    monkeypatch.setattr(theme, "_loaded", None)  # as if this were the first call in the process
    assert theme.apply(app, "dark") == "dark"  # loads the fonts
    assert asked == list(theme.FONT_FILES)  # every file found through resources.path, none by another way
    known = set(QFontDatabase.families())
    assert "IBM Plex Sans" in known
    assert "IBM Plex Mono" in known
    assert {"IBM Plex Sans", "IBM Plex Mono"} <= set(theme.load_fonts())


def test_load_fonts_once_per_process(app, monkeypatch):
    theme.load_fonts()
    calls: list[str] = []
    real = QFontDatabase.addApplicationFont
    monkeypatch.setattr(QFontDatabase, "addApplicationFont", staticmethod(lambda p: calls.append(p) or real(p)))
    theme.load_fonts()
    theme.apply(app, "light")
    assert calls == []


def test_a_font_file_that_will_not_load_is_left_out_and_the_look_still_applies(app, monkeypatch):
    monkeypatch.setattr(theme, "_loaded", None)
    monkeypatch.setattr(QFontDatabase, "addApplicationFont", staticmethod(lambda p: -1))
    assert theme.load_fonts() == []
    assert theme.apply(app, "light") == "light"  # the window still opens, in the fallback fonts

def test_the_fonts_ship_with_their_licence():
    assert resources.path("fonts/OFL.txt").is_file()
    for name in theme.FONT_FILES:
        assert resources.path(name).is_file(), name


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_apply_sets_palette_and_style_sheet_from_the_tokens(app, mode):
    assert theme.apply(app, mode) == mode
    t = theme.TOKENS[mode]
    palette = app.palette()
    assert palette.color(QPalette.ColorRole.Window).name().upper() == t["win"]
    assert palette.color(QPalette.ColorRole.WindowText).name().upper() == t["text"]
    assert palette.color(QPalette.ColorRole.Base).name().upper() == t["field"]
    sheet = app.styleSheet()
    for token in ("win", "bar", "panel", "hair", "line", "text", "muted", "accent", "onAccent", "danger"):
        assert t[token] in sheet, token
    other = theme.TOKENS["light" if mode == "dark" else "dark"]
    assert other["win"] not in sheet  # nothing of the other theme is left behind


def test_apply_defaults_to_dark_and_reads_an_unknown_mode_as_dark(app):
    assert theme.apply(app) == "dark"
    assert theme.apply(app, "sepia") == "dark"


@pytest.mark.parametrize("scheme, expected", [
    (Qt.ColorScheme.Light, "light"), (Qt.ColorScheme.Dark, "dark"), (Qt.ColorScheme.Unknown, "dark")])
def test_system_mode_follows_qt_colour_scheme(app, monkeypatch, scheme, expected):
    monkeypatch.setattr(type(app.styleHints()), "colorScheme", lambda self: scheme)
    assert theme.apply(app, "system") == expected


@pytest.mark.parametrize("mode, scheme", [("dark", Qt.ColorScheme.Dark), ("light", Qt.ColorScheme.Light),
                                          ("sepia", Qt.ColorScheme.Dark)])
def test_the_title_bar_follows_the_theme_chosen(app, monkeypatch, mode, scheme):
    """Windows draws each window's title bar in Qt's colour scheme: the app sets it to its own theme, so a dark window
    never has a light bar (Ariel's walk 2026-12-02). The tests' offscreen platform ignores the scheme, so the call is
    recorded; on the real Windows platform the bar was read back dark and light (DWMWA_USE_IMMERSIVE_DARK_MODE), also on a
    window already open, 2026-12-02."""
    calls = []
    monkeypatch.setattr(type(app.styleHints()), "setColorScheme", lambda self, s: calls.append(s))
    theme.apply(app, mode)
    other = Qt.ColorScheme.Light if scheme == Qt.ColorScheme.Dark else Qt.ColorScheme.Dark
    theme.apply(app, "light" if other == Qt.ColorScheme.Light else "dark")  # and again at a change (Settings' Save)
    assert calls == [scheme, other]


def test_system_mode_hands_the_title_bar_back_to_windows(app, monkeypatch):
    """System: the scheme is unset first (Windows' own again), then read, and not set to anything of the app's."""
    calls = []
    hints = type(app.styleHints())
    monkeypatch.setattr(hints, "setColorScheme", lambda self, s: calls.append(("set", s)))
    monkeypatch.setattr(hints, "unsetColorScheme", lambda self: calls.append(("unset",)))
    monkeypatch.setattr(hints, "colorScheme", lambda self: Qt.ColorScheme.Light)
    assert theme.apply(app, "system") == "light"
    assert calls == [("unset",)]


def test_the_font_lists_end_with_the_emoji_and_symbol_families():
    """Plan 4 design D9: after the existing fallbacks come Segoe UI Emoji and Windows 11's Sans Serif Collection, which has
    the rare symbols titles carry (U+AA5C, a Cham sign used as decoration on X, drew as an empty box in 0.2.0)."""
    assert theme.SANS == ["IBM Plex Sans", "Segoe UI", "sans-serif", "Segoe UI Emoji", "Sans Serif Collection"]
    assert theme.MONO == ["IBM Plex Mono", "Consolas", "monospace", "Segoe UI Emoji", "Sans Serif Collection"]


_DRAWN = r'''
import sys
sys.stdout.reconfigure(encoding="utf-8")
from PySide6.QtGui import QTextLayout
from PySide6.QtWidgets import QApplication
from transcript_shelf import theme
app = QApplication([])
theme.load_fonts()
from PySide6.QtGui import QFont, QFontDatabase


def counts(text, font):
    layout = QTextLayout(text, font)
    layout.beginLayout()
    layout.createLine()
    layout.endLayout()
    glyphs = [glyph for run in layout.glyphRuns() for glyph in run.glyphIndexes()]
    return len(glyphs), sum(1 for glyph in glyphs if glyph == 0)


print("collection", "Sans Serif Collection" in QFontDatabase.families())
for font in (theme.sans(13), theme.mono(12)):
    print("title", *counts(sys.argv[1], font))
    # The control: the bundled Plex alone, with fallback off, has no glyph for the Cham sign, so the detector must count the
    # box there on any machine (an unassigned character was drawn by some font on CI's runner, so it proved nothing).
    alone = QFont(font)
    alone.setFamilies([font.families()[0]])
    alone.setStyleStrategy(QFont.StyleStrategy.NoFontMerging)
    print("control", *counts(chr(0xAA5C), alone))
'''


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own fonts")
@pytest.mark.parametrize("title", [
    "꩜ | BBS SHEA - WYN",                # the regression guard: an empty box in 0.2.0, drawn only by Sans Serif Collection
    "\U0001F373 Five-minute omelette",  # a control: Qt already fell back to Segoe UI Emoji
    "Chess ♞ openings",                 # a control: Segoe UI Symbol
])
def test_a_title_with_an_emoji_or_rare_symbol_is_drawn_without_the_missing_glyph(title):
    """Drawn with Windows' own font engine (a child process on the ``windows`` platform: the tests' offscreen platform does
    no font fallback), no character of the title lands on glyph 0, the empty box; the same detector counts the box for two
    unassigned characters, so it can fail."""
    done = subprocess.run([sys.executable, "-c", _DRAWN, title], capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, "QT_QPA_PLATFORM": "windows"}, timeout=120)
    assert done.returncode == 0, done.stderr
    lines = [line.split() for line in done.stdout.splitlines()]
    has_collection = lines[0] == ["collection", "True"]
    if "꩜" in title and not has_collection:
        # Windows 10 has no Sans Serif Collection: the box stays there, as in 0.2.0 (design D9). On CI a skip would hide it.
        assert not os.environ.get("CI"), "Sans Serif Collection is missing on the CI runner"
        pytest.skip("this Windows has no Sans Serif Collection")
    titles = [(int(total), int(missing)) for kind, total, missing in lines[1:] if kind == "title"]
    controls = [(int(total), int(missing)) for kind, total, missing in lines[1:] if kind == "control"]
    assert len(titles) == len(controls) == 2, done.stdout
    assert all(total >= len(title.split()) and missing == 0 for total, missing in titles), done.stdout
    assert all(missing >= 1 for _, missing in controls), done.stdout


def test_eliding_never_splits_an_emoji(app):
    """A long title that ends in an emoji, cut at every width: never half an emoji (a lone surrogate)."""
    from PySide6.QtGui import QFontMetrics

    title = "How to make a five-minute omelette that actually works \U0001F373\U0001F95A"
    metrics = QFontMetrics(theme.sans(13))
    cuts = [metrics.elidedText(title, Qt.TextElideMode.ElideRight, width)
            for width in range(10, metrics.horizontalAdvance(title) + 20, 3)]
    for cut in cuts:
        assert not any(0xD800 <= ord(char) <= 0xDFFF for char in cut), cut
    assert any(cut.endswith("…") and len(cut) > 1 for cut in cuts)  # some were really cut
    assert cuts[-1] == title  # the widest is the whole title
    middle = "How to make \U0001F373\U0001F95A a five-minute omelette that actually works"  # emoji kept whole when cut after
    cut_after = [metrics.elidedText(middle, Qt.TextElideMode.ElideRight, width)
                 for width in range(10, metrics.horizontalAdvance(middle) + 20)]
    assert any(cut.endswith("…") and "\U0001F373\U0001F95A" in cut for cut in cut_after)
    for cut in cut_after:
        assert not any(0xD800 <= ord(char) <= 0xDFFF for char in cut), cut


@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("role, tone", [("primary", None), ("outlined", None), ("outlined", "accent"), ("outlined", "danger")])
def test_disabled_amber_and_outlined_buttons_look_disabled(app, qtbot, mode, role, tone):
    """Plan 4 design D11: a disabled amber or outlined button looked exactly like an enabled one (the only disabled rules were
    the library dialog's and the Read rail's); now its text is muted and its fill or border drops back."""
    from PySide6.QtWidgets import QPushButton

    theme.apply(app, mode)
    shots = []
    for enabled in (True, False):
        button = QPushButton("Use this folder")
        button.setProperty("role", role)
        if tone:
            button.setProperty("tone", tone)
        button.setEnabled(enabled)
        button.resize(160, 34)
        qtbot.addWidget(button)
        button.show()
        qtbot.wait(10)
        shots.append(button.grab().toImage())
    on, off = shots
    tokens = theme.tokens()

    def near(pixel: QColor, token: str) -> bool:
        want = QColor(tokens[token])
        return abs(pixel.red() - want.red()) + abs(pixel.green() - want.green()) + abs(pixel.blue() - want.blue()) < 24

    assert on != off  # it looks different when off
    border = off.pixelColor(0, 17)  # the left border, mid height
    assert near(border, "line" if role == "primary" else "hair"), border.name()
    if role == "primary":
        assert not near(off.pixelColor(6, 17), "accent")  # the amber fill drops back
        assert near(on.pixelColor(6, 17), "accent")


def test_the_app_font_is_plex_sans_with_the_fallbacks_named(app):
    theme.apply(app, "dark")
    assert app.font().families()[:2] == ["IBM Plex Sans", "Segoe UI"]
    assert app.font().pixelSize() == 13
    assert theme.mono(12).families()[0] == "IBM Plex Mono"
    assert QApplication.instance() is app
