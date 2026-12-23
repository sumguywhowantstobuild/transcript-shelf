"""The Read panel: a filed transcript shown in place of the board (design B, the side rail).

The bar holds ``‹ Board``, the label READ and the note's title. The words fill the left, scrollable and selectable, each
paragraph led by its time in the accent text colour. A 280 px rail holds ABOUT (platform, length, when it was filed, the
source link as plain text), COPY AND SAVE (Copy all, Save as text…, Save subtitles…) and THE FILE (Open file, Show in
folder, then, after a divider, Delete…); a footer line says what was done. Narrow, the rail drops below
the text. A note the checker refuses shows the WARN box and only THE FILE.

Delete… asks first (``DeleteQuestion``: the title and site as plain text, Cancel the default, closing it cancels), and nothing
is deleted until the answer is Delete. What the question says is read from the note and its history in a job (``DeleteHooks``),
and the delete itself is a job too: the git lock can be held by a push for a minute or more, so the panel never waits on its own
thread. While a job runs every button is off and the footer says "Deleting…"; the answer goes to the window (``deleted``).

Everything that comes from the note is a stranger's text: titles, links and speech reach the screen only as plain text
(``ui.plain``, a tooltip through ``ui.tip``, a text view filled one character run at a time), never through Qt's rich
text, so markup is shown as the characters it is and no link can be followed. The file is reached only through
``repo.note_path``, again at each click, because the folder can change while the panel is open.

The panel never touches anything outside itself directly: the app that opens a file, the clipboard, the save and the
caption lookup are passed in (the window passes the real ones), so a test answers for each.
"""

import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetricsF, QGuiApplication, QTextBlockFormat, QTextCharFormat, QTextOption,
)
from PySide6.QtWidgets import (
    QBoxLayout, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy,
    QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)

from transcript_shelf import progress, savefile, theme, ui
from transcript_shelf.background import Ticket
from transcript_shelf.captions_store import CAPTIONS_DIR
from transcript_shelf.commit import NOT_DELETED_CHANGED, DeleteFacts, DeleteResult
from transcript_shelf.notetext import MAX_BYTES, Block, NoteText, export_text, note_text, same_list
from transcript_shelf.paragraphs import format_time
from transcript_shelf.repo import note_path
from transcript_shelf.window import (
    NOT_IN_FOLDER, _ElidedLabel, _label, _outlined_button, _set_property, _WrappedLabel,
)

NOT_SHOWN = "This note doesn't match the transcript rules, so it can't be shown here."
WARN_NOTE = "It may have been changed by hand. Open file shows it as it is."
GONE_TEXT = "This note isn't in the folder any more."  # plan 4 design D8
GONE_NOTE = "It may have been deleted or moved."
_WARN_WIDTH = 480  # the box's own width where the panel has the room (design drawing read.html, states 13 and 14: 480 px)
NOTHING_TO_SAVE = "Nothing to copy or save from this note."
SUBS_SHORT = "Short lines timed to the speech, for a video player."  # the row says "short"
SUBS_LONG = "Long captions, about 30 seconds each, timed by the engine."  # the row says "kept"
SUBS_FAILED = "No subtitles were kept for this transcript"
SUBS_OLD = "Subtitles are kept for transcripts made from version 0.2 on"
SUBS_UNREADABLE = "The subtitles could not be read."
OPEN_FAILED = "The file could not be opened."
SAVE_TEXT_TITLE = "Save as text"
SAVE_SUBS_TITLE = "Save subtitles"  # the row says "short"
SAVE_LONG_TITLE = "Save long captions (about 30 seconds each)"  # the row says "kept"
RAIL_WIDTH = 280
TEXT_WIDTH = 640  # the text column's widest line
_NARROW_RAIL_HEIGHT = 300  # the rail below the text, scrolling inside this
_WIDGET_MAX = 16777215


class _WarnBox(QFrame):
    """The WARN or GONE box. It asks for its full width, so a left-aligned layout gives it that (where there is room) and
    its wrapped words have their lines; a box sized from its wrapped labels' own small hints was squeezed one word wide."""

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(max(hint.width(), _WARN_WIDTH), hint.height())


def subtitles_state(note: NoteText, captions: str | None, caption_there: bool) -> tuple[str, str]:
    """What Save subtitles… shows: ``("hidden", "")`` for a written X post (no timings) or a row that has no captions of
    its own (``captions`` "none"); ``("on", words)`` when short lines (``"short"``) or the long captions (``"kept"``) were
    kept and the filing's own file is there, with the words for that kind; otherwise ``("off", reason)``, the reason also
    written under the button."""
    if (note.platform == "x" and not note.timed) or captions == "none":
        return "hidden", ""
    if captions is None:
        return "off", SUBS_OLD
    if caption_there and captions in ("short", "kept"):
        return "on", SUBS_SHORT if captions == "short" else SUBS_LONG
    return "off", SUBS_FAILED  # "failed", a kept copy whose file is gone, or an answer this version does not know


def caption_file(home: Path, filing_id: int) -> Path | None:
    """The kept captions file of a filing, through the caption store (read here when first needed, so this screen loads
    without it)."""
    from transcript_shelf import captions_store

    return captions_store.caption_file(home, filing_id)


def to_clipboard(text: str) -> None:
    QGuiApplication.clipboard().setText(text)


def _words(note: NoteText) -> int:
    return sum(len(block.text.split()) for block in note.blocks)


# ---- the question before a delete ---------------------------------------------------------------------------------------

DELETING = "Deleting…"
DELETE_LINK_WORDS = ("It leaves your folder and is added to the deleted list, so the same video isn't filed again. It stays "
                     "in the library's history: while the video is still online, paste its link again and choose Bring "
                     "back my note to get it back, with your edits. Or use Bring it back on the line that says it was "
                     "deleted.")
DELETE_FILE_WORDS = ("It leaves your folder. It came from a video file, not a link, so it can be brought back only from the "
                     "line that says it was deleted, until your next add, drop or delete.")
DELETE_NO_ID_WORDS = ("It leaves your folder. The video won't be refused if it's shared again. It can be brought back only "
                      "from the line that says it was deleted, until your next add, drop or delete.")
DELETE_EDITED_WORDS = " Your edits are saved first, so they come back with it."
DELETE_FOLDER_WORDS = "It goes to the Recycle Bin. You can restore it from there."


def delete_words(facts: DeleteFacts) -> str:
    """What the question says of this note: in a study library, what happens and how it comes back; in a plain folder (kind
    "folder"), that it goes to the Recycle Bin and nothing is saved first (design D3)."""
    if facts.kind == "folder":
        return DELETE_FOLDER_WORDS
    base = {"link": DELETE_LINK_WORDS, "file": DELETE_FILE_WORDS}.get(facts.kind, DELETE_NO_ID_WORDS)
    return base + (DELETE_EDITED_WORDS if facts.edited else "")


@dataclass(frozen=True)
class DeletePrompt:
    """What the question shows. All of it is plain text; the title and the site come from the note."""

    title: str
    site: str
    filed: str  # "8 Dec", or "" when the note says no day
    words: str


class DeleteQuestion(QDialog):
    """The question before a delete, built like the close question: a 400 px dialog, the note's title and site, what happens to
    it, Delete (the danger outline, on the left) and Cancel (on the right, the default and the focus). Escape, Cancel and the
    close button all cancel. ``choice`` is ``"delete"`` or ``"cancel"``."""

    def __init__(self, prompt: DeletePrompt, parent=None) -> None:
        super().__init__(parent)
        self.choice = "cancel"
        self.setObjectName("deleteQuestion")
        self.setWindowTitle("Transcript Shelf")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setFixedWidth(400)
        column = QVBoxLayout(self)
        column.setContentsMargins(16, 16, 16, 16)
        column.setSpacing(12)
        column.addWidget(self._label("deleteTitle", "Delete this note?", theme.sans(15, QFont.Weight.DemiBold)))
        about = QVBoxLayout()
        about.setSpacing(2)
        title = self._label("deleteNoteTitle", prompt.title, theme.sans(13, QFont.Weight.DemiBold))
        ui.tip(title, prompt.title)
        meta = self._label("deleteNoteMeta", f"{prompt.site} · filed {prompt.filed}" if prompt.filed else prompt.site,
                           theme.mono(12))
        about.addWidget(title)
        about.addWidget(meta)
        column.addLayout(about)
        column.addWidget(self._label("deleteWords", prompt.words, theme.sans(13)))
        self.deleteButton = _outlined_button("deleteButton", "Delete", height=34)
        self.deleteButton.setProperty("tone", "danger")
        self.cancelButton = _outlined_button("cancelButton", "Cancel", height=34)
        for button in (self.deleteButton, self.cancelButton):
            button.setFont(theme.sans(13))
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.deleteButton.setAutoDefault(False)
        self.cancelButton.setAutoDefault(True)
        self.cancelButton.setDefault(True)  # Enter never deletes
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.deleteButton, 1)
        row.addWidget(self.cancelButton, 1)
        column.addLayout(row)
        self.deleteButton.clicked.connect(self._delete)
        self.cancelButton.clicked.connect(self.reject)
        self.cancelButton.setFocus()

    @staticmethod
    def _label(name: str, text: str, font: QFont) -> QLabel:
        label = QLabel()
        label.setObjectName(name)
        label.setFont(font)
        label.setWordWrap(True)
        ui.plain(label, text)
        return label

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt's name)
        """As tall as the words need at the dialog's own width. Qt sizes a window from its labels' hints before they are
        wrapped to that width, which left the longest words (a note edited by hand) two lines short."""
        width = self.minimumWidth()  # the fixed width
        return QSize(width, self.layout().totalHeightForWidth(width))

    def _delete(self) -> None:
        self.choice = "delete"
        self.accept()

    def reject(self) -> None:  # Cancel, Escape and the close button all land here
        self.choice = "cancel"
        super().reject()


def ask_delete(parent: QWidget | None, prompt: DeletePrompt) -> bool:
    """Show the question and wait for the answer (on the window's thread: it is a modal box). True only for Delete."""
    question = DeleteQuestion(prompt, parent)
    question.exec()
    return question.choice == "delete"


@dataclass(frozen=True)
class DeleteHooks:
    """What the panel deletes with (the window passes the real ones; a test answers for each). ``facts`` and ``delete`` run
    through ``submit`` (off the window's thread); ``confirm`` is the question, asked on it."""

    facts: Callable[[str], "DeleteFacts | str"]  # the note's name -> what the question says, or why it cannot be deleted
    delete: Callable[[str], DeleteResult]  # the note's name -> the answer
    submit: Callable[[Callable[[], object]], Ticket]
    confirm: Callable[[QWidget, DeletePrompt], bool] = ask_delete


@dataclass(frozen=True)
class DeleteDone:
    """How a delete ended, for the window: the note's name, its title and the answer."""

    rel: str
    title: str
    result: DeleteResult


class _TextView(QTextEdit):
    """The note's words: read-only, selectable, no links, in a column of at most ``TEXT_WIDTH`` that starts at the left."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("readText")
        self.setAccessibleName("Transcript text")
        self.setReadOnly(True)
        self.setAcceptRichText(False)
        self.setUndoRedoEnabled(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                     | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.document().setDefaultFont(theme.sans(14))
        self._side = 28

    def set_pad(self, side: int) -> None:
        """The space round the text; the lines are at most ``TEXT_WIDTH`` long, and shorter when the pane is."""
        self._side = side
        self.document().setDocumentMargin(side)
        self._wrap()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._wrap()

    def _wrap(self) -> None:
        if self.viewport().width() - 2 * self._side > TEXT_WIDTH:
            self.setLineWrapMode(QTextEdit.LineWrapMode.FixedPixelWidth)
            self.setLineWrapColumnOrWidth(TEXT_WIDTH + 2 * self._side)
        elif self.lineWrapMode() != QTextEdit.LineWrapMode.WidgetWidth:
            self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)

    def show_blocks(self, note: NoteText, accent: str, muted: str) -> None:
        """The blocks as paragraphs, the time of a timed one first in the accent colour, an X Article's headings, lists,
        quotes and code each in their look. Characters are inserted as they are (``insertText``), one run at a time: nothing
        here is read as markup."""
        self.clear()
        time_format = QTextCharFormat()
        time_format.setFont(theme.mono(12))
        time_format.setForeground(QColor(accent))
        body_format = QTextCharFormat()
        body_format.setFont(theme.sans(14))
        quiet_format = QTextCharFormat(body_format)
        quiet_format.setForeground(QColor(muted))
        formats = {"quote": quiet_format}
        for kind, font in (("heading", theme.sans(17, QFont.Weight.DemiBold)), ("subheading", theme.sans(14, QFont.Weight.DemiBold)),
                           ("code", theme.mono(13))):
            formats[kind] = QTextCharFormat()
            formats[kind].setFont(font)
        gap = _line_height(14)  # the blank line between two paragraphs, as in the copied text, 14 px high as drawn
        places = self._mark_places(note.blocks)
        cursor = self.textCursor()
        cursor.beginEditBlock()
        for index, block in enumerate(note.blocks):
            paragraph = _line_height(26 if block.kind == "heading" else 21 if block.kind == "code" else 23)
            if block.mark:
                # The words stand in one column, wrapped lines too, and the mark hangs to the left of it.
                margin, width = places[index]
                paragraph.setLeftMargin(margin)
                paragraph.setTextIndent(-width)
            if index:
                if not same_list(note.blocks[index - 1], block):
                    cursor.insertBlock(gap, body_format)
                cursor.insertBlock(paragraph, body_format)
            else:
                cursor.setBlockFormat(paragraph)
            look = formats.get(block.kind, body_format)
            if block.time:
                cursor.insertText(block.time, time_format)
                cursor.insertText(" ", body_format)
            elif block.mark:
                cursor.insertText(f"{block.mark} ", look)
            cursor.insertText(block.text, look)
        cursor.endEditBlock()
        self.moveCursor(self.textCursor().MoveOperation.Start)

    @staticmethod
    def _mark_places(blocks: tuple[Block, ...]) -> list[tuple[float, float]]:
        """For each block: where the words of its list start (past the list's widest mark), and its own mark's width."""
        metrics = QFontMetricsF(theme.sans(14))
        widths = [metrics.horizontalAdvance(f"{block.mark} ") if block.mark else 0.0 for block in blocks]
        places: list[tuple[float, float]] = []
        for end in range(1, len(blocks) + 1):
            if end == len(blocks) or not same_list(blocks[end - 1], blocks[end]):
                run = widths[len(places):end]
                widest = max(run)
                places += [(widest, width) for width in run]
        return places


def _line_height(pixels: int) -> QTextBlockFormat:
    paragraph = QTextBlockFormat()
    paragraph.setLineHeight(pixels, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
    return paragraph


class _Value(QTextEdit):
    """One fact's value as selectable plain text that wraps anywhere (a long link has no spaces) and is exactly as tall
    as its lines."""

    def __init__(self, name: str, key: str, font: QFont) -> None:
        super().__init__()
        self.setObjectName(name)
        self.setProperty("role", "readValue")
        self.setAccessibleName(key)
        self.setReadOnly(True)
        self.setAcceptRichText(False)
        self.setUndoRedoEnabled(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFont(font)
        self.document().setDefaultFont(font)
        self.document().setDocumentMargin(0)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(18)

    def set_text(self, text: str) -> None:
        ui.plain(self, text)
        self._fit()

    def sizeHint(self) -> QSize:
        return QSize(0, self.height())

    def minimumSizeHint(self) -> QSize:
        return QSize(0, self.height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        width = self.viewport().width()
        if width <= 0:
            return
        document = self.document()
        document.setTextWidth(width)
        height = math.ceil(document.size().height()) + 2 * self.frameWidth()
        if height != self.height():
            self.setFixedHeight(height)


class ReadScreen(QWidget):
    """``leave`` is sent by ``‹ Board``. ``rel`` is the note's name in ``repo`` (the transcripts folder); ``filing_id`` and
    ``captions`` are what the row says about the subtitles kept for it (``captions``: "short", "kept" (the long captions),
    "failed", "none", or None for a row filed before they were kept); ``home`` is the working folder the caption lookup is given.
    ``delete`` (None offers no Delete…) is what the panel deletes with, for a study library or a plain folder alike; ``deleted``
    says how a delete ended (a ``DeleteDone``)."""

    leave = Signal()
    deleted = Signal(object)

    def __init__(self, repo: Path, rel: str, *, home: Path, filing_id: int | None, captions: str | None,
                 open_outside: Callable[[str | Path], None], caption_file: Callable[[Path, int], Path | None] = caption_file,
                 save: Callable = savefile.save_as, copy: Callable[[str], None] = to_clipboard,
                 narrow: bool = False, delete: DeleteHooks | None = None) -> None:
        super().__init__()
        self._repo = repo
        self._rel = rel
        self._home = home
        self._filing_id = filing_id
        self._captions = captions
        self._open_outside = open_outside
        self._caption_file = caption_file
        self._save = save
        self._copy = copy
        self._narrow = narrow
        self._hooks = delete
        self._job: tuple[Ticket, str] | None = None  # the facts or the delete in flight, and which
        self._asked_title = ""  # the title the question showed, for the answer
        self._timer = QTimer(self)  # reads the job's ticket; the screen's own thread never waits on it
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._poll_job)
        self.setObjectName("readPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_bar())
        column.addWidget(self._build_body(), 1)
        column.addWidget(self._build_footer())
        self._note: NoteText | None = None
        self._show_note()
        self.set_narrow(narrow, force=True)

    # ---- building ---------------------------------------------------------------------------------------------------

    def _build_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("readBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(16, 10, 16, 10)
        row.setSpacing(12)
        self.backButton = _outlined_button("readBack", "‹ Board", height=30)
        self.backButton.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.backButton.clicked.connect(self.leave.emit)
        tag = _label("readTag", theme.mono(11.5, spacing_em=0.08))
        ui.plain(tag, "READ")
        self.titleLabel = _ElidedLabel("readTitle", theme.sans(13, QFont.Weight.Medium))
        row.addWidget(self.backButton)
        row.addWidget(tag)
        row.addWidget(self.titleLabel, 1)
        return bar

    def _build_body(self) -> QWidget:
        body = QWidget()
        self._body = QBoxLayout(QBoxLayout.Direction.LeftToRight, body)
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(0)
        self._left = QStackedWidget()
        self.textView = _TextView()
        self._left.addWidget(self.textView)
        self._left.addWidget(self._build_warn())
        self._body.addWidget(self._left, 1)
        self._body.addWidget(self._build_rail(), 0)
        return body

    def _build_warn(self) -> QWidget:
        holder = QWidget()
        outer = QVBoxLayout(holder)
        outer.setContentsMargins(28, 24, 28, 24)
        box = _WarnBox()
        box.setObjectName("readWarn")
        box.setMaximumWidth(_WARN_WIDTH)
        inner = QVBoxLayout(box)
        inner.setContentsMargins(16, 16, 16, 16)
        inner.setSpacing(10)
        tag = _label("readWarnTag", theme.mono(11, QFont.Weight.Medium))
        ui.plain(tag, "WARN")
        text = _label("readWarnText", theme.sans(14), wrap=True)
        ui.plain(text, NOT_SHOWN)
        note = _label("readWarnNote", theme.sans(13), wrap=True)
        ui.plain(note, WARN_NOTE)
        for each in (tag, text, note):
            inner.addWidget(each)
        self._warnBox, self._warnTag, self._warnText, self._warnNote = box, tag, text, note
        outer.addWidget(box, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        outer.addStretch(1)
        return holder

    def _section(self, text: str) -> QLabel:
        label = _label("readSection", theme.mono(11.5, spacing_em=0.08))
        label.setProperty("role", "readSection")
        ui.plain(label, text)
        return label

    def _build_rail(self) -> QScrollArea:
        self.rail = QScrollArea()
        self.rail.setObjectName("readRail")
        self.rail.setWidgetResizable(True)
        self.rail.setFrameShape(QFrame.Shape.NoFrame)
        self.rail.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("readRailContent")
        column = QVBoxLayout(content)
        column.setContentsMargins(16, 16, 16, 16)
        column.setSpacing(16)
        self._about = self._build_about()
        self._actions = self._build_actions()
        column.addWidget(self._about)
        column.addWidget(self._actions)
        column.addWidget(self._build_file())
        column.addStretch(1)
        self.rail.setWidget(content)
        return self.rail

    def _build_about(self) -> QWidget:
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        column.addWidget(self._section("ABOUT"))
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        grid.setColumnMinimumWidth(0, 72)
        grid.setColumnStretch(1, 1)
        self._values: dict[str, _Value] = {}
        for row, (key, font) in enumerate((("Platform", theme.sans(12)), ("Length", theme.mono(12)),
                                           ("Filed", theme.mono(12)), ("Source", theme.mono(12)))):
            name = _label("readKey", theme.sans(13))
            name.setProperty("role", "readKey")
            ui.plain(name, key)
            value = _Value(f"fact{key}", key, font)
            self._values[key] = value
            grid.addWidget(name, row, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(value, row, 1)
        column.addLayout(grid)
        return holder

    def _rail_button(self, button: QPushButton, height: int, size: int) -> QPushButton:
        button.setFont(theme.sans(size))
        button.setFixedHeight(height)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        return button

    def _build_actions(self) -> QWidget:
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        column.addWidget(self._section("COPY AND SAVE"))
        self.copyButton = QPushButton()
        self.copyButton.setObjectName("copyAll")
        self.copyButton.setProperty("role", "primary")
        ui.plain(self.copyButton, "Copy all")
        self.copyButton.setFont(theme.sans(13, QFont.Weight.Medium))
        self.copyButton.setFixedHeight(34)
        self.copyButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copyButton.clicked.connect(self._copy_all)
        self.saveTextButton = self._rail_button(_outlined_button("saveText", "Save as text…", height=34), 34, 13)
        self.saveTextButton.clicked.connect(self._save_text)
        self.saveSubsButton = self._rail_button(_outlined_button("saveSubs", "Save subtitles…", height=34), 34, 13)
        self.saveSubsButton.clicked.connect(self._save_subtitles)
        self.subsNote = _label("readSubsNote", theme.sans(12), wrap=True)
        self.subsNote.setProperty("role", "readNote")
        for each in (self.copyButton, self.saveTextButton, self.saveSubsButton, self.subsNote):
            column.addWidget(each)
        return holder

    def _build_file(self) -> QWidget:
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(8)
        column.addWidget(self._section("THE FILE"))
        # Plan 4 design D2: Open in Obsidian is the first action under THE FILE, the accent one.
        self.obsidianButton = self._rail_button(_outlined_button("openObsidian", "Open in Obsidian", height=32, accent=True),
                                                32, 12)
        self.obsidianButton.clicked.connect(self._open_in_obsidian)
        column.addWidget(self.obsidianButton)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.openButton = self._rail_button(_outlined_button("openFile", "Open file", height=32), 32, 12)
        self.openButton.clicked.connect(self._open_file)
        self.folderButton = self._rail_button(_outlined_button("showFolder", "Show in folder", height=32), 32, 12)
        self.folderButton.clicked.connect(self._show_folder)
        row.addWidget(self.openButton, 1)
        row.addWidget(self.folderButton, 1)
        column.addLayout(row)
        self.deleteButton: QPushButton | None = None
        self._divider: QFrame | None = None
        if self._hooks is not None:  # Delete… is the last action, after a divider
            divider = QFrame()
            self._divider = divider
            divider.setObjectName("readDivider")
            divider.setFixedHeight(1)
            self.deleteButton = self._rail_button(_outlined_button("deleteNote", "Delete…", height=32), 32, 12)
            self.deleteButton.setProperty("tone", "danger")
            self.deleteButton.clicked.connect(self._delete_clicked)
            column.addWidget(divider)
            column.addWidget(self.deleteButton)
        return holder

    def _build_footer(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("readFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(16, 10, 16, 10)
        row.setSpacing(10)
        # The footer's words run onto a second line where they are long (the board's reply line does the same), and the
        # reply that names a folder to give Obsidian has the board's Copy folder beside it.
        self.footerLine = _WrappedLabel("readFooterText", theme.mono(12))
        self.footerLine.setProperty("kind", "plain")
        self.copyFolderButton = _outlined_button("readCopyFolder", "Copy folder", height=24, accent=True)
        self.copyFolderButton.clicked.connect(self._copy_folder)
        self.copyFolderButton.hide()
        self._footer_folder: str | None = None  # what Copy folder puts on the clipboard, while its reply is shown
        row.addWidget(self.footerLine)
        row.addWidget(self.copyFolderButton)
        row.addStretch(1)
        return footer

    # ---- layout -----------------------------------------------------------------------------------------------------

    def body_direction(self) -> QBoxLayout.Direction:
        return self._body.direction()

    def set_narrow(self, narrow: bool, force: bool = False) -> None:
        """The narrow layout: the rail below the text, as wide as the window and no taller than ``_NARROW_RAIL_HEIGHT``."""
        if narrow == self._narrow and not force:
            return
        self._narrow = narrow
        _set_property(self.rail, "narrow", "true" if narrow else "false")
        if narrow:
            self._body.setDirection(QBoxLayout.Direction.TopToBottom)
            self.rail.setMinimumWidth(0)
            self.rail.setMaximumWidth(_WIDGET_MAX)
            self.rail.setMaximumHeight(_NARROW_RAIL_HEIGHT)
            self.rail.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        else:
            self._body.setDirection(QBoxLayout.Direction.LeftToRight)
            self.rail.setMaximumHeight(_WIDGET_MAX)
            self.rail.setFixedWidth(RAIL_WIDTH)
            self.rail.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.textView.set_pad(16 if narrow else 28)

    # ---- what is shown ----------------------------------------------------------------------------------------------

    def _path(self) -> Path | None:
        """The note's file, checked now; None (and the person told) when it is not a note of the transcripts folder."""
        path = note_path(self._repo, self._rel)
        if path is None:
            self._say(NOT_IN_FOLDER, "bad")
        return path

    def _say(self, words: str, kind: str = "plain", folder: str | None = None) -> None:
        """The footer's words. ``folder`` shows Copy folder beside them (Obsidian's not knowing the folder); any other words
        take the button away."""
        ui.plain(self.footerLine, words)
        ui.tip(self.footerLine, words)
        _set_property(self.footerLine, "kind", kind)
        self._footer_folder = folder
        self.copyFolderButton.setVisible(folder is not None)

    def _show_note(self) -> None:
        path = note_path(self._repo, self._rel)
        note = note_text(path) if path is not None else None
        self._note = note
        name = self._rel.rpartition("/")[2]
        title = note.title if note is not None else name
        ui.plain(self.titleLabel, title)
        ui.tip(self.titleLabel, title)
        if note is None:
            gone = path is not None and not os.path.lexists(path)  # design D8: not there at all, not a note it refuses
            self._show_box(gone)
            self._left.setCurrentIndex(1)
            self._about.hide()
            self._actions.hide()
            self._say(NOTHING_TO_SAVE)
            return
        self._show_box(False)
        self._left.setCurrentIndex(0)
        colours = theme.tokens()
        self.textView.show_blocks(note, colours["accentText"], colours["muted"])
        self._values["Platform"].set_text("X, written post" if note.platform == "x" and not note.timed
                                          else progress.site_name(note.platform))
        self._values["Length"].set_text(
            "no audio" if note.platform == "x" and not note.timed
            else format_time(note.seconds) if note.seconds else "unknown")
        self._values["Filed"].set_text(f"{note.filed.day} {note.filed:%b %Y}" if note.filed else "unknown")
        self._values["Source"].set_text(note.url or "No link")
        self._refresh_subtitles()
        self._say_count()

    def _show_box(self, gone: bool) -> None:
        """The box's words and THE FILE's buttons: a note that is gone shows GONE and only Show in folder (nothing to open,
        read or delete); a note the checker refuses keeps WARN and every file action, as before."""
        ui.plain(self._warnTag, "GONE" if gone else "WARN")
        ui.plain(self._warnText, GONE_TEXT if gone else NOT_SHOWN)
        ui.plain(self._warnNote, GONE_NOTE if gone else WARN_NOTE)
        for widget in (self._warnBox, self._warnTag):
            _set_property(widget, "kind", "gone" if gone else "")
        for widget in (self.openButton, self.obsidianButton, self.deleteButton, self._divider):
            if widget is not None:
                widget.setVisible(not gone)

    def _say_count(self) -> None:
        """The footer's resting line: the note's word count."""
        if self._note is None:
            return
        count = _words(self._note)
        self._say(f"{count} word{'' if count == 1 else 's'} · the line keeps running while you are here.")

    def _caption(self) -> Path | None:
        if self._captions not in ("short", "kept") or self._filing_id is None:
            return None
        return self._caption_file(self._home, self._filing_id)

    def _refresh_subtitles(self) -> None:
        """Save subtitles…: shown or hidden, on or off with its reason written under it (and as its tooltip)."""
        note = self._note
        state, words = subtitles_state(note, self._captions, False)
        if state != "hidden":
            state, words = subtitles_state(note, self._captions, self._caption() is not None)
        shown = state != "hidden"
        self.saveSubsButton.setVisible(shown)
        self.subsNote.setVisible(shown)
        if not shown:
            return
        self.saveSubsButton.setEnabled(state == "on")
        ui.tip(self.saveSubsButton, words)  # on or off, the tooltip is the note's words
        ui.plain(self.subsNote, words)
        _set_property(self.subsNote, "tone", "muted" if state == "on" else "warn")

    # ---- the buttons ------------------------------------------------------------------------------------------------

    def _copy_all(self) -> None:
        if self._note is None:
            return
        self._copy(export_text(self._note))  # the very string Save as text writes
        count = _words(self._note)
        self._say(f"Copied {count} word{'' if count == 1 else 's'}, with the title, source and times.", "done")

    def _text_bytes(self) -> bytes:
        """The text as the file keeps it: ``export_text`` (Windows line ends, so Notepad shows the lines right) in UTF-8."""
        return export_text(self._note).encode("utf-8")

    def _forbidden(self, path: Path) -> set[Path]:
        """Where a save may never land: the note, and the kept captions of this filing when there are any."""
        forbidden = {path}
        caption = self._caption()
        if caption is not None:
            forbidden.add(caption)
        return forbidden

    def _saved(self, path: Path, extension: str, data: bytes, title: str) -> None:
        try:
            # No destination anywhere in the captions folder either: a numbered file there is another filing's original, or
            # one a later filing will keep.
            saved = self._save(self, path.stem, extension, data, self._forbidden(path), title=title,
                               forbidden_dirs={self._home / CAPTIONS_DIR})
        except savefile.SaveError as error:
            self._say(str(error), "bad")
            return
        if saved is None:  # Cancel (or a No to replacing) writes nothing; the footer goes back to the note's word count
            self._say_count()
        else:
            self._say(f"Saved {saved.name}.", "done")

    def _save_text(self) -> None:
        path = self._path()
        if path is not None and self._note is not None:
            self._saved(path, ".txt", self._text_bytes(), SAVE_TEXT_TITLE)

    def _save_subtitles(self) -> None:
        path = self._path()
        if path is None:
            return
        caption = self._caption()
        if caption is None:  # taken away since the panel opened
            self._refresh_subtitles()
            self._say(SUBS_FAILED, "bad")
            return
        try:
            with open(caption, "rb") as handle:
                data = handle.read(MAX_BYTES + 1)
        except OSError:
            data = b""
        if not data or len(data) > MAX_BYTES:
            self._say(SUBS_UNREADABLE, "bad")
            return
        self._saved(path, ".srt", data, SAVE_SUBS_TITLE if self._captions == "short" else SAVE_LONG_TITLE)

    def _open(self, target: str | Path) -> None:
        try:
            self._open_outside(target)
        except (OSError, ValueError):
            self._say(OPEN_FAILED, "bad")

    def _open_file(self) -> None:
        path = self._path()
        if path is not None:
            self._open(path)

    def _open_in_obsidian(self) -> None:
        """The note's own checked path as an ``obsidian://`` address. When Obsidian's readable vault list has neither the
        folder nor a vault holding it, nothing opens and the footer says what to do in Obsidian (the board's own words);
        when the list can't be read (no Obsidian) the note opens in Windows' app for .md files, as the board's Open note does
        (``progress.note_target`` is the one place that decides)."""
        path = self._path()
        if path is None:
            return
        knows = progress.obsidian_knows(self._repo)
        if knows is False:
            reply = progress.obsidian_unknown_reply(self._repo)
            self._say(reply.text, "plain", folder=reply.copy)
            return
        self._open(progress.note_target(path, knows))

    def _copy_folder(self) -> None:
        """The footer's Copy folder: the folder Obsidian needs goes to the clipboard and the button stays (it can be copied
        again), as on the board."""
        folder = self._footer_folder
        if folder is not None:
            self._copy(folder)
            self._say(progress.OBSIDIAN_COPIED, "plain", folder=folder)

    def _show_folder(self) -> None:
        path = self._path()
        if path is not None:
            self._open(path.parent)

    # ---- Delete… ----------------------------------------------------------------------------------------------------

    def _deletable(self) -> bool:
        """Whether the note is, now, a regular file at its checked place (``note_path``: no link in the way): the folder can
        change while the panel is open, and the question can stay up a long time."""
        path = note_path(self._repo, self._rel)
        try:
            return (path is not None and not os.path.islink(path) and not os.path.isjunction(path) and path.is_file())
        except OSError:
            return False

    def _buttons_off(self, off: bool) -> None:
        """Every button of the panel is off while a job runs (the ‹ Board button too: the answer would have no panel to go
        to), and back as they were when it ends."""
        for button in (self.backButton, self.copyButton, self.saveTextButton, self.saveSubsButton, self.obsidianButton,
                       self.openButton, self.folderButton, self.deleteButton, self.copyFolderButton):
            if button is not None:
                button.setEnabled(not off)
        if not off and self._note is not None:
            self._refresh_subtitles()  # Save subtitles… is on or off by what was kept, not by this

    def _start(self, kind: str, job: Callable[[], object]) -> None:
        self._job = (self._hooks.submit(job), kind)
        self._timer.start()

    def _delete_clicked(self) -> None:
        if self._hooks is None or self._job is not None:
            return
        if not self._deletable():
            self._refused(NOT_DELETED_CHANGED)
            return
        self._buttons_off(True)
        hooks, rel = self._hooks, self._rel  # (the job holds these, never the panel)
        self._start("facts", lambda: hooks.facts(rel))

    def hand_over(self) -> tuple[Ticket, str, str] | None:
        """The window is closing the panel while the delete itself is still running (a tray notice was clicked while a push
        held the git lock): the panel lets go of the job's ticket, with the note's name and title, so the window takes the
        answer and the board still hears of the delete. None when no delete is running (a question still being read for is
        let go: nothing has been deleted)."""
        if self._job is None or self._job[1] != "delete":
            return None
        ticket = self._job[0]
        self._job = None
        self._timer.stop()
        return ticket, self._rel, self._asked_title

    def _refused(self, words: str) -> None:
        """The delete did not happen: the reason in the footer, and the window is told (it says it on the reply line too)."""
        self._say(words, "bad")
        self.deleted.emit(DeleteDone(self._rel, self._asked_title, DeleteResult(False, words)))

    def _poll_job(self) -> None:
        if self._job is None:
            self._timer.stop()
            return
        ticket, kind = self._job
        if not ticket.done:
            return
        self._job = None
        self._timer.stop()
        if ticket.error is not None:  # the job itself broke: told in plain words, and the panel is as it was
            self._buttons_off(False)
            self._refused("Not deleted: something went wrong, so nothing was changed. Try again in a moment.")
            return
        if kind == "facts":
            self._facts_in(ticket.result)
        else:
            self._delete_in(ticket.result)

    def _facts_in(self, found: "DeleteFacts | str") -> None:
        if isinstance(found, str):  # it cannot be deleted now: the reason, and no question
            self._buttons_off(False)
            self._refused(found)
            return
        filed = self._note.filed if self._note is not None else None
        prompt = DeletePrompt(found.title, progress.site_name(found.platform), f"{filed.day} {filed:%b}" if filed else "",
                              delete_words(found))
        self._asked_title = found.title
        answer = self._hooks.confirm(self, prompt)
        if not answer or not self._deletable():  # Cancel or closing deletes nothing; the note is checked again at the click
            self._buttons_off(False)
            if answer:
                self._refused(NOT_DELETED_CHANGED)
            return
        self._say(DELETING)
        hooks, rel = self._hooks, self._rel
        self._start("delete", lambda: hooks.delete(rel))

    def _delete_in(self, result: DeleteResult) -> None:
        self._buttons_off(False)
        if result.ok:
            self._say(result.message, "done")
            self.deleted.emit(DeleteDone(self._rel, self._asked_title, result))
        else:
            self._refused(result.message)
