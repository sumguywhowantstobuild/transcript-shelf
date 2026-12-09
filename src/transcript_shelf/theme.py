"""The look: dark graphite with amber (the default) and the light palette A "Crisp", IBM Plex Sans and Mono.

``TOKENS`` holds every colour by the design's own names (``chip``, the heading's count chips, is the bar's own colour in
dark, as drawn with no fill, and white in light, as palette A draws them); ``apply`` sets the palette and one style sheet built from
them. Fonts are set in code where a widget needs a size, a weight or letter-spacing (a style sheet has no
letter-spacing), through ``sans`` and ``mono``, so a missing Plex file falls back to Segoe UI or Consolas.
"""

from string import Template

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

from transcript_shelf import focusring, resources

TOKENS: dict[str, dict[str, str]] = {
    "dark": {
        "win": "#15171B", "bar": "#1C1F24", "panel": "#1A1D21", "hair": "#2A2E35", "line": "#3A3F47",
        "frame": "#30343B", "field": "#0F1114", "sel": "#2A2418", "text": "#E4E6EA", "muted": "#9399A3",
        "accent": "#F2A93B", "onAccent": "#1A1205", "accentText": "#F2B65A", "accentLine": "#6B5126",
        "danger": "#FF8577", "dangerLine": "#6B3A35", "ok": "#7BC9A1", "warn": "#F2B65A", "warnLine": "#6B5126",
        "info": "#8DB7F0", "track": "#2C3036", "fill": "#F2A93B", "lead": "#E4E6EA", "chip": "#1C1F24",
    },
    "light": {
        "win": "#FFFFFF", "bar": "#F3F4F6", "panel": "#F6F7F9", "hair": "#E3E6EA", "line": "#CDD2D8",
        "frame": "#C3C8CF", "field": "#FFFFFF", "sel": "#FCEFD9", "text": "#16181D", "muted": "#59606A",
        "accent": "#E8A23A", "onAccent": "#1A1205", "accentText": "#8A4B00", "accentLine": "#E2BC80",
        "danger": "#B42318", "dangerLine": "#F0C2BD", "ok": "#1F7046", "warn": "#8A4B00", "warnLine": "#E2BC80",
        "info": "#1F5FA8", "track": "#E3E6EA", "fill": "#B06A00", "lead": "#16181D", "chip": "#FFFFFF",
    },
}

FONT_FILES = ("fonts/IBMPlexSans-Regular.ttf", "fonts/IBMPlexSans-Medium.ttf",
              "fonts/IBMPlexMono-Regular.ttf", "fonts/IBMPlexMono-Medium.ttf")

# Last in each list: Windows' emoji font and Windows 11's Sans Serif Collection, which has the rare symbols titles carry
# (a Cham sign, U+AA5C, used as decoration on X, drew as an empty box in 0.2.0; plan 4 design D9).
SANS = ["IBM Plex Sans", "Segoe UI", "sans-serif", "Segoe UI Emoji", "Sans Serif Collection"]
MONO = ["IBM Plex Mono", "Consolas", "monospace", "Segoe UI Emoji", "Sans Serif Collection"]

_loaded: list[str] | None = None  # the families loaded, once per process
_mode = "dark"  # what ``apply`` last used, for the parts that paint themselves

_STYLE = Template("""
QMainWindow, QWidget#central { background: $win; }
QToolTip { background: $panel; color: $text; border: 1px solid $line; padding: 4px 6px; }

QFrame#heading { background: $bar; border: 0; border-bottom: 1px solid $hair; }
QLineEdit#addBox { background: $field; color: $text; border: 1px solid $line; border-radius: 4px;
                   padding: 0 10px; selection-background-color: $accent; selection-color: $onAccent; }
QLineEdit#addBox:focus { border: 1px solid $accentText; }
QPushButton#addButton { background: $accent; color: $onAccent; border: 1px solid $accent; border-radius: 4px;
                        padding: 0 18px; }
QPushButton#addButton[keyFocus="true"]:focus { border: 1px solid $text; }
QPushButton#addButton:pressed { background: $accentText; border: 1px solid $accentText; }

QFrame[role="countChip"] { background: $chip; border: 1px solid $hair; border-radius: 4px; }
QFrame[role="countChip"][tone="danger"] { border: 1px solid $dangerLine; }
QLabel#chipNumber { color: $text; }
QLabel#chipNumber[tone="danger"] { color: $danger; }
QLabel#chipNumber[tone="quiet"] { color: $muted; }
QLabel#chipWord { color: $muted; }
QFrame#sinceLine { background: transparent; border: 0; border-bottom: 1px solid $hair; }
QLabel#sinceLead, QLabel#sinceRest, QLabel#sinceBackupText, QLabel#sinceNeed { color: $muted; }
QLabel#sinceNeed[tone="danger"] { color: $danger; }

QFrame#replyRow { background: transparent; border: 0; border-bottom: 1px solid $hair; }
QLabel#replyLine { color: $muted; }
QLabel#replyLine[kind="ok"] { color: $text; }
QLabel#replyLine[kind="bad"] { color: $danger; }

QPushButton[role="outlined"] { background: transparent; color: $text; border: 1px solid $line; border-radius: 3px;
                               padding: 0 10px; }
QPushButton[role="outlined"][tone="accent"] { color: $accentText; border: 1px solid $accentLine; }
QPushButton[role="outlined"][tone="danger"] { color: $danger; border: 1px solid $dangerLine; }
QPushButton[role="outlined"][level="ERROR"] { color: $danger; border: 1px solid $dangerLine; }
QPushButton[role="outlined"][level="WARN"] { color: $warn; border: 1px solid $warnLine; }
QPushButton[role="outlined"]:checked { background: $sel; }
QPushButton[role="outlined"]:hover { border: 1px solid $text; }
QPushButton[role="outlined"][keyFocus="true"]:focus { border: 1px solid $accentText; }
QPushButton[role="outlined"]:pressed { background: $sel; }
QPushButton[role="outlined"]:disabled { color: $muted; border: 1px solid $hair; }
QPushButton[role="outlined"][tone]:disabled { color: $muted; border: 1px solid $hair; }
QPushButton#replyButton { padding: 0 8px; }
QPushButton[role="link"] { background: transparent; color: $text; border: 1px solid transparent; border-radius: 3px;
                           padding: 0 2px; }
QPushButton[role="link"][tone="accent"] { color: $accentText; }
QPushButton[role="link"][keyFocus="true"]:focus { border: 1px solid $accentText; }

QFrame#notice { background: transparent; border: 1px solid $hair; border-radius: 6px; }
QFrame#notice[level="ERROR"] { border: 1px solid $dangerLine; }
QFrame#notice[level="WARN"] { border: 1px solid $warnLine; }
QFrame#noticeRows { background: transparent; border: 1px solid $hair; border-radius: 6px; }
QFrame#noticeRow { background: transparent; border: 0; border-bottom: 1px solid $hair; }
QFrame#noticeRow[last="true"] { border-bottom: 0; }
QLabel#noticeTag { color: $info; }
QLabel#noticeTag[level="ERROR"] { color: $danger; }
QLabel#noticeTag[level="WARN"] { color: $warn; }
QLabel#noticeTitle, QLabel#noticeText, QLabel#noticeSteps { color: $text; }
QLabel#noticeNote { color: $muted; }

QPushButton[role="tab"] { background: transparent; color: $muted; border: 0; border-bottom: 2px solid $hair;
                          padding: 0 4px; }
QPushButton[role="tab"][tone="danger"] { color: $danger; }
QPushButton[role="tab"][selected="true"] { border-bottom: 2px solid $accent; }
QPushButton[role="tab"][keyFocus="true"]:focus { background: $sel; }

QFrame#nowPanel { background: $panel; border: 1px solid $hair; border-radius: 6px; }
QLabel#nowLabel { color: $accentText; }
QLabel#nowElapsed, QLabel#nowSite, QLabel#nowDetail, QLabel#nowPercent { color: $muted; }
QLabel#nowTitle { color: $text; }
QLabel[role="chip"] { color: $muted; background: transparent; border: 1px solid $hair; border-radius: 3px;
                      padding: 0 8px; }
QLabel[role="chip"][state="done"] { padding-left: 23px; }
QLabel[role="chip"][state="active"] { color: $accentText; background: $sel; border: 1px solid $accentLine; }
QLabel#nowTag { color: $accentText; background: $sel; border: 1px solid $accentLine; border-radius: 3px;
                padding: 0 7px; }

QDialog#closeQuestion { background: $win; }
QLabel#closeTitle { color: $text; }
QLabel#closeBody { color: $muted; }
QPushButton#keepButton { background: $accent; color: $onAccent; border: 1px solid $accent; border-radius: 4px; }
QPushButton#keepButton[keyFocus="true"]:focus { border: 1px solid $text; }
QPushButton#keepButton:pressed { background: $accentText; border: 1px solid $accentText; }
QDialog#closeQuestion QPushButton[role="outlined"] { border-radius: 4px; }

QDialog#deleteQuestion { background: $win; }
QLabel#deleteTitle, QLabel#deleteNoteTitle { color: $text; }
QLabel#deleteNoteMeta, QLabel#deleteWords { color: $muted; }
QDialog#deleteQuestion QPushButton[role="outlined"] { border-radius: 4px; }
QDialog#deleteQuestion QPushButton[role="outlined"][keyFocus="true"]:focus { border: 1px solid $accentText; }
QFrame#readDivider { background: $hair; border: 0; }

QMenu { background: $panel; color: $text; border: 1px solid $line; border-radius: 6px; padding: 6px; }
QMenu::item { height: 34px; padding: 0 10px; border-radius: 4px; background: transparent; }
QMenu::item:selected { background: $sel; color: $accentText; }
QMenu::item:disabled { color: $muted; background: transparent; }

QFrame#waitingBox, QFrame#needsBox, QFrame#filedBox { background: transparent; border: 1px solid $hair;
                                                      border-radius: 6px; }
QFrame#waitingHeaderStrip, QFrame#needsHeaderStrip, QFrame#filedHeaderStrip {
    background: $panel; border: 0; border-bottom: 1px solid $hair; border-top-left-radius: 5px;
    border-top-right-radius: 5px; }
QLabel[role="listHeader"] { color: $muted; }
QLabel[role="listHeader"][tone="danger"] { color: $danger; }
QScrollArea#waitingScroll, QScrollArea#needsScroll, QScrollArea#filedScroll {
    background: $win; border: 0; border-bottom-left-radius: 5px; border-bottom-right-radius: 5px; }
QWidget#waitingList, QWidget#needsList, QWidget#filedList { background: $win; }
QFrame#waitingRow, QFrame#needsRow, QFrame#filedRow { background: transparent; border: 0;
                                                      border-bottom: 1px solid $hair; }
QLabel#rowTitle, QLabel#filedTitle { color: $text; }
QLabel#rowSub, QLabel#rowSite, QLabel#filedMeta, QLabel#filedAge { color: $muted; }
QFrame#waitingRow QLabel#rowNumber { color: $muted; }
QFrame#needsRow QLabel#rowNumber, QLabel#rowReason { color: $danger; }
QLabel#stepTag { color: $danger; background: transparent; border: 1px solid $dangerLine; border-radius: 3px;
                 padding: 0 5px; }
QLabel#waitingEmpty, QLabel#needsEmpty, QLabel#filedEmpty { color: $muted; }

QPushButton#gearButton { background: transparent; color: $muted; border: 1px solid $line; border-radius: 4px; }
QPushButton#gearButton:hover { border: 1px solid $text; }
QPushButton#gearButton[keyFocus="true"]:focus { border: 1px solid $accentText; }

QWidget#settingsPage { background: $win; }
QScrollArea#settingsScroll, QWidget#settingsContent { background: $win; border: 0; }
QFrame#settingsBar { background: $bar; border: 0; border-bottom: 1px solid $hair; }
QFrame#settingsFooter { background: $bar; border: 0; border-top: 1px solid $hair; }
QFrame[role="settingsGroup"] { background: transparent; border: 1px solid $hair; border-radius: 6px; }
QFrame[role="settingsHeader"] { background: $panel; border: 0; border-bottom: 1px solid $hair;
                                border-top-left-radius: 5px; border-top-right-radius: 5px; }
QLabel[role="settingsLabel"], QLabel[role="settingsMuted"] { color: $muted; }
QLabel[role="settingsText"] { color: $text; }
QLabel[role="settingsText"][kind="ok"], QLabel[role="settingsMuted"][kind="ok"] { color: $ok; }
QLabel[role="settingsText"][kind="bad"], QLabel[role="settingsMuted"][kind="bad"] { color: $danger; }
QLineEdit[role="field"] { background: $field; color: $text; border: 1px solid $line; border-radius: 4px;
                          padding: 0 10px; selection-background-color: $accent; selection-color: $onAccent; }
QLineEdit[role="field"]:focus { border: 1px solid $accentText; }
QListWidget[role="field"] { background: $field; color: $text; border: 1px solid $line; border-radius: 4px; outline: 0;
                            padding: 2px; }
QListWidget[role="field"]::item { padding: 4px 10px; }
QListWidget[role="field"]::item:selected { background: $sel; color: $accentText; }
QListWidget[role="field"]:focus { border: 1px solid $accentText; }
QPushButton[role="primary"] { background: $accent; color: $onAccent; border: 1px solid $accent; border-radius: 4px;
                              padding: 0 18px; }
QPushButton[role="primary"][keyFocus="true"]:focus { border: 1px solid $text; }
QPushButton[role="primary"]:pressed { background: $accentText; border: 1px solid $accentText; }
QPushButton[role="primary"]:disabled { background: transparent; color: $muted; border: 1px solid $line; }
QPushButton[role="choice"] { background: transparent; color: $text; border: 1px solid $line; border-radius: 3px;
                             padding: 0 12px; }
QPushButton[role="choice"]:hover { border: 1px solid $text; }
QPushButton[role="choice"][keyFocus="true"]:focus { border: 1px solid $accentText; }
QPushButton[role="choice"]:checked { background: $sel; color: $accentText; border: 1px solid $accentLine;
                                     padding-left: 26px; }

QPushButton[role="outlined"][tone="ok"] { color: $ok; border: 1px solid $ok; }
QLabel[role="pageTitle"] { color: $accentText; }
QWidget#pageRoot { background: $win; }
QScrollArea#pageScroll, QWidget#pageContent { background: $win; border: 0; }
QFrame#pageBar { background: $bar; border: 0; border-bottom: 1px solid $hair; }
QFrame#pageFooter { background: $bar; border: 0; border-top: 1px solid $hair; }
QFrame[role="stepRow"] { background: transparent; border: 0; border-bottom: 1px solid $hair; }
QFrame[role="stepRow"][last="true"] { border-bottom: 0; }
QLabel[role="optionalTag"] { color: $muted; background: transparent; border: 1px solid $hair; border-radius: 3px;
                             padding: 0 5px; }
QFrame[role="statusBox"] { background: $panel; border: 1px solid $hair; border-radius: 4px; }
QFrame[role="banner"] { background: transparent; border: 1px solid $warnLine; border-radius: 6px; }
QFrame[role="banner"][tone="ok"] { border: 1px solid $hair; }

QWidget#readPage { background: $win; }
QFrame#readBar { background: $bar; border: 0; border-bottom: 1px solid $hair; }
QFrame#readFooter { background: $bar; border: 0; border-top: 1px solid $hair; }
QLabel#readTag { color: $accentText; }
QLabel#readTitle { color: $text; }
QLabel[role="readSection"], QLabel[role="readKey"] { color: $muted; }
QLabel[role="readNote"] { color: $muted; }
QLabel[role="readNote"][tone="warn"] { color: $warn; }
QLabel#readFooterText { color: $muted; }
QLabel#readFooterText[kind="done"] { color: $accentText; }
QLabel#readFooterText[kind="bad"] { color: $danger; }
QTextEdit#readText { background: $win; color: $text; border: 0; selection-background-color: $accent;
                     selection-color: $onAccent; }
QTextEdit[role="readValue"] { background: $panel; color: $text; border: 0; selection-background-color: $accent;
                              selection-color: $onAccent; }
QScrollArea#readRail, QWidget#readRailContent { background: $panel; }
QScrollArea#readRail[narrow="false"] { border: 0; border-left: 1px solid $hair; }
QScrollArea#readRail[narrow="true"] { border: 0; border-top: 1px solid $hair; }
QWidget#readRailContent QPushButton[role="outlined"]:disabled { color: $muted; border: 1px solid $hair; }
QFrame#readWarn { background: transparent; border: 1px solid $warnLine; border-radius: 6px; }
QLabel#readWarnTag { color: $warn; }
QFrame#readWarn[kind="gone"] { border-color: $hair; }
QLabel#readWarnTag[kind="gone"] { color: $info; }
QLabel#readWarnText { color: $text; }
QLabel#readWarnNote { color: $muted; }

QListView#tagPopup { background: $win; color: $text; border: 1px solid $line; outline: 0; padding: 2px; }
QListView#tagPopup::item { padding: 4px 10px; }
QListView#tagPopup::item:selected { background: $sel; color: $accentText; }

QWidget#setupPage { background: $win; }
QFrame#setupBar { background: $bar; border: 0; border-bottom: 1px solid $hair; }
QFrame#setupFooter { background: $bar; border: 0; border-top: 1px solid $hair; }
QScrollArea#setupScroll, QWidget#setupContent { background: $win; border: 0; }
QLabel#setupHeading { color: $text; }
QFrame[role="setupGroup"] { background: transparent; border: 0; border-bottom: 1px solid $hair; }
QFrame[role="setupRow"] { background: transparent; border: 0; border-top: 1px solid $hair; }
QPushButton[role="setupHead"] { background: transparent; color: $text; border: 1px solid transparent; border-radius: 3px;
                                text-align: left; padding: 0; }
QPushButton[role="setupHead"][keyFocus="true"]:focus { border: 1px solid $accentText; }
QLabel[role="setupName"] { color: $text; }
QLabel[role="setupSummary"] { color: $muted; }
QLabel[role="setupSummary"][tone="bad"] { color: $danger; }
QPushButton[role="modeChoice"] { background: transparent; border: 1px solid $hair; border-radius: 6px; text-align: left;
                                 padding: 0; }
QPushButton[role="modeChoice"]:hover { border: 1px solid $line; }
QPushButton[role="modeChoice"]:checked { background: $sel; border: 1px solid $accentLine; }
QPushButton[role="modeChoice"][keyFocus="true"]:focus { border: 1px solid $accentText; }
QFrame[role="programList"] { background: transparent; border: 1px solid $hair; border-radius: 6px; }
QFrame[role="programRow"] { background: transparent; border: 0; border-bottom: 1px solid $hair; }
QFrame[role="programRow"][last="true"] { border-bottom: 0; }
QLabel[role="programTag"] { color: $muted; }
QLabel[role="programTag"][tone="todo"] { color: $text; }
QLabel[role="programTag"][tone="ok"] { color: $ok; }
QLabel[role="command"] { color: $text; background: $panel; border: 1px solid $hair; border-radius: 4px; padding: 3px 8px; }
QPushButton#setupFinish { background: transparent; color: $muted; border: 1px solid $line; border-radius: 4px;
                          padding: 0 18px; }
QPushButton#setupFinish[ready="true"] { background: $accent; color: $onAccent; border: 1px solid $accent; }
QPushButton#setupFinish[ready="true"][keyFocus="true"]:focus { border: 1px solid $text; }
QPushButton#setupFinish[keyFocus="true"]:focus { border: 1px solid $accentText; }
QLabel#setupFooterText { color: $muted; }
QLabel#setupFooterText[kind="bad"] { color: $danger; }
QLabel#setupFooterText[kind="ok"] { color: $text; }
QDialog#libraryDialog { background: $win; }
QPlainTextEdit#libraryUntracked { background: $panel; color: $text; border: 1px solid $hair; border-radius: 4px;
                                  selection-background-color: $accent; selection-color: $onAccent; }
QDialog#libraryDialog QPushButton[role="primary"]:disabled { background: transparent; color: $muted; border: 1px solid $line; }

QScrollBar:vertical { background: $win; width: 12px; margin: 0; }
QScrollBar::handle:vertical { background: $line; border-radius: 4px; min-height: 28px; margin: 2px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
""")


def load_fonts() -> list[str]:
    """Register the four Plex files, found through ``resources.path``, and return the families Qt now knows from
    them. Done once per process. A file that will not load is left out (the style falls back to Segoe UI or
    Consolas); the tests check that the bundled files do load."""
    global _loaded
    if _loaded is None:
        families: list[str] = []
        for name in FONT_FILES:
            font_id = QFontDatabase.addApplicationFont(str(resources.path(name)))
            if font_id < 0:
                continue
            families += [f for f in QFontDatabase.applicationFontFamilies(font_id) if f not in families]
        _loaded = families
    return list(_loaded)


def tokens() -> dict[str, str]:
    """The colours of the theme ``apply`` last used (dark before any call)."""
    return TOKENS[_mode]


def sans(pixels: float, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    font = QFont()
    font.setFamilies(SANS)
    font.setPixelSize(round(pixels))
    font.setWeight(weight)
    return font


def mono(pixels: float, weight: QFont.Weight = QFont.Weight.Normal, spacing_em: float = 0.0) -> QFont:
    """Plex Mono; ``spacing_em`` is the design's letter-spacing in em (0.08 for the section labels)."""
    font = QFont()
    font.setFamilies(MONO)
    font.setPixelSize(round(pixels))
    font.setWeight(weight)
    if spacing_em:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, pixels * spacing_em)
    return font


def apply(app: QApplication, mode: str = "dark") -> str:
    """Set the fonts, palette and style sheet. ``mode`` is "dark", "light" or "system" (Qt's colour scheme; an
    unknown scheme or an unknown mode reads dark). Returns the mode used.

    Windows draws each window's title bar in Qt's colour scheme, so a chosen theme is set as that scheme too (a dark window
    never has a light bar); "system" hands it back to Windows first and then reads it (Ariel's walk, 2026-12-02)."""
    global _mode
    hints = app.styleHints()
    if mode == "system":
        hints.unsetColorScheme()
        mode = "light" if hints.colorScheme() == Qt.ColorScheme.Light else "dark"
    else:
        mode = mode if mode in TOKENS else "dark"
        hints.setColorScheme(Qt.ColorScheme.Light if mode == "light" else Qt.ColorScheme.Dark)
    focusring.install(app)  # the button focus rules ask for keyboard focus (focusring.py)
    load_fonts()
    t = TOKENS[mode]
    _mode = mode
    app.setStyle("Fusion")  # the same drawing everywhere; the style sheet then sets the look
    app.setFont(sans(13))
    app.setPalette(_palette(t))
    app.setStyleSheet(_STYLE.substitute(t))
    return mode


def _palette(t: dict[str, str]) -> QPalette:
    palette = QPalette()
    roles = {
        QPalette.ColorRole.Window: t["win"], QPalette.ColorRole.WindowText: t["text"],
        QPalette.ColorRole.Base: t["field"], QPalette.ColorRole.AlternateBase: t["panel"],
        QPalette.ColorRole.Text: t["text"], QPalette.ColorRole.Button: t["bar"],
        QPalette.ColorRole.ButtonText: t["text"], QPalette.ColorRole.BrightText: t["text"],
        QPalette.ColorRole.Highlight: t["accent"], QPalette.ColorRole.HighlightedText: t["onAccent"],
        QPalette.ColorRole.PlaceholderText: t["muted"], QPalette.ColorRole.ToolTipBase: t["panel"],
        QPalette.ColorRole.ToolTipText: t["text"], QPalette.ColorRole.Link: t["accentText"],
        QPalette.ColorRole.Light: t["hair"], QPalette.ColorRole.Mid: t["line"], QPalette.ColorRole.Dark: t["frame"],
    }
    for role, colour in roles.items():
        palette.setColor(role, QColor(colour))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(t["muted"]))
    return palette
