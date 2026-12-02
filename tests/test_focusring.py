"""The focus ring shows on a button only when focus came from the keyboard (Ariel's re-check, 2026-12-02: the amber outline on
a clicked setup row, and on the row focused when the window opens, read as a stray highlight). Like a browser's
``:focus-visible``: Tab, Backtab and shortcuts show it; a click never does; focus moved by the program shows it only when the
last thing the person did was a key press. Text fields keep their focus border on a click (it marks where typing goes)."""

import re

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit, QPushButton, QVBoxLayout, QWidget

from study_transcriber import focusring, theme

PROPERTY = focusring.PROPERTY


@pytest.fixture
def panel(qtbot, qapp):
    theme.apply(qapp, "dark")  # installs the watcher, as the app does
    widget = QWidget()
    layout = QVBoxLayout(widget)
    buttons = [QPushButton(f"Button {n}") for n in range(3)]
    for button in buttons:
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout.addWidget(button)
    field = QLineEdit()
    layout.addWidget(field)
    qtbot.addWidget(widget)
    widget.show()
    qtbot.waitExposed(widget)
    widget.activateWindow()
    qtbot.waitUntil(widget.isActiveWindow, timeout=3000)
    focusring.watcher().reset()  # each test starts as a window just opened: no key pressed yet
    return widget, buttons, field


def shows_ring(button) -> bool:
    return button.hasFocus() and button.property(PROPERTY) is True


def test_a_click_never_shows_the_ring(panel):
    _, buttons, _ = panel
    QTest.mouseClick(buttons[1], Qt.MouseButton.LeftButton)
    assert buttons[1].hasFocus() and not shows_ring(buttons[1])


def test_tab_and_backtab_show_it(panel):
    _, buttons, _ = panel
    QTest.mouseClick(buttons[0], Qt.MouseButton.LeftButton)
    QTest.keyClick(buttons[0], Qt.Key.Key_Tab)
    assert shows_ring(buttons[1])
    QTest.keyClick(buttons[1], Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    assert shows_ring(buttons[0])
    assert buttons[1].property(PROPERTY) is not True  # a button that lost focus loses the ring


def test_focus_set_by_the_program_follows_what_the_person_did_last(panel):
    _, buttons, _ = panel
    buttons[0].setFocus(Qt.FocusReason.OtherFocusReason)  # as when the window opens on its first row
    assert buttons[0].hasFocus() and not shows_ring(buttons[0])
    QTest.keyClick(buttons[0], Qt.Key.Key_F)  # a key press (not an arrow, which moves focus): the keyboard from now on
    assert shows_ring(buttons[0])  # the focused button shows it at once, as a browser does
    buttons[2].setFocus(Qt.FocusReason.OtherFocusReason)  # e.g. a row that finished hands focus on
    assert shows_ring(buttons[2])
    QTest.mouseClick(buttons[1], Qt.MouseButton.LeftButton)  # back on the mouse
    buttons[0].setFocus(Qt.FocusReason.OtherFocusReason)
    assert not shows_ring(buttons[0])


def test_a_modifier_alone_is_not_the_keyboard(panel):
    _, buttons, _ = panel
    buttons[0].setFocus(Qt.FocusReason.OtherFocusReason)
    for key in (Qt.Key.Key_Alt, Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Meta):  # as in Alt+Tab to another app
        QTest.keyClick(buttons[0], key)
    assert not shows_ring(buttons[0])


def test_the_window_coming_back_after_a_click_shows_no_ring(panel, qtbot):
    widget, buttons, _ = panel
    QTest.mouseClick(buttons[1], Qt.MouseButton.LeftButton)
    buttons[1].clearFocus()
    buttons[1].setFocus(Qt.FocusReason.ActiveWindowFocusReason)
    assert not shows_ring(buttons[1])


def test_focus_qt_hands_on_after_a_click_shows_no_ring(panel):
    """Qt moves focus off a button that hides (a step folding) with the Tab reason: after a click that is no Tab key."""
    _, buttons, _ = panel
    QTest.mouseClick(buttons[0], Qt.MouseButton.LeftButton)
    buttons[0].hide()
    assert buttons[1].hasFocus() and not shows_ring(buttons[1])
    buttons[0].show()
    QTest.keyClick(buttons[1], Qt.Key.Key_F)  # but after a key press the same hand-on shows it
    buttons[1].hide()
    focused = [b for b in buttons if b.hasFocus()]
    assert focused and shows_ring(focused[0])


def test_the_window_coming_back_after_a_key_shows_the_ring_again(panel):
    _, buttons, _ = panel
    QTest.keyClick(buttons[0], Qt.Key.Key_F)
    buttons[1].clearFocus()
    buttons[1].setFocus(Qt.FocusReason.ActiveWindowFocusReason)
    assert shows_ring(buttons[1])


def test_the_gear_brightens_for_keyboard_focus_only(qtbot, qapp):
    from study_transcriber.window import _GearButton

    theme.apply(qapp, "dark")
    gear = _GearButton()
    qtbot.addWidget(gear)
    gear.show()
    qtbot.waitExposed(gear)
    gear.activateWindow()
    qtbot.waitUntil(gear.isActiveWindow, timeout=3000)
    focusring.watcher().reset()
    muted, bright = (theme.TOKENS["dark"][key] for key in ("muted", "text"))

    def glyph_has(colour) -> bool:
        image = gear.grab().toImage()
        centre = image.width() // 2
        return any(image.pixelColor(x, y).name() == colour.lower()
                   for x in range(centre - 8, centre + 9) for y in range(centre - 8, centre + 9))

    QTest.mouseClick(gear, Qt.MouseButton.LeftButton, pos=gear.rect().topLeft() + QPoint(1, 1))  # off the glyph
    gear.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
    assert gear.hasFocus() and glyph_has(muted) and not glyph_has(bright)
    QTest.keyClick(gear, Qt.Key.Key_F)
    assert glyph_has(bright)


def test_every_buttons_focus_rule_needs_the_keyboard_and_fields_keep_theirs(qapp):
    for mode in ("dark", "light"):
        theme.apply(qapp, mode)
        sheet = qapp.styleSheet()
        button_rules = re.findall(r"QPushButton[^{}]*:focus", sheet)
        assert len(button_rules) >= 10  # an empty match must not pass
        assert all(f'[{PROPERTY}="true"]:focus' in rule for rule in button_rules), button_rules
        field_rules = re.findall(r"(?:QLineEdit|QListWidget)[^{}]*:focus", sheet)
        assert field_rules and all(PROPERTY not in rule for rule in field_rules)
    theme.apply(qapp, "dark")


def test_the_watcher_is_installed_once(qapp):
    theme.apply(qapp, "dark")
    first = focusring.watcher()
    theme.apply(qapp, "light")
    theme.apply(qapp, "dark")
    assert focusring.watcher() is first
