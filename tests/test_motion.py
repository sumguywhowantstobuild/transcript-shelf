"""The setup screen's motion (Task 16c): whether Windows' animation effects are on, and the animator that fades parts in,
rises them, reveals and folds a step, pops a tick and slides a track. Offscreen Qt, plain widgets: the screen's own use of
it is in test_setup_screen.py. The suite runs with motion off (``conftest.no_motion``); each test here that wants it on
builds an ``Animator`` with ``enabled = True``."""

import sys

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFocusEvent
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QVBoxLayout, QWidget

from study_transcriber import motion

REAL_REDUCED = motion.reduced  # the real one: conftest swaps ``motion.reduced`` for a stand-in in every test
REAL_READ = motion._read_animation_flag


class FakeUser32:
    """``user32`` with one call, ``SystemParametersInfoW``: it writes what it was told to into the buffer it is given."""

    def __init__(self, effects_on: bool | None, ok: bool = True, error: Exception | None = None) -> None:
        self.effects_on, self.ok, self.error = effects_on, ok, error
        self.calls: list[tuple[int, int, int]] = []

    def SystemParametersInfoW(self, action, param, buffer, flags):  # noqa: N802 (Windows' name)
        self.calls.append((action, param, flags))
        if self.error is not None:
            raise self.error
        if self.ok and self.effects_on is not None:
            buffer.contents.value = 1 if self.effects_on else 0
        return 1 if self.ok else 0


def test_motion_is_off_when_windows_animation_effects_are_off(monkeypatch):
    off, on = FakeUser32(effects_on=False), FakeUser32(effects_on=True)
    assert REAL_READ(off) is False and REAL_READ(on) is True
    assert off.calls == [(0x1042, 0, 0)]  # SPI_GETCLIENTAREAANIMATION, nothing else asked
    monkeypatch.setattr(motion, "_read_animation_flag", lambda *a: False)
    assert REAL_REDUCED() is True  # the effects are off: motion is reduced
    monkeypatch.setattr(motion, "_read_animation_flag", lambda *a: True)
    assert REAL_REDUCED() is False


def test_motion_stays_on_when_the_call_fails(monkeypatch):
    for broken in (FakeUser32(effects_on=None, ok=False), FakeUser32(True, error=OSError("no user32")),
                   FakeUser32(True, error=AttributeError("not windows"))):
        assert REAL_READ(broken) is None, broken.error
    monkeypatch.setattr(motion, "_read_animation_flag", lambda *a: None)
    assert REAL_REDUCED() is False  # an answer that cannot be read never turns motion off
    if sys.platform == "win32":
        assert REAL_READ() in (True, False)  # the real call, on this machine: it answers


# ---- the animator ------------------------------------------------------------------------------------------------------

@pytest.fixture
def stage(qtbot):
    """A window with three parts of different heights in a column, each in a ``Rise``, and an enabled animator."""
    window = QWidget()
    column = QVBoxLayout(window)
    column.setContentsMargins(0, 0, 0, 0)
    column.setSpacing(0)
    rises = []
    for height in (30, 52, 41):
        part = QWidget()
        part.setFixedHeight(height)
        inner = QVBoxLayout(part)
        inner.setContentsMargins(0, 0, 0, 0)
        field = QLineEdit()
        field.setObjectName("field")
        inner.addWidget(field)
        rise = motion.Rise(part)
        rises.append(rise)
        column.addWidget(rise)
    column.addStretch(1)
    window.resize(400, 400)
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    animator = motion.Animator(window)
    animator.enabled = True
    window.rises, window.animator = rises, animator
    return window


def heights(window):
    return [rise.height() for rise in window.rises]


def test_the_rise_keeps_each_parts_height(qtbot, stage):
    before = heights(stage)
    assert len(set(before)) == 3
    for index, rise in enumerate(stage.rises):
        assert stage.animator.fade_rise(rise, delay_ms=20 * index, duration_ms=300)
    seen = set()
    for _ in range(12):
        qtbot.wait(30)
        seen.add(tuple(heights(stage)))
        margins = {(r.margins()[0] + r.margins()[1]) for r in stage.rises}
        assert margins == {motion.RISE_PX}  # the top and the bottom margin always add up to the same 8 px
    qtbot.waitUntil(lambda: stage.animator.active() == 0, timeout=3000)
    assert seen == {tuple(before)} and heights(stage) == before  # nothing below moved, before, during or after
    assert all(rise.margins() == (0, motion.RISE_PX) for rise in stage.rises)  # the top margin went 8 to 0, the bottom 0 to 8
    started = []
    rise = stage.rises[0]
    stage.animator.fade_rise(rise, delay_ms=0, duration_ms=400)
    qtbot.wait(40)
    started.append(rise.margins())
    assert started[0][0] > 0 and started[0][1] < motion.RISE_PX  # it did start from the top (a check that can fail)
    stage.animator.finish_all()


def test_a_clicked_or_focused_animation_jumps_to_its_end(qtbot, stage):
    rise = stage.rises[1]
    assert stage.animator.fade_rise(rise, delay_ms=0, duration_ms=5000)
    assert stage.animator.active() == 1 and rise.graphicsEffect() is not None
    qtbot.mouseClick(rise.findChild(QLineEdit, "field"), Qt.MouseButton.LeftButton)  # a click on something inside the part
    assert stage.animator.active() == 0 and rise.graphicsEffect() is None and rise.margins() == (0, motion.RISE_PX)
    # a focus the person caused (a Tab, a click) does the same; the window giving its first focus does not
    other = stage.rises[2]
    assert stage.animator.fade_rise(other, delay_ms=0, duration_ms=5000)
    field = other.findChild(QLineEdit, "field")
    QApplication.sendEvent(field, QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.ActiveWindowFocusReason))
    assert stage.animator.active() == 1  # not the person
    QApplication.sendEvent(field, QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.TabFocusReason))
    assert stage.animator.active() == 0 and other.graphicsEffect() is None
    # one part's click leaves another part's animation running
    first, second = stage.rises[0], stage.rises[1]
    stage.animator.fade_rise(first, 0, 5000)
    stage.animator.fade_rise(second, 0, 5000)
    qtbot.mouseClick(first.findChild(QLineEdit, "field"), Qt.MouseButton.LeftButton)
    assert stage.animator.active() == 1 and second.graphicsEffect() is not None
    stage.animator.finish_all()
    assert stage.animator.active() == 0


def test_no_animation_runs_while_the_window_is_hidden_or_minimised(qtbot, stage):
    rise = stage.rises[0]
    assert stage.animator.fade_rise(rise, 0, 5000)
    stage.rises[0].hide()  # the part itself goes: it stops at its end
    assert stage.animator.active() == 0 and rise.graphicsEffect() is None
    rise.show()
    other = stage.rises[1]
    assert stage.animator.fade_rise(other, 0, 5000)
    stage.setWindowState(Qt.WindowState.WindowMinimized)  # the window is minimised
    qtbot.waitUntil(lambda: stage.animator.active() == 0, timeout=3000)
    assert other.graphicsEffect() is None
    assert stage.animator.fade_rise(stage.rises[2], 0, 5000) is False  # and nothing starts in it either
    stage.setWindowState(Qt.WindowState.WindowNoState)
    qtbot.waitUntil(lambda: not stage.isMinimized(), timeout=3000)
    stage.hide()
    assert stage.animator.fade_rise(stage.rises[2], 0, 5000) is False  # nor in a hidden one
    assert stage.animator.active() == 0


def test_an_effect_is_removed_when_its_animation_ends(qtbot, stage):
    rise = stage.rises[0]
    assert stage.animator.fade_rise(rise, delay_ms=0, duration_ms=120)
    assert rise.graphicsEffect() is not None
    qtbot.waitUntil(lambda: stage.animator.active() == 0, timeout=3000)
    assert rise.graphicsEffect() is None  # removed, not only the animation deleted
    body = QWidget(stage)
    column = QVBoxLayout(body)
    column.addWidget(QLineEdit())
    body.setGeometry(0, 200, 300, 60)
    body.show()
    assert stage.animator.reveal(body, 300, duration=120)
    assert body.graphicsEffect() is not None  # one effect at a time on a part
    qtbot.waitUntil(lambda: stage.animator.active() == 0, timeout=3000)
    assert body.graphicsEffect() is None and body.findChild(QLineEdit).graphicsEffect() is None
    assert stage.animator.fold(body, duration=100)
    qtbot.waitUntil(lambda: stage.animator.active() == 0, timeout=3000)
    assert not body.isVisible() and body.graphicsEffect() is None and body.maximumHeight() == motion.QWIDGETSIZE_MAX


def wrapped_body(parent, words: str):
    body = QWidget(parent)
    column = QVBoxLayout(body)
    column.setContentsMargins(0, 0, 0, 0)
    label = QLabel(words)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    column.addWidget(label)
    body.label, body.column = label, column
    return body


def test_a_revealed_step_can_grow_after_its_reveal(qtbot, stage):
    body = wrapped_body(stage, "Words that wrap onto several lines when the body is narrow. " * 3)
    body.setGeometry(0, 150, 200, 20)
    body.show()
    narrow, wide = motion.target_height(body, 120), motion.target_height(body, 800)
    assert narrow > wide > 0  # the target comes from heightForWidth: labels wrap
    assert stage.animator.reveal(body, 120, duration=150)
    assert body.maximumHeight() < 16777215
    qtbot.waitUntil(lambda: stage.animator.active() == 0, timeout=3000)
    assert body.maximumHeight() == motion.QWIDGETSIZE_MAX == 16777215  # released, so what grows later is not clipped
    body.resize(200, body.height())
    before = body.layout().sizeHint().height()
    body.column.addWidget(QLabel("A row that appears later (the engine box, the program rows)."))
    qtbot.wait(30)  # a widget added to a shown parent is shown on the next turn of the event loop
    assert body.layout().sizeHint().height() > before and body.maximumHeight() == 16777215


def test_nothing_animates_when_motion_is_off_and_the_caller_is_told(qtbot, stage):
    stage.animator.enabled = False
    assert stage.animator.fade_rise(stage.rises[0], 0, 300) is False
    assert stage.rises[0].graphicsEffect() is None and stage.animator.active() == 0
    body = wrapped_body(stage, "x")
    body.show()
    assert stage.animator.reveal(body, 100) is False and stage.animator.fold(body) is False
