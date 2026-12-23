"""The main window: the add box with what happened since it was last opened, the reply line, the notices with their
fixes, Now (what is running) and the three lists (Waiting, Needs you and Filed today) with their buttons; below
``NARROW_BELOW`` pixels wide, the counts drop to their own line, Now shortens and the lists become tabs.

Only the Qt main thread touches a widget. The worker reaches the window through the ``ProgressBox`` and the line
alone; a ``QTimer`` reads them every ``poll_ms`` and draws what it finds, and the window never waits on the worker.
Every piece of outside text (titles, links, sites, tags, reasons, replies, notice words) is set through
``ui.plain`` and its tooltip through ``ui.tip``, so markup in a title is shown as the characters it is.
"""

import dataclasses
import re
import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

from PySide6.QtCore import (
    QDir, QEvent, QModelIndex, QPoint, QPointF, QRect, QRectF, QSize, QStringListModel, Qt, QTimer, Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QTextLayout, QTextOption
from PySide6.QtWidgets import (
    QApplication, QCompleter, QFileDialog, QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit, QMainWindow, QPushButton,
    QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from transcript_shelf import notices as notice_words
from transcript_shelf import background, focusring, proc, progress, theme, ui
from transcript_shelf import commit as library_commit
from transcript_shelf.commit import BackupState, is_note_path
from transcript_shelf.deleted import read_deleted
from transcript_shelf.inbox import InboxChecks, Outcome
from transcript_shelf.line import ENGINE_FAILURE, FiledNote, Line, folder_key
from transcript_shelf.linkline import Entry, parse_line
from transcript_shelf.notices import LastOpen, Notice, Recheck
from transcript_shelf.repo import app_program_path, note_path
from transcript_shelf.progress import ProgressBox, Reply
from transcript_shelf.settings import Settings
from transcript_shelf.switcher import DeviceSwitcher, SwitchRun
from transcript_shelf.tray import (
    CloseQuestion, InTray, Notifier, PhoneRefused, StillWorking, TrayIcon, Watcher, is_busy, status_line, tray_state,
)

NARROW_BELOW = 880  # narrower than this, the window takes the narrow layout (the design draws it at 400 to 480)
_WIDGET_MAX = 16777215  # Qt's own largest widget size
_BAR_BLOCKS = 48
_BAR_BLOCKS_NARROW = 24
_BAR_GAP = 3
_NO_REPLY_CLEAR = progress.EMPTY_BOX  # the one reply that leaves the typed text in the box
_TOLD_TRAY = "told_tray"  # the line's meta: "1" once the person was told the app keeps running in the tray when closed
_PLACEHOLDER = "Paste a link, then tags · or drop a video file"
_PLACEHOLDER_NARROW = "Paste a link or drop a file"
_DROPPED = "A file was dropped on the window. Press Add, or type tags after it."
DROP_FILE_TITLE = "Choose the video or audio file"
DROP_FILE_FILTER = ("Video and audio files (*.mp4 *.mkv *.webm *.mov *.avi *.m4v *.mp3 *.m4a *.wav *.aac *.ogg "
                    "*.opus *.flac);;All files (*)")
_MAX_TAG_ROWS = 8
_TAG_POPUP_WIDTH = 220
# What is being typed after the link: the link, whitespace, then the tags. The part being typed is what follows the
# last space or comma.
_AFTER_LINK = re.compile(r"\s*\S+\s+(.*)", re.DOTALL)
_TAG_PART = re.compile(r"[^,\s]*\Z")
_LIST_KEYS = ("needs", "waiting", "filed")  # the narrow tabs, in their order (Needs you first, as drawn)
OTHER_FOLDER_TIP = "Filed in another transcripts folder"  # the tool's own words
NOT_IN_FOLDER = "That note is not inside the transcripts folder, so it was not opened."
_NO_BACKUP = BackupState("unknown")  # what a folder shows of the backup: nothing
_ITEM_NOTICES = ("phone:nolink", "phone:outsider")  # the phone inbox's combined notices for items of the inbox itself
# The buttons of the hand-change notices that commit or restore: what the reply line says while it runs, and the words a
# failure opens with (design Rules: these run as background jobs, the git lock can be held by a push for a minute or more).
_HAND_KINDS = {"hand_edited": "edit", "hand_added": "new", "hand_renamed": "rename"}  # a notice's key says what Save saves
_HAND_JOBS = {
    "hand_finish": ("Finishing…", "Not finished"),
    "hand_bring_back": ("Bringing it back…", "Not brought back"),
    "hand_save": ("Saving…", "Not saved"),
    "restore_deleted_list": ("Bringing it back…", "Not brought back"),
}


def _draw_tick(painter: QPainter, rect: QRectF, colour: str, stroke: float) -> None:
    """The design's check mark (a 24-unit drawing: 4.5,12.5 to 9,17 to 19.5,7), scaled into ``rect``."""
    scale = min(rect.width(), rect.height()) / 24
    origin = rect.topLeft()
    points = [QPointF(origin.x() + x * scale, origin.y() + y * scale) for x, y in ((4.5, 12.5), (9, 17), (19.5, 7))]
    pen = QPen(QColor(colour), stroke * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
               Qt.PenJoinStyle.RoundJoin)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(pen)
    painter.drawPolyline(points)
    painter.restore()


class _ElidedLabel(QLabel):
    """A one-line label that shows "..." where the text does not fit and never asks for more width than it has,
    so a long title or link cannot widen the window. ``text()`` is always the whole text."""

    def __init__(self, name: str, font: QFont) -> None:
        super().__init__()
        self.setObjectName(name)
        self.setFont(font)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        area = self.contentsRect()
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        shown = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, area.width())
        painter.drawText(area, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), shown)


class _WrappedLabel(QLabel):
    """A label that runs onto a second line (then a third and a fourth) where its text does not fit on one: broken between
    words, and inside a word only when the word alone is wider than the line (a long link). Text that needs more than
    ``max_lines`` ends in "…" on the last one. Like ``_ElidedLabel`` it never asks for more width than it has, so a long
    reply cannot widen the window, and ``text()`` is always the whole text."""

    def __init__(self, name: str, font: QFont, max_lines: int = 4) -> None:
        super().__init__()
        self.setObjectName(name)
        self.setFont(font)
        self._max_lines = max_lines
        self._laid: tuple[str, int, list[str]] | None = None  # the text and width last laid out, and their lines
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def _lines(self, width: int) -> list[str]:
        text, width = self.text(), max(1, width)
        if self._laid is not None and self._laid[0] == text and self._laid[1] == width:
            return self._laid[2]
        layout = QTextLayout(text, self.font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        spans: list[tuple[int, int]] = []
        while len(spans) <= self._max_lines:  # one line more than is shown says whether the last one must end in "…"
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            spans.append((line.textStart(), line.textLength()))
        layout.endLayout()
        units = text.encode("utf-16-le")  # Qt counts in UTF-16 units; an emoji is two of them and one Python character

        def piece(start: int, length: int | None = None) -> str:
            end = len(units) if length is None else 2 * (start + length)
            return units[2 * start:end].decode("utf-16-le", "replace")

        lines = [piece(start, length).rstrip() for start, length in spans[:self._max_lines]]
        if len(spans) > self._max_lines:
            rest = piece(spans[self._max_lines - 1][0])
            lines[-1] = self.fontMetrics().elidedText(rest, Qt.TextElideMode.ElideRight, width)
        lines = lines or [""]
        self._laid = (text, width, lines)
        return lines

    def shown_lines(self) -> list[str]:
        """The lines as drawn at the label's width now."""
        return list(self._lines(self.contentsRect().width()))

    def _height(self, count: int) -> int:
        metrics = self.fontMetrics()
        margins = self.contentsMargins()
        return metrics.height() + (count - 1) * metrics.lineSpacing() + margins.top() + margins.bottom()

    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt's name)
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt's name)
        margins = self.contentsMargins()
        return self._height(len(self._lines(width - margins.left() - margins.right())))

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt's name)
        margins = self.contentsMargins()
        natural = self.fontMetrics().horizontalAdvance(self.text()) + 2 + margins.left() + margins.right()
        return QSize(min(natural, _WIDGET_MAX), self._height(1))  # one line where there is room for it

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt's name)
        return QSize(0, self._height(1))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        area = self.contentsRect()
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        metrics = self.fontMetrics()
        lines = self._lines(area.width())
        height = metrics.height() + (len(lines) - 1) * metrics.lineSpacing()
        top = area.y() + max(0, (area.height() - height) // 2)
        for index, line in enumerate(lines):
            place = QRect(area.x(), top + index * metrics.lineSpacing(), area.width(), metrics.height())
            painter.drawText(place, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), line)


class _Chip(QLabel):
    """A step chip. A done chip draws the design's green tick in the space its style reserves on the left."""

    def __init__(self, name: str, text: str) -> None:
        super().__init__()
        self.setObjectName(name)
        self.setProperty("role", "chip")
        self.setProperty("state", "waiting")
        self.setFont(theme.mono(11.5, spacing_em=0.04))
        self.setFixedHeight(22)
        ui.plain(self, text)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.property("state") == "done":
            painter = QPainter(self)
            top = (self.height() - 10) / 2
            _draw_tick(painter, QRectF(8, top, 10, 10), theme.tokens()["ok"], 3)


class _Tick(QWidget):
    """The green tick in front of a filed row: a 12 px mark in a 16 px slot."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(16, 16)

    def paintEvent(self, event) -> None:
        _draw_tick(QPainter(self), QRectF(2, 2, 12, 12), theme.tokens()["ok"], 2.6)


class _Mark(QWidget):
    """The backup chip's mark, drawn: the green tick (up to date), the clock (waits for the line) or a dot (the
    backup waits, goes out or is paused)."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(12, 12)
        self._kind = ""

    def set_kind(self, kind: str) -> None:
        if kind != self._kind:
            self._kind = kind
            self.update()

    def paintEvent(self, event) -> None:
        t = theme.tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._kind == "tick":
            _draw_tick(painter, QRectF(0, 0, 12, 12), t["ok"], 2.6)
        elif self._kind == "clock":  # the design's 24-unit clock: a circle of radius 9 and hands to 12,6 and 16,14
            scale = 12 / 24
            pen = QPen(QColor(t["muted"]), 2.6 * scale, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                       Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.drawEllipse(QPointF(6, 6), 9 * scale, 9 * scale)
            hands = QPainterPath(QPointF(12 * scale, 6 * scale))
            hands.lineTo(12 * scale, 12 * scale)
            hands.lineTo(16 * scale, 14 * scale)
            painter.drawPath(hands)
        elif self._kind == "dot":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t["warn"]))
            painter.drawEllipse(QRectF(2, 2, 8, 8))


class _GearButton(QPushButton):
    """The gear on the top row that opens Settings: an outlined square with the gear drawn in it (a gear glyph would
    depend on the font)."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("gearButton")
        self.setFixedSize(34, 34)
        self.setAccessibleName("Settings")
        ui.tip(self, "Settings")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        keyboard = self.hasFocus() and self.property(focusring.PROPERTY) is True  # the ring for the keyboard only
        colour = QColor(theme.tokens()["text" if self.underMouse() or keyboard else "muted"])
        centre = QPointF(self.width() / 2, self.height() / 2)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(colour, 1.8))
        painter.drawEllipse(centre, 4.0, 4.0)  # the hub
        painter.setPen(QPen(colour, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for step in range(8):  # eight teeth
            painter.save()
            painter.translate(centre)
            painter.rotate(step * 45)
            painter.drawLine(QPointF(0, -7.0), QPointF(0, -9.0))
            painter.restore()
        painter.setPen(QPen(colour, 1.8))
        painter.drawEllipse(centre, 7.0, 7.0)  # the ring the teeth stand on


class _ShrinkingRow(QWidget):
    """A row of chips that asks for no width of its own, so it never holds the window wider than its minimum
    (the narrow layout replaces it before it would be squeezed)."""

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())


class _FlowLayout(QLayout):
    """Puts its widgets on one line while they fit and starts a new line for the next one when not (the narrow
    counts line: the backup's sentence wraps under the counts on a window too narrow for both; a Needs you row's
    buttons)."""

    def __init__(self, parent: QWidget | None = None, hspacing: int = 8, vspacing: int = 2) -> None:
        super().__init__(parent)
        self._items = []
        self._h = hspacing
        self._v = vspacing

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), place=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, place=True)

    @staticmethod
    def _size(item, room: int) -> QSize:
        """An item's size on a line ``room`` wide: never wider than the line; a word-wrapping label takes its text's
        own width when that fits, else the line's width and the height of its wrapped lines."""
        widget = item.widget()
        hint = item.sizeHint()
        if isinstance(widget, QLabel) and widget.wordWrap():
            natural = widget.fontMetrics().horizontalAdvance(widget.text()) + 2
            width = max(1, min(natural, room))
            return QSize(width, max(widget.heightForWidth(width), widget.fontMetrics().height()))
        return QSize(min(hint.width(), room), hint.height())

    def sizeHint(self) -> QSize:
        margins = self.contentsMargins()
        shown = [self._size(item, 1 << 20) for item in self._items if not item.isEmpty()]
        width = sum(s.width() for s in shown) + self._h * max(0, len(shown) - 1)
        height = max((s.height() for s in shown), default=0)
        return QSize(width + margins.left() + margins.right(), height + margins.top() + margins.bottom())

    def minimumSize(self) -> QSize:
        margins = self.contentsMargins()
        size = QSize()
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _arrange(self, rect: QRect, place: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y, line = area.x(), area.y(), 0
        rows: list[list[tuple[object, QSize, int]]] = [[]]
        for item in self._items:
            if item.isEmpty():
                continue
            hint = self._size(item, max(1, area.width()))
            if x + hint.width() > area.right() + 1 and line > 0:
                x, y, line = area.x(), y + line + self._v, 0
                rows.append([])
            rows[-1].append((item, hint, x))
            x += hint.width() + self._h
            line = max(line, hint.height())
        if place:  # each line's widgets centred on the line, so a smaller font sits level with a larger one
            top = area.y()
            for row in rows:
                tallest = max((hint.height() for _, hint, _ in row), default=0)
                for item, hint, left in row:
                    item.setGeometry(QRect(QPoint(left, top + (tallest - hint.height()) // 2), hint))
                top += tallest + self._v
        return y + line - rect.y() + margins.bottom()


class BlockBar(QWidget):
    """The progress bar of blocks: done blocks, one brighter leading block, then the empty ones."""

    def __init__(self, count: int = _BAR_BLOCKS) -> None:
        super().__init__()
        self.setObjectName("nowBar")
        self._count = count
        self._fraction: float | None = None
        self.setFixedHeight(10)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_count(self, count: int) -> None:
        if count != self._count:
            self._count = count
            self.update()

    def set_fraction(self, fraction: float | None) -> None:
        if fraction != self._fraction:
            self._fraction = fraction
            self.update()

    def fraction(self) -> float | None:
        return self._fraction

    def block_kinds(self) -> list[str]:
        return progress.blocks(self._fraction or 0.0, self._count)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        t = theme.tokens()
        colours = {"fill": QColor(t["fill"]), "lead": QColor(t["lead"]), "track": QColor(t["track"])}
        width = (self.width() - _BAR_GAP * (self._count - 1)) / self._count
        for index, kind in enumerate(self.block_kinds()):
            painter.setBrush(colours[kind])
            painter.drawRoundedRect(QRectF(index * (width + _BAR_GAP), 0, width, self.height()), 2, 2)


def _label(name: str, font: QFont, wrap: bool = False) -> QLabel:
    label = QLabel()
    label.setObjectName(name)
    label.setFont(font)
    label.setTextFormat(Qt.TextFormat.PlainText)
    if wrap:
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
    return label


def _set_property(widget: QWidget, name: str, value: str) -> None:
    """Change a property a style rule reads, and have the style read it again."""
    if widget.property(name) != value:
        widget.setProperty(name, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


def _set_text(label: QLabel, text: str) -> None:
    if label.text() != text:
        ui.plain(label, text)


def _ask_for_file(parent: QWidget) -> str:
    """The file picker of Drop file…: the path chosen, or ``""`` when it was cancelled. Kept apart so a test can answer
    for it (a real dialog is never opened in a test)."""
    path, _filter = QFileDialog.getOpenFileName(parent, DROP_FILE_TITLE, "", DROP_FILE_FILTER)
    return path


def _outlined_button(name: str, text: str, height: int = 28, accent: bool = False) -> QPushButton:
    """An outlined button (the design's neutral one; ``accent`` is the amber one, such as Retry)."""
    button = QPushButton()
    button.setObjectName(name)
    button.setProperty("role", "outlined")
    if accent:
        button.setProperty("tone", "accent")
    ui.plain(button, text)
    button.setFont(theme.sans(12, QFont.Weight.Medium if accent else QFont.Weight.Normal))
    button.setFixedHeight(height)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    # Reached by Tab, not taken by a click: a click on a row's button redraws the list, and a focused button that is
    # then deleted would send the focus (and the scroll place) somewhere else.
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
    return button


def _tone_button(button: QPushButton, accent: bool) -> None:
    """An outlined button's amber (main) or plain look, changed in place: the style rule and the weight."""
    _set_property(button, "tone", "accent" if accent else "plain")
    button.setFont(theme.sans(12, QFont.Weight.Medium if accent else QFont.Weight.Normal))


def _link_button(name: str, text: str, accent: bool, weight: QFont.Weight) -> QPushButton:
    """A borderless button that reads as a link (Retry all, Clear all, Open in Obsidian)."""
    button = QPushButton()
    button.setObjectName(name)
    button.setProperty("role", "link")
    button.setProperty("tone", "accent" if accent else "plain")
    ui.plain(button, text)
    button.setFont(theme.sans(12, weight))
    button.setFixedHeight(24)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class _CountChip(QFrame):
    """One of the heading's counts: the number, then its word (``chipNumber``, ``chipWord``)."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.setObjectName(name)
        self.setProperty("role", "countChip")
        self.setProperty("tone", "plain")
        self.setFixedHeight(26)
        row = QHBoxLayout(self)
        row.setContentsMargins(9, 0, 9, 0)
        row.setSpacing(6)
        self.number = _label("chipNumber", theme.mono(12, QFont.Weight.Medium))
        self.word = _label("chipWord", theme.sans(12))
        row.addWidget(self.number)
        row.addWidget(self.word)

    def set(self, number: str, word: str, tone: str) -> None:
        """``tone``: "plain", "danger" (need you above zero) or "quiet" (need you at zero: a muted number)."""
        _set_text(self.number, number)
        _set_text(self.word, word)
        _set_property(self, "tone", tone)
        _set_property(self.number, "tone", tone)


class _BackupChip(QFrame):
    """The backup's chip: its mark and word, with the full sentence as its tooltip."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("sinceBackup")
        self.setProperty("role", "countChip")
        self.setProperty("mark", "")
        self.setFixedHeight(26)
        row = QHBoxLayout(self)
        row.setContentsMargins(9, 0, 9, 0)
        row.setSpacing(6)
        self.mark = _Mark()
        self.word = _label("chipWord", theme.sans(12))
        row.addWidget(self.mark)
        row.addWidget(self.word)

    def set(self, chip: tuple[str, str, str] | None) -> None:
        if chip is None:
            self.hide()
            return
        mark, word, sentence = chip
        _set_property(self, "mark", mark)
        self.mark.set_kind(mark)
        _set_text(self.word, word)
        if self.toolTip() != sentence:
            self.setToolTip(sentence)  # the tool's own words, never outside text
        self.show()


class _NoticeStack(QWidget):
    """The notices under the reply line, one per key: those with steps, a note or two buttons as boxes of their own
    (first), then the one-button ones as rows in one shared box. A notice set again unchanged is left as it is, so
    steps opened by "How to fix" stay open while the timer redraws. A button press is sent as ``acted(notice,
    action)`` (a signal, so the stack holds no reference back to the window and the window is freed when let go)."""

    acted = Signal(object, str)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("notices")
        self._shown: dict[str, tuple[Notice, QFrame]] = {}
        self._column = QVBoxLayout(self)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._column.setSpacing(8)
        self._rows = QFrame()
        self._rows.setObjectName("noticeRows")
        self._row_column = QVBoxLayout(self._rows)
        self._row_column.setContentsMargins(1, 1, 1, 1)
        self._row_column.setSpacing(0)
        self._column.addWidget(self._rows)
        self._rows.hide()
        self.hide()

    def keys(self) -> list[str]:
        return list(self._shown)

    def count(self, level: str) -> int:
        return sum(1 for notice, _ in self._shown.values() if notice.level == level)

    def set(self, key: str, notice: Notice) -> None:
        held = self._shown.get(key)
        if held is not None and held[0] == notice:
            return
        if held is not None:
            self._drop(held[1])
        self._shown[key] = (notice, self._frame(notice))
        self._place()

    def clear(self, key: str) -> None:
        held = self._shown.pop(key, None)
        if held is not None:
            self._drop(held[1])
            self._place()

    def _drop(self, frame: QFrame) -> None:
        frame.hide()
        frame.setParent(None)
        frame.deleteLater()

    def _place(self) -> None:
        """Lay the frames out again in their order: the boxes, then the shared box of rows."""
        boxes = [frame for notice, frame in self._shown.values() if notice.stacked]
        rows = [frame for notice, frame in self._shown.values() if not notice.stacked]
        for index, frame in enumerate(boxes):
            self._column.insertWidget(index, frame)
        for index, frame in enumerate(rows):
            self._row_column.insertWidget(index, frame)
            _set_property(frame, "last", "true" if index == len(rows) - 1 else "false")
        for frame in boxes + rows:
            frame.show()
        self._rows.setVisible(bool(rows))
        self.setVisible(bool(self._shown))

    def _frame(self, notice: Notice) -> QFrame:
        frame = QFrame(self)
        frame.setObjectName("notice" if notice.stacked else "noticeRow")
        frame.setProperty("level", notice.level)
        frame.setProperty("noticeKey", notice.key)
        row = QHBoxLayout(frame)
        row.setSpacing(10 if not notice.stacked else 8)
        row.setContentsMargins(*((12, 12, 12, 12) if notice.stacked else (12, 8, 12, 8)))
        tag = _label("noticeTag", theme.mono(11, QFont.Weight.Medium))
        tag.setProperty("level", notice.level)
        tag.setFixedWidth(52)
        ui.plain(tag, notice.level)
        words = QHBoxLayout()
        words.setSpacing(5)
        if notice.title:
            title = _label("noticeTitle", theme.sans(13, QFont.Weight.DemiBold))
            ui.plain(title, notice.title + ".")
            words.addWidget(title, 0, Qt.AlignmentFlag.AlignTop)
        text = _label("noticeText", theme.sans(13), wrap=True)
        text.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)  # level with the title's first line
        ui.plain(text, notice.text)
        words.addWidget(text, 1)
        accent = notice.stacked or notice.accent  # the main action of a box, or of a row that says so (Save my edits)
        fix = self._button(notice, "noticeFix", notice.fix_label, notice.fix, tone="accent" if accent else "")
        if not notice.stacked:
            row.addWidget(tag, 0, Qt.AlignmentFlag.AlignVCenter)
            block = QWidget()  # the words as one block, centred on the row like the tag and the button
            words.setContentsMargins(0, 0, 0, 0)
            block.setLayout(words)
            block.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            row.addWidget(block, 1, Qt.AlignmentFlag.AlignVCenter)
            if fix is not None:
                if not notice.accent:
                    fix.setProperty("level", notice.level)  # the row's button takes the level's colours
                row.addWidget(fix, 0, Qt.AlignmentFlag.AlignVCenter)
            return frame
        row.addWidget(tag, 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(8)
        column.addLayout(words)
        if notice.note:
            note = _label("noticeNote", theme.sans(12), wrap=True)
            ui.plain(note, notice.note)
            column.addWidget(note)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        if notice.steps:
            steps = _label("noticeSteps", theme.sans(13), wrap=True)
            ui.plain(steps, "\n".join(f"{n}. {step}" for n, step in enumerate(notice.steps, start=1)))
            steps.hide()
            column.addWidget(steps)
            how = _outlined_button("noticeHow", "How to fix")
            how.setCheckable(True)
            how.setAccessibleName(f"How to fix: {notice.title or notice.text}")
            how.toggled.connect(steps.setVisible)
            if notice.step_buttons:  # the steps' own buttons, under them and shown with them
                step_row = QWidget()
                step_buttons = QHBoxLayout(step_row)
                step_buttons.setContentsMargins(0, 0, 0, 0)
                step_buttons.setSpacing(6)
                for n, (step_label, step_action) in enumerate(notice.step_buttons):
                    step_buttons.addWidget(self._button(notice, f"noticeStepButton{n}", step_label, step_action))
                step_buttons.addStretch(1)
                step_row.hide()
                column.addWidget(step_row)
                how.toggled.connect(step_row.setVisible)
            buttons.addWidget(how)
        other = self._button(notice, "noticeOther", notice.other_label, notice.other)
        if other is not None:
            buttons.addWidget(other)
        if fix is not None:
            buttons.addWidget(fix)
        buttons.addStretch(1)
        column.addLayout(buttons)
        row.addLayout(column, 1)
        return frame

    def _button(self, notice: Notice, name: str, label: str, action: str, tone: str = "") -> QPushButton | None:
        if not label:
            return None
        button = _outlined_button(name, label, accent=tone == "accent")
        button.clicked.connect(lambda _checked=False, n=notice, a=action: self.acted.emit(n, a))
        return button


class _ListBox(QFrame):
    """One of the three lists: a header strip (the label with its count, and room for buttons on the right) over a
    scrolling body of rows, with a sentence for when there are none. The three share their look and their parts."""

    def __init__(self, key: str, empty_text: str) -> None:
        super().__init__()
        self.setObjectName(f"{key}Box")
        # Equal columns: the width a box asks for is ignored, so a long title cannot make one wider than the rest.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        column = QVBoxLayout(self)
        column.setContentsMargins(1, 1, 1, 1)
        column.setSpacing(0)
        strip = QFrame()
        strip.setObjectName(f"{key}HeaderStrip")
        strip.setFixedHeight(33)
        self.strip = strip
        self.narrow = False  # on a narrow window the count is in the tab, so the header shows no words
        self._header_text = ""
        self.stripRow = QHBoxLayout(strip)
        self.stripRow.setContentsMargins(12, 0, 12, 0)
        self.stripRow.setSpacing(12)
        self.header = _ElidedLabel(f"{key}Header", theme.mono(11.5, QFont.Weight.Medium, 0.08))
        self.header.setProperty("role", "listHeader")
        self.header.setProperty("tone", "muted")
        self.stripRow.addWidget(self.header, 1)
        column.addWidget(strip)

        self.scroll = QScrollArea()
        self.scroll.setObjectName(f"{key}Scroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # where focus rests when its button's row has gone
        self.body = QWidget()
        self.body.setObjectName(f"{key}List")
        self._rows_layout = QVBoxLayout(self.body)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(0)
        self.empty = _label(f"{key}Empty", theme.sans(13))
        ui.plain(self.empty, empty_text)
        self.empty.setContentsMargins(12, 10, 12, 10)
        self._rows_layout.addWidget(self.empty)
        self._rows_layout.addStretch(1)
        self.scroll.setWidget(self.body)
        column.addWidget(self.scroll, 1)

        self.rows: list[QFrame] = []
        self.signature: list | None = None
        self._place = 0
        # The scroll range follows the new rows a moment later, so the old place is put back from a timer.
        self._restore = QTimer(self)
        self._restore.setSingleShot(True)
        self._restore.setInterval(0)
        self._restore.timeout.connect(self._restore_place)

    def set_header(self, text: str, danger: bool = False) -> None:
        self._header_text = text
        _set_text(self.header, "" if self.narrow else text)
        _set_property(self.header, "tone", "danger" if danger else "muted")

    def set_narrow(self, narrow: bool) -> None:
        self.narrow = narrow
        _set_text(self.header, "" if narrow else self._header_text)

    def set_rows(self, rows: list[QFrame], acted: object = None) -> None:
        """Replace the rows, keeping the place the person had scrolled to and, for the keyboard, the focus.

        Focus goes back to the same button (by its name) of the row with the same key (the link's id). If that row
        is gone, focus moves to the same button of the row that takes its place only when ``acted`` (the key of the
        row the person pressed Remove, Retry or Clear on) is that row; otherwise it goes to the list itself, never to
        another link's button."""
        self._place = self.scroll.verticalScrollBar().value()
        held = QApplication.focusWidget()
        again: tuple[int, object, str] | None = None
        if held is not None:
            again = next(((i, old.property("rowKey"), held.objectName())
                          for i, old in enumerate(self.rows) if old.isAncestorOf(held)), None)
        old_rows, self.rows = self.rows, rows
        for index, row in enumerate(rows):  # the new rows go in ahead of the old ones, which are taken out below
            self._rows_layout.insertWidget(index, row)
            row.show()  # shown now, not a turn later, so the scroll range counts it straight away
        if again is not None:
            # Decided before the old rows go: taking out a row that holds the focus would hand it to some other
            # button for a moment.
            index, key, name = again
            row = next((r for r in rows if r.property("rowKey") == key), None)
            if row is None and key == acted and rows:
                row = rows[min(index, len(rows) - 1)]
            target = row.findChild(QPushButton, name) if row is not None else None
            if target is not None:
                target.setFocus(Qt.FocusReason.TabFocusReason)
            else:
                self.scroll.setFocus(Qt.FocusReason.OtherFocusReason)
        for old in old_rows:
            self._rows_layout.removeWidget(old)
            old.setParent(None)
            old.deleteLater()
        self.empty.setVisible(not rows)
        if self._place:
            self._restore.start()

    def _restore_place(self) -> None:
        # Let the new rows be laid out first (the scroll range grows with them), then go back to the old place.
        QApplication.sendPostedEvents(self.body, QEvent.Type.LayoutRequest)
        self.scroll.verticalScrollBar().setValue(self._place)


def _slot_width(highest: int) -> int:
    """The width of the number column: 16 px, or wider when the biggest number needs more room."""
    return max(16, QFontMetrics(theme.mono(12)).horizontalAdvance("9" * len(str(max(highest, 1)))) + 2)


class MainWindow(QMainWindow):
    def __init__(self, line: Line, box: ProgressBox, notices: list[Notice], blocked: bool,
                 open_outside: Callable[[str | Path], None], home: Path, repo: Path | None,
                 tags: Callable[[], list[str]] = list, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, poll_ms: int = 250, last_open: LastOpen | None = None,
                 recheck: Callable[[], Recheck] | None = None,
                 settings_screen: Callable[[], QWidget | None] | None = None, keep_as: str = "library",
                 device_switcher: DeviceSwitcher | None = None,
                 device_of: Callable[[], str] = lambda: "gpu", inbox: InboxChecks | None = None,
                 settings_now: Callable[[], Settings | None] = lambda: None,
                 caption_file: Callable[[Path, int], Path | None] | None = None,
                 setup_screen: Callable[..., QWidget] | None = None, show_setup: bool = False,
                 on_saved: Callable[[dict[str, str]], None] | None = None) -> None:
        super().__init__()
        self._line = line
        # First setup: made from the factory with the window's side of it (the start checks again, the paste bar's add, the phone
        # page, opening a note), shown in place of the board while it is open. ``show_setup`` opens it first, as the app does on
        # a first open. ``on_saved`` is told what a conversion to a study library saved, for a conversion the window has taken
        # over from a Settings screen that was closed.
        self._setup_factory = setup_screen
        self._setup_page: QWidget | None = None
        self._on_saved = on_saved
        self._conversion = None
        # Read: the panel that takes the board's place while a note is read (None when it is not open), and how it finds the
        # kept captions of a filing (None: the caption store's own lookup).
        self._read_page: QWidget | None = None
        self._caption_file = caption_file
        # The phone inbox: its checks (None: no phone parts, whatever the settings say), the settings in force now (read for
        # the key reminder; a Save in Settings reaches it), whether a phone route stands (an inbox is set and a key stored, as
        # of the last check: the "from phone" chip shows only then), the items with no link the person dismissed, and
        # whether the line was busy at the last look (a link running or waiting: its end, with the line empty, asks for a check).
        self._inbox = inbox
        self._settings_now = settings_now
        self._phone_route = False
        self._phone_was_refused = False  # the last check ended with the key refused (told once, until one that was not)
        self._phone_words = ""  # the board's phone notice words for the last check's problem ("" when it had none)
        self._phone_listed = 0  # the checks that have finished having read the inbox's list (the setup pages count from it)
        # The two combined item notices ("phone:nolink", "phone:outsider"), each from the latest list that was read: the items
        # in it as (issue id, number), the issue ids the person dismissed (kept for the session, whatever a list says), and the
        # ids the notice showing now names (the three it spells out; a dismissal takes only those).
        self._item_latest: dict[str, list[tuple[int, int]]] = {key: [] for key in _ITEM_NOTICES}
        self._item_hidden: dict[str, set[int]] = {key: set() for key in _ITEM_NOTICES}
        self._item_named: dict[str, list[int]] = {key: [] for key in _ITEM_NOTICES}
        self._line_was_busy = False
        # Use the processor instead (a failed row whose engine could not be used, while the device is the graphics card):
        # the switcher starts the switch on its own thread; ``device_of`` says which device the worker uses now. The switch the
        # window follows on the reply line, and the link that asked for it (put back once the switch has worked).
        self._switcher = device_switcher
        self._device_of = device_of
        self._switch_run: SwitchRun | None = None
        self._switch_retry: int | None = None
        self._switch_text = ""
        self._box = box
        self._blocked = blocked
        self._open_outside = open_outside
        self._open_settings_file = proc.open_settings_file  # settings.env in Notepad (a test replaces it)
        self._open_windows_security = proc.open_windows_security  # its Ransomware protection page (a test replaces it)
        self._program_location = app_program_path  # the installed TranscriptShelf.exe, or None from the source
        self._home = home
        self._repo = repo
        # The transcripts folder as a string to compare with what a filed row says it was filed in. Worked out here, once,
        # and again when Check again finds another folder: never once for each row drawn.
        self._repo_key = folder_key(repo) if repo is not None else None
        # Kept in a plain folder: no backup exists, so its chip, its sentence, its notices and its "Try now" are not shown.
        self._folder_mode = keep_as == "folder"
        # When the window was last opened (read and marked by the start-up), for the heading's counts.
        self._last_open = last_open if last_open is not None else LastOpen(None, "", wall())
        self._recheck = recheck  # Check again: the start-up checks once more (and the worker starts once fixed)
        # The gear's Settings: makes a fresh screen each time (None when the settings file cannot be read). The screen
        # takes the place of the board while it is open; the board's timer and the worker go on behind it.
        self._settings_factory = settings_screen
        self._settings_page: QWidget | None = None
        self._narrow = False
        self._tab = "needs"  # the list shown on a narrow window
        self._many_failed = False
        # The tags already used, read once at open (the scan of the transcripts repo is not repeated while the window
        # is open); a newly filed row then adds its own tags (``_draw_filed``).
        self._tags: list[str] = list(tags())
        self._tag_source = tags  # read again once Check again finds the repo a bad settings file hid
        self._board = progress.Board([], [])  # what the lists last drew: typed numbers are read against it
        # The board as it was when the add box went from empty to holding text: a typed ``clear 3`` keeps meaning the
        # link that was drawn as 3 then, however many redraws come before Enter. Dropped when the box is emptied or
        # its text submitted.
        self._typing_board: progress.Board | None = None
        self._acted: int | None = None  # the row whose Remove, Retry or Clear the person just pressed
        self._clock = clock
        self._wall = wall
        self._reply_note: Path | None = None
        self._reply_rel: str | None = None  # its name in the transcripts folder, and the folder it was shown for
        self._reply_folder: str | None = None
        self._reply_filing_id: int | None = None  # what the reply says about the subtitles kept, for its Read
        self._reply_captions: str | None = None
        self._read_first: bool | None = None  # which of the reply line's two buttons is first (see ``_order_reply_buttons``)
        self._reply_again: tuple[str, str] | None = None
        self._reply_again_file: str | None = None  # a refused dropped file: File it anyway adds the file again
        self._reply_copy: str | None = None  # the text the reply's Copy folder button puts on the clipboard
        # Bringing a deleted note back: the note's name (the line that says it was deleted) or the video (a link pasted again) the
        # reply's button acts on, and whether the reply is kept against the worker's later plain replies (design D4).
        self._reply_restore_rel: str | None = None
        self._reply_restore_video: tuple[str, str] | None = None
        self._reply_kept = False
        # The jobs of a delete and a bring back run on a thread of their own, made when first needed: the library's git lock can be
        # held by a push for a minute or more, and the shared background thread must not wait behind that. Their tickets are read
        # by the timer; each is kept with the name of the method that takes its answer (never a bound method: no cycle).
        self._removed_rows: dict[str, FiledNote] = {}  # a deleted note's filed row, to put back if it is brought back
        self._deletes: background.Background | None = None
        self._jobs_out: list[tuple[background.Ticket, str, tuple]] = []
        self._hand_busy = False  # a hand-change notice's button is working: one at a time
        self._now_tip = ""
        self._filed_key: list | None = None

        self.setWindowTitle("Transcript Shelf")
        self.setAcceptDrops(True)  # a video file dropped anywhere on the window is typed into the add box
        self.resize(1040, 760)
        self.setMinimumSize(400, 520)
        self._stack = QStackedWidget()  # the board (first page), and the Settings screen while it is open
        self.setCentralWidget(self._stack)
        central = QWidget()
        central.setObjectName("central")
        self._stack.addWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_heading())
        root.addWidget(self._build_since_line())
        root.addWidget(self._build_reply_row())
        self._body = QVBoxLayout()
        self._body.setContentsMargins(16, 14, 16, 14)
        self._body.setSpacing(12)
        self.notices = _NoticeStack()
        self.notices.acted.connect(self._notice_action)
        for notice in notices:
            self.notices.set(notice.key, notice)
        self._body.addWidget(self.notices)
        self._body.addWidget(self._build_now())
        self._body.addLayout(self._build_lists(), 1)
        root.addLayout(self._body, 1)

        self._timer = QTimer(self)
        self._timer.setInterval(poll_ms)
        self._timer.timeout.connect(self._poll)
        self._timer.start()
        self._poll()
        if show_setup:
            self._show_setup()

    # ---- building ------------------------------------------------------------------------------------------

    def _build_heading(self) -> QFrame:
        heading = QFrame()
        heading.setObjectName("heading")
        row = QHBoxLayout(heading)
        row.setContentsMargins(16, 10, 16, 10)
        row.setSpacing(8)
        self._heading_row = row
        self.addBox = QLineEdit()
        self.addBox.setObjectName("addBox")
        self.addBox.setAccessibleName("Link or video file")
        self.addBox.setPlaceholderText(_PLACEHOLDER)
        self.addBox.setAcceptDrops(False)  # so a drop on it reaches the window, never typed in as an address
        self.addBox.setProperty("dropping", False)  # the amber border from a drop until Add or until it is emptied
        self.addBox.setFont(theme.sans(13))
        self.addBox.setFixedHeight(34)
        self.addBox.returnPressed.connect(self._add)
        self.addBox.textChanged.connect(self._typing_changed)  # typed, pasted or set: any way text arrives
        self._build_tag_completer()
        self.addButton = QPushButton()
        self.addButton.setObjectName("addButton")
        ui.plain(self.addButton, "Add")
        self.addButton.setFont(theme.sans(13, QFont.Weight.Medium))
        self.addButton.setFixedHeight(34)
        self.addButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.addButton.clicked.connect(self._add)
        row.addWidget(self.addBox, 1)
        row.addWidget(self.addButton)
        row.addWidget(self._build_since_chips())
        self.gearButton = _GearButton()
        self.gearButton.clicked.connect(self._open_settings)
        self.gearButton.setVisible(self._settings_factory is not None)
        row.addWidget(self.gearButton)
        return heading

    def _build_since_chips(self) -> QWidget:
        """What happened since the window was last opened, as chips after Add (the time is their tooltip)."""
        self.sinceChips = _ShrinkingRow()
        self.sinceChips.setObjectName("sinceChips")
        chips = QHBoxLayout(self.sinceChips)
        chips.setContentsMargins(4, 0, 0, 0)
        chips.setSpacing(6)
        self._count_chips: dict[str, _CountChip] = {}
        for key in ("phone", "filed", "needYou", "waiting"):
            chip = _CountChip(f"since{key[0].upper()}{key[1:]}")
            chip.hide()  # shown once there is a count for it (the phone's only with a phone route)
            self._count_chips[key] = chip
            chips.addWidget(chip)
        self.backupChip = _BackupChip()
        self.backupChip.hide()  # until the worker has said how the backup stands
        chips.addWidget(self.backupChip)
        return self.sinceChips

    def _build_since_line(self) -> QFrame:
        """The narrow window's counts line under the add box: SINCE and the time, the need-you count, the rest, and
        the backup's sentence, which wraps under the counts when the line is too short for it."""
        self.sinceLine = QFrame()
        self.sinceLine.setObjectName("sinceLine")
        flow = _FlowLayout(self.sinceLine, hspacing=8, vspacing=2)
        flow.setContentsMargins(12, 6, 12, 6)
        self.sinceLead = _label("sinceLead", theme.mono(11.5, spacing_em=0.08))
        self.sinceNeed = _label("sinceNeed", theme.sans(13, QFont.Weight.DemiBold))
        self.sinceRest = _label("sinceRest", theme.mono(12))
        self.sinceBackupText = _label("sinceBackupText", theme.sans(12), wrap=True)  # wraps on a 400 px window
        for each in (self.sinceLead, self.sinceNeed, self.sinceRest, self.sinceBackupText):
            flow.addWidget(each)
        self.sinceLine.hide()  # the wide window shows the chips instead
        return self.sinceLine

    def _build_reply_row(self) -> QFrame:
        self.replyRow = QFrame()
        self.replyRow.setObjectName("replyRow")
        self.replyRow.setMinimumHeight(35)
        row = QHBoxLayout(self.replyRow)
        row.setContentsMargins(16, 5, 16, 5)
        row.setSpacing(10)
        # A long reply runs onto a second line; it is never cut with "…" while there is room to show it (plan 4 design).
        self.replyLine = _WrappedLabel("replyLine", theme.mono(12))
        self.replyLine.setProperty("kind", "plain")
        # The line's buttons: Open note, or File it anyway on a deleted video's refusal (``show_reply``), and Read beside Open
        # note (the main one, first, in a plain folder; ``_order_reply_buttons``).
        self.replyButton = _outlined_button("replyButton", "Open note", height=24, accent=True)
        self.replyButton.clicked.connect(self._reply_action)
        self.replyButton.hide()
        self.readButton = _outlined_button("replyReadButton", "Read", height=24)
        self.readButton.clicked.connect(self._read_reply)
        self.readButton.hide()
        # Bring it back (the line that says a note was deleted) or Bring back my note (a deleted link pasted again): first
        # on the line, in the accent colour, before File it anyway.
        self.bringButton = _outlined_button("replyBringButton", "Bring it back", height=24, accent=True)
        self.bringButton.clicked.connect(self._bring_back)
        self.bringButton.hide()
        self._reply_layout = row
        row.addWidget(self.replyLine)
        row.addWidget(self.bringButton)
        row.addWidget(self.replyButton)
        row.addWidget(self.readButton)
        row.addStretch(1)
        self.replyRow.hide()  # hidden until there is a reply
        return self.replyRow

    # ---- the notices' buttons --------------------------------------------------------------------------------

    def _notice_action(self, notice: Notice, action: str) -> None:
        if action == "check_again":
            self._check_again()
        elif action == "backup_now":
            self._backup_now()
        elif action == "dismiss":
            self.notices.clear(notice.key)
            if notice.key in _ITEM_NOTICES:  # only the items it named stay out for this session; the rest are said next
                self._item_hidden[notice.key] |= set(self._item_named[notice.key])
                self._show_items(notice.key)
            self.show_reply(Reply("plain", "Dismissed."))
        elif action == "open_settings":
            try:
                self._open_settings_file(self._home / proc.SETTINGS_NAME)
            except (OSError, ValueError):
                self.show_reply(Reply("bad", "The settings file could not be opened."))
        elif action == "open_windows_security":
            try:
                self._open_windows_security()
            except OSError:
                self.show_reply(Reply("bad", "Windows Security could not be opened. Open it from the Start menu."))
        elif action == "copy_program_location":
            program = self._program_location()
            if program is None:
                self.show_reply(Reply("plain", "Only the installed Transcript Shelf has a program location to copy."))
            else:
                QApplication.clipboard().setText(str(program))
                self.show_reply(Reply("plain", "Copied. In Browse all apps, paste it into the File name box."))
        elif action in _HAND_JOBS:
            self._hand_action(notice, action)
        elif action == "show_in_folder":
            if self._repo is not None:
                self._open(self._repo, "The folder could not be opened.")
        elif action == "open_hand_note":
            self._open_hand_note(notice.paths[0] if notice.paths else "")
        elif action == "check_inbox":
            self.check_inbox_now()
            self.show_reply(Reply("plain", "Checking the phone inbox now."))
        elif action == "renew_keys":
            self._show_settings("renew")  # Settings, straight at the four-step page for renewing both keys

    def _check_again(self) -> None:
        """Run the start-up checks again: the problems that are gone leave, what still stands is shown, and once
        nothing holds links back the worker starts (the start-up's ``recheck`` starts it) and the waiting links run."""
        looked = self._run_recheck()
        if looked is None:
            return
        self.show_reply(Reply("plain", looked[1]))
        self._poll()

    def _run_recheck(self) -> tuple[Recheck, str] | None:
        """The start-up checks again, drawn (notices, the held-back state, the mode and the folder), without a word on the reply
        line: what was found and the words Check again says of it. None when there is nothing to run them with."""
        if self._recheck is None:
            return None
        found = self._recheck()
        was_blocked = self._blocked
        keys = {notice.key for notice in found.notices}
        for key in self.notices.keys():
            if key.startswith("check:") and key not in keys:
                self.notices.clear(key)
        for notice in found.notices:
            self.notices.set(notice.key, notice)
        self._blocked = found.blocked
        if found.keep_as is not None:
            if (found.keep_as == "folder") != self._folder_mode:
                self._filed.signature = None  # the rows' buttons are ordered by the mode (Read is the main one in a folder)
            self._folder_mode = found.keep_as == "folder"
        if found.repo is not None and found.repo != self._repo:
            self._repo = found.repo
            self._repo_key = folder_key(found.repo)
            self.obsidianButton.setVisible(True)
            self._filed.signature = None  # the rows' Open note buttons now have a repo to open notes in
            self._tags = sorted(set(self._tags) | set(self._tag_source()))
            self._show_lists()  # a narrow window's Filed strip holds Open in Obsidian
        if was_blocked and not found.blocked:
            count = len(self._line.snapshot().waiting)
            words = ("Fixed." if count == 0 else "Fixed. 1 waiting link starts now." if count == 1
                     else f"Fixed. {count} waiting links start now.")
        elif found.notices:
            words = "Still a problem; see the notice."
        else:
            words = "Fixed."
        return found, words

    # ---- First setup, in place of the board ----------------------------------------------------------------------------

    def _show_setup(self) -> None:
        """The first setup in place of the board (made once; shown again when Settings returns to it)."""
        if self._setup_factory is None:
            return
        if self._setup_page is not None:
            self._stack.setCurrentWidget(self._setup_page)
            return
        page = self._setup_factory(recheck=self._recheck_for_setup, add_link=self._add_for_setup,
                                   open_phone=self._open_phone_from_setup, open_note=self._open_note_from_setup)
        page.finished.connect(self._setup_finished)
        page.leave.connect(self._close_setup)
        self._setup_page = page
        self._stack.addWidget(page)
        self._stack.setCurrentWidget(page)

    def _close_setup(self) -> None:
        page, self._setup_page = self._setup_page, None
        if page is None:
            return
        self._stack.setCurrentIndex(0)
        self._stack.removeWidget(page)
        page.close()  # stops its timer and drops the answers it still had out
        page.deleteLater()

    def _setup_finished(self) -> None:
        """Finish setup: the line is marked done (by the screen); the start checks run again, which start the worker, and the
        board is shown."""
        self._close_setup()
        looked = self._run_recheck()
        held = looked is not None and looked[0].blocked
        self.show_reply(Reply("plain", "Setup is done, but a problem still holds links back; see the notice." if held
                              else "Setup is done."))
        self._poll()

    def _recheck_for_setup(self) -> Recheck:
        """Try one link's start checks: Check again, silently (the setup screen is in front of the reply line)."""
        looked = self._run_recheck()
        self._poll()
        return looked[0] if looked is not None else Recheck([], self._blocked, self._repo, None)

    def _add_for_setup(self, text: str) -> tuple[str, int | None]:
        """Try one link's add: the paste bar's own path (``progress.add_reply``, source paste). Returns its words and the id of
        the line's item for that link (None when nothing was added or found), so the screen follows that item by its id."""
        parsed = parse_line(text)
        reply, _action = progress.add_reply(text, self._line, self._blocked, self._box.info()[0])
        found = None
        if isinstance(parsed, Entry) and parsed.file is None:
            snapshot = self._line.snapshot()
            items = ([snapshot.current] if snapshot.current is not None else []) + snapshot.waiting + snapshot.failed
            found = next((item.id for item in items if item.url == parsed.url and item.file_path is None), None)
        self._draw_lists()
        return (reply.text if reply is not None else ""), found

    def _open_phone_from_setup(self) -> None:
        """The Phone step's button: Settings' Phone setup, whose back button leads here."""
        self._show_settings("phone-setup")

    def _open_note_from_setup(self, rel: str, folder: str | None = None) -> None:
        """Open note on the test link's filing: with the folder it was filed in, so a note of another transcripts folder is
        refused by the board's own check (``_open_filed_note``), not opened under a matching name here."""
        self._open_filed_note(rel, folder)

    # ---- Settings, in place of the board -----------------------------------------------------------------------------

    def _open_settings(self) -> None:
        """The gear: a fresh Settings screen takes the board's place (the timer, and the worker, go on behind it)."""
        self._show_settings(None)

    def _show_settings(self, page: str | None) -> None:
        """Settings in place of the board; with ``page`` "renew" it opens straight at the Renew keys page (its back button
        then leads to the board)."""
        if self._settings_page is not None or self._settings_factory is None:
            return
        screen = self._settings_factory()
        if screen is None:  # the settings file cannot be read: the notice says what to fix
            self.show_reply(Reply("plain", "Settings could not be opened: fix the problem in the notice first."))
            return
        screen.leave.connect(self._close_settings)
        if hasattr(screen, "open_setup"):
            screen.open_setup.connect(self._open_setup_from_settings)
        self._settings_page = screen
        self._stack.addWidget(screen)
        self._stack.setCurrentWidget(screen)
        if hasattr(screen, "attach_phone"):  # the real screen: the pages need the window's side of the phone inbox
            screen.attach_phone(
                meta_get=self._line.meta_get, meta_set=self._line.meta_set,
                received_since=lambda at: self._line.received_since(at), check_now=self.check_inbox_now,
                checking=lambda: self._inbox is not None and self._inbox.busy(), next_check_in=self._next_check_in,
                problem=lambda: self._phone_words, reminder=self._reminder_words, open_outside=self._open_outside,
                wall=self._wall, listed=lambda: self._phone_listed)
            if page == "renew":
                screen.show_renew("board")
            elif page == "phone-setup":
                screen.show_phone("setup")

    def _open_setup_from_settings(self) -> None:
        """Open first setup… in Settings: Settings closes (it asked about unsaved changes first) and the setup screen takes its
        place. The setup screen is read only for the mode once setup is done."""
        self._close_settings("")
        self._show_setup()

    def _next_check_in(self) -> float | None:
        """Seconds to the next scheduled check of the phone inbox (None while one is out, or with no phone parts)."""
        return None if self._inbox is None else self._inbox.seconds_until_check(self._clock())

    def _reminder_words(self) -> str:
        """The key reminder's sentence as the board shows it now ("" when there is none)."""
        found = self._key_reminder()
        return found.text if found is not None else ""

    def _key_reminder(self) -> Notice | None:
        settings = self._settings_now()
        return notice_words.key_reminder_notice(settings.keys_expire_on if settings is not None else None, self._wall())

    def _close_settings(self, reply: str) -> None:
        """Back to the board, with ``reply`` on the reply line when there is one."""
        screen, self._settings_page = self._settings_page, None
        if screen is None:
            return
        if self._setup_page is not None:  # Settings was opened from the first setup (its Phone step): back to it
            self._stack.setCurrentWidget(self._setup_page)
        else:
            self._stack.setCurrentIndex(0)
        self._stack.removeWidget(screen)
        running = screen.running_switch() if hasattr(screen, "running_switch") else None
        converting = screen.running_conversion() if hasattr(screen, "running_conversion") else None
        converted = getattr(screen, "converted", False)
        screen.close()  # not only hidden: closing stops its timer and drops the checks it still has out
        screen.deleteLater()
        if converted:  # a conversion finished in Settings: the board now follows the new mode
            self._run_recheck()
        if converting is not None:  # a conversion the screen started goes on: the window says how it ends
            self._conversion = converting
        if running is not None:  # a switch the screen started goes on: the window says how it ends
            self.adopt_switch(running)
        elif reply:
            self.show_reply(Reply("plain", reply))

    def _poll_conversion(self) -> None:
        """The end of a conversion the window took over from a closed Settings screen: said on the reply line, the running
        worker told the mode from its next link, and the board's controls follow the mode as after Check again."""
        run = self._conversion
        if run is None or not run.done:
            return
        self._conversion = None
        result = run.result
        if not result.ok:
            self.show_reply(Reply("bad", result.message))
            return
        if self._on_saved is not None:
            self._on_saved({"KEEP_AS": "library", "TRANSCRIPTS_REMOTE": ""})  # (the step published it; idempotent)
        self._run_recheck()
        self.show_reply(Reply("plain", result.message))

    def _backup_now(self) -> None:
        """The backup's Try now (or Check again on a pause): the worker tries once the line is idle. A folder has no backup:
        nothing is asked of the worker and nothing is said."""
        if self._folder_mode:
            return
        self._box.request_backup()
        busy = self._box.get() is not None or bool(self._line.snapshot().waiting)
        self.show_reply(Reply("plain", "The backup is tried once the line empties." if busy
                              else "Trying the backup now."))

    def _build_now(self) -> QFrame:
        self.nowPanel = QFrame()
        self.nowPanel.setObjectName("nowPanel")
        self.nowPanel.setMinimumHeight(112)
        panel = QVBoxLayout(self.nowPanel)
        panel.setContentsMargins(16, 14, 16, 14)
        panel.setSpacing(0)
        self._now_layout = panel

        top = QHBoxLayout()
        top.setSpacing(10)
        label = _label("nowLabel", theme.mono(11.5, QFont.Weight.Medium, 0.08))
        ui.plain(label, "NOW")
        label.setMinimumHeight(22)  # the chips' height, so the row does not jump when they come and go
        self.nowLabel = label
        top.addWidget(label)
        self.nowTag = QLabel()  # "STARTED AGAIN AFTER A STOP", right of NOW while the running link was restarted
        self.nowTag.setObjectName("nowTag")
        self.nowTag.setFont(theme.mono(11, spacing_em=0.04))
        self.nowTag.setFixedHeight(20)
        ui.plain(self.nowTag, "STARTED AGAIN AFTER A STOP")
        self.nowTag.hide()
        top.addWidget(self.nowTag)
        self._now_top = top
        self._tag_row = QHBoxLayout()  # where the tag goes on a narrow window: a row of its own under NOW
        self._tag_row.setContentsMargins(0, 0, 0, 0)
        self._tag_row.addStretch(1)  # the tag keeps its own width
        self._tag_shown = False
        self.nowChips = QWidget()
        self.nowChips.setObjectName("nowChips")
        self._chip_layout = QHBoxLayout(self.nowChips)
        self._chip_layout.setContentsMargins(0, 0, 0, 0)
        self._chip_layout.setSpacing(4)
        self._chips: list[_Chip] = []
        self._chip_names: tuple[str, ...] = ()
        self._set_chips(progress.CHIPS)
        top.addWidget(self.nowChips)
        top.addStretch(1)
        self.nowElapsed = _label("nowElapsed", theme.mono(12))
        top.addWidget(self.nowElapsed)
        panel.addLayout(top)
        panel.addLayout(self._tag_row)

        self._info_row = QWidget()
        info = QHBoxLayout(self._info_row)
        info.setContentsMargins(0, 10, 0, 0)
        info.setSpacing(12)
        self.nowSite = _label("nowSite", theme.mono(12))
        self.nowSite.setContentsMargins(0, 0, 0, 3)  # the site and the title sit on one baseline (as drawn)
        self.nowTitle = _ElidedLabel("nowTitle", theme.sans(17, QFont.Weight.Medium))
        info.addWidget(self.nowSite, 0, Qt.AlignmentFlag.AlignBottom)
        info.addWidget(self.nowTitle, 1)
        panel.addWidget(self._info_row)

        self._bar_row = QWidget()
        bar = QVBoxLayout(self._bar_row)
        bar.setContentsMargins(0, 12, 0, 0)
        self.nowBar = BlockBar()
        bar.addWidget(self.nowBar)
        panel.addWidget(self._bar_row)

        self._detail_row = QWidget()
        self._detail_layout = QHBoxLayout(self._detail_row)
        self._detail_layout.setContentsMargins(0, 10, 0, 0)
        self.nowDetail = _label("nowDetail", theme.sans(13))
        self.nowPercent = _label("nowPercent", theme.mono(12))
        self._detail_layout.addWidget(self.nowDetail, 1)
        self._detail_layout.addWidget(self.nowPercent)
        panel.addWidget(self._detail_row)
        panel.addStretch(1)
        return self.nowPanel

    def _build_lists(self) -> QVBoxLayout:
        """Waiting, Needs you and Filed today: three equal columns under Now, a gap of 12, each scrolling alone. On
        a narrow window, tabs above them (Needs you, Waiting, Filed, with their counts) show one at a time."""
        outer = QVBoxLayout()
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        self.listTabs = QWidget()
        self.listTabs.setObjectName("listTabs")
        tabs = QHBoxLayout(self.listTabs)
        tabs.setContentsMargins(0, 0, 0, 0)
        tabs.setSpacing(0)
        self._tabs: dict[str, QPushButton] = {}
        for key in _LIST_KEYS:
            button = QPushButton()
            button.setObjectName(f"{key}Tab")
            button.setProperty("role", "tab")
            button.setProperty("selected", "true" if key == self._tab else "false")
            button.setProperty("tone", "muted")
            button.setFont(theme.mono(11, spacing_em=0.08))
            button.setFixedHeight(30)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setProperty("tabKey", key)
            button.clicked.connect(self._tab_clicked)  # a method, not a lambda holding the window: it can be freed
            self._tabs[key] = button
            tabs.addWidget(button)
        self.listTabs.hide()  # the wide window shows the three side by side
        outer.addWidget(self.listTabs)
        lists = QHBoxLayout()
        lists.setContentsMargins(0, 0, 0, 0)
        lists.setSpacing(12)
        outer.addLayout(lists, 1)
        waiting = _ListBox("waiting", "Nothing waiting.")
        needs = _ListBox("needs", "Nothing needs you.")
        filed = _ListBox("filed", "Nothing filed today.")
        self._waiting, self._needs, self._filed = waiting, needs, filed
        # kept under their own names (the tests and the design call them these)
        self.waitingBox, self.needsBox, self.filedBox = waiting, needs, filed
        self.waitingHeader, self.needsHeader, self.filedHeader = waiting.header, needs.header, filed.header
        self.waitingList, self.needsList, self.filedList = waiting.body, needs.body, filed.body
        self.waitingEmpty, self.needsEmpty, self.filedEmpty = waiting.empty, needs.empty, filed.empty

        self.retryAllButton = _link_button("retryAllButton", "Retry all", True, QFont.Weight.Medium)
        self.retryAllButton.clicked.connect(self._retry_all)
        self.clearAllButton = _link_button("clearAllButton", "Clear all", False, QFont.Weight.Normal)
        self.clearAllButton.clicked.connect(self._clear_all)
        needs.stripRow.addWidget(self.retryAllButton)
        needs.stripRow.addWidget(self.clearAllButton)
        self.retryAllButton.hide()  # shown only with two or more links under Needs you
        self.clearAllButton.hide()

        self.obsidianButton = _link_button("obsidianButton", "Open in Obsidian", True, QFont.Weight.Medium)
        self.obsidianButton.clicked.connect(self._open_obsidian)
        filed.stripRow.addWidget(self.obsidianButton)
        self.obsidianButton.setVisible(self._repo is not None)

        for box in (waiting, needs, filed):
            lists.addWidget(box, 1)
        self._lists_row = lists
        return outer

    def _tab_clicked(self) -> None:
        self._select_tab(self.sender().property("tabKey"))

    def _select_tab(self, key: str) -> None:
        self._tab = key
        for name, button in self._tabs.items():
            _set_property(button, "selected", "true" if name == key else "false")
        self._show_lists()

    def _show_lists(self) -> None:
        """Which lists and header strips show: all three on a wide window; the chosen tab's alone on a narrow one,
        whose header strip shows only for its buttons (Retry all and Clear all with two or more failures, Open in
        Obsidian)."""
        boxes = {"needs": self._needs, "waiting": self._waiting, "filed": self._filed}
        for key, box in boxes.items():
            box.setVisible(not self._narrow or key == self._tab)
            box.set_narrow(self._narrow)
        self._waiting.strip.setVisible(not self._narrow)
        self._needs.strip.setVisible(not self._narrow or self._many_failed)
        self._filed.strip.setVisible(not self._narrow or self._repo is not None)

    # ---- the narrow layout -----------------------------------------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._set_narrow(self.width() < NARROW_BELOW)

    def _set_narrow(self, narrow: bool) -> None:
        if narrow == self._narrow:
            return
        self._narrow = narrow
        self.addBox.setPlaceholderText(_PLACEHOLDER_NARROW if narrow else _PLACEHOLDER)
        side = 12 if narrow else 16
        self._heading_row.setContentsMargins(side, 10, side, 10)
        self._heading_row.setSpacing(6 if narrow else 8)
        self._body.setContentsMargins(side, 12 if narrow else 14, side, 12 if narrow else 14)
        self._body.setSpacing(10 if narrow else 12)
        self.sinceChips.setVisible(not narrow)
        self.sinceLine.setVisible(narrow)
        self.listTabs.setVisible(narrow)
        self._now_layout.setContentsMargins(*((12, 10, 12, 10) if narrow else (16, 14, 16, 14)))
        self.nowPanel.setMinimumHeight(0 if narrow else 112)
        self.nowBar.set_count(_BAR_BLOCKS_NARROW if narrow else _BAR_BLOCKS)
        if self._read_page is not None:
            self._read_page.set_narrow(narrow)
        self._show_lists()
        self._draw_now()

    # ---- tag completions -------------------------------------------------------------------------------------

    def _build_tag_completer(self) -> None:
        """A popup under the add box offering the tags already used, for the part being typed after the link.
        The list is filtered here (case-insensitive prefix, eight at most), so the popup shows exactly that."""
        self._tag_model = QStringListModel(self)
        self.tagCompleter = QCompleter(self._tag_model, self)
        self.tagCompleter.setWidget(self.addBox)
        self.tagCompleter.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.tagCompleter.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.tagCompleter.setCompletionPrefix("")
        self.tagCompleter.setMaxVisibleItems(_MAX_TAG_ROWS)
        popup = self.tagCompleter.popup()
        popup.setObjectName("tagPopup")
        popup.setFont(theme.mono(12))
        popup.installEventFilter(self)  # Enter and Tab accept the chosen tag without adding the link
        self.tagCompleter.activated[str].connect(self._accept_tag)  # a click on a row
        self.addBox.textEdited.connect(self._offer_tags)

    @staticmethod
    def tag_part(text: str) -> str | None:
        """The part of the tags being typed (after the last space or comma), or None while the link is still being
        typed or nothing of a tag is typed yet."""
        after = _AFTER_LINK.match(text)
        if after is None:
            return None
        part = _TAG_PART.search(after.group(1)).group(0)
        return part or None

    def _offer_tags(self, text: str) -> None:
        popup = self.tagCompleter.popup()
        part = self.tag_part(text)
        matches = [t for t in self._tags if part is not None and t.lower().startswith(part.lower())]
        matches = matches[:_MAX_TAG_ROWS]
        if not matches:
            popup.hide()
            return
        self._tag_model.setStringList(matches)
        popup.setCurrentIndex(QModelIndex())  # nothing chosen yet: Down picks, Enter then accepts
        # under the add box, starting where the part being typed starts
        metrics = self.addBox.fontMetrics()
        left = max(0, self.addBox.cursorRect().left() - metrics.horizontalAdvance(part) - 4)
        self.tagCompleter.complete(QRect(left, 0, _TAG_POPUP_WIDTH, self.addBox.height()))

    def _accept_tag(self, tag: str) -> None:
        text = self.addBox.text()
        start = _TAG_PART.search(text).start()
        self.addBox.setText(text[:start] + tag)
        self.addBox.setFocus()

    def eventFilter(self, watched, event) -> bool:
        popup = self.tagCompleter.popup()
        if watched is popup and event.type() == QEvent.Type.KeyPress and popup.isVisible():
            key = event.key()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
                index = popup.currentIndex()
                if not index.isValid() and key == Qt.Key.Key_Tab:
                    index = popup.model().index(0, 0)  # Tab with nothing chosen takes the top one
                if index.isValid():
                    popup.hide()
                    self._accept_tag(index.data())
                    return True  # accepted: this key is not also an Enter in the add box or a Tab to the next part
        return super().eventFilter(watched, event)

    # ---- the add box and the reply line ----------------------------------------------------------------------

    def bring_to_front(self) -> None:
        self._surface()  # also from the tray: a hidden window is shown, a minimised one restored
        self.show_reply(Reply("plain", "Already open: brought to the front."))

    def refresh(self) -> None:
        """The command added links to the line and said so (the pipe's ``refresh``): read the line and draw it now, the way
        the timer does every tick, without surfacing the window or saying anything."""
        self._poll()

    def show_reply(self, reply: Reply) -> None:
        self._reply_note = reply.note
        # What the reply's Open note will use: the folder as it is now and the note's name in it (None when the note is not
        # in the transcripts folder at all). Only text is worked out here; no file is touched until the click.
        self._reply_folder = self._repo_key
        self._reply_rel = None
        if reply.note is not None and self._repo is not None:
            try:
                self._reply_rel = reply.note.relative_to(self._repo).as_posix()
            except ValueError:
                pass
        self._reply_again = reply.again
        self._reply_again_file = reply.again_file
        self._reply_filing_id = reply.filing_id
        self._reply_captions = reply.captions
        self._reply_copy = reply.copy
        self._reply_restore_rel = reply.restore_rel
        self._reply_restore_video = reply.restore_video
        self._reply_kept = reply.restore_rel is not None  # a person's next action (any reply shown directly) ends it
        ui.plain(self.replyLine, "› " + reply.text)
        ui.tip(self.replyLine, reply.text)
        _set_property(self.replyLine, "kind", reply.kind)
        label = ("File it anyway" if reply.again is not None else "Copy folder" if reply.copy is not None else "Open note")
        if self.replyButton.text() != label:
            ui.plain(self.replyButton, label)
        self.replyButton.setVisible(reply.note is not None or reply.again is not None or reply.copy is not None)
        has_bring = reply.restore_rel is not None or reply.restore_video is not None
        bring = "Bring it back" if reply.restore_rel is not None else "Bring back my note"
        if self.bringButton.text() != bring:
            ui.plain(self.bringButton, bring)
        self.bringButton.setVisible(has_bring)
        # Read sits beside Open note, and is the line's main button in a plain folder (first, in the accent colour).
        has_read = reply.note is not None and reply.again is None and self._repo is not None
        read_main = self._folder_mode and has_read
        self._order_reply_buttons(self._folder_mode)
        _tone_button(self.readButton, read_main)
        _tone_button(self.replyButton, not read_main and not has_bring)  # beside Bring back my note, File it anyway is plain
        self.readButton.setVisible(has_read)
        self.replyRow.show()

    def _order_reply_buttons(self, read_first: bool) -> None:
        if read_first == self._read_first:
            return
        self._read_first = read_first
        first, second = (self.readButton, self.replyButton) if read_first else (self.replyButton, self.readButton)
        self._reply_layout.removeWidget(first)
        self._reply_layout.removeWidget(second)
        self._reply_layout.insertWidget(2, first)  # (the bring button is at 1, before both)
        self._reply_layout.insertWidget(3, second)

    def _typing_changed(self, text: str) -> None:
        if not text:
            self._typing_board = None
            self._set_dropping(False)  # emptied: the border is the line colour again
        elif self._typing_board is None:
            self._typing_board = self._board  # the first keystroke or paste: this is what the person is looking at

    def _set_dropping(self, on: bool) -> None:
        """The add box's border is amber from a drop (or a chosen file) until it is submitted or emptied: no overlay,
        no other change on the window. A rule of the box's own over the application's style sheet, in the colour of
        the theme in use."""
        if self.addBox.property("dropping") is on:
            return
        self.addBox.setProperty("dropping", on)
        accent = theme.tokens()["accent"]
        self.addBox.setStyleSheet(f"QLineEdit#addBox {{ border: 1px solid {accent}; }}" if on else "")

    def _type_file(self, path: str, rest: str = "") -> None:
        """Type ``"<path>"`` (always in quotes), then ``rest``, into the add box: amber border, ready for tags and
        Enter."""
        quoted = f'"{QDir.toNativeSeparators(path)}"'
        self.addBox.setText(f"{quoted} {rest}" if rest else quoted)
        self._set_dropping(True)
        self.addBox.setFocus()

    @staticmethod
    def _dragged_files(event) -> list[str]:
        """The files of a drag (their paths as text, Windows separators), or ``[]`` when it holds anything else, a web
        address included. A file URL with a server name is a network path: it is written ``\\\\server\\...`` so that it
        is told apart as text, without any call that would reach that server."""
        data = event.mimeData()
        urls = data.urls() if data.hasUrls() else []
        if not urls or not all(url.isLocalFile() for url in urls):
            return []
        paths = []
        for url in urls:
            path = QDir.toNativeSeparators(url.toLocalFile())
            if url.host() and not progress.is_network_path(path):
                path = "\\\\" + url.host() + "\\" + path.lstrip("\\")
            paths.append(path)
        return paths

    @staticmethod
    def _copy_offered(event) -> bool:
        """Only a copy is taken: the file is read from where it is and never moved, so a drag that offers nothing but
        Move (a source that would delete its file once the drop 'succeeded') is refused."""
        return bool(event.possibleActions() & Qt.DropAction.CopyAction)

    def dragEnterEvent(self, event) -> None:
        if self._dragged_files(event) and self._copy_offered(event):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()  # taken, so that a folder or several files can be refused on the drop
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        self.dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        paths = self._dragged_files(event)
        if not paths or not self._copy_offered(event):
            event.ignore()
        elif any(progress.is_network_path(path) for path in paths):  # as text, before any call that touches the disk
            event.ignore()
            self.show_reply(Reply("bad", progress.NETWORK_REFUSED))
        elif len(paths) != 1 or Path(paths[0]).is_dir():
            event.ignore()
            self.show_reply(Reply("bad", progress.FOLDER_REFUSED))
        else:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            self._type_file(paths[0])
            self.show_reply(Reply("plain", _DROPPED))

    def _drop_file(self, id: int) -> None:
        """Drop file… on a failed link's row: pick the video or audio file and type it with that row's link and tags.
        The row is read by its id now (the list may have moved); Cancel changes nothing."""
        path = _ask_for_file(self)
        if not path:
            return
        if progress.is_network_path(QDir.toNativeSeparators(path)):  # as text: the picker may hand back a share
            self.show_reply(Reply("bad", progress.NETWORK_REFUSED))
            return
        row = next((i for i in self._line.snapshot().failed if i.id == id), None)
        rest = " ".join(part for part in (row.url, row.topic) if part) if row is not None else ""
        self._type_file(path, rest)

    def _add(self) -> None:
        self._set_dropping(False)  # submitted (the empty reply leaves text in the box, so the clear is not enough)
        reply, action = progress.add_reply(self.addBox.text(), self._line, self._blocked, self._box.info()[0],
                                           board=self._typing_board or self._board, drawn=self._board)
        self._typing_board = None  # submitted
        if reply is not None:
            self.show_reply(reply)
        if reply is None or reply.text != _NO_REPLY_CLEAR:
            self.addBox.clear()
        self._draw_lists()  # what was added, removed or put back shows at once
        if action == "quit":
            self.close()

    def _open(self, target: str | Path, failure: str) -> None:
        try:
            self._open_outside(target)
        except (OSError, ValueError):
            self.show_reply(Reply("bad", failure))

    def _open_link(self, url: str) -> None:
        """Open link on a Needs you row: the link as it was added, in the person's browser. The opener takes no ``http://``
        address, so one is asked for as ``https://``. The row stays as it is."""
        scheme, rest = url[:7], url[7:]
        self._open(f"https://{rest}" if scheme.lower() == "http://" else url, "That link could not be opened.")

    def _open_note(self) -> None:
        """The reply line's Open note. The reply may stay on screen long after the worker checked its path, and the folder
        can change in between, so the click goes through the same checked opener as a Filed today row, with the folder and
        the name the reply was shown for."""
        if self._reply_note is None:
            return
        if self._reply_rel is None:  # not a note of the transcripts folder: nothing to open
            self.show_reply(Reply("bad", NOT_IN_FOLDER))
            return
        self._open_filed_note(self._reply_rel, self._reply_folder)

    def _read_reply(self) -> None:
        """The reply line's Read: as Open note, the note of the reply goes through the folder as it is now and the name the
        reply was shown for."""
        if self._reply_note is None:
            return
        if self._reply_rel is None:
            self.show_reply(Reply("bad", NOT_IN_FOLDER))
            return
        self._read_filed_note(self._reply_rel, self._reply_folder, self._reply_filing_id, self._reply_captions)

    def _read_filed_note(self, rel: str, folder: str | None, filing_id: int | None, captions: str | None) -> None:
        """Show a stored note in place of the board. Like ``_open_filed_note`` it reaches the file only through ``note_path``
        (the panel does so again at each click), and a row filed in another transcripts folder is not read at all. Nothing
        opens over the Settings screen or a note already being read. ``filing_id`` and ``captions`` are what the row (or the
        reply) says about the subtitles kept for it."""
        if self._repo is None or (folder is not None and folder != self._repo_key):
            return
        if self._read_page is not None or self._settings_page is not None:
            return
        if note_path(self._repo, rel) is None:
            self.show_reply(Reply("bad", NOT_IN_FOLDER))
            return
        from transcript_shelf.read_screen import ReadScreen  # it uses this module's widgets, so it is imported when needed

        lookup = {} if self._caption_file is None else {"caption_file": self._caption_file}
        page = ReadScreen(self._repo, rel, home=self._home, filing_id=filing_id, captions=captions,
                          open_outside=self._open_outside, narrow=self._narrow,
                          delete=self._delete_hooks(), **lookup)
        page.leave.connect(self._close_read)
        page.deleted.connect(self._deleted_from_read)
        self._read_page = page
        self._stack.addWidget(page)
        self._stack.setCurrentWidget(page)

    def _close_read(self) -> None:
        """Back to the board."""
        page, self._read_page = self._read_page, None
        if page is None:
            return
        handed = page.hand_over()  # a delete still running: the window takes its answer, the panel's timer goes with the panel
        if handed is not None:
            self._jobs_out.append((handed[0], "_delete_ended", (handed[1], handed[2])))
        self._stack.setCurrentIndex(0)
        self._stack.removeWidget(page)
        page.close()
        page.deleteLater()

    # ---- delete and bring back (a study library): jobs on a thread of their own --------------------------------------

    def _delete_thread(self) -> background.Background:
        if self._deletes is None:
            self._deletes = background.Background()
        return self._deletes

    def _delete_hooks(self):
        """What the Read panel deletes with, for the folder as it is now. The jobs hold the folder, the working folder and the
        line (never the window), and reach ``commit`` (a study library) or ``recycle`` (a plain folder, which makes no git call
        and sends the note to the Recycle Bin) through the module as they run."""
        from transcript_shelf import read_screen  # the panel uses this module's widgets, so it is imported when needed

        repo, home, line = self._repo, self._home, self._line
        if self._folder_mode:
            from transcript_shelf import recycle

            return read_screen.DeleteHooks(lambda rel: recycle.folder_facts(repo, rel),
                                           lambda rel: recycle.delete_folder_note(repo, rel), self._delete_thread().submit,
                                           lambda parent, prompt: read_screen.ask_delete(parent, prompt))
        store = line if hasattr(line, "outbox_remove") else None  # (the line on disk holds the outbox)

        def facts(rel: str):
            return library_commit.delete_facts(repo, rel, home=home)

        def delete(rel: str):
            return library_commit.delete_note(repo, rel, store=store, home=home)

        return read_screen.DeleteHooks(facts, delete, self._delete_thread().submit,
                                       lambda parent, prompt: read_screen.ask_delete(parent, prompt))

    def _deleted_from_read(self, done) -> None:
        """A delete the Read panel asked for has ended. Deleted: the note leaves the board, and the reply line says so with
        Bring it back, kept until the person's next action; the worker is asked to send the commit, saying nothing. Not
        deleted: the panel stays, and the reason is on the reply line as well as the panel's footer."""
        if not done.result.ok:
            self.show_reply(Reply("bad", done.result.message))
            return
        self._close_read()
        self._note_deleted(done)

    def _delete_ended(self, ticket: background.Ticket, rel: str, title: str) -> None:
        """The answer of a delete that was still running when its Read panel was closed (``_close_read`` handed it over)."""
        from transcript_shelf.read_screen import DeleteDone

        if ticket.error is not None:
            self.show_reply(Reply("bad", "Not deleted: something went wrong, so nothing was changed. Try again in a moment."))
        elif ticket.result.ok:
            self._note_deleted(DeleteDone(rel, title, ticket.result))
        else:
            self.show_reply(Reply("bad", ticket.result.message))

    def _note_deleted(self, done) -> None:
        """A note was deleted: its filed row leaves the board (kept here, so that bringing the note back puts it on the board
        as it was), the reply line says so with Bring it back, and the worker is asked to send the commit. In a plain folder
        the note is in the Recycle Bin, which is the way back: no button, no row kept, no commit to send."""
        try:
            for row in self._line.filed_remove(done.rel, self._repo_key):
                if not self._folder_mode:
                    self._removed_rows[done.rel] = row
        except Exception:  # the row is only a list entry: the note is deleted whatever the line says
            pass
        if self._folder_mode:
            self.show_reply(Reply("plain", done.result.message))
        else:
            self.show_reply(Reply("plain", done.result.message, restore_rel=done.rel))
            self._box.request_push()
        self._draw_lists()

    def _run_job(self, work: Callable[[], object], done: str, *args: object) -> None:
        """Run ``work`` on the delete thread; when it has finished, ``self.<done>(ticket, *args)`` takes the answer on the
        window's thread (read by the timer)."""
        self._jobs_out.append((self._delete_thread().submit(work), done, args))

    def _poll_jobs(self) -> None:
        out, self._jobs_out = self._jobs_out, []  # (an answer may start another job: it goes on the new list)
        for item in out:
            ticket, done, args = item
            if ticket.done:
                getattr(self, done)(ticket, *args)
            else:
                self._jobs_out.append(item)

    def _bring_back(self) -> None:
        """The reply line's Bring it back (the note's name is known) or Bring back my note (the video is: its note is found in
        the history by what it says). The commit is made on the delete thread; the answer replaces the reply."""
        repo, home = self._repo, self._home
        rel, video = self._reply_restore_rel, self._reply_restore_video
        again, again_file = self._reply_again, self._reply_again_file  # File it anyway, when the reply offered it too
        if repo is None or (rel is None and video is None):
            return
        self.show_reply(Reply("plain", "Bringing it back…"))

        def work() -> tuple[str | None, library_commit.DeleteResult]:
            found = rel if rel is not None else library_commit.find_deletion(repo, video[0], video[1])
            if found is None:
                return None, library_commit.DeleteResult(False, library_commit.NO_SAVED_COPY)
            return found, library_commit.bring_back(repo, found, home=home)

        self._run_job(work, "_brought_back", rel, video, again, again_file)

    def _brought_back(self, ticket: background.Ticket, asked_rel: str | None, asked_video: tuple[str, str] | None,
                      asked_again: tuple[str, str] | None = None, asked_again_file: str | None = None) -> None:
        # A bring back that did not work leaves its buttons on the reply, so there is something to try again with (and File
        # it anyway, where the reply offered it beside Bring back my note).
        again = {"restore_rel": asked_rel, "restore_video": asked_video, "again": asked_again,
                 "again_file": asked_again_file}
        if ticket.error is not None:
            self.show_reply(Reply("bad", "Not brought back: something went wrong, so nothing was changed. Try again in a "
                                  "moment.", **again))
            return
        rel, result = ticket.result
        if rel is None and asked_again is not None:
            # A link pasted again whose note is not in the history: Bring back my note could only fail again, so the reply
            # offers what its words name, File it anyway, alone and as the main button (drawing 22).
            self.show_reply(Reply("ok", result.message, again=asked_again, again_file=asked_again_file))
            return
        if not result.ok or rel is None or self._repo is None:
            self.show_reply(Reply("bad", result.message, **again))
            return
        row = self._removed_rows.pop(rel, None)
        if row is not None:  # filed from here and deleted from here: back on the board with the time it was filed
            try:
                self._line.filed_add(row)
            except Exception:
                pass
        self.show_reply(Reply("ok", result.message, note=self._repo / rel))
        self._box.request_push()
        self._draw_lists()

    def _reply_action(self) -> None:
        """The reply line's button: File it anyway on a deleted video's refusal, Copy folder on Obsidian's not knowing the
        folder, else Open note."""
        if self._reply_again is not None:
            self._file_anyway(*self._reply_again)
        elif self._reply_copy is not None:
            folder = self._reply_copy
            QApplication.clipboard().setText(folder)
            self.show_reply(Reply("plain", progress.OBSIDIAN_COPIED, copy=folder))
        else:
            self._open_note()

    def _file_anyway(self, url: str, topic: str) -> None:
        self._answer(progress.file_anyway_reply(self._line, url, topic, self._box.info()[0],
                                                file_path=self._reply_again_file))

    # ---- the buttons of the lists: each acts on the id of its row, never on a number ---------------------------

    def _answer(self, reply: Reply) -> None:
        self.show_reply(reply)
        self._draw_lists()

    def _act_on_row(self, id: int, reply: Callable[[Line, int], Reply]) -> None:
        """Press Remove, Retry or Clear on a row: the redraw may then send the focus on to the next row, for this id
        only (any other row that goes leaves the focus on the list)."""
        self._acted = id
        try:
            self._answer(reply(self._line, id))
        finally:
            self._acted = None

    def _remove(self, id: int) -> None:
        self._act_on_row(id, progress.remove_reply)

    def _retry(self, id: int) -> None:
        self._act_on_row(id, progress.retry_reply)

    def _clear(self, id: int) -> None:
        self._act_on_row(id, progress.clear_reply)

    # ---- the speech engine's device: Use the processor instead ----------------------------------------------------

    def _offers_processor(self, item) -> bool:
        """A failed row offers the processor when its own record says its last attempt failed because the engine could not be
        used (never read from the words), that attempt ran on the graphics card, the engine runs on the graphics card now,
        and there is a way to switch. The record is the row's, so a restart keeps it, a Retry clears it, and a failure of any
        other kind replaces it."""
        return (self._switcher is not None and self._device_of() == "gpu" and item.failure == ENGINE_FAILURE
                and item.attempted_device == "gpu")

    def _use_processor(self, id: int) -> None:
        """Switch the engine to the processor and, once that has worked, put this one link back with its kept audio. A switch
        that cannot begin (a link is running, or a switch is out) is said and nothing changes."""
        if self._switcher is None:
            return
        run = self._switcher.start("cpu")
        if run.done:  # refused at once, with its reason
            self.show_reply(Reply("bad", run.result.message))
            return
        self.adopt_switch(run, id)

    def adopt_switch(self, run: SwitchRun, retry_id: int | None = None) -> None:
        """Follow ``run`` on the reply line until it ends. When it worked and ``retry_id`` is set, that link goes back into the
        line once (its kept audio is reused: no new download)."""
        self._switch_run, self._switch_retry, self._switch_text = run, retry_id, ""
        self._poll_switch()

    def _poll_switch(self) -> None:
        run = self._switch_run
        if run is None:
            return
        if not run.done:
            text = run.text()
            if text != self._switch_text:  # only a change is drawn
                self._switch_text = text
                self.show_reply(Reply("plain", text))
            return
        self._switch_run = None
        retry_id, self._switch_retry = self._switch_retry, None
        result = run.result
        if not result.ok:
            self.show_reply(Reply("bad", result.message))
            return
        words = result.message
        if retry_id is not None:
            words += " " + progress.retry_reply(self._line, retry_id).text  # (the requeue clears the record: used once)
        self.show_reply(Reply("plain", words))
        self._draw_lists()

    def _retry_all(self) -> None:
        self._answer(progress.retry_all_reply(self._line))

    def _clear_all(self) -> None:
        self._answer(progress.clear_all_reply(self._line))

    def _open_filed_note(self, rel: str, folder: str | None = None) -> None:
        """Open a stored note path. It reaches a file only through ``note_path`` (the shape, no link or junction, a real place
        inside the folder); where that says no the person is told in plain words. A row filed in another transcripts folder
        is not opened at all (its button is off; this is the same answer for any other way in)."""
        if self._repo is None or (folder is not None and folder != self._repo_key):
            return
        path = note_path(self._repo, rel)
        if path is None:
            self.show_reply(Reply("bad", NOT_IN_FOLDER))
            return
        # Plan 4 design D2: in Obsidian when Obsidian knows the folder (as a vault or inside one); in every other case
        # (no Obsidian, an unreadable list, a list without it) in Windows' own app for .md files, exactly as before.
        self._open(progress.note_target(path, progress.obsidian_knows(self._repo)), "That note could not be opened.")

    def _open_obsidian(self) -> None:
        """Open the transcripts folder in Obsidian, which resolves ``obsidian://open?path=`` only inside a vault it already has
        (the folder itself or a vault holding it). When its own vault list is readable and does not hold the folder, nothing is
        opened and the reply says what to
        do in Obsidian; when the list cannot be read the button opens as it always did. (The list is one small local file, read
        here on the window's thread as the button is pressed: no wait worth a background job.)"""
        if self._repo is None:
            return
        if progress.obsidian_knows(self._repo) is False:
            self.show_reply(progress.obsidian_unknown_reply(self._repo))
            return
        self._open(progress.obsidian_url(self._repo), "Obsidian could not be opened.")

    def _open_hand_note(self, rel: str) -> None:
        """Open a note a "Left for you" notice names. Only a note's own path shape is opened (a platform folder, then the
        note), so nothing the notice carries can lead out of the repo; the worker's scan has already checked it."""
        if is_note_path(rel):
            self._open_filed_note(rel)

    def _hand_poll(self) -> None:
        """Show the notes a person deleted or changed by hand and the deleted list's state as notices, and take away the
        ones the worker's last good scan no longer finds. The other notices are not touched."""
        wanted: dict[str, Notice] = {}
        found = None if self._folder_mode else self._box.hand_changes()  # a folder has neither: nothing looks at git
        if found is not None:
            hashes = dict(found.hashes)  # each notice carries the bytes' hash of the notes it names
            for items, make in ((found.deleted, notice_words.hand_deleted_notice),
                                (found.edited, partial(notice_words.hand_edited_notice, hashes=hashes)),
                                (found.renamed, partial(notice_words.hand_renamed_notice, hashes=hashes)),
                                (found.added, partial(notice_words.hand_added_notice, hashes=hashes))):
                if items:
                    notice = make(items)
                    wanted[notice.key] = notice
        if not self._folder_mode and self._box.deleted_list_problem():
            wanted["deleted_list"] = notice_words.deleted_list_notice()
        for key in self.notices.keys():
            if notice_words.is_hand_key(key) and key not in wanted:
                self.notices.clear(key)
        for key, notice in wanted.items():
            self.notices.set(key, notice)

    def _hand_action(self, notice: Notice, action: str) -> None:
        """A button of a hand-change notice (Finish deleting, Bring it back, Save my edit, Bring back the last saved copy). It
        acts on exactly the paths the notice carries, as a background job (the library's git lock can be held by a push for a
        minute or more); one at a time. A plain folder makes no git call, so nothing here starts there."""
        if self._folder_mode or self._repo is None or self._hand_busy:
            return
        working, _refused = _HAND_JOBS[action]
        repo, home, line, key = self._repo, self._home, self._line, self._repo_key
        paths, gone, hashes = notice.paths, notice.gone, notice.hashes
        kind = _HAND_KINDS.get(notice.key, "")  # what the notice says it is: the commit and the reply say the same
        store = line if hasattr(line, "outbox_remove") else None  # (the line on disk holds the outbox)
        self._hand_busy = True
        self.show_reply(Reply("plain", working))

        def filed_paths():
            return line.filed_rels(key) if hasattr(line, "filed_rels") else ()

        def work():
            try:
                filed = filed_paths()  # what the notice's own scan was given (the click looks the same way)
            except Exception:
                filed = ()
            if action == "hand_finish":
                result = library_commit.finish_hand_delete(repo, paths, home=home, store=store, filed=filed)
            elif action == "hand_bring_back":
                result = library_commit.restore_hand_deleted(repo, paths, home=home, store=store, filed=filed)
            elif action == "hand_save":
                result = library_commit.save_hand_edit(repo, paths, home=home, store=store, gone=gone, hashes=hashes,
                                                       kind=kind)
            else:
                result = library_commit.restore_deleted_list(repo, home=home, store=store)
            # What the worker's next look would find, read now, so the notice that was acted on goes (or the rest come next).
            # The action is done by now: a look that fails (the line's file busy) is only the next look's to make, and must
            # never turn into "nothing was changed".
            try:
                pending = store.outbox_pending() if store is not None else ()
                scan = (library_commit.hand_changes(repo, pending=pending, filed=filed_paths()), read_deleted(repo).problem)
            except Exception:
                scan = None
            return result, scan

        self._run_job(work, "_hand_done", action, paths)

    def _hand_done(self, ticket: background.Ticket, action: str, paths: tuple[str, ...]) -> None:
        self._hand_busy = False
        if ticket.error is not None:
            self.show_reply(Reply("bad", f"{_HAND_JOBS[action][1]}: something went wrong, so nothing was changed. Try again "
                                  "in a moment."))
            return
        result, scan = ticket.result
        if scan is not None:
            changes, list_problem = scan
            if changes.problem is None:
                self._box.set_hand_changes(changes)
            self._box.set_deleted_list_problem(list_problem)
        if result.ok and action == "hand_finish":
            for rel in paths:  # the note is deleted: it leaves the board's list too
                try:
                    self._line.filed_remove(rel, self._repo_key)
                except Exception:  # the row is only a list entry
                    pass
        if result.ok and action in ("hand_finish", "hand_save"):
            self._box.request_push()  # a commit was made: the worker sends it, saying nothing
        self.show_reply(Reply("ok" if result.ok else "bad", result.message))
        self._hand_poll()
        self._draw_lists()

    # ---- the phone inbox and the key reminder ----------------------------------------------------------------------

    def check_inbox_now(self) -> None:
        """Ask for a check of the phone inbox at once (Check now; also for the setup panels). One at a time: a request made
        while a check is out runs when it finishes. Nothing happens with no phone parts."""
        if self._inbox is None:
            return
        self._inbox.trigger()
        self._inbox_poll()

    def _inbox_poll(self) -> None:
        """Run what the inbox is due, and draw what it found. A link running or waiting that is no longer there (the line
        emptied) asks for a check: the worker is idle, and shares may have come in."""
        if self._inbox is None:
            return
        snapshot = self._line.snapshot()
        busy = snapshot.current is not None or bool(snapshot.waiting)
        if self._line_was_busy and not busy:
            self._inbox.trigger()
        self._line_was_busy = busy
        outcome = self._inbox.poll(self._clock())
        if outcome is not None:
            self._phone_checked(outcome)

    def _phone_checked(self, outcome: Outcome) -> None:
        """What a finished check says on the screen. No inbox or no key: no phone parts at all. A problem listing: its notice
        (one at a time), which the next check that lists clears. Items with no link, and issues not made by the inbox's
        owner or team: one combined notice for each kind."""
        found = outcome.collected
        refused = found is not None and found.problem == "refused"
        newly_refused = refused and not self._phone_was_refused
        self._phone_was_refused = refused
        if newly_refused:
            self._tell_phone_refused()
        if not outcome.route or not outcome.key or found is None:
            self._phone_words = ""
            self._phone_route = False
            for key in _ITEM_NOTICES:
                self._item_latest[key] = []
                self._item_named[key] = []
            for key in self.notices.keys():
                if notice_words.is_phone_key(key):
                    self.notices.clear(key)
            return
        self._phone_route = True
        if found.problem in (None, "cant_close"):
            self._phone_listed += 1  # the list was read (a "cant_close" check also collected what it found)
        if found.problem is not None:
            problem = notice_words.phone_notice(found.problem, outcome.inbox)
            self._phone_words = problem.text  # the setup pages say the same words under Check now
            self.notices.set("phone", problem)
            if found.problem != "cant_close":  # the list was not read: what the last one said stands
                return
        else:
            self._phone_words = ""
            self.notices.clear("phone")
        self._item_latest["phone:nolink"] = list(found.skipped)
        self._item_latest["phone:outsider"] = list(found.outsiders)
        for key in _ITEM_NOTICES:
            self._show_items(key)

    def _tell_phone_refused(self) -> None:
        """The one tray notification for a laptop key that has newly been refused (the notice on the board stands as well).
        The same path and the same rule as the other notifications: none while the window is in front, none with no tray."""
        if self._tray is None:
            return
        event = PhoneRefused()
        if self._notifier.should_notify(event, self._window_active()):
            self._tray.popup(*self._notifier.words(event))

    def _show_items(self, key: str) -> None:
        """One combined notice for the items of the latest list that was read, less those the person dismissed (kept for
        the session, so an item that leaves a short list and comes back is not said again). An item that is not in the list
        has no part in it; a dismissal took only the three the notice named, so the rest come next."""
        showing = [item for item in self._item_latest[key] if item[0] not in self._item_hidden[key]]
        if not showing:
            self._item_named[key] = []
            self.notices.clear(key)
            return
        build = notice_words.no_link_notice if key == "phone:nolink" else notice_words.outsider_notice
        self._item_named[key] = notice_words.named_numbers(showing)
        self.notices.set(key, build(showing))

    def _reminder_poll(self) -> None:
        """The key reminder, from 14 days before the expiry date in the settings (kept up to date: it changes at local
        midnight, and with a Save that renews the date). It does not depend on the inbox being set."""
        found = self._key_reminder()
        if found is None:
            self.notices.clear("keys")
        else:
            self.notices.set("keys", found)

    # ---- drawing what the worker left in the box and the line ------------------------------------------------

    def closeEvent(self, event) -> None:
        if not self._closing:
            choice = self._close_choice()
            if choice == "cancel":
                event.ignore()
                return
            if choice in ("keep", "hide"):
                event.ignore()
                self._hide_to_tray(closed=choice == "hide")
                return
            if self._settings_page is not None and not self._settings_page.confirm_leave():
                event.ignore()  # unsaved settings, and the person chose to go on editing
                return
            self._shut_down()
        super().closeEvent(event)

    def _poll(self) -> None:
        replies = self._box.take_replies()
        if replies:  # the last one, but a refusal with its File it anyway is not lost to plain replies after it
            chosen = next((r for r in reversed(replies) if r.again is not None), replies[-1])
            if not (self._reply_kept and chosen.again is None):  # the line that says a note was deleted is kept (D4)
                self.show_reply(chosen)
        self._poll_jobs()
        self._poll_switch()
        self._poll_conversion()
        stuck = self._box.take_stuck()  # taken once: the board's notice and the tray both get it
        if stuck:
            self.notices.set("stuck", notice_words.stuck_notice())
        backup = self._backup_state()
        backup_notice = notice_words.backup_notice(backup, self._repo)
        if backup_notice is None:
            self.notices.clear("backup")
        else:
            self.notices.set("backup", backup_notice)
        self._hand_poll()
        self._inbox_poll()
        self._reminder_poll()
        self._draw_now()
        self._draw_lists()
        self._draw_since(backup)
        self._tray_poll(stuck)

    def _backup_state(self) -> BackupState:
        """What the worker last said of the backup; in a plain folder there is none, whatever the box holds."""
        return _NO_BACKUP if self._folder_mode else self._box.backup()

    def _draw_since(self, backup) -> None:
        """The heading's counts (or, narrow, the counts line): filed since the last open, what needs you and what
        waits now, and the backup."""
        from_phone = (self._line.received_since(notice_words.since_start(self._last_open)) if self._phone_route else None)
        since = notice_words.count_since(self._last_open, self._line, len(self._board.waiting),
                                         len(self._board.failed), self.notices.count("ERROR"), backup, from_phone)
        now = self._wall()
        tip = notice_words.since_tip(self._last_open, now)
        if self.sinceChips.toolTip() != tip:
            self.sinceChips.setToolTip(tip)  # the tool's own words and a time: no outside text
        shown = set()
        for key, number, word, danger in notice_words.count_chips(since):
            tone = "danger" if danger else "quiet" if key == "needYou" else "plain"
            self._count_chips[key].set(number, word, tone)
            self._count_chips[key].show()
            shown.add(key)
        for key, chip in self._count_chips.items():
            if key not in shown:
                chip.hide()
        self.backupChip.set(notice_words.backup_chip(backup))
        lead, need, rest, sentence = notice_words.narrow_words(since, self._last_open, now)
        _set_text(self.sinceLead, lead)
        _set_text(self.sinceNeed, need)
        _set_property(self.sinceNeed, "tone", "danger" if since.need_you else "muted")
        _set_text(self.sinceRest, rest)
        _set_text(self.sinceBackupText, sentence)
        self.sinceBackupText.setVisible(bool(sentence))

    def _set_chips(self, names: tuple[str, ...]) -> None:
        """Build the chip row from ``names`` (``chip0``, ``chip1``, ...), replacing the chips there were."""
        for chip in self._chips:
            self._chip_layout.removeWidget(chip)
            chip.setParent(None)  # no longer a child, so it is not found by name while it waits to be deleted
            chip.deleteLater()
        self._chips = [_Chip(f"chip{i}", name) for i, name in enumerate(names)]
        self._chip_names = names
        for chip in self._chips:
            self._chip_layout.addWidget(chip)

    def _draw_now(self) -> None:
        view = progress.now_view(self._box.get(), self._box.info(), self._clock(), self._blocked)
        if view.detail == progress.IDLE and self._phone_route:  # idle, and shares from the phone are being collected
            view = dataclasses.replace(view, detail=progress.IDLE_PHONE)
        running = view.active is not None
        if view.chips and view.chips != self._chip_names:  # idle has no chips: the row is left as it was
            self._set_chips(view.chips)
        for index, chip in enumerate(self._chips):
            state = "waiting" if not running or index > view.active else "active" if index == view.active else "done"
            _set_property(chip, "state", state)
        narrow = self._narrow
        # Narrow, Now is short: "NOW · TRANSCRIBE" with the percentage (or how far) on the right, the title, the bar.
        _set_text(self.nowLabel, f"NOW · {self._chip_names[view.active]}" if narrow and running else "NOW")
        self.nowChips.setVisible(running and not narrow)
        self._info_row.setVisible(running)
        self.nowSite.setVisible(not narrow)
        _set_text(self.nowElapsed, (view.percent or view.detail) if narrow and running else view.elapsed)
        _set_text(self.nowSite, view.site)
        _set_text(self.nowTitle, view.title)
        if view.title != self._now_tip:  # set only when it changes, so a tooltip being shown is not reset
            self._now_tip = view.title
            if view.title:
                ui.tip(self.nowTitle, view.title)
            else:
                self.nowTitle.setToolTip("")
        has_bar = view.fraction is not None
        self.nowBar.set_fraction(view.fraction)
        self._bar_row.setVisible(has_bar)
        self.nowPercent.setVisible(has_bar and not narrow)
        _set_text(self.nowPercent, view.percent)
        _set_text(self.nowDetail, view.detail)
        self.nowDetail.setFont(theme.mono(12) if running else theme.sans(13))
        self._detail_row.setVisible(not (narrow and running))  # idle, the sentence still shows on a narrow window
        self._detail_layout.setContentsMargins(0, 6 if has_bar else 12 if running else 10, 0, 0)
        self._draw_tag()

    def _draw_lists(self) -> None:
        """Read the line once and draw the three lists; each is rebuilt only when what it shows has changed."""
        current = progress.board(self._line.snapshot())
        self._board = current
        self._draw_waiting(current.waiting)
        self._draw_needs(current.failed, len(current.waiting))
        self._draw_filed()

    def _draw_waiting(self, numbered: list) -> None:
        box = self._waiting
        shown = [(n, item.id, progress.row_title(item), progress.row_sub(item)) for n, item in numbered]
        box.set_header(f"WAITING {len(shown)}")
        _set_text(self._tabs["waiting"], f"WAITING {len(shown)}")
        if shown == box.signature:
            return
        box.signature = shown
        slot = _slot_width(len(shown))
        box.set_rows([self._waiting_row(n, id, title, sub, slot) for n, id, title, sub in shown], self._acted)

    def _waiting_row(self, number: int, id: int, title_text: str, sub_text: str, slot: int) -> QFrame:
        row = QFrame()
        row.setObjectName("waitingRow")
        row.setProperty("rowKey", id)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)
        digits = _label("rowNumber", theme.mono(12))
        digits.setFixedWidth(slot)
        ui.plain(digits, str(number))
        layout.addWidget(digits, 0, Qt.AlignmentFlag.AlignVCenter)
        middle = QVBoxLayout()
        middle.setSpacing(2)
        title = _ElidedLabel("rowTitle", theme.sans(13))
        ui.plain(title, title_text)
        ui.tip(title, title_text)
        sub = _ElidedLabel("rowSub", theme.mono(12))
        ui.plain(sub, sub_text)
        ui.tip(sub, sub_text)
        middle.addWidget(title)
        middle.addWidget(sub)
        layout.addLayout(middle, 1)
        remove = _outlined_button("removeButton", "Remove")
        remove.setAccessibleName(f"Remove number {number}")
        remove.clicked.connect(lambda _checked=False, id=id: self._remove(id))
        layout.addWidget(remove, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _draw_needs(self, numbered: list, waiting_count: int) -> None:
        box = self._needs
        snapshot = self._line.snapshot()
        now = progress.board(snapshot)
        shown = [(n, item.id, progress.row_title(item), progress.site_for(item),
                  progress.STEP_TAGS.get(item.step, ""), item.message,
                  item.step == "download" and item.file_path is None,  # Drop file… only on a link's download failure
                  progress.file_note(item, now, snapshot.current),
                  self._offers_processor(item), item.url) for n, item in numbered]
        box.set_header(f"NEEDS YOU {len(shown)}", danger=bool(shown))
        _set_text(self._tabs["needs"], f"NEEDS YOU {len(shown)}")
        _set_property(self._tabs["needs"], "tone", "danger" if shown else "muted")
        many = len(shown) > 1
        self.retryAllButton.setVisible(many)
        self.clearAllButton.setVisible(many)
        if many != self._many_failed:
            self._many_failed = many
            self._show_lists()
        if shown == box.signature:
            return
        box.signature = shown
        slot = _slot_width(waiting_count + len(shown))
        box.set_rows([self._needs_row(*each, slot) for each in shown], self._acted)

    def _needs_row(self, number: int, id: int, title_text: str, site_text: str, step_tag: str, reason_text: str,
                   can_drop_file: bool, file_note_text: str, can_use_processor: bool, url: str, slot: int) -> QFrame:
        row = QFrame()
        row.setObjectName("needsRow")
        row.setProperty("rowKey", id)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(12, 8, 12, 10)
        layout.setSpacing(10)
        digits = _label("rowNumber", theme.mono(12))
        digits.setProperty("tone", "danger")
        digits.setFixedWidth(slot)
        digits.setContentsMargins(0, 1, 0, 0)
        ui.plain(digits, str(number))
        layout.addWidget(digits, 0, Qt.AlignmentFlag.AlignTop)
        right = QVBoxLayout()
        right.setSpacing(0)
        title = _ElidedLabel("rowTitle", theme.sans(13))
        ui.plain(title, title_text)
        ui.tip(title, title_text)
        right.addWidget(title)
        right.addSpacing(3)
        site_row = QHBoxLayout()
        site_row.setSpacing(6)
        site = _ElidedLabel("rowSite", theme.mono(12))
        ui.plain(site, site_text)
        ui.tip(site, site_text)
        tag = _label("stepTag", theme.mono(10.5, spacing_em=0.06))
        tag.setFixedHeight(17)
        tag.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        tag.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ui.plain(tag, step_tag)
        if not step_tag:
            tag.hide()  # a step with no tag shows none (never ``setVisible(True)`` before it has a parent: that
            #             would open it as a window of its own)
        site_row.addWidget(site)
        site_row.addWidget(tag)
        site_row.addStretch(1)
        right.addLayout(site_row)
        right.addSpacing(3)
        reason = _label("rowReason", theme.sans(13), wrap=True)
        ui.plain(reason, reason_text)
        ui.tip(reason, reason_text)
        right.addWidget(reason)
        if file_note_text:  # a file that came with this link is in the line: the row leaves once it is filed
            note = _label("rowFileNote", theme.mono(12), wrap=True)
            note.setStyleSheet(f"color: {theme.tokens()['muted']};")  # muted, as the rows' other small notes
            ui.plain(note, file_note_text)
            right.addSpacing(3)
            right.addWidget(note)
        right.addSpacing(8)
        buttons = _FlowLayout(hspacing=6, vspacing=6)  # a column too narrow for them all puts the rest on a second line
        buttons.setContentsMargins(0, 0, 0, 0)
        retry = _outlined_button("retryButton", "Retry", accent=True)
        retry.setAccessibleName(f"Retry number {number}")
        retry.clicked.connect(lambda _checked=False, id=id: self._retry(id))
        drop = _outlined_button("dropFileButton", "Drop file…")
        drop.setAccessibleName(f"Drop file for number {number}")
        drop.clicked.connect(lambda _checked=False, id=id: self._drop_file(id))
        if not can_drop_file:
            drop.hide()  # (never ``setVisible(True)`` before it has a parent: that would open it as a window)
        clear = _outlined_button("clearButton", "Clear")
        clear.setAccessibleName(f"Clear number {number}")
        clear.clicked.connect(lambda _checked=False, id=id: self._clear(id))
        use = None
        if can_use_processor:  # made only for a row that offers it, so no other row gains a hidden button
            use = _outlined_button("useProcessorButton", "Use the processor instead")
            use.setAccessibleName(f"Use the processor instead for number {number}")
            use.clicked.connect(lambda _checked=False, id=id: self._use_processor(id))
        link = None
        if url:  # a dropped file with no link has nothing to open
            link = _outlined_button("openLinkButton", "Open link")
            link.setAccessibleName(f"Open link number {number}")
            link.clicked.connect(lambda _checked=False, url=url: self._open_link(url))
        for each in (retry, use, drop, link, clear):
            if each is not None:
                buttons.addWidget(each)
        right.addLayout(buttons)
        layout.addLayout(right, 1)
        return row

    def _draw_filed(self) -> None:
        now = self._wall()
        notes = self._line.filed_today(now)
        # A newly filed row adds its tags to what the popup offers (sorted, unique); the repo is not scanned again.
        key = [(n.rel, n.filed_at) for n in notes]
        if key != self._filed_key:
            self._filed_key = key
            known = set(self._tags)
            new = {tag for n in notes for tag in n.tags} - known
            if new:
                self._tags = sorted(known | new)
        # ``filing_id`` and ``captions`` are the row's own names for the subtitles kept (Task 24, the caption store's half).
        shown = [(n.rel, n.title, progress.site_name(n.platform), tuple(n.tags), progress.age_text(now - n.filed_at),
                  n.folder, getattr(n, "filing_id", None), getattr(n, "captions", None)) for n in notes]
        box = self._filed
        box.set_header(f"FILED TODAY {len(shown)}")
        _set_text(self._tabs["filed"], f"FILED {len(shown)}")
        if shown == box.signature:
            return
        box.signature = shown
        box.set_rows([self._filed_row(*each) for each in shown])

    def _filed_row(self, rel: str, title_text: str, site: str, tags: tuple[str, ...], age: str,
                   folder: str | None = None, filing_id: int | None = None, captions: str | None = None) -> QFrame:
        row = QFrame()
        row.setObjectName("filedRow")
        row.setProperty("rowKey", rel)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)
        layout.addWidget(_Tick(), 0, Qt.AlignmentFlag.AlignVCenter)
        middle = QVBoxLayout()
        middle.setSpacing(2)
        title = _ElidedLabel("filedTitle", theme.sans(13))
        ui.plain(title, title_text)
        ui.tip(title, title_text)
        meta_text = site + (f" · {', '.join(tags)}" if tags else "")
        meta = _ElidedLabel("filedMeta", theme.mono(12))
        ui.plain(meta, meta_text)
        ui.tip(meta, meta_text)
        middle.addWidget(title)
        middle.addWidget(meta)
        layout.addLayout(middle, 1)
        age_label = _label("filedAge", theme.mono(12))
        ui.plain(age_label, age)
        layout.addWidget(age_label, 0, Qt.AlignmentFlag.AlignVCenter)
        open_note = _outlined_button("openNoteButton", "Open note")
        open_note.setAccessibleName(f"Open note: {title_text}")
        if self._repo is None:
            open_note.hide()  # nothing to open it in (and never ``setVisible(True)`` before it has a parent)
        elif folder is not None and folder != self._repo_key:
            open_note.setEnabled(False)  # filed in a folder that is not the transcripts folder now: its path means nothing here
            open_note.setToolTip(OTHER_FOLDER_TIP)
        open_note.clicked.connect(lambda _checked=False, rel=rel, folder=folder: self._open_filed_note(rel, folder))
        # Read beside Open note: the main button, first, in a plain folder. Off, with the same words, for a row filed in
        # another transcripts folder.
        read = _outlined_button("readNoteButton", "Read", accent=self._folder_mode)
        read.setAccessibleName(f"Read: {title_text}")
        if self._repo is None:
            read.hide()
        elif folder is not None and folder != self._repo_key:
            read.setEnabled(False)
            read.setToolTip(OTHER_FOLDER_TIP)
        read.clicked.connect(lambda _checked=False, rel=rel, folder=folder, fid=filing_id, kept=captions:
                             self._read_filed_note(rel, folder, fid, kept))
        for each in ((read, open_note) if self._folder_mode else (open_note, read)):
            layout.addWidget(each, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    # ---- the tray, the close question and quitting (Task 9) --------------------------------------------------
    # The defaults are class attributes, so a window made without ``attach_tray`` (and the first ``_poll`` of the
    # constructor, which runs before it) closes and quits the way it always did.

    _tray: TrayIcon | None = None
    _notifier: Notifier | None = None
    _watcher: Watcher | None = None
    _quitting: threading.Event | None = None
    _quit_app: Callable[[], None] | None = None
    _closing = False  # the window has decided to quit: its closing is no longer asked about
    _asking = False  # the close question is on screen
    _from_tray = False  # the close under way is the tray's Quit, not the window's own close

    def attach_tray(self, tray: TrayIcon | None, notifier: Notifier, quitting: threading.Event | None,
                    quit_app: Callable[[], None]) -> None:
        """Give the window its tray (None when the system has none: then closing never asks, there being nowhere to
        keep working), the event the worker looks at once the app is quitting, and the way to end the app."""
        self._tray, self._notifier, self._quitting, self._quit_app = tray, notifier, quitting, quit_app
        if tray is not None:
            self._watcher = Watcher(self._line.filed_since)
            tray.openRequested.connect(self._surface)
            tray.quitRequested.connect(self.request_quit)
            tray.notificationClicked.connect(self.open_at)
        self._tray_poll()

    def _tray_poll(self, stuck: bool = False) -> None:
        """Last in every poll: the tray's icon and words, and the notifications that are now due. ``stuck`` is the
        box's ``take_stuck()`` of this poll, taken by ``_poll`` (it can be taken only once)."""
        tray = self._tray
        if tray is None:
            return
        snapshot = self._line.snapshot()
        blocked = self._blocked
        tray.set_state(tray_state(snapshot, blocked), status_line(snapshot, self._box.get(), blocked))
        events = self._watcher.update(snapshot, blocked, self._backup_state().state, self._clock(), self._wall(),
                                      stuck)
        for event in events:
            if self._notifier.should_notify(event, self._window_active()):
                tray.popup(*self._notifier.words(event))

    def _window_active(self) -> bool:
        """The window is in front of the person: shown, not minimised and the active window."""
        return self.isVisible() and not self.isMinimized() and self.isActiveWindow()

    def _surface(self) -> None:
        """Show the window and bring it to the front, from hidden (in the tray) or minimised."""
        QApplication.setQuitOnLastWindowClosed(True)  # off only while hidden, so the tray keeps the app alive
        if self.isMinimized():
            self.showNormal()
        elif not self.isVisible():
            self.show()
        self.raise_()
        self.activateWindow()

    def open_at(self, target: str) -> None:
        """A click on a notification: the window, with the board in front (a note being read is closed first, for any target:
        what the notice promised is on the board, not behind it), at the part that needs you when ``target`` is ``"needs"``
        (the NEEDS YOU tab when narrow; the Needs you list scrolled to its top when wide)."""
        self._surface()
        self._close_read()
        if target == "needs":
            if self._narrow:
                self._select_tab("needs")
            else:
                self._needs.scroll.verticalScrollBar().setValue(0)

    def request_quit(self) -> None:
        """The tray's Quit: asks while links run or wait, else quits, whatever closing the window does (the tray is
        where an app kept running is quit from)."""
        self._from_tray = True
        try:
            self.close()
        finally:
            self._from_tray = False

    @staticmethod
    def _session_ending() -> bool:
        """Windows is ending the session: Qt then closes every visible window, and one that ignores its close cancels the
        shutdown or sign-out, so closing quits cleanly then, without hiding or asking."""
        application = QApplication.instance()
        return application is not None and application.isSavingSession()

    def _close_to(self) -> str:
        """What closing the window does as the settings say now (a save reaches it): ``"tray"``, the default also when the
        settings cannot be read, or ``"quit"``."""
        settings = self._settings_now()
        return settings.close_to if settings is not None else "tray"

    def _close_choice(self) -> str:
        """What closing does now: ``"hide"`` (the window's own close with the tray setting: the app keeps running),
        ``"quit"``, or what the person answers while links run or wait: ``"keep"``, ``"quit"`` or ``"cancel"``. With no
        tray there is nowhere to keep running, so it quits."""
        if self._tray is None:
            return "quit"
        if self._session_ending():  # Windows is shutting down or signing out: a refused close would cancel it
            return "quit"
        if self._asking:  # a second close while the question is up (the tray's Quit): the first one is answered
            return "cancel"
        if not self._from_tray and self._close_to() == "tray":
            return "hide"
        try:
            snapshot = self._line.snapshot()
        except Exception:  # a line that cannot be read must never stop the window closing
            return "quit"
        if not is_busy(snapshot, self._blocked):
            return "quit"
        self._asking = True
        try:
            return self._ask_close(1 if snapshot.current is not None else 0, len(snapshot.waiting))
        finally:
            self._asking = False

    def _ask_close(self, running: int, waiting: int) -> str:
        question = CloseQuestion(running, waiting, self if self.isVisible() else None)
        question.exec()
        return question.choice

    def _hide_to_tray(self, closed: bool = False) -> None:
        """Keep working in the tray: the window goes, the app stays (and keeps watching the line and the phone inbox).
        The person is told at most once per hide, and only when the window was showing and now is not (Keep working
        chosen again from the tray's Quit, with the window already hidden, says nothing more). ``closed``: the window's
        own close with the tray setting, which tells where the app went the first time ever (the line's ``told_tray``),
        and after that "Still working" only while links run or wait; Keep working from the question says "Still working"."""
        QApplication.setQuitOnLastWindowClosed(False)
        was_showing = self.isVisible()
        self.hide()
        if not was_showing:
            return
        event: object = StillWorking()
        if closed:
            if not self._told_tray():
                event = InTray()
            elif not self._busy_now():
                return
        if self._notifier.should_notify(event, self._window_active()):
            self._tray.popup(*self._notifier.words(event))
            if isinstance(event, InTray):
                try:
                    self._line.meta_set(_TOLD_TRAY, "1")
                except Exception:  # a line that cannot be written tells it again next time: harmless
                    pass

    def _told_tray(self) -> bool:
        try:
            return self._line.meta_get(_TOLD_TRAY) == "1"
        except Exception:  # a line that cannot be read: say nothing rather than tell it at every close
            return True

    def _busy_now(self) -> bool:
        try:
            return is_busy(self._line.snapshot(), self._blocked)
        except Exception:
            return False

    def end_with_the_app(self) -> None:
        """The app is ending without the window's own quit (Windows ending the session, often with the window hidden in
        the tray): the same clean close as Quit, the app being on its way out already. Nothing more after a quit."""
        if not self._closing:
            self._shut_down(end_app=False)

    def _shut_down(self, end_app: bool = True) -> None:
        """Quit now, or an idle close: the worker is told first (it then records nothing and takes nothing), the
        running link goes back to the front of the line, not counted as a stop, the close is marked clean, and the
        app ends (which ends every program it started) unless ``end_app`` is False (it is ending already)."""
        self._closing = True
        self._timer.stop()
        if self._quitting is not None:
            self._quitting.set()
        try:
            running = self._line.snapshot().current
            if running is not None:
                self._line.put_back(running.id)
        except Exception:  # whatever cannot be written is recovered as a stop at the next open
            pass
        try:
            notice_words.mark_closed_cleanly(self._line)  # the next open then does not say "closed unexpectedly"
        except Exception:  # a line that cannot be written must never stop the window closing
            pass
        if self._tray is not None:
            self._tray.hide()
        if end_app and self._quit_app is not None:
            self._quit_app()

    def _draw_tag(self) -> None:
        """The tag on Now while the link running now was started again after a stop; right of NOW, or in a row of its
        own under it when narrow."""
        current = self._line.snapshot().current
        shown = current is not None and current.interrupted >= 1
        tag = self.nowTag
        in_row = self._tag_row.indexOf(tag) >= 0
        if self._narrow and not in_row:
            self._now_top.removeWidget(tag)
            self._tag_row.insertWidget(0, tag)
        elif not self._narrow and in_row:
            self._tag_row.removeWidget(tag)
            self._now_top.insertWidget(1, tag)
        self._tag_row.setContentsMargins(0, 8 if shown and self._narrow else 0, 0, 0)
        if shown != self._tag_shown:
            self._tag_shown = shown
            tag.setVisible(shown)
