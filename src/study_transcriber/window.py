"""The main window: the add box, the reply line, Now (what is running) and Filed today.

Only the Qt main thread touches a widget. The worker reaches the window through the ``ProgressBox`` alone; a
``QTimer`` reads the box every ``poll_ms`` and draws what it finds, and the window never waits on the worker.
Every piece of outside text (titles, links, sites, tags, replies, notice words) is set through ``ui.plain`` and
its tooltip through ``ui.tip``, so markup in a title is shown as the characters it is.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout,
    QWidget,
)

from study_transcriber import progress, theme, ui
from study_transcriber.line import Line
from study_transcriber.progress import Filed, ProgressBox, Reply

_BAR_BLOCKS = 48
_BAR_GAP = 3
_NO_REPLY_CLEAR = "Paste a link first."  # the one reply that leaves the typed text in the box
_ERROR_NOTE = "Links you add or share are kept, and start once this is fixed."


@dataclass(frozen=True)
class StartNotice:  # Task 8's notices.py replaces it
    level: str  # "ERROR", "WARN" or "INFO"
    text: str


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


class BlockBar(QWidget):
    """The progress bar of blocks: done blocks, one brighter leading block, then the empty ones."""

    def __init__(self, count: int = _BAR_BLOCKS) -> None:
        super().__init__()
        self.setObjectName("nowBar")
        self._count = count
        self._fraction: float | None = None
        self.setFixedHeight(10)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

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


class MainWindow(QMainWindow):
    def __init__(self, line: Line, box: ProgressBox, notices: list[StartNotice], blocked: bool,
                 open_outside: Callable[[str | Path], None], clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, poll_ms: int = 250) -> None:
        super().__init__()
        self._line = line
        self._box = box
        self._blocked = blocked
        self._open_outside = open_outside
        self._clock = clock
        self._wall = wall
        self._reply_note: Path | None = None
        self._now_tip = ""
        self._filed_signature: list | None = None
        self._filed_rows: list[QFrame] = []

        self.setWindowTitle("Transcriber")
        self.resize(1040, 760)
        self.setMinimumSize(720, 520)
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_heading())
        root.addWidget(self._build_reply_row())
        body = QVBoxLayout()
        body.setContentsMargins(16, 14, 16, 14)
        body.setSpacing(12)
        body.addWidget(self._build_notices(notices))
        body.addWidget(self._build_now())
        body.addWidget(self._build_filed(), 1)
        root.addLayout(body, 1)

        self._timer = QTimer(self)
        self._timer.setInterval(poll_ms)
        self._timer.timeout.connect(self._poll)
        self._timer.start()
        self._poll()

    # ---- building ------------------------------------------------------------------------------------------

    def _build_heading(self) -> QFrame:
        heading = QFrame()
        heading.setObjectName("heading")
        row = QHBoxLayout(heading)
        row.setContentsMargins(16, 10, 16, 10)
        row.setSpacing(8)
        self.addBox = QLineEdit()
        self.addBox.setObjectName("addBox")
        self.addBox.setAccessibleName("Link or video file")
        self.addBox.setPlaceholderText("Paste a link, then tags")
        self.addBox.setFont(theme.sans(13))
        self.addBox.setFixedHeight(34)
        self.addBox.returnPressed.connect(self._add)
        self.addButton = QPushButton()
        self.addButton.setObjectName("addButton")
        ui.plain(self.addButton, "Add")
        self.addButton.setFont(theme.sans(13, QFont.Weight.Medium))
        self.addButton.setFixedHeight(34)
        self.addButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.addButton.clicked.connect(self._add)
        row.addWidget(self.addBox, 1)
        row.addWidget(self.addButton)
        return heading

    def _build_reply_row(self) -> QFrame:
        self.replyRow = QFrame()
        self.replyRow.setObjectName("replyRow")
        self.replyRow.setMinimumHeight(35)
        row = QHBoxLayout(self.replyRow)
        row.setContentsMargins(16, 5, 16, 5)
        row.setSpacing(10)
        self.replyLine = _ElidedLabel("replyLine", theme.mono(12))
        self.replyLine.setProperty("kind", "plain")
        self.replyButton = QPushButton()
        self.replyButton.setObjectName("replyButton")
        ui.plain(self.replyButton, "Open note")
        self.replyButton.setFont(theme.sans(12, QFont.Weight.Medium))
        self.replyButton.setFixedHeight(24)
        self.replyButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.replyButton.clicked.connect(self._open_note)
        self.replyButton.hide()
        row.addWidget(self.replyLine)
        row.addWidget(self.replyButton)
        row.addStretch(1)
        self.replyRow.hide()  # hidden until there is a reply
        return self.replyRow

    def _build_notices(self, notices: list[StartNotice]) -> QWidget:
        self.notices = QWidget()
        self.notices.setObjectName("notices")
        column = QVBoxLayout(self.notices)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        for notice in notices:
            column.addWidget(self._notice_box(notice))
        self.notices.setVisible(bool(notices))
        return self.notices

    def _notice_box(self, notice: StartNotice) -> QFrame:
        box = QFrame()
        box.setObjectName("notice")
        box.setProperty("level", notice.level)
        row = QHBoxLayout(box)
        row.setContentsMargins(12, 12, 12, 12)
        row.setSpacing(8)
        tag = _label("noticeTag", theme.mono(11, QFont.Weight.Medium))
        tag.setProperty("level", notice.level)
        tag.setFixedWidth(52)
        ui.plain(tag, notice.level)
        row.addWidget(tag, 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(8)
        text = _label("noticeText", theme.sans(13), wrap=True)
        ui.plain(text, notice.text)
        column.addWidget(text)
        if notice.level == "ERROR":
            note = _label("noticeNote", theme.sans(12), wrap=True)
            ui.plain(note, _ERROR_NOTE)
            column.addWidget(note)
        row.addLayout(column, 1)
        return box

    def _build_now(self) -> QFrame:
        self.nowPanel = QFrame()
        self.nowPanel.setObjectName("nowPanel")
        self.nowPanel.setMinimumHeight(112)
        panel = QVBoxLayout(self.nowPanel)
        panel.setContentsMargins(16, 14, 16, 14)
        panel.setSpacing(0)

        top = QHBoxLayout()
        top.setSpacing(10)
        label = _label("nowLabel", theme.mono(11.5, QFont.Weight.Medium, 0.08))
        ui.plain(label, "NOW")
        label.setMinimumHeight(22)  # the chips' height, so the row does not jump when they come and go
        top.addWidget(label)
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

    def _build_filed(self) -> QFrame:
        box = QFrame()
        box.setObjectName("filedBox")
        column = QVBoxLayout(box)
        column.setContentsMargins(1, 1, 1, 1)
        column.setSpacing(0)
        strip = QFrame()
        strip.setObjectName("filedHeaderStrip")
        strip.setFixedHeight(33)
        strip_row = QHBoxLayout(strip)
        strip_row.setContentsMargins(12, 0, 12, 0)
        self.filedHeader = _label("filedHeader", theme.mono(11.5, QFont.Weight.Medium, 0.08))
        strip_row.addWidget(self.filedHeader)
        column.addWidget(strip)

        scroll = QScrollArea()
        scroll.setObjectName("filedScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.filedList = QWidget()
        self.filedList.setObjectName("filedList")
        self._filed_layout = QVBoxLayout(self.filedList)
        self._filed_layout.setContentsMargins(0, 0, 0, 0)
        self._filed_layout.setSpacing(0)
        self.filedEmpty = _label("filedEmpty", theme.sans(13))
        ui.plain(self.filedEmpty, "Nothing filed today.")
        self.filedEmpty.setContentsMargins(12, 10, 12, 10)
        self._filed_layout.addWidget(self.filedEmpty)
        self._filed_layout.addStretch(1)
        scroll.setWidget(self.filedList)
        column.addWidget(scroll, 1)
        return box

    # ---- the add box and the reply line ----------------------------------------------------------------------

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        elif not self.isVisible():
            self.show()
        self.raise_()
        self.activateWindow()
        self.show_reply(Reply("plain", "Already open: brought to the front."))

    def show_reply(self, reply: Reply) -> None:
        self._reply_note = reply.note
        ui.plain(self.replyLine, "› " + reply.text)
        ui.tip(self.replyLine, reply.text)
        _set_property(self.replyLine, "kind", reply.kind)
        self.replyButton.setVisible(reply.note is not None)
        self.replyRow.show()

    def _add(self) -> None:
        reply, action = progress.add_reply(self.addBox.text(), self._line, self._blocked, self._box.info()[0])
        if reply is not None:
            self.show_reply(reply)
        if reply is None or reply.text != _NO_REPLY_CLEAR:
            self.addBox.clear()
        if action == "quit":
            self.close()

    def _open_note(self) -> None:
        if self._reply_note is None:
            return
        try:
            self._open_outside(self._reply_note)
        except (OSError, ValueError):
            self.show_reply(Reply("bad", "That note could not be opened."))

    # ---- drawing what the worker left in the box -------------------------------------------------------------

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)

    def _poll(self) -> None:
        replies = self._box.take_replies()
        if replies:
            self.show_reply(replies[-1])
        self._draw_now()
        self._draw_filed()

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
        running = view.active is not None
        if view.chips and view.chips != self._chip_names:  # idle has no chips: the row is left as it was
            self._set_chips(view.chips)
        for index, chip in enumerate(self._chips):
            state = "waiting" if not running or index > view.active else "active" if index == view.active else "done"
            _set_property(chip, "state", state)
        self.nowChips.setVisible(running)
        self._info_row.setVisible(running)
        _set_text(self.nowElapsed, view.elapsed)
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
        self.nowPercent.setVisible(has_bar)
        _set_text(self.nowPercent, view.percent)
        _set_text(self.nowDetail, view.detail)
        self.nowDetail.setFont(theme.mono(12) if running else theme.sans(13))
        self._detail_layout.setContentsMargins(0, 6 if has_bar else 12 if running else 10, 0, 0)

    def _draw_filed(self) -> None:
        today = datetime.fromtimestamp(self._wall()).date()
        now = self._wall()
        shown = [f for f in self._box.filed() if datetime.fromtimestamp(f.filed_at).date() == today]
        signature = [(f.title, f.site, f.tags, str(f.note), progress.age_text(now - f.filed_at)) for f in shown]
        if signature == self._filed_signature:
            return
        self._filed_signature = signature
        for row in self._filed_rows:
            self._filed_layout.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        self._filed_rows = []
        for index, (filed, (_, _, _, _, age)) in enumerate(zip(shown, signature)):
            row = self._filed_row(filed, age)
            self._filed_layout.insertWidget(index, row)
            self._filed_rows.append(row)
        ui.plain(self.filedHeader, f"FILED TODAY {len(shown)}")
        self.filedEmpty.setVisible(not shown)

    def _filed_row(self, filed: Filed, age: str) -> QFrame:
        row = QFrame()
        row.setObjectName("filedRow")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)
        layout.addWidget(_Tick(), 0, Qt.AlignmentFlag.AlignVCenter)
        middle = QVBoxLayout()
        middle.setSpacing(2)
        title = _ElidedLabel("filedTitle", theme.sans(13))
        ui.plain(title, filed.title)
        ui.tip(title, filed.title)
        meta_text = filed.site + (f" · {', '.join(filed.tags)}" if filed.tags else "")
        meta = _ElidedLabel("filedMeta", theme.mono(12))
        ui.plain(meta, meta_text)
        ui.tip(meta, meta_text)
        middle.addWidget(title)
        middle.addWidget(meta)
        layout.addLayout(middle, 1)
        age_label = _label("filedAge", theme.mono(12))
        ui.plain(age_label, age)
        layout.addWidget(age_label, 0, Qt.AlignmentFlag.AlignVCenter)
        return row
