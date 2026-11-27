"""The Read panel: a filed transcript shown in place of the board (design B, the side rail).

The bar holds ``‹ Board``, the label READ and the note's title. The words fill the left, scrollable and selectable, each
paragraph led by its time in the accent text colour. A 280 px rail holds ABOUT (platform, length, when it was filed, the
source link as plain text), COPY AND SAVE (Copy all, Save as text…, Save subtitles…) and THE FILE (Open file, Show in
folder); a footer line says what was done. Narrow, the rail drops below the text. A note the checker refuses shows the
WARN box and only THE FILE.

Everything that comes from the note is a stranger's text: titles, links and speech reach the screen only as plain text
(``ui.plain``, a tooltip through ``ui.tip``, a text view filled one character run at a time), never through Qt's rich
text, so markup is shown as the characters it is and no link can be followed. The file is reached only through
``repo.note_path``, again at each click, because the folder can change while the panel is open.

The panel never touches anything outside itself directly: the app that opens a file, the clipboard, the save and the
caption lookup are passed in (the window passes the real ones), so a test answers for each.
"""

import math
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QTextBlockFormat, QTextCharFormat, QTextOption
from PySide6.QtWidgets import (
    QBoxLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
    QTextEdit, QVBoxLayout, QWidget,
)

from study_transcriber import progress, savefile, theme, ui
from study_transcriber.captions_store import CAPTIONS_DIR
from study_transcriber.notetext import MAX_BYTES, NoteText, export_text, note_text
from study_transcriber.paragraphs import format_time
from study_transcriber.repo import note_path
from study_transcriber.window import NOT_IN_FOLDER, _ElidedLabel, _label, _outlined_button, _set_property

NOT_SHOWN = "This note doesn't match the transcript rules, so it can't be shown here."
WARN_NOTE = "It may have been changed by hand. Open file shows it as it is."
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
    from study_transcriber import captions_store

    return captions_store.caption_file(home, filing_id)


def to_clipboard(text: str) -> None:
    QGuiApplication.clipboard().setText(text)


def _words(note: NoteText) -> int:
    return sum(len(block.text.split()) for block in note.blocks)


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

    def show_blocks(self, note: NoteText, accent: str) -> None:
        """The blocks as paragraphs, the time of a timed one first in the accent colour. Characters are inserted as they
        are (``insertText``), one run at a time: nothing here is read as markup."""
        self.clear()
        time_format = QTextCharFormat()
        time_format.setFont(theme.mono(12))
        time_format.setForeground(QColor(accent))
        body_format = QTextCharFormat()
        body_format.setFont(theme.sans(14))
        paragraph = QTextBlockFormat()
        paragraph.setLineHeight(23, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
        gap = QTextBlockFormat()  # the blank line between two paragraphs, as in the copied text, 14 px high as drawn
        gap.setLineHeight(14, QTextBlockFormat.LineHeightTypes.FixedHeight.value)
        cursor = self.textCursor()
        cursor.beginEditBlock()
        for index, block in enumerate(note.blocks):
            if index:
                cursor.insertBlock(gap, body_format)
                cursor.insertBlock(paragraph, body_format)
            else:
                cursor.setBlockFormat(paragraph)
            if block.time:
                cursor.insertText(block.time, time_format)
                cursor.insertText(" ", body_format)
            cursor.insertText(block.text, body_format)
        cursor.endEditBlock()
        self.moveCursor(self.textCursor().MoveOperation.Start)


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
    "failed", "none", or None for a row filed before they were kept); ``home`` is the working folder the caption lookup is given."""

    leave = Signal()

    def __init__(self, repo: Path, rel: str, *, home: Path, filing_id: int | None, captions: str | None,
                 open_outside: Callable[[str | Path], None], caption_file: Callable[[Path, int], Path | None] = caption_file,
                 save: Callable = savefile.save_as, copy: Callable[[str], None] = to_clipboard,
                 narrow: bool = False) -> None:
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
        box = QFrame()
        box.setObjectName("readWarn")
        box.setMaximumWidth(520)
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
        row = QHBoxLayout()
        row.setSpacing(8)
        self.openButton = self._rail_button(_outlined_button("openFile", "Open file", height=32), 32, 12)
        self.openButton.clicked.connect(self._open_file)
        self.folderButton = self._rail_button(_outlined_button("showFolder", "Show in folder", height=32), 32, 12)
        self.folderButton.clicked.connect(self._show_folder)
        row.addWidget(self.openButton, 1)
        row.addWidget(self.folderButton, 1)
        column.addLayout(row)
        return holder

    def _build_footer(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("readFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(16, 10, 16, 10)
        self.footerLine = _ElidedLabel("readFooterText", theme.mono(12))
        self.footerLine.setProperty("kind", "plain")
        row.addWidget(self.footerLine, 1)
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

    def _say(self, words: str, kind: str = "plain") -> None:
        ui.plain(self.footerLine, words)
        ui.tip(self.footerLine, words)
        _set_property(self.footerLine, "kind", kind)

    def _show_note(self) -> None:
        path = note_path(self._repo, self._rel)
        note = note_text(path) if path is not None else None
        self._note = note
        name = self._rel.rpartition("/")[2]
        title = note.title if note is not None else name
        ui.plain(self.titleLabel, title)
        ui.tip(self.titleLabel, title)
        if note is None:
            self._left.setCurrentIndex(1)
            self._about.hide()
            self._actions.hide()
            self._say(NOTHING_TO_SAVE)
            return
        self._left.setCurrentIndex(0)
        self.textView.show_blocks(note, theme.tokens()["accentText"])
        self._values["Platform"].set_text("X, written post" if note.platform == "x" and not note.timed
                                          else progress.site_name(note.platform))
        self._values["Length"].set_text(
            "no audio" if note.platform == "x" and not note.timed
            else format_time(note.seconds) if note.seconds else "unknown")
        self._values["Filed"].set_text(f"{note.filed.day} {note.filed:%b %Y}" if note.filed else "unknown")
        self._values["Source"].set_text(note.url or "No link")
        self._refresh_subtitles()
        self._say_count()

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

    def _open(self, target: Path) -> None:
        try:
            self._open_outside(target)
        except (OSError, ValueError):
            self._say(OPEN_FAILED, "bad")

    def _open_file(self) -> None:
        path = self._path()
        if path is not None:
            self._open(path)

    def _show_folder(self) -> None:
        path = self._path()
        if path is not None:
            self._open(path.parent)
