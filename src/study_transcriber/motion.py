"""Motion for the first-time setup screen (Task 16c): whether Windows' animation effects are on, and the animations the screen
uses (a part fading in and rising, a step revealing and folding, a tick popping, a track sliding, a ring turning).

All of it runs on the Qt main thread with Qt's own animation classes, eased out, and nothing waits on it: an animation stops at
its end (every effect removed, every size released) the moment its widget is clicked, given focus by the person, or hidden, or
its window is minimised. Parts rise by their wrapper's margins (the top from 8 px to 0, the bottom from 0 to 8, so the wrapper's
height never changes), never by moving the widget: the layout puts every widget back where it belongs on each relayout, and
relayouts happen all through the first open. A reveal's target height is the content's ``heightForWidth`` at the width it will
have, and at its end the maximum height goes back to ``QWIDGETSIZE_MAX`` so content that grows later is never clipped.
"""

import ctypes
import time
from collections.abc import Callable
from ctypes import wintypes

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QSequentialAnimationGroup, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtWidgets import QApplication, QGraphicsOpacityEffect, QVBoxLayout, QWidget

SPI_GETCLIENTAREAANIMATION = 0x1042
QWIDGETSIZE_MAX = 16777215
RISE_PX = 8
_PERSON = (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.MouseFocusReason,
           Qt.FocusReason.ShortcutFocusReason)  # a focus the person caused; the window's own first focus is not one


def _read_animation_flag(user32=None) -> bool | None:
    """What Windows says about "Animation effects": True when they are on, False when they are off, None when the call fails
    (no ``user32``, or it answers that it could not tell)."""
    try:
        if user32 is None:
            user32 = ctypes.windll.user32
        flag = wintypes.BOOL(1)
        ok = user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, ctypes.pointer(flag), 0)
    except (AttributeError, OSError, ctypes.ArgumentError):
        return None
    return bool(flag.value) if ok else None


def reduced() -> bool:
    """True when Windows' animation effects are off: nothing moves then. If the call fails, motion stays on."""
    return _read_animation_flag() is False


def target_height(body: QWidget, width: int) -> int:
    """The height ``body``'s content wants at ``width`` (labels wrap, so it is not a constant)."""
    layout = body.layout()
    if layout is None:
        return body.sizeHint().height()
    if layout.hasHeightForWidth():
        return layout.totalHeightForWidth(width)
    return layout.sizeHint().height()


class Rise(QWidget):
    """One part of the screen in a wrapper whose margins carry the rise: at rest 0 above and ``RISE_PX`` below, at the start
    of a rise ``RISE_PX`` above and 0 below. The two always add up to the same, so the wrapper is as tall as it ever is."""

    def __init__(self, part: QWidget, name: str = "") -> None:
        super().__init__()
        if name:
            self.setObjectName(name)
        self.part = part
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, RISE_PX)
        self._layout.setSpacing(0)
        self._layout.addWidget(part)

    def set_progress(self, progress: float) -> None:
        """0: the part sits ``RISE_PX`` low; 1: it is at rest."""
        top = round(RISE_PX * (1 - max(0.0, min(1.0, progress))))
        self._layout.setContentsMargins(0, top, 0, RISE_PX - top)

    def margins(self) -> tuple[int, int]:
        """The top and the bottom margin now."""
        margins = self._layout.contentsMargins()
        return margins.top(), margins.bottom()


class _Run:
    """One animation in flight: what it is about, how it ends, and a way to jump to that end."""

    def __init__(self, animator: "Animator", widget: QWidget, animation, end: Callable[[], None]) -> None:
        self.animator, self.widget, self.animation, self._end = animator, widget, animation, end
        self.done = False

    def finish(self) -> None:
        if self.done:
            return
        self.done = True
        self.animation.stop()
        self._end()
        self.animation.deleteLater()
        self.animator._forget(self)


class Animator(QObject):
    """The screen's animations. ``enabled`` is False when Windows' animation effects are off (the screen reads it each time it is
    shown): then every method returns False and the caller puts the end state in place at once. A run that is live stops at its
    end on a click or a focus the person caused anywhere inside its widget, on its widget being hidden, and on its window being
    minimised."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.enabled = True
        self._runs: list[_Run] = []

    def active(self) -> int:
        return len(self._runs)

    def allowed(self, widget: QWidget) -> bool:
        return self.enabled and widget.isVisible() and not widget.window().isMinimized()

    # ---- the animations ------------------------------------------------------------------------------------------------

    def fade_rise(self, rise: Rise, delay_ms: int, duration_ms: int = 450) -> bool:
        """The part fades from 0 to 1 and rises ``RISE_PX``, after ``delay_ms``. It is invisible from this call until it starts."""
        if not self.allowed(rise):
            return False
        self.finish(rise)
        effect = QGraphicsOpacityEffect(rise)
        effect.setOpacity(0.0)
        rise.setGraphicsEffect(effect)
        rise.set_progress(0.0)
        animation = QVariantAnimation(rise)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setDuration(duration_ms)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)

        def frame(value) -> None:
            effect.setOpacity(float(value))
            rise.set_progress(float(value))

        animation.valueChanged.connect(frame)
        group = QSequentialAnimationGroup(rise)
        group.addPause(delay_ms)
        group.addAnimation(animation)

        def end() -> None:
            rise.setGraphicsEffect(None)
            rise.set_progress(1.0)

        self._start(rise, group, end)
        return True

    def reveal(self, body: QWidget, width: int, duration: int = 320, on_frame: Callable[[], None] | None = None,
               on_end: Callable[[], None] | None = None) -> bool:
        """``body`` (already shown) fades in and grows from 0 to its height at ``width``. At the end its maximum height is released."""
        if not self.allowed(body):
            return False
        self.finish(body)
        target = target_height(body, width)
        effect = QGraphicsOpacityEffect(body)
        effect.setOpacity(0.0)
        body.setGraphicsEffect(effect)
        body.setMaximumHeight(0)
        animation = QVariantAnimation(body)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setDuration(duration)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)

        def frame(value) -> None:
            effect.setOpacity(float(value))
            body.setMaximumHeight(max(0, round(target * float(value))))
            if on_frame is not None:
                on_frame()

        animation.valueChanged.connect(frame)

        def end() -> None:
            body.setGraphicsEffect(None)
            body.setMaximumHeight(QWIDGETSIZE_MAX)
            if on_end is not None:
                on_end()

        self._start(body, animation, end)
        return True

    def fold(self, body: QWidget, duration: int = 200, on_end: Callable[[], None] | None = None) -> bool:
        """``body`` shrinks to nothing and is hidden. Its maximum height is released after, for the next time it is shown."""
        if not self.allowed(body):
            return False
        self.finish(body)
        start = body.height()
        animation = QVariantAnimation(body)
        animation.setStartValue(1.0)
        animation.setEndValue(0.0)
        animation.setDuration(duration)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.valueChanged.connect(lambda value: body.setMaximumHeight(max(0, round(start * float(value)))))

        def end() -> None:
            body.hide()
            body.setMaximumHeight(QWIDGETSIZE_MAX)
            if on_end is not None:
                on_end()

        self._start(body, animation, end)
        return True

    def pop(self, ring, duration: int = 300) -> bool:
        """A tick that has just filled pops from 40% to full size (``OutBack``)."""
        if not self.allowed(ring):
            return False
        self.finish(ring)
        animation = QVariantAnimation(ring)
        animation.setStartValue(0.4)
        animation.setEndValue(1.0)
        animation.setDuration(duration)
        animation.setEasingCurve(QEasingCurve.Type.OutBack)
        ring.set_scale(0.4)
        animation.valueChanged.connect(lambda value: ring.set_scale(float(value)))
        self._start(ring, animation, lambda: ring.set_scale(1.0))
        return True

    def slide(self, track, target: float, duration: int = 200) -> bool:
        """The count's track slides from where it is to ``target`` (a fraction from 0 to 1)."""
        if not self.allowed(track):
            return False
        self.finish(track)
        animation = QVariantAnimation(track)
        animation.setStartValue(float(track.shown()))
        animation.setEndValue(float(target))
        animation.setDuration(duration)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.valueChanged.connect(lambda value: track.set_shown(float(value)))
        self._start(track, animation, lambda: track.set_shown(float(target)))
        return True

    # ---- stopping --------------------------------------------------------------------------------------------------------

    def finish(self, widget: QWidget) -> None:
        """Every run about ``widget``, or about a part inside it, jumps to its end."""
        for run in [run for run in self._runs if run.widget is widget or widget.isAncestorOf(run.widget)]:
            run.finish()

    def finish_all(self) -> None:
        for run in list(self._runs):
            run.finish()

    # ---- inside ----------------------------------------------------------------------------------------------------------

    def _start(self, widget: QWidget, animation, end: Callable[[], None]) -> None:
        run = _Run(self, widget, animation, end)
        animation.finished.connect(run.finish)
        if not self._runs:
            QApplication.instance().installEventFilter(self)  # one filter for the app while anything runs: a click or a focus anywhere
        self._runs.append(run)
        animation.start()

    def _forget(self, run: _Run) -> None:
        if run in self._runs:
            self._runs.remove(run)
        if not self._runs:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt's name)
        if not self._runs or not isinstance(obj, QWidget):
            return False
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress or (kind == QEvent.Type.FocusIn and event.reason() in _PERSON):
            for run in [run for run in self._runs if run.widget is obj or run.widget.isAncestorOf(obj)]:
                run.finish()
        elif kind == QEvent.Type.Hide:
            for run in [run for run in self._runs if run.widget is obj]:
                run.finish()
        elif kind == QEvent.Type.WindowStateChange and obj.isWindow() and obj.isMinimized():
            for run in [run for run in self._runs if run.widget.window() is obj]:
                run.finish()
        return False


class Spinner(QObject):
    """One timer for every ring that turns: a full turn every 0.8 s. It runs only while ``set_active(True)`` was the last word,
    so a hidden or minimised window, or a screen with motion off, spends nothing."""

    turned = Signal(float)

    def __init__(self, parent: QObject | None = None, interval_ms: int = 33, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self._clock = clock
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(lambda: self.turned.emit(self.angle()))

    def angle(self) -> float:
        """Degrees: 0 to 360, once round every 0.8 s."""
        return (self._clock() % 0.8) / 0.8 * 360.0

    def active(self) -> bool:
        return self._timer.isActive()

    def set_active(self, on: bool) -> None:
        if on and not self._timer.isActive():
            self._timer.start()
        elif not on and self._timer.isActive():
            self._timer.stop()
