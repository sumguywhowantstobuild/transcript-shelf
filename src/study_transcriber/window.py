"""The main window: the add box, the reply line, Now (what is running) and the three lists (Waiting, Needs you and
Filed today) with their buttons.

Only the Qt main thread touches a widget. The worker reaches the window through the ``ProgressBox`` and the line
alone; a ``QTimer`` reads them every ``poll_ms`` and draws what it finds, and the window never waits on the worker.
Every piece of outside text (titles, links, sites, tags, reasons, replies, notice words) is set through
``ui.plain`` and its tooltip through ``ui.tip``, so markup in a title is shown as the characters it is.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEvent, QModelIndex, QPointF, QRect, QRectF, QSize, QStringListModel, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QCompleter, QFrame, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from study_transcriber import progress, theme, ui
from study_transcriber.line import Line
from study_transcriber.progress import ProgressBox, Reply

_BAR_BLOCKS = 48
_BAR_GAP = 3
_NO_REPLY_CLEAR = "Paste a link first."  # the one reply that leaves the typed text in the box
_ERROR_NOTE = "Links you add or share are kept, and start once this is fixed."
_MAX_TAG_ROWS = 8
_TAG_POPUP_WIDTH = 220
# What is being typed after the link: the link, whitespace, then the tags. The part being typed is what follows the
# last space or comma.
_AFTER_LINK = re.compile(r"\s*\S+\s+(.*)", re.DOTALL)
_TAG_PART = re.compile(r"[^,\s]*\Z")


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
        _set_text(self.header, text)
        _set_property(self.header, "tone", "danger" if danger else "muted")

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
    def __init__(self, line: Line, box: ProgressBox, notices: list[StartNotice], blocked: bool,
                 open_outside: Callable[[str | Path], None], home: Path, repo: Path | None,
                 tags: Callable[[], list[str]] = list, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, poll_ms: int = 250) -> None:
        super().__init__()
        self._line = line
        self._box = box
        self._blocked = blocked
        self._open_outside = open_outside
        self._home = home
        self._repo = repo
        # The tags already used, read once at open (the scan of the transcripts repo is not repeated while the window
        # is open); a newly filed row then adds its own tags (``_draw_filed``).
        self._tags: list[str] = list(tags())
        self._board = progress.Board([], [])  # what the lists last drew: typed numbers are read against it
        # The board as it was when the add box went from empty to holding text: a typed ``clear 3`` keeps meaning the
        # link that was drawn as 3 then, however many redraws come before Enter. Dropped when the box is emptied or
        # its text submitted.
        self._typing_board: progress.Board | None = None
        self._acted: int | None = None  # the row whose Remove, Retry or Clear the person just pressed
        self._clock = clock
        self._wall = wall
        self._reply_note: Path | None = None
        self._now_tip = ""
        self._filed_key: list | None = None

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
        body.addLayout(self._build_lists(), 1)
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
        self.replyButton = _outlined_button("replyButton", "Open note", height=24, accent=True)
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

    def _build_lists(self) -> QHBoxLayout:
        """Waiting, Needs you and Filed today: three equal columns under Now, a gap of 12, each scrolling alone."""
        lists = QHBoxLayout()
        lists.setContentsMargins(0, 0, 0, 0)
        lists.setSpacing(12)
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
        return lists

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

    def _typing_changed(self, text: str) -> None:
        if not text:
            self._typing_board = None
        elif self._typing_board is None:
            self._typing_board = self._board  # the first keystroke or paste: this is what the person is looking at

    def _add(self) -> None:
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

    def _open_note(self) -> None:
        if self._reply_note is not None:
            self._open(self._reply_note, "That note could not be opened.")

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

    def _retry_all(self) -> None:
        self._answer(progress.retry_all_reply(self._line))

    def _clear_all(self) -> None:
        self._answer(progress.clear_all_reply(self._line))

    def _open_filed_note(self, rel: str) -> None:
        if self._repo is not None:
            self._open(self._repo / rel, "That note could not be opened.")

    def _open_obsidian(self) -> None:
        if self._repo is not None:
            self._open(progress.obsidian_url(self._repo), "Obsidian could not be opened.")

    # ---- drawing what the worker left in the box and the line ------------------------------------------------

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)

    def _poll(self) -> None:
        replies = self._box.take_replies()
        if replies:
            self.show_reply(replies[-1])
        self._draw_now()
        self._draw_lists()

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
        shown = [(n, item.id, progress.row_title(item), progress.site_for(item),
                  progress.STEP_TAGS.get(item.step, ""), item.message) for n, item in numbered]
        box.set_header(f"NEEDS YOU {len(shown)}", danger=bool(shown))
        many = len(shown) > 1
        self.retryAllButton.setVisible(many)
        self.clearAllButton.setVisible(many)
        if shown == box.signature:
            return
        box.signature = shown
        slot = _slot_width(waiting_count + len(shown))
        box.set_rows([self._needs_row(*each, slot) for each in shown], self._acted)

    def _needs_row(self, number: int, id: int, title_text: str, site_text: str, step_tag: str, reason_text: str,
                   slot: int) -> QFrame:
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
        right.addSpacing(8)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        retry = _outlined_button("retryButton", "Retry", accent=True)
        retry.setAccessibleName(f"Retry number {number}")
        retry.clicked.connect(lambda _checked=False, id=id: self._retry(id))
        drop = _outlined_button("dropFileButton", "Drop file…")  # Task 10 shows it (download failures) and wires it
        drop.hide()
        clear = _outlined_button("clearButton", "Clear")
        clear.setAccessibleName(f"Clear number {number}")
        clear.clicked.connect(lambda _checked=False, id=id: self._clear(id))
        for each in (retry, drop, clear):
            buttons.addWidget(each)
        buttons.addStretch(1)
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
        shown = [(n.rel, n.title, progress.site_name(n.platform), tuple(n.tags), progress.age_text(now - n.filed_at))
                 for n in notes]
        box = self._filed
        box.set_header(f"FILED TODAY {len(shown)}")
        if shown == box.signature:
            return
        box.signature = shown
        box.set_rows([self._filed_row(*each) for each in shown])

    def _filed_row(self, rel: str, title_text: str, site: str, tags: tuple[str, ...], age: str) -> QFrame:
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
        open_note.clicked.connect(lambda _checked=False, rel=rel: self._open_filed_note(rel))
        layout.addWidget(open_note, 0, Qt.AlignmentFlag.AlignVCenter)
        return row
