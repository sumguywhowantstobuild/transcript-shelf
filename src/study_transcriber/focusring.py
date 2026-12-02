"""The focus ring for the keyboard only: a button shows its focus border when focus came from the keyboard, never after a
click (Ariel's re-check, 2026-12-02: the amber outline on a clicked setup row, and on the row focused when the window
opens, read as a stray highlight).

It works like a browser's ``:focus-visible`` (W3C technique C45, which meets WCAG 2.4.7): Tab, Backtab and a shortcut show
the ring; a click never does; focus moved by the program (a window opening, a finished step handing focus on) shows it
only when the last thing the person did was press a key, a modifier alone not counting; a key pressed on a button that was
focused by a click shows its ring at once. Qt has no such state of its own, so one application event filter keeps the
``keyFocus`` property on the focused button, and the style sheet's button focus rules ask for ``[keyFocus="true"]``.
Text fields are left alone: their focus border marks where typing goes, so it shows on a click too.
"""

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QApplication, QPushButton

PROPERTY = "keyFocus"

_MODIFIERS = {Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_Meta, Qt.Key.Key_AltGr,
              Qt.Key.Key_CapsLock, Qt.Key.Key_NumLock, Qt.Key.Key_ScrollLock}
_POINTER = (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick, QEvent.Type.TouchBegin,
            QEvent.Type.TabletPress)


class _Watcher(QObject):
    def __init__(self) -> None:
        super().__init__()
        self._keyboard = False  # a window opens as if the pointer was last: no ring until a key is pressed

    def reset(self) -> None:
        """Back to "the pointer was last" (a test starting as a newly opened window), and the focused button, which gets no
        new focus event, loses a ring it had."""
        self._keyboard = False
        focused = QApplication.focusWidget()
        if isinstance(focused, QPushButton):
            _mark(focused, False)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 (Qt's name)
        kind = event.type()
        if kind in _POINTER:
            self._keyboard = False
        elif kind == QEvent.Type.KeyPress and event.key() not in _MODIFIERS:
            self._keyboard = True
            focused = QApplication.focusWidget()
            if isinstance(focused, QPushButton):
                _mark(focused, True)
        elif kind == QEvent.Type.FocusIn and isinstance(watched, QPushButton):
            # Tab and Backtab count only after a key press: Qt also gives those reasons when it hands focus on by itself (a
            # focused button that hides, as a folding step's does), which after a click is no keyboard (review F1). A real
            # Tab press has set ``_keyboard`` before focus moves; a shortcut sends no key press here, so it always counts.
            reason = event.reason()
            by_keyboard = reason == Qt.FocusReason.ShortcutFocusReason or (
                reason != Qt.FocusReason.MouseFocusReason and self._keyboard)
            _mark(watched, by_keyboard)
        elif kind == QEvent.Type.FocusOut and isinstance(watched, QPushButton):
            _mark(watched, False)
        return False  # only watches: every event goes on as before


def _mark(button: QPushButton, on: bool) -> None:
    if bool(button.property(PROPERTY)) is on:  # never set counts as off: a first focus-out restyles nothing
        return
    button.setProperty(PROPERTY, on)
    style = button.style()  # a dynamic property is read by the style sheet only when the widget is polished again
    style.unpolish(button)
    style.polish(button)
    button.update()


_watcher: _Watcher | None = None


def install(app: QApplication) -> None:
    """Watch the whole application, once (``theme.apply`` calls this every time it runs)."""
    global _watcher
    if _watcher is None:
        _watcher = _Watcher()
        app.installEventFilter(_watcher)


def watcher() -> _Watcher | None:
    return _watcher
