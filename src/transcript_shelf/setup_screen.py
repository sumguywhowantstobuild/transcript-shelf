"""First setup: the screen that takes the board's place on the first open and from Settings (Task 16 the screens; Task 16c made it
one calm list).

``SetupScreen`` is one list in two groups, one step open at a time: the needed steps first (Speech engine, Transcripts folder,
Programs), then Try one link, Phone inbox and Shortcut under "WHEN YOU WANT THEM". A row is a head (the step's tick, its name and
a one-line summary) and, when it is open, the step's own controls. How the transcripts are kept (a folder or a study library) is
chosen inside the Transcripts folder step; it is saved at once and every step checks itself again when it changes. Each step is
kept when the window closes: Programs, Engine and Folder by their checks (so a step that breaks later shows again), the others by
marks on the line. Reopened from Settings once setup is done, the mode is text only and the screen saves nothing of it.

What each step does is the logic half's (``setup_steps``, given as ``steps``; its default is imported inside the default, so
this module does not import it): the screen only asks, shows the answer in plain words and keeps no state of its own beyond what
is on screen. Threads: only the Qt main thread touches a widget. The engine setup runs on its own thread (``steps.start_engine``)
and the screen reads its ``EngineRun`` on its own timer; every other outside call (the step checks, nvidia-smi, git, PowerShell,
the yt-dlp download) is a job on the one background thread, its ticket read on the same timer. Outside text (a graphics card's
name, a path, a title, a failure's words) is set through ``ui.plain``. The motion is ``motion.py``'s.

``LibraryPreviewDialog`` and ``ConversionRun`` are Settings' Make it a study library…: the list of what will be saved, and the
conversion on a thread of its own, read on a timer by whoever shows it.
"""

import dataclasses
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path, PureWindowsPath

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QBoxLayout, QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from transcript_shelf import background, credential, engine_setup, mark, motion, search_path, theme, ui
from transcript_shelf.engine_setup import engine_problem
from transcript_shelf.line import folder_key
from transcript_shelf.progress import site_name
from transcript_shelf.repo import repo_problem
from transcript_shelf.settings_screen import _CONTROL, _Choice, _ChoiceButton, _button, _field, _show, _text, _tone, choose_folder
from transcript_shelf.window import NARROW_BELOW, BlockBar, _draw_tick, _label, _set_property, _set_text, _Tick

MODE_CHOICES = (
    ("folder", "A folder", "Plain note files, one folder per site. Nothing else to install."),
    ("library", "A study library", "The same notes with their own history, a table for Obsidian, and an optional private backup "
                                   "on GitHub. Needs Git."),
)
MODE_TEXT = {"folder": "Transcripts are kept as a folder.", "library": "Transcripts are kept as a study library."}
STEP_NAMES = {"engine": "Speech engine", "folder": "Transcripts folder", "programs": "Programs", "test": "Try one link",
              "phone": "Phone inbox", "shortcut": "Shortcut"}
NEEDED = ("engine", "folder", "programs")  # the first group, in the order they are shown (the engine's download runs while the rest is done)
LATER_STEPS = ("test", "phone", "shortcut")  # the second group, under "WHEN YOU WANT THEM"
ORDER = NEEDED + LATER_STEPS
LATER_LABEL = "WHEN YOU WANT THEM"
_SPOKEN = {"done": "done", "problem": "needs you", "busy": "working", "todo": "to do", "later": "later", "optional": "optional",
           "recommended": "optional but recommended", "checking": "checking"}
_RING_OF = {"done": "done", "later": "done", "problem": "problem", "busy": "working"}  # every other state is an empty ring
_LOCK_WORDS = "The mode can't change once a test link has run."
_FOOTER_WAIT = "Finish works once the three needed steps are done"
_FOOTER_READY = "Ready. The rest can wait."
_CHECKING = "Checking…"
_PANEL_WORDS = {
    "programs": "Free programs the tool runs to download videos and read their sound. Each is checked where Windows looks "
                "for programs.",
    "folder-folder": "Where your notes are written, one folder per site, as plain note files. Open it in Obsidian as a vault "
                     "if you like.",
    "folder-library": "Where your notes are written, one folder per site. Open it in Obsidian as a vault. It keeps its own "
                      "history, so a note can always be brought back.",
    "phone": "Share a post from your phone and it waits here next time. Needs a GitHub account.",
    "shortcut": "So you can open Transcript Shelf like any other app. Opening it a second time brings this window to the front.",
    "test": "Optional, but recommended: a first link tried here shows that the whole path works. Paste a short public video, a minute or "
            "two long. It is filed as a real note, which you can delete afterwards.",
}
_TEST_LOCKED = "Opens once the speech engine is ready."
_GIT_OPTIONAL = "optional: needed for a study library"
_PASTE_WORDS = "Paste it into PowerShell (press the Windows key, type PowerShell, press Enter), then come back here."
_NOT_CHECKED = "Could not check just now. Try again."
_NO_SETTINGS = "The settings file could not be read. Fix the problem in the notice first."
_UNEXPECTED = "That could not be done because of an unexpected problem. Try again."
FOLDER_PREPARING = "Preparing the folder…"
FOLDER_WAITING = "Waiting for the yt-dlp download to finish, then preparing the folder…"  # plan 4 design D11
_LINK_START = re.compile(r"https?://", re.IGNORECASE | re.ASCII)
_ENGINE_STAGES = {"python": "Unpacking", "packages": "Installing", "libs": "Unpacking", "model": "Installing",
                  "self-check": "Checking with a test clip", "swap": "Installing", "done": "Checking with a test clip"}
_GIB = 1024 ** 3
_MIB = 1024 ** 2
_STACK_BELOW = 520  # narrower than this, a field's button goes under it
_LIST_MAX = 640  # the list is at most this wide, centred (below NARROW_BELOW it fills the width)
_INDENT = 34  # a step's content lines up with its name (none in a narrow window)
_LIST_CAP = 20  # names shown in the library preview before "and N more"


def _default_steps():
    from transcript_shelf import setup_steps  # imported only when the screen is made without a ``steps`` argument
    return setup_steps


def size_words(total: int) -> str:
    """A download's size for a button: ``1.4 GB`` (one decimal) from a gigabyte up, else whole megabytes."""
    if total >= _GIB:
        return f"{total / _GIB:.1f} GB"
    return f"{max(1, round(total / _MIB))} MB"


def _primary(name: str, text: str) -> QPushButton:
    button = QPushButton()
    button.setObjectName(name)
    button.setProperty("role", "primary")
    ui.plain(button, text)
    button.setFont(theme.sans(13, QFont.Weight.Medium))
    button.setFixedHeight(34)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    return button


def _mono_text(name: str, muted: bool = True) -> QLabel:
    label = _text(name, muted=muted)
    label.setFont(theme.mono(12))
    return label


def _section_label(name: str, text: str) -> QLabel:
    label = _label(name, theme.mono(11.5, QFont.Weight.Medium, 0.08), wrap=True)  # wraps: a long one never widens the window
    label.setProperty("role", "settingsLabel")
    ui.plain(label, text)
    return label


def _mode_name() -> str:
    return "light" if theme.tokens() is theme.TOKENS["light"] else "dark"


def ring_colour(kind: str, mode: str) -> str:
    """The colour of a tick ring (``todo``, ``working``, ``done`` or ``problem``) in the ``dark`` or ``light`` theme. Each is at
    least 3:1 against the window; the turning ring is the accent in dark and the accent's text colour in light, as the plain
    accent is too pale on the light window."""
    t = theme.TOKENS[mode]
    if kind == "working":
        return t["accent"] if mode == "dark" else t["accentText"]
    if kind == "problem":
        return t["danger"]
    if kind == "done":
        return t["ok"]
    return t["muted"]


# ---- the pieces of the list -------------------------------------------------------------------------------------------------

class _Ring(QWidget):
    """The tick: an empty ring (to do), a ring with a gap that turns (working), a filled circle with a check mark (done or
    put off on purpose) or a ring in the danger colour (needs you). ``scale`` is the pop of a step that has just finished;
    ``set_angle`` turns a working ring (a still ring with a gap when it is never told)."""

    def __init__(self, size: int = 20) -> None:
        super().__init__()
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.kind = "todo"
        self.scale = 1.0
        self._angle = 0.0

    def set_kind(self, kind: str) -> None:
        if kind != self.kind:
            self.kind = kind
            self.update()

    def set_scale(self, scale: float) -> None:
        self.scale = scale
        self.update()

    def set_angle(self, angle: float) -> None:
        if self.kind == "working" and angle != self._angle:
            self._angle = angle
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        mode = _mode_name()
        colour = QColor(ring_colour(self.kind, mode))
        side = float(self.width())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        centre = QPointF(side / 2, side / 2)
        painter.translate(centre)
        painter.scale(self.scale, self.scale)
        painter.translate(-centre)
        if self.kind == "done":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(colour)
            painter.drawEllipse(QRectF(0.5, 0.5, side - 1, side - 1))
            _draw_tick(painter, QRectF(side * 0.2, side * 0.2, side * 0.6, side * 0.6), theme.TOKENS[mode]["win"], 3.2)
        else:
            pen = QPen(colour, 1.7)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            ring = QRectF(1.3, 1.3, side - 2.6, side - 2.6)
            if self.kind == "working":
                painter.drawArc(ring, int(-self._angle * 16), 270 * 16)  # a ring with a gap
            else:
                painter.drawEllipse(ring)
        painter.end()


class _Logo(QWidget):
    """The app mark's tile, 34 px, drawn at the screen's own pixels (the tile is graphite in either theme)."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(34, 34)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        painter = QPainter(self)
        painter.drawPixmap(0, 0, mark.tile_pixmap(34, self.devicePixelRatioF()))
        painter.end()


class _Track(QWidget):
    """The count's thin track (6 px): ``track`` colour, filled in ``fill`` as far as ``shown()``. ``fraction()`` is where it is
    going; ``shown()`` is where it is drawn now (it slides, see ``motion.Animator.slide``)."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(180, 6)
        self._fraction = 0.0
        self._shown = 0.0

    def fraction(self) -> float:
        return self._fraction

    def shown(self) -> float:
        return self._shown

    def set_fraction(self, fraction: float) -> None:
        self._fraction = fraction

    def set_shown(self, shown: float) -> None:
        if shown != self._shown:
            self._shown = shown
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        t = theme.tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(t["track"]))
        painter.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 3, 3)
        if self._shown > 0:
            painter.setBrush(QColor(t["fill"]))
            painter.drawRoundedRect(QRectF(0, 0, max(6.0, self.width() * self._shown), self.height()), 3, 3)
        painter.end()


class _Summary(QLabel):
    """The words on the right of a closed head, in one line: cut with an ellipsis where they do not fit (a Qt label does not do
    that by itself) and never asking for more width than it has. ``text()`` is always the whole text."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.setObjectName(name)
        self.setProperty("role", "setupSummary")
        self.setFont(theme.sans(13))
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt's name)
        return QSize(0, super().minimumSizeHint().height())

    def shown_text(self) -> str:
        """What is drawn now: the words, cut to the room there is."""
        return self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, max(0, self.contentsRect().width()))

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(self.contentsRect(), int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter), self.shown_text())
        painter.end()


class _StepHead(QPushButton):
    """A row's head: a button the full width of the row holding the tick, the step's name and its one-line summary. It handles
    Enter and Space itself, because a push button outside a dialog ignores Enter."""

    def __init__(self, key: str) -> None:
        super().__init__()
        self.key = key
        suffix = key.capitalize()
        self.setObjectName(f"stepHead{suffix}")
        self.setProperty("role", "setupHead")
        self.setProperty("step", key)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 14, 2, 6)  # the 8 px under the row's wrapper (the rise) is the rest of the padding
        row.setSpacing(14)
        self.ring = _Ring()
        self.ring.setObjectName(f"stepTick{suffix}")
        self.name = _label(f"stepName{suffix}", theme.sans(14, QFont.Weight.Medium))
        self.name.setProperty("role", "setupName")
        self.name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        ui.plain(self.name, STEP_NAMES[key])
        self.summary = _Summary(f"stepSummary{suffix}")
        row.addWidget(self.ring, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.name, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.summary, 1)
        self.setMinimumHeight(42)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            if not event.isAutoRepeat():
                self.click()
            event.accept()
            return
        super().keyPressEvent(event)


class _ModeChoice(QPushButton):
    """One of the two ways to keep transcripts: a checkable button holding its name and its words (the other is unchecked)."""

    def __init__(self, key: str, title: str, words: str) -> None:
        super().__init__()
        suffix = key.capitalize()
        self.setObjectName(f"folderMode{suffix}")
        self.setProperty("role", "modeChoice")
        self.setProperty("mode", key)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(title)
        self.setAccessibleDescription(words)
        column = QVBoxLayout(self)
        column.setContentsMargins(14, 10, 14, 10)
        column.setSpacing(2)
        name = _label(f"folderMode{suffix}Title", theme.sans(14, QFont.Weight.Medium), wrap=True)
        name.setProperty("role", "settingsText")
        ui.plain(name, title)
        text = _label(f"folderMode{suffix}Words", theme.sans(13), wrap=True)
        text.setProperty("role", "settingsMuted")
        ui.plain(text, words)
        for label in (name, text):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            column.addWidget(label)

    # A push button does not ask its own layout how tall the wrapped words need to be, so it is told here.
    def hasHeightForWidth(self) -> bool:  # noqa: N802 (Qt's name)
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802 (Qt's name)
        return max(56, self.layout().totalHeightForWidth(width))

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt's name)
        return QSize(super().sizeHint().width(), self.heightForWidth(self.width() if self.width() > 0 else 400))

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt's name)
        return QSize(0, self.heightForWidth(self.width() if self.width() > 0 else 400))


@dataclasses.dataclass
class _Row:
    """One step of the list: its wrapper (the part that rises), its frame, its head, the indent and the content that opens."""

    key: str
    rise: motion.Rise
    frame: QFrame
    head: _StepHead
    indent: QWidget
    body: QWidget


# ---- the screen -------------------------------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class _Checked:
    """What the step checks found, on the background thread: the settings as they stand, the program rows, and whether
    Programs, Engine, Folder and Phone are done."""

    settings: object
    rows: tuple
    programs: bool
    engine: bool
    folder: bool
    phone: bool


def _check_job(settings_of: Callable, steps) -> _Checked:
    settings = settings_of()
    if settings is None:
        return _Checked(None, (), False, False, False, False)
    rows = tuple(steps.program_rows(settings, settings.keep_as))
    programs = bool(steps.programs_done(rows))
    engine = engine_problem(settings.engine, settings.engine_device) is None
    folder = repo_problem(settings) is None
    key = False
    if settings.inbox_repo:  # no inbox name, no route: Credential Manager is not asked at all (a sealed run never reaches it)
        try:
            key = credential.exists()
        except credential.CredentialError:
            key = False
    return _Checked(settings, rows, programs, engine, folder, key)


def _checked_words(found: "_Checked | None") -> str:
    """The line under Check again after a look: that it ran, and the needed programs still missing (an optional one never
    counts). A look that broke, or could not read the settings, says so rather than leave an older answer standing."""
    if found is None:
        return _NOT_CHECKED  # the look itself failed: trying again can fix it
    if found.settings is None:
        return _NO_SETTINGS  # the settings file cannot be read: pressing again cannot help, so say what to fix
    missing = [row.name for row in found.rows if row.required and not row.found]
    if not missing:
        return "Checked just now: everything needed is found."
    if len(missing) == 1:
        names = missing[0]
    else:
        # a comma list with "and" before the last; a comma before that "and" when a name holds "and" itself ("FFmpeg and
        # FFprobe"), so it never reads as a join of two names
        comma = "," if any(" and " in name for name in missing) else ""
        names = f"{', '.join(missing[:-1])}{comma} and {missing[-1]}"
    return f"Checked just now: still missing {names}."


def _path_tail(path) -> str:
    """The last two parts of a folder, for a summary (``Documents\\Transcripts``)."""
    return str(PureWindowsPath(*PureWindowsPath(str(path)).parts[-2:]))  # (a drive or share root already ends in a backslash)


def _walk_focusable(layout, found: list[QWidget]) -> None:
    """Every widget a Tab can reach under ``layout``, in the order they are laid out (not the order they were made in)."""
    for index in range(layout.count()):
        item = layout.itemAt(index)
        widget = item.widget()
        if widget is not None:
            if widget.focusPolicy() & Qt.FocusPolicy.TabFocus:
                found.append(widget)
            if widget.layout() is not None:
                _walk_focusable(widget.layout(), found)
        elif item.layout() is not None:
            _walk_focusable(item.layout(), found)


@dataclasses.dataclass(frozen=True)
class _TestView:
    kind: str = "idle"  # idle, busy, done, failed, gone
    text: str = ""
    rel: str | None = None
    folder: str | None = None  # the folder key the note was filed in (None: not recorded)


class SetupScreen(QWidget):
    """``finished``: Finish setup pressed with every needed step done (the line is marked done first). ``leave``: closed from
    Settings without finishing. Everything outside the screen is passed in, so a test replaces each: ``settings_of`` (the
    settings as the file holds them now, None when it cannot be read), ``gate`` (the worker's, for the engine's reservation),
    ``recheck`` (the window's start checks again, which start the worker), ``add_link`` (the paste bar's path: text to
    ``(words, id of the item or None)``), ``open_phone``, ``open_note`` (a note's name in the transcripts folder), ``on_saved``
    (told what a step saved that the running worker follows: ``KEEP_AS`` and ``ENGINE_DEVICE``), the background ``submit`` and
    the folder picker. ``first_open`` plays the first-open motion once, when the screen is first shown (the app passes it only
    for the first screen of a run while setup is not done)."""

    finished = Signal()
    leave = Signal()

    def __init__(self, home: Path, line, settings_of: Callable, gate, *, recheck: Callable, add_link: Callable,
                 open_phone: Callable, read_only_mode: bool = False, steps=None, poll_ms: int = 250,
                 submit: Callable = background.submit, choose_folder: Callable = choose_folder,
                 open_note: Callable[[str, str | None], None] | None = None,
                 on_saved: Callable[[dict], None] | None = None, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, refresh_path: Callable[[], list[str]] = search_path.refresh,
                 first_open: bool = False) -> None:
        super().__init__()
        self._refresh_path = refresh_path  # the saved search path read again; always on the main thread (see refresh_checks)
        self._left = False  # the window was left (another one took the front) since it last came to the front
        self._wall = wall  # the wall clock: the day a test link was added, to look for its filed note on that day too
        self._home = home
        self._line = line
        self._settings_of = settings_of
        self._gate = gate
        self._recheck = recheck
        self._add_link = add_link
        self._open_phone = open_phone
        self._read_only = read_only_mode
        self._steps = steps if steps is not None else _default_steps()
        self._submit = submit
        self._choose_folder = choose_folder
        self._open_note = open_note
        self._on_saved = on_saved
        self._clock = clock
        self._pending: dict[str, tuple[background.Ticket, str, tuple]] = {}  # names, never bound methods (see _start)
        # what the checks found: ``_checked`` is the look at the mode in use now (None: none yet, or a failed one; Finish needs
        # it), ``_display`` the look the rows show (a mode change drops ``_checked`` and the rows keep the last one until the
        # new one lands)
        self._checked: _Checked | None = None
        self._display: _Checked | None = None
        self._looked = False  # a look has come back (good or failed): before that every row says "Checking…"
        self._stale = False  # the mode changed and the look for it is out
        self._generation = 0  # counts mode changes: a look asked under an earlier one is dropped when it comes back
        self._words_generation = 0  # the mode change the folder step's message was made under: only an earlier one is cleared
        self._identity_generation = 0  # the same for the request for a name and email
        self._look_seq = 0  # counts the looks asked: each has its number, and a job's guard names the first one after it
        self._look_words = ""  # why the last look showed nothing (the look failed, or the settings could not be read)
        self._seen: dict[str, str] | None = None  # every step's state at the last good look (None: no good look yet)
        # steps whose own job just reported done, each with the number of the first look asked after it finished: it finishes
        # when that look, or a later one, agrees (a look that was already out when the job finished says nothing of it)
        self._reported: dict[str, int] = {}
        self._open: str | None = None
        self._person = False  # the person has opened or closed a row themselves
        self._focus_left: str | None = None  # a step whose button held the focus when it went, and whose row is about to fold
        self._started = False
        self._first_open = first_open
        self._narrow = False
        self._stacked = False
        self._pairs: list[tuple[QHBoxLayout, QPushButton]] = []
        # the engine step
        self._engine_run = None
        self._engine_result = None
        self._engine_label_shown = ""
        self._engine_fraction: float | None = None
        self._card: tuple[str | None, str] | None = None  # (the card's name, the suggested device), once asked
        self._device_touched = False
        self._setting_device = False
        # the folder step
        self._folder_busy = False
        self._folder_waiting = False  # its job is queued behind the yt-dlp download (design D11)
        self._folder_started = threading.Event()
        self._folder_refused = False  # the last folder job did not pass: the field shows a folder that is not in use
        self._folder_submitted: str | None = None  # the folder (as ``folder_key``) the last job was asked to prepare
        self._folder_result = None
        self._folder_touched = False
        self._needs_identity = False
        self._folder_git_signature: tuple | None = None
        # the programs, shortcut and test steps
        self._programs_signature: tuple | None = None
        self._shortcut_busy = False
        self._test_id = self._read_test_id()
        self._test_since = clock()
        self._test_wall: float | None = None  # when this window added the link (None: it was added by an earlier window)
        self._test_done_base = 0  # how many links the line had finished then
        self._test_view = _TestView()
        self._view_shown: _TestView | None = None
        self._flash = False  # Finish was pressed too early: the footer says so until a step changes
        self._notice: str | None = None  # a refusal the footer shows (the settings file could not be read)
        self._status_seen: tuple | None = None
        self._again = False  # the step checks are to be asked once more when the one out comes back
        self._installed = bool(self._steps.shortcut_by_installer())
        first = settings_of()
        self._mode_value = first.keep_as if first is not None else "library"
        self._mode_unverified = first is None  # the settings could not be read: the mode shown is the fallback, not the file's
        self._animator = motion.Animator(self)
        self._animator.enabled = False  # read from Windows each time the screen is shown
        self._spinner = motion.Spinner(self)
        self._spinner.turned.connect(self._turn_rings)
        self._ensure_timer = QTimer(self)  # the open row is brought into view once the layout has caught up with it...
        self._ensure_timer.setSingleShot(True)
        self._ensure_timer.timeout.connect(self._ensure_open_row_visible)
        self._settle_timer = QTimer(self)  # ...and again each time the list's length changes until it has settled
        self._settle_timer.setSingleShot(True)
        self._settle_timer.timeout.connect(self._settled_in_view)
        self._ensure_pending = False
        self._watched_window: QWidget | None = None

        self.setObjectName("setupPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_bar())
        column.addWidget(self._build_list(), 1)
        column.addWidget(self._build_footer())
        self._scroll.verticalScrollBar().rangeChanged.connect(self._range_changed)
        self._reset_tab_order()

        self._timer = QTimer(self)
        self._timer.setInterval(poll_ms)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._poll_test()
        self._refresh()

    # ---- building ----------------------------------------------------------------------------------------------------

    def _centred(self, inner: QWidget, side: int) -> QHBoxLayout:
        """A row that holds ``inner`` at most ``_LIST_MAX`` wide in the middle, with ``side`` px beside it."""
        row = QHBoxLayout()
        row.setContentsMargins(side, 0, side, 0)
        row.setSpacing(0)
        row.addStretch(1)
        inner.setMaximumWidth(_LIST_MAX)
        inner.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        row.addWidget(inner, 100)
        row.addStretch(1)
        return row

    def _build_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("setupBar")
        self._bar_sides = QHBoxLayout(bar)
        self._bar_sides.setContentsMargins(20, 0, 20, 0)
        self._bar_sides.setSpacing(0)
        inner = QWidget()
        inner.setObjectName("setupBarInner")
        inner.setMaximumWidth(_LIST_MAX)
        inner.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._bar_sides.addStretch(1)
        self._bar_sides.addWidget(inner, 100)
        self._bar_sides.addStretch(1)
        self._bar_inner = inner
        column = QVBoxLayout(inner)
        column.setContentsMargins(0, 14, 0, 6)  # (each part brings 8 px of its own below it)
        column.setSpacing(0)
        self._bar_top = QHBoxLayout()
        self._bar_top.setSpacing(12)
        self.setupBack = _button("setupBack", "‹ Board")
        self.setupBack.setFixedHeight(30)
        self.setupBack.clicked.connect(self.leave)
        self.setupBack.setVisible(self._read_only)
        self._bar_top.addWidget(self.setupBack, 0, Qt.AlignmentFlag.AlignTop)
        heading_part = QWidget()
        heading_row = QHBoxLayout(heading_part)
        heading_row.setContentsMargins(0, 0, 0, 0)
        heading_row.setSpacing(12)
        heading_row.addWidget(_Logo())
        self.setupHeading = _label("setupHeading", theme.sans(24, QFont.Weight.Medium))
        ui.plain(self.setupHeading, "Setup" if self._read_only else "Set up Transcript Shelf")
        heading_row.addWidget(self.setupHeading)
        self._heading_rise = motion.Rise(heading_part, "setupHeadingRise")
        self._bar_top.addWidget(self._heading_rise)
        self._bar_top.addStretch(1)
        count_part = QWidget()
        count_column = QVBoxLayout(count_part)
        count_column.setContentsMargins(0, 0, 0, 0)
        count_column.setSpacing(6)
        self.setupCount = _label("setupCount", theme.mono(12))
        self.setupCount.setProperty("role", "settingsMuted")
        self.setupCountTrack = _Track()
        self.setupCountTrack.setObjectName("setupCountTrack")
        count_column.addWidget(self.setupCount)
        count_column.addWidget(self.setupCountTrack)
        self._count_column = count_column
        self._count_rise = motion.Rise(count_part, "setupCountRise")
        column.addLayout(self._bar_top)
        self._bar_under = QHBoxLayout()  # the count's place in a narrow window: under the heading
        self._bar_under.setContentsMargins(0, 0, 0, 0)
        column.addLayout(self._bar_under)
        self._place_count()
        return bar

    def _place_count(self) -> None:
        """The count sits at the right of the heading, or under it in a narrow window."""
        align = Qt.AlignmentFlag.AlignLeft if self._narrow else Qt.AlignmentFlag.AlignRight
        self._bar_top.removeWidget(self._count_rise)
        self._bar_under.removeWidget(self._count_rise)
        if self._narrow:
            self._bar_under.addWidget(self._count_rise, 0, Qt.AlignmentFlag.AlignLeft)
        else:
            self._bar_top.addWidget(self._count_rise, 0, Qt.AlignmentFlag.AlignRight)
        self._count_column.setAlignment(self.setupCount, align)
        self._count_column.setAlignment(self.setupCountTrack, align)

    def _group(self, name: str) -> QFrame:
        group = QFrame()
        group.setObjectName(name)
        group.setProperty("role", "setupGroup")
        column = QVBoxLayout(group)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        return group

    def _build_list(self) -> QScrollArea:
        self._scroll = QScrollArea()
        self._scroll.setObjectName("setupScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)  # up and down only, never sideways
        content = QWidget()
        content.setObjectName("setupContent")
        self._holder = QWidget()
        self._holder.setObjectName("setupHolder")
        self._sides = self._centred(self._holder, 20)
        content.setLayout(self._sides)
        column = QVBoxLayout(self._holder)
        column.setContentsMargins(0, 18, 0, 24)
        column.setSpacing(0)
        self._scroll.setWidget(content)
        self._rows: dict[str, _Row] = {}
        builders = {"engine": self._build_engine, "folder": self._build_folder, "programs": self._build_programs,
                    "test": self._build_test, "phone": self._build_phone, "shortcut": self._build_shortcut}
        needed = self._group("setupGroupNeeded")
        for key in NEEDED:
            needed.layout().addWidget(self._make_row(key, builders[key]).rise)
        column.addWidget(needed)
        label = _section_label("setupLaterLabel", LATER_LABEL)
        label.setContentsMargins(0, 22, 0, 0)
        self._later_rise = motion.Rise(label, "setupLaterRise")
        column.addWidget(self._later_rise)
        later = self._group("setupGroupLater")
        for key in LATER_STEPS:
            later.layout().addWidget(self._make_row(key, builders[key]).rise)
        column.addWidget(later)
        column.addStretch(1)
        return self._scroll

    def _make_row(self, key: str, build: Callable[[QVBoxLayout], None]) -> _Row:
        suffix = key.capitalize()
        frame = QFrame()
        frame.setObjectName(f"stepRow{suffix}")
        frame.setProperty("role", "setupRow")
        column = QVBoxLayout(frame)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        head = _StepHead(key)
        head.clicked.connect(self._head_pressed)
        column.addWidget(head)
        indent = QWidget()
        indent.setFixedWidth(_INDENT)
        indent.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Ignored)
        holder = QWidget()
        holder_row = QHBoxLayout(holder)
        holder_row.setContentsMargins(0, 0, 0, 0)
        holder_row.setSpacing(0)
        body = QWidget()
        body.setObjectName(f"stepBody{suffix}")
        content = QVBoxLayout(body)
        content.setContentsMargins(0, 4, 0, 10)
        content.setSpacing(12)
        build(content)
        holder_row.addWidget(indent)
        holder_row.addWidget(body, 1)
        column.addWidget(holder)
        body.hide()
        row = _Row(key, motion.Rise(frame, f"stepRise{suffix}"), frame, head, indent, body)
        self._rows[key] = row
        return row

    def _build_footer(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("setupFooter")
        self._footer_sides = QHBoxLayout(footer)
        self._footer_sides.setContentsMargins(20, 12, 20, 4)  # (the part brings 8 px of its own below it)
        self._footer_sides.setSpacing(0)
        part = QWidget()
        row = QHBoxLayout(part)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        self.setupFooterText = _label("setupFooterText", theme.mono(12), wrap=True)
        self.setupFinish = QPushButton()
        self.setupFinish.setObjectName("setupFinish")
        self.setupFinish.setProperty("ready", "false")
        ui.plain(self.setupFinish, "Finish setup")
        self.setupFinish.setFont(theme.sans(13, QFont.Weight.Medium))
        self.setupFinish.setFixedHeight(34)
        self.setupFinish.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setupFinish.clicked.connect(self._finish)
        row.addWidget(self.setupFooterText, 1)
        row.addWidget(self.setupFinish)
        self._footer_rise = motion.Rise(part, "setupFooterRise")
        self._footer_rise.setMaximumWidth(_LIST_MAX)
        self._footer_sides.addStretch(1)
        self._footer_sides.addWidget(self._footer_rise, 100)
        self._footer_sides.addStretch(1)
        self._footer = footer
        return footer

    # -- the step contents --

    def _pair(self, field: QLineEdit, button: QPushButton) -> QWidget:
        field.setMinimumWidth(200)
        field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(field, 1)
        row.addWidget(button, 0)
        self._pairs.append((row, button))
        return holder

    def _build_programs(self, body: QVBoxLayout) -> None:
        words = _text("programsWords", muted=True)
        ui.plain(words, _PANEL_WORDS["programs"])
        body.addWidget(words)
        self._programs_frame = QFrame()
        self._programs_frame.setObjectName("programList")
        self._programs_frame.setProperty("role", "programList")
        self._programs_layout = QVBoxLayout(self._programs_frame)
        self._programs_layout.setContentsMargins(0, 0, 0, 0)
        self._programs_layout.setSpacing(0)
        body.addWidget(self._programs_frame)
        self.programsMessage = _text("programsMessage")
        body.addWidget(self.programsMessage)
        _show(self.programsMessage, "")
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.programsCheck = _primary("programsCheck", "Check again")
        self.programsCheck.clicked.connect(self.refresh_checks)
        self.ytdlpGet = _button("ytdlpGet", "Get yt-dlp")
        self.ytdlpGet.setFixedHeight(34)
        self.ytdlpGet.clicked.connect(self._get_ytdlp)
        buttons.addWidget(self.programsCheck)
        buttons.addWidget(self.ytdlpGet)
        buttons.addStretch(1)
        body.addLayout(buttons)
        self.programsChecked = _text("programsChecked", muted=True)  # says the look ran, and what it found (every look)
        body.addWidget(self.programsChecked)
        _show(self.programsChecked, "")
        self.ytdlpGet.hide()

    def _build_engine(self, body: QVBoxLayout) -> None:
        box = QFrame()
        box.setProperty("role", "statusBox")
        row = QHBoxLayout(box)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(10)
        self._card_tick = _Tick()
        self.engineCard = _text("engineCard")
        ui.plain(self.engineCard, "Looking for a graphics card…")
        row.addWidget(self._card_tick, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.engineCard, 1)
        self._card_tick.hide()
        body.addWidget(box)
        self.engineChoice = _Choice("engineChoice", ("Graphics card", "Processor"))
        self.engineChoice.changed.connect(self._device_changed)
        body.addWidget(self.engineChoice)
        self.engineNote = _text("engineNote", muted=True)
        ui.plain(self.engineNote, self._steps.PROCESSOR_NOTE)
        body.addWidget(self.engineNote)
        self.engineNote.hide()
        self._engine_box = QFrame()  # the progress line: its words and a track, while it works
        self._engine_box.setObjectName("engineBox")
        self._engine_box.setProperty("role", "statusBox")
        inner = QVBoxLayout(self._engine_box)
        inner.setContentsMargins(14, 12, 14, 12)
        inner.setSpacing(10)
        top = QHBoxLayout()
        self.engineLabel = _mono_text("engineLabel")
        self.enginePercent = _label("enginePercent", theme.mono(12))
        self.enginePercent.setProperty("role", "settingsMuted")
        top.addWidget(self.engineLabel, 1)
        top.addWidget(self.enginePercent, 0, Qt.AlignmentFlag.AlignTop)
        inner.addLayout(top)
        self.engineBar = BlockBar(40)
        self.engineBar.setObjectName("engineBar")
        inner.addWidget(self.engineBar)
        body.addWidget(self._engine_box)
        self._engine_box.hide()
        self.engineWords = _text("engineWords", muted=True)
        body.addWidget(self.engineWords)
        start = QHBoxLayout()
        self.engineStart = _primary("engineStart", "Download the engine")
        self.engineStart.clicked.connect(self._start_engine_pressed)
        self.engineProcessor = _button("engineProcessor", "Use the processor instead")
        self.engineProcessor.setFixedHeight(34)
        self.engineProcessor.clicked.connect(self._use_processor)
        self.engineCarry = _button("engineCarry", "Carry on while it downloads")
        self.engineCarry.setFixedHeight(34)
        self.engineCarry.clicked.connect(self._carry_on)
        start.addWidget(self.engineStart)
        start.addWidget(self.engineProcessor)
        start.addWidget(self.engineCarry)
        start.addStretch(1)
        body.addLayout(start)
        self.engineProcessor.hide()
        self.engineCarry.hide()
        self.engineResult = _mono_text("engineResult", muted=False)
        body.addWidget(self.engineResult)
        _show(self.engineResult, "")

    def _build_folder(self, body: QVBoxLayout) -> None:
        self.folderWords = _text("folderWords", muted=True)
        body.addWidget(self.folderWords)
        self.folderEdit = _field("folderEdit", "Transcripts folder")
        self.folderEdit.setFont(theme.mono(12.5))
        self.folderEdit.textEdited.connect(self._folder_typed)
        self.folderChoose = _button("folderChoose", "Change…")
        self.folderChoose.setFixedHeight(32)
        self.folderChoose.clicked.connect(self._choose)
        body.addWidget(self._pair(self.folderEdit, self.folderChoose))
        self.folderNote = _text("folderNote", muted=True)
        ui.plain(self.folderNote, self._steps.OTHER_SOFTWARE)
        body.addWidget(self.folderNote)
        self._mode_choices = QWidget()  # the two ways to keep transcripts, as two choices
        choices = QVBoxLayout(self._mode_choices)
        choices.setContentsMargins(0, 0, 0, 0)
        choices.setSpacing(8)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_buttons: dict[str, _ModeChoice] = {}
        for mode, title, words in MODE_CHOICES:
            choice = _ModeChoice(mode, title, words)
            choice.clicked.connect(self._mode_pressed)
            self._mode_group.addButton(choice)
            self._mode_buttons[mode] = choice
            choices.addWidget(choice)
        self.folderModeFolder, self.folderModeLibrary = self._mode_buttons["folder"], self._mode_buttons["library"]
        body.addWidget(self._mode_choices)
        self.folderModeText = _text("folderModeText")  # once setup is done, or a test link has run: the mode as text
        body.addWidget(self.folderModeText)
        self.folderModeMessage = _text("folderModeMessage")
        body.addWidget(self.folderModeMessage)
        _show(self.folderModeMessage, "")
        self._folder_git = QWidget()  # Git's install line (a study library needs Git): the same row Programs shows
        self._folder_git_layout = QVBoxLayout(self._folder_git)
        self._folder_git_layout.setContentsMargins(0, 0, 0, 0)
        body.addWidget(self._folder_git)
        self._folder_git.hide()
        self._identity = QWidget()
        self._identity.setObjectName("folderIdentity")
        identity = QVBoxLayout(self._identity)
        identity.setContentsMargins(0, 0, 0, 0)
        identity.setSpacing(6)
        identity.addWidget(_section_label("identityLabel", "YOUR NAME AND EMAIL, FOR THIS FOLDER'S HISTORY ONLY"))
        self.folderIdentityName = _field("folderIdentityName", "Name", "Your name")
        self.folderIdentityEmail = _field("folderIdentityEmail", "Email", "you@example.com")
        identity.addWidget(self.folderIdentityName)
        identity.addWidget(self.folderIdentityEmail)
        body.addWidget(self._identity)
        self._identity.hide()
        self.folderResult = _mono_text("folderResult", muted=False)
        body.addWidget(self.folderResult)
        _show(self.folderResult, "")
        self.folderUse = _primary("folderUse", "Use this folder")
        body.addWidget(self.folderUse, 0, Qt.AlignmentFlag.AlignLeft)
        self.folderUse.clicked.connect(self._use_folder)

    def _build_phone(self, body: QVBoxLayout) -> None:
        words = _text("phoneWords", muted=True)
        ui.plain(words, _PANEL_WORDS["phone"])
        body.addWidget(words)
        self.phoneState = _text("phoneState")
        body.addWidget(self.phoneState)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.phoneOpen = _primary("phoneOpen", "Set up the phone inbox…")
        self.phoneOpen.clicked.connect(self._open_phone_pressed)
        self.phoneLater = _button("phoneLater", "Not now")
        self.phoneLater.setFixedHeight(34)
        self.phoneLater.clicked.connect(self._phone_later)
        buttons.addWidget(self.phoneOpen)
        buttons.addWidget(self.phoneLater)
        buttons.addStretch(1)
        body.addLayout(buttons)

    def _build_shortcut(self, body: QVBoxLayout) -> None:
        words = _text("shortcutWords", muted=True)
        ui.plain(words, _PANEL_WORDS["shortcut"])
        body.addWidget(words)
        self.shortcutInstalled = _text("shortcutInstalled")
        ui.plain(self.shortcutInstalled, "Made by the installer.")
        body.addWidget(self.shortcutInstalled)
        self._shortcut_boxes = QWidget()
        boxes = QHBoxLayout(self._shortcut_boxes)
        boxes.setContentsMargins(0, 0, 0, 0)
        boxes.setSpacing(8)
        self.shortcutStart = self._tick_button("shortcutStart", "In the Start menu", True)
        self.shortcutDesktop = self._tick_button("shortcutDesktop", "On the desktop", False)
        boxes.addWidget(self.shortcutStart)
        boxes.addWidget(self.shortcutDesktop)
        boxes.addStretch(1)
        body.addWidget(self._shortcut_boxes)
        self.shortcutMessage = _mono_text("shortcutMessage", muted=False)
        body.addWidget(self.shortcutMessage)
        _show(self.shortcutMessage, "")
        self.shortcutAdd = _primary("shortcutAdd", "Add shortcut")
        self.shortcutAdd.clicked.connect(self._add_shortcut)
        body.addWidget(self.shortcutAdd, 0, Qt.AlignmentFlag.AlignLeft)

    @staticmethod
    def _tick_button(name: str, text: str, checked: bool) -> QPushButton:
        """A box to tick: the outlined choice button, which draws the design's tick when it is on (colour is not all)."""
        button = _ChoiceButton()
        button.setObjectName(name)
        button.setProperty("role", "choice")
        button.setCheckable(True)
        ui.plain(button, text)
        button.setFont(theme.sans(12))
        button.setFixedHeight(28)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        # Its width comes from its words with the tick shown (the style gives a ticked button room for the tick on its left),
        # not from the unticked look: otherwise the ticked one is cut ("n the deskto").
        button.setChecked(True)
        button.setMinimumWidth(button.sizeHint().width())
        button.setChecked(checked)
        return button

    def _build_test(self, body: QVBoxLayout) -> None:
        words = _text("testWords", muted=True)
        ui.plain(words, _PANEL_WORDS["test"])
        body.addWidget(words)
        self.testLocked = _text("testLocked", muted=True)
        ui.plain(self.testLocked, _TEST_LOCKED)
        body.addWidget(self.testLocked)
        self.testEdit = _field("testEdit", "Test link", "Paste a short public video link")
        self.testRun = _primary("testRun", "Try it")
        self.testRun.clicked.connect(self._try_link)
        self.testEdit.returnPressed.connect(self._try_link)
        self._test_row = self._pair(self.testEdit, self.testRun)
        body.addWidget(self._test_row)
        self.testBusy = _mono_text("testBusy")
        body.addWidget(self.testBusy)
        self.testBusy.hide()
        self._test_done_box = QFrame()
        self._test_done_box.setObjectName("testDone")
        self._test_done_box.setProperty("role", "statusBox")
        row = QHBoxLayout(self._test_done_box)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(10)
        row.addWidget(_Tick(), 0, Qt.AlignmentFlag.AlignTop)
        self.testFiled = _text("testFiled")
        self.testOpen = _button("testOpen", "Open note")
        self.testOpen.setProperty("tone", "accent")
        self.testOpen.clicked.connect(self._open_test_note)
        row.addWidget(self.testFiled, 1)
        row.addWidget(self.testOpen, 0, Qt.AlignmentFlag.AlignTop)
        body.addWidget(self._test_done_box)
        self._test_done_box.hide()
        self.testMessage = _mono_text("testMessage")
        body.addWidget(self.testMessage)
        _show(self.testMessage, "")

    # ---- small helpers -------------------------------------------------------------------------------------------------

    def _marks(self) -> set[str]:
        return set(self._steps.marks(self._line))

    def _read_test_id(self) -> int | None:
        raw = self._line.meta_get(self._steps.TEST_ITEM_KEY)
        try:
            return int(raw) if raw else None
        except ValueError:
            return None

    def busy(self) -> bool:
        """Whether a call is still out on the background thread."""
        return bool(self._pending)

    def _start(self, key: str, job: Callable[[], object], done: str, *args: object) -> None:
        """Queue ``job``; once finished, the method named ``done`` is called with its ticket and ``args``. A name, not a bound
        method or a lambda over ``self``: either would hold the screen from its own ``_pending`` in a reference cycle that only
        Python's collector frees, on a thread Qt does not expect (see ``SettingsScreen._start``)."""
        self._pending[key] = (self._submit(job), done, args)

    def _settings(self):
        """The settings as the file holds them now, for an action; None (and the footer says why) when it cannot be read."""
        settings = self._settings_of()
        self._notice = None if settings is not None else _NO_SETTINGS
        if settings is None:
            self._mode_unverified = True
        return settings

    def _saved(self, changes: dict[str, str]) -> None:
        if self._on_saved is not None:
            self._on_saved(dict(changes))

    def _done_flags(self) -> dict[str, bool]:
        checked = self._checked
        return {"programs": bool(checked and checked.programs), "engine": self._engine_done(),
                "folder": bool(checked and checked.folder) and not self._folder_pending()}  # (Try one link: recommended only)

    def _engine_pending(self) -> bool:
        """The engine setup is running, or has succeeded and the check that confirms it is still out: the files the earlier check
        passed may be the ones being replaced, so the step is not done (for Finish or for Try one link) until that check is in."""
        return self._engine_run is not None or "engine" in self._reported

    def _folder_pending(self) -> bool:
        """The same for the folder: its job is running (a folder that was already valid may be being replaced), or it has
        succeeded and its confirming check is still out, or it was refused and the field still shows the folder that was
        refused (the saved one is not what the person last asked for)."""
        return self._folder_busy or "folder" in self._reported or self._folder_held(self._checked)

    def _folder_held(self, checked) -> bool:
        """The last folder job did not pass (a refusal, a request for a name and email, or a job that broke) and the field is
        not back on the saved folder: the folder a passing check found is the earlier one, so the step is not done. It is
        released when a folder job passes (and its confirming look is in) or when the field shows the saved folder again."""
        if not self._folder_refused:
            return False
        settings = checked.settings if checked is not None else None
        shown = self.folderEdit.text().strip()
        if settings is None or not shown:
            return True
        return folder_key(self._home / shown) != folder_key(settings.transcripts)

    def _identity_asked(self) -> bool:
        """A folder job asked for a name and email under the mode in use now (an earlier mode's request is not this one's)."""
        return self._needs_identity and self._identity_generation == self._generation

    def _folder_failed(self) -> bool:
        """The folder job's words say it failed (asking for a name and email is not a failure, and the words of an earlier
        mode's attempt are gone once the look for the new mode is in)."""
        result = self._folder_result
        return result is not None and not result.ok and not result.needs_identity

    def _engine_failed(self) -> bool:
        """The last run of the engine setup in this window ended badly (its test clip, for one, did not come out right even
        though the engine's files are whole). That result stands until a new run replaces it: it decides the step's state,
        its buttons and Finish, whatever ``engine_problem`` says of the files."""
        return self._engine_result is not None and not self._engine_result.ok

    def _engine_done(self) -> bool:
        return bool(self._checked and self._checked.engine) and not self._engine_failed() and not self._engine_pending()

    def _engine_shown_done(self) -> bool:
        """The engine as the rows show it (the last look, kept while a new one is out)."""
        return bool(self._display and self._display.engine) and not self._engine_failed() and not self._engine_pending()

    # ---- the mode, inside the Transcripts folder step ------------------------------------------------------------------------

    def _mode_pressed(self) -> None:
        self._pick_mode(self.sender().property("mode"))

    def _pick_mode(self, mode: str) -> None:
        """A choice the person makes is saved at once and marks the mode; only then does every step look again. The two
        choices are text once setup is done (the reopened screen never saves) or once a test link has run (``_mode_locked``)."""
        if self._read_only or self._mode_locked() or self._folder_busy:  # (a folder job keeps the mode it began with)
            self._refresh()
            return
        settings = self._settings()
        if settings is None:  # nothing to base a choice on: the mode is neither saved nor marked
            self._refresh()
            return
        if mode == self._mode_value == settings.keep_as:  # the suggested one, kept: choosing it still marks the mode as chosen
            # (as the file holds it now: a file repaired while setup was open may say another mode than the one shown, and
            # that choice is then saved below, not only marked)
            if "mode" not in self._marks():
                self._steps.add_mark(self._line, "mode")
            _show(self.folderModeMessage, "")
            self._refresh()
            return
        problem = self._steps.save_values(self._home, {"KEEP_AS": mode})
        if problem is not None:
            _show(self.folderModeMessage, problem, "bad")  # the choice goes back to the mode the file holds
            self._refresh()
            return
        if "mode" not in self._marks():
            self._steps.add_mark(self._line, "mode")
        self._saved({"KEEP_AS": mode})
        self._mode_value = mode
        self._checked = None  # what was found under the other mode no longer stands: not for Finish, not for the steps
        self._stale = True  # ...and the rows keep what they last showed until the look for this mode comes back
        self._generation += 1  # a look out now was asked under the other mode: its answer, good or broken, is dropped; the
        # folder step's words made under the other mode (their generation is older) go when the new look is in
        _show(self.folderModeMessage, "")
        self.refresh_checks()
        self._refresh()

    def _mode_locked(self) -> bool:
        """The mode cannot change once Try one link has put a link in the line: the worker is running then, and a mode that
        changed under it would be used by half a filing."""
        return self._test_id is not None

    def _mode(self) -> str:
        """How the transcripts are kept, as last read from the file or picked here."""
        return self._mode_value

    # ---- the checks ----------------------------------------------------------------------------------------------------

    def refresh_checks(self) -> None:
        """Look at Programs, Engine, Folder and Phone again (on the background thread). A look already out is let finish and
        asked once more after it, so the answer shown is always of a time after the change that asked."""
        if "checks" in self._pending:
            self._again = True
            return
        self._again = False
        # The saved search path is read here, on the main thread, and only then is the look handed to the background thread: a
        # program installed since the window opened is then found by this look and by every program started after it.
        self._refresh_path()
        settings_of, steps = self._settings_of, self._steps
        self._look_seq += 1
        self._start("checks", lambda: _check_job(settings_of, steps), "_checked_in", self._generation, self._look_seq)

    def _guard_until_next_look(self, step: str) -> None:
        """A job (the engine setup, the folder job) has just finished well: ``step`` is not done until the first look asked
        after this moment, or a later one, is in. A look that is out now began before the job ended and may have read the
        files the job was replacing, so it releases nothing. Called before the look is asked for."""
        self._reported[step] = self._look_seq + 1

    def _checked_in(self, ticket: background.Ticket, generation: int, number: int) -> None:
        # Only a look asked under the mode in use now counts. A look begun under the mode that was changed since says nothing,
        # whether it came back good or broken (the one after it will); a look that broke, or could not read the settings, shows
        # the to-do states with its message.
        if generation != self._generation:
            if self._again:
                self.refresh_checks()
            self._refresh()
            return
        found = ticket.result if ticket.error is None else None
        unusable = found is None or found.settings is None
        quiet = self._read_only and not self._looked  # the reopened screen takes its first result without moving anything
        if found is not None and found.settings is None:
            self._mode_unverified = True  # the file could not be read: the mode shown is only a fallback
        elif found is not None and self._mode_unverified:
            # The file is readable again after it could not be read (repaired while setup was open): the choice shows the file's
            # mode before this look counts, unless a test link has locked the mode. A readable file that is edited by hand is not
            # followed (parked: the screen is not told of it).
            self._mode_unverified = False
            if not self._mode_locked():
                self._mode_value = found.settings.keep_as
        if self._words_generation < self._generation:  # the words of the other mode's attempt (a refusal)...
            self._words_generation = self._generation
            self._folder_result = None
            _show(self.folderResult, "")
        if self._identity_generation < self._generation:  # ...and its request for a name and email (a newer one stays)
            self._identity_generation = self._generation
            self._needs_identity = False
        released = {step for step, first in self._reported.items() if first <= number}
        for step in released:
            del self._reported[step]
        if ("folder" in released and self._folder_submitted is not None
                and folder_key(self._home / self.folderEdit.text().strip()) != self._folder_submitted):
            self._folder_refused = True  # the field was changed while the job ran: the folder that passed is not the one it shows
        words = _checked_words(found)
        self._checked = None if unusable else found
        self._display = self._checked
        self._look_words = words if unusable else ""
        self._looked = True
        self._stale = False
        self._notice = _NO_SETTINGS if found is not None and found.settings is None else (None if not unusable else self._notice)
        _show(self.programsChecked, words)
        enabled = self._animator.enabled
        if quiet:
            self._animator.enabled = False
        try:
            self._evaluate(from_look=True, released=released)
            if self._again:
                self.refresh_checks()
            self._refresh()
        finally:
            self._animator.enabled = enabled

    def _ask_card(self) -> None:
        if self._card is not None or "card" in self._pending:
            return
        steps = self._steps
        self._start("card", lambda: (steps.graphics_card_name(), steps.suggested_device()), "_card_in")

    def _card_in(self, ticket: background.Ticket) -> None:
        self._card = ticket.result if ticket.error is None else (None, "cpu")
        if not self._device_touched:
            self.select_device(self._card[1] if not (self._checked and self._checked.engine) else self._saved_device())
        self._refresh()

    def _saved_device(self) -> str:
        settings = self._settings_of()
        return settings.engine_device if settings is not None else "gpu"

    # ---- opening and closing rows ------------------------------------------------------------------------------------------

    def _head_pressed(self) -> None:
        key = self.sender().property("step")
        if not self._looked:
            return  # nothing is known yet: a head opens nothing until the first look is in
        self._set_open(None if self._open == key else key, person=True)
        self._refresh()

    def select(self, key: str) -> None:
        """Open step ``key`` (closing the one that was open)."""
        self._set_open(key, person=True)
        self._refresh()

    def current_step(self) -> str | None:
        """The step that is open, or None."""
        return self._open

    def _leave_focus(self, key: str) -> None:
        """A button of step ``key`` that holds the focus is about to hide or go off: the step's own head takes the focus, and the
        step is remembered, because its row may fold next and the focus then goes on to the row that opens."""
        self._rows[key].head.setFocus(Qt.FocusReason.OtherFocusReason)
        self._focus_left = key

    def _focus_in(self, key: str | None) -> bool:
        if key is None:
            return False
        widget = self.focusWidget()
        return widget is not None and self._rows[key].body.isAncestorOf(widget)

    def _set_open(self, key: str | None, *, person: bool = False) -> None:
        """Open row ``key`` and close the one that was open (None: only close). Focus that was inside the row that closes goes to
        the head of the row that opens, or to the closed row's own head when none does; a row the person opens keeps the focus
        on its head, and focus anywhere else stays where it is."""
        if not self._looked:
            return  # nothing is known yet: no row opens, by a click, a key or a call, until the first look is in
        old = self._open
        if person:
            self._person = True
        if key == old:
            return
        moved = self._focus_in(old) or (old is not None and self._focus_left == old)
        self._focus_left = None
        self._open = key
        for other, row in self._rows.items():  # an open head shows its step's words below it, not its summary beside the name
            row.head.summary.setVisible(other != key)
        if old is not None:
            self._close_row(old)
        if key is not None:
            self._open_row(key)
        if moved:
            (self._rows[key] if key is not None else self._rows[old]).head.setFocus(Qt.FocusReason.OtherFocusReason)

    def _open_row(self, row_key: str) -> None:
        # Rows open and fold at once, whatever Windows' animation setting: a row growing by hundreds of pixels moved in uneven
        # steps on a 165 Hz screen, since Qt steps a widget animation on its own clock (Ariel's re-check, 2026-12-02).
        self._rows[row_key].body.show()
        self._ensure_pending = True
        self._ensure_timer.start(0)
        self._settle_timer.start(450)

    def _close_row(self, row_key: str) -> None:
        self._rows[row_key].body.hide()

    def _range_changed(self, low: int, high: int) -> None:
        if self._ensure_pending:
            self._ensure_open_row_visible()

    def _settled_in_view(self) -> None:
        self._ensure_pending = False
        self._ensure_open_row_visible()

    def _ensure_open_row_visible(self) -> None:
        """The list scrolls so the open row's head, and as much of its content as fits, are in view."""
        key = self._open
        if key is None:
            return
        row = self._rows[key]
        self._scroll.ensureWidgetVisible(row.rise, 0, 8)
        if row.rise.height() > self._scroll.viewport().height():  # more than fits: its head comes first
            top = row.rise.mapTo(self._scroll.widget(), QPoint(0, 0)).y()
            self._scroll.verticalScrollBar().setValue(top)

    def _next_unfinished(self, states: dict[str, str], exclude: tuple[str, ...] = ()) -> str | None:
        """The step to open next: the first unfinished needed step in list order, then Try one link. A step that is working
        (the engine still downloading) is skipped."""
        for key in NEEDED + ("test",):
            if key not in exclude and states[key] not in ("done", "busy", "checking"):
                return key
        return None

    def _carry_on(self) -> None:
        """Carry on while it downloads: the next unfinished step that is not working opens; the download runs on."""
        self._set_open(self._next_unfinished(self._states(), exclude=("engine",)), person=True)
        self._refresh()

    def _reset_tab_order(self) -> None:
        """Tab goes through the heads in order, entering the open step's controls after its head. Set again whenever a step's rows
        were rebuilt (the new widgets would otherwise come last)."""
        chain: list[QWidget] = [self.setupBack]
        for key in ORDER:
            row = self._rows[key]
            chain.append(row.head)
            _walk_focusable(row.body.layout(), chain)
        chain.append(self.setupFinish)
        for first, second in zip(chain, chain[1:]):
            QWidget.setTabOrder(first, second)

    # ---- the status of every step --------------------------------------------------------------------------------------------

    def _states(self) -> dict[str, str]:
        """Every step's state as the rows show it: ``checking`` (before the first look), ``todo``, ``busy``, ``done``,
        ``problem``, ``later``, ``optional`` or ``recommended``. From the last look shown, so a mode change keeps them."""
        if not self._looked:
            return dict.fromkeys(ORDER, "checking")
        checked = self._display
        marks = self._marks()
        engine = "todo"
        if self._engine_run is not None or "engine" in self._reported:
            engine = "busy"
        elif self._engine_failed():
            engine = "problem"
        elif checked is not None and checked.engine:
            engine = "done"
        folder = "todo"
        if self._folder_busy or "folder" in self._reported:
            folder = "busy"
        elif self._folder_held(checked):  # refused, and the field is not back on the saved folder: not done, whatever passed
            folder = "problem" if self._folder_failed() else "todo"
        elif checked is not None and checked.folder:
            folder = "done"
        elif self._folder_failed():
            folder = "problem"
        phone = "done" if checked is not None and checked.phone else "later" if "phone-later" in marks else "optional"
        test = "recommended"  # not tried yet: advised, never needed
        if self._test_view.kind == "busy":  # the link tried now comes first: the mark only says an earlier one was filed
            test = "busy"
        elif self._test_view.kind == "failed":
            test = "problem"
        elif self._test_view.kind == "gone":  # a link tried now that left the line unfiled says so, whatever an earlier one did
            test = "recommended"
        elif "test" in marks:
            test = "done"
        return {
            "engine": engine, "folder": folder,
            "programs": "done" if checked is not None and checked.programs else "todo",  # missing: to do, never "needs you"
            "test": test, "phone": phone, "shortcut": "done" if self._installed or "shortcut" in marks else "optional",
        }

    def _evaluate(self, from_look: bool = False, released: frozenset | set = frozenset()) -> None:
        try:
            self._evaluate_states(from_look, released)
        finally:
            if from_look and self._focus_left not in self._reported:
                # the look is in: a row that was to fold has, or it never will (but not while that step's own confirming look is
                # still out: an older look must leave the hand-off for it)
                self._focus_left = None

    def _evaluate_states(self, from_look: bool, released: frozenset | set) -> None:
        """What opens, folds and pops on its own (see the design). Nothing does before a look has come back or while the look
        for a changed mode is out. A failed look opens Programs. The first good look opens the first unfinished step. After
        that, a step that finishes pops; when it is the open one it folds and the next unfinished step opens. ``released``:
        the steps whose own job finished and whose confirming look is this one (a step in it that is done pops again)."""
        if not self._looked or self._stale:
            return
        reported = set(released) if from_look else set()
        states = self._states()
        if self._display is None:  # a failed look: the to-do states, and Programs opens once for Check again
            if from_look and self._seen is None and not self._person:
                self._set_open("programs")
            return
        previous = self._seen
        self._seen = states
        if previous is None:  # the first good look
            if not self._person:
                self._set_open(self._next_unfinished(states))
            return
        finished = [key for key in ORDER if states[key] == "done" and (previous.get(key) != "done" or key in reported)]
        for key in finished:
            ring = self._rows[key].head.ring
            ring.set_kind("done")
            self._animator.pop(ring)
        if self._open in finished:
            self._set_open(self._next_unfinished(states, exclude=(self._open,)))

    def _refresh(self) -> None:
        states = self._states()
        self._refresh_rows(states, frozen=self._stale)
        self._evaluate()
        if not self._stale:  # while the look for a changed mode is out the count holds still too
            needed_done = sum(1 for key in NEEDED if states[key] == "done")
            if self._looked:
                _set_text(self.setupCount, f"{needed_done} of 3 needed steps done")
            else:
                _set_text(self.setupCount, _CHECKING)
            fraction = needed_done / 3 if self._looked else 0.0
            track = self.setupCountTrack
            if fraction != track.fraction():
                track.set_fraction(fraction)
                if not self._animator.slide(track, fraction):
                    track.set_shown(fraction)
        ok, left = self._steps.can_finish(self._done_flags())
        signature = tuple(states.values())
        if signature != self._status_seen:
            self._status_seen = signature
            self._flash = False
        if self._notice is not None:
            words, kind = self._notice, "bad"
        elif self._read_only:
            words, kind = ("Everything needed is done.", "ok") if ok else (f"Still to do: {', '.join(left)}.",
                                                                           "bad" if self._flash else "")
        elif ok:
            words, kind = _FOOTER_READY, "ok"
        elif self._flash:
            words, kind = f"Still to do: {', '.join(left)}.", "bad"
        else:
            words, kind = _FOOTER_WAIT, ""
        _set_text(self.setupFooterText, words)
        _tone(self.setupFooterText, kind)
        _set_property(self.setupFinish, "ready", "true" if ok else "false")
        self._refresh_programs()
        self._refresh_engine()
        self._refresh_folder()
        self._refresh_phone()
        self._refresh_shortcut()
        self._refresh_test()
        self._spin_check()

    def _refresh_rows(self, states: dict[str, str], frozen: bool = False) -> None:
        """Each head's tick, summary and spoken name from ``states``. ``frozen``: the look for a changed mode is out, so each row
        keeps what it last showed (only which row is open is told)."""
        for key in ORDER:
            row = self._rows[key]
            row.head.setAccessibleDescription("Open" if key == self._open else "Closed")
            row.head.summary.setVisible(key != self._open)
            if frozen:
                continue
            state = states[key]
            row.head.ring.set_kind(_RING_OF.get(state, "todo"))
            words = self._summary_words(key, state)
            if row.head.summary.text() != words:
                ui.plain(row.head.summary, words)
                ui.tip(row.head, words)  # the full words, as plain text
            _set_property(row.head.summary, "tone", "bad" if state == "problem" else "")
            row.head.setAccessibleName(f"{STEP_NAMES[key]}, {_SPOKEN[state]}")

    def _summary_words(self, key: str, state: str) -> str:
        """The words on the right of a closed head (the design's table)."""
        if state == "checking":
            return _CHECKING
        checked = self._display
        if key == "engine":
            if state == "busy":
                return self._engine_working_words()
            if state == "problem":
                first = (self._engine_result.message.strip().splitlines() or [""])[0]
                return f"Needs you: {first}"
            if state == "done":
                device = checked.settings.engine_device if checked is not None and checked.settings is not None else "gpu"
                card = self._card[0] if self._card is not None else None
                return "Processor · ready" if device == "cpu" else f"{card} · ready" if card else "Graphics card · ready"
            return f"{size_words(engine_setup.download_total(self.engine_device()))}, downloads once"
        if key == "folder":
            if state == "busy":
                return "Setting up the folder"
            if state == "problem":
                return "Needs you"
            if state == "done" and checked is not None and checked.settings is not None:
                kept = "A folder" if checked.settings.keep_as == "folder" else "A study library"
                return f"{kept} · {_path_tail(checked.settings.transcripts)}"
            return "Pick where notes go"
        if key == "programs":
            if checked is None:
                return self._look_words or _NOT_CHECKED
            missing = [row.name for row in checked.rows if row.required and not row.found]
            if not missing:
                return "All found"
            return f"{missing[0]} is missing" if len(missing) == 1 else f"{len(missing)} are missing"
        if key == "test":
            return {"busy": "Working on it", "problem": "Didn't work", "done": "Worked"}.get(state, "Optional · recommended")
        if key == "phone":
            return {"done": "Set up", "later": "Later"}.get(state, "Optional · needs GitHub")
        if state == "done":
            return "Made by the installer" if self._installed else "Made"
        return "Not made"

    def _engine_working_words(self) -> str:
        """One phrase for the stage the engine setup is at."""
        run = self._engine_run
        if run is None:  # the run is over and the look that confirms it is out: what is left is its test clip
            return "Checking with a test clip"
        step = run.step
        if step is None:
            return "Starting"
        if step.stage == "download":
            fraction = self._engine_fraction
            return "Downloading" if fraction is None else f"Downloading · {int(fraction * 100)}%"
        return _ENGINE_STAGES.get(step.stage, "Working")

    # ---- Programs ------------------------------------------------------------------------------------------------------

    def _refresh_programs(self) -> None:
        checked = self._display
        rows = checked.rows if checked is not None else ()
        keep_as = checked.settings.keep_as if checked is not None and checked.settings is not None else "library"
        signature = (keep_as, tuple((r.name, r.found, r.required, r.why, r.winget) for r in rows))
        if signature != self._programs_signature:
            self._programs_signature = signature
            self._build_program_rows(rows)
            self._reset_tab_order()
        ytdlp = next((row for row in rows if row.name == "yt-dlp"), None)
        self.ytdlpGet.setVisible(ytdlp is not None and not ytdlp.found)
        self.ytdlpGet.setEnabled("ytdlp" not in self._pending)

    def _build_program_rows(self, rows) -> None:
        while self._programs_layout.count():
            item = self._programs_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        for index, row in enumerate(rows):
            self._programs_layout.addWidget(self._program_row(
                row, last=index == len(rows) - 1, name=lambda base, index=index: f"program{base}{index}"))

    def _program_row(self, row, last: bool, name: Callable[[str], str]) -> QFrame:
        """One program: its tick, its name and why, its install line to copy when it is missing, and Found, Missing or Optional.
        ``name`` gives the object name of each part (Programs' rows and the folder step's Git line are the same row)."""
        frame = QFrame()
        frame.setObjectName(name("Row"))
        frame.setProperty("role", "programRow")
        frame.setProperty("last", "true" if last else "false")
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(12)
        tick = _Ring(18)
        tick.setObjectName(name("Tick"))
        tick.set_kind("done" if row.found else "todo")  # missing is a step to do, as the folded row says, never red
        layout.addWidget(tick, 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(2)
        title = _label(name("Name"), theme.sans(13, QFont.Weight.Medium), wrap=True)
        title.setProperty("role", "settingsText")
        ui.plain(title, row.name)
        why = _label(name("Why"), theme.sans(12), wrap=True)
        why.setProperty("role", "settingsMuted")
        ui.plain(why, _GIT_OPTIONAL if row.name == "Git" and not row.required else row.why)
        column.addWidget(title)
        column.addWidget(why)
        if not row.found and row.winget:
            command = f"winget install --id {row.winget} -e"
            line = QHBoxLayout()
            line.setSpacing(8)
            text = _label(name("Winget"), theme.mono(12), wrap=True)
            text.setProperty("role", "command")
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            ui.plain(text, command)
            copy = _button(name("Copy"), "Copy")
            copy.setProperty("command", command)
            copy.clicked.connect(self._copy_command)
            line.addWidget(text, 1)
            line.addWidget(copy, 0, Qt.AlignmentFlag.AlignTop)
            column.addLayout(line)
            paste = _label(name("Paste"), theme.sans(12), wrap=True)  # where to run the line, and what to do after
            paste.setProperty("role", "settingsMuted")
            ui.plain(paste, _PASTE_WORDS)
            column.addWidget(paste)
        layout.addLayout(column, 1)
        tag = _label(name("Tag"), theme.mono(11, QFont.Weight.Medium))
        tag.setProperty("role", "programTag")
        # Missing in the plain text colour, Optional quieter: only Missing holds Finish back
        word, tone = ("Found", "ok") if row.found else ("Missing", "todo") if row.required else ("Optional", "")
        ui.plain(tag, word)
        _set_property(tag, "tone", tone)
        layout.addWidget(tag, 0, Qt.AlignmentFlag.AlignTop)
        return frame

    def _copy_command(self) -> None:
        QGuiApplication.clipboard().setText(self.sender().property("command"))

    def _get_ytdlp(self) -> None:
        settings = self._settings()
        if settings is None or "ytdlp" in self._pending:
            return
        _show(self.programsMessage, "Downloading yt-dlp…")
        self.ytdlpGet.setEnabled(False)
        steps, home, target = self._steps, self._home, settings.ytdlp
        self._start("ytdlp", lambda: steps.fetch_ytdlp(home, target), "_ytdlp_done")

    def _ytdlp_done(self, ticket: background.Ticket) -> None:
        if ticket.error is not None:
            _show(self.programsMessage, _UNEXPECTED, "bad")
        else:
            result = ticket.result
            _show(self.programsMessage, result.message, "" if result.ok else "bad")
        self.refresh_checks()

    # ---- Speech engine -------------------------------------------------------------------------------------------------

    def engine_device(self) -> str:
        """The device the choice names now: ``gpu`` or ``cpu``."""
        return "gpu" if self.engineChoice.currentText() == "Graphics card" else "cpu"

    def select_device(self, device: str) -> None:
        self._setting_device = True
        try:
            self.engineChoice.setCurrentText("Graphics card" if device == "gpu" else "Processor")
        finally:
            self._setting_device = False
        self._refresh()

    def _device_changed(self) -> None:
        if not self._setting_device:
            self._device_touched = True
        self._refresh()

    def _refresh_engine(self) -> None:
        done = self._engine_shown_done()
        running = self._engine_run is not None
        card = self._card
        if card is None:
            pass
        elif card[0]:
            ui.plain(self.engineCard, f"Graphics card found: {card[0]}")
            self._card_tick.show()
        else:
            ui.plain(self.engineCard, "No NVIDIA graphics card found: the processor will be used.")
            self._card_tick.hide()
        device = self.engine_device()
        size = size_words(engine_setup.download_total(device))
        # The room the setup really requires at its peak (``space_needed``, the value its own refusal uses), not the download.
        _set_text(self.engineWords, "Turns speech into text on this laptop; nothing is sent anywhere. You need about "
                                    f"{engine_setup.space_words(device)} free while it sets up; {size} is downloaded once, and every "
                                    "file is checked against a fingerprint before use.")
        self.engineNote.setVisible(device == "cpu")
        _set_text(self.engineStart, f"Download the engine ({size})")
        # Who holds the focus is read before any button hides or goes off: Qt moves it on at once when its holder does.
        carry_next = running and self.focusWidget() is self.engineStart  # Download pressed from the keyboard: Carry on is next
        carry_going = not running and self.focusWidget() is self.engineCarry
        self.engineCarry.setVisible(running)
        if carry_next:
            self.engineCarry.setFocus(Qt.FocusReason.OtherFocusReason)
        if carry_going:
            self._leave_focus("engine")  # the button that held the focus is going
        # (a finished download whose confirming check is out is not a reason to offer it again)
        self.engineStart.setVisible(not done and not running and not self._engine_pending())
        self.engineStart.setEnabled(not running)
        self.engineChoice.setEnabled(not running)
        self._engine_box.setVisible(running)
        result = self._engine_result
        offer = (not running and not done and result is not None and not result.ok
                 and bool(getattr(result, "offer_processor", False)))
        self.engineProcessor.setVisible(offer)
        if running:
            _show(self.engineResult, "")
        elif result is not None:
            _show(self.engineResult, result.message, "ok" if result.ok else "bad")
        elif done:
            _show(self.engineResult, "The speech engine is set up.", "ok")
        else:
            _show(self.engineResult, "")

    def _start_engine_pressed(self) -> None:
        self._begin_engine(self.engine_device())

    def _use_processor(self) -> None:
        self.select_device("cpu")
        self._device_touched = True
        self._begin_engine("cpu")

    def _begin_engine(self, device: str) -> None:
        if self._engine_pending():
            return  # one engine setup at a time in this window (the gate refuses a second one as well), and none while the check
            # that confirms the last one is out
        settings = self._settings()
        if settings is None:
            return
        self._engine_result = None
        self._engine_label_shown = ""
        self._engine_fraction = None
        self.engineBar.set_fraction(None)
        self._engine_run = self._steps.start_engine(self._home, settings, device, self._gate)
        self._poll_engine()
        self._refresh()

    def _poll_engine(self) -> None:
        """Read the engine's progress, on this timer and nowhere else: its thread writes under a lock and touches no widget."""
        run = self._engine_run
        if run is None:
            return
        finished = run.done
        step = run.step
        text = run.text()
        if text != self._engine_label_shown:
            self._engine_label_shown = text
            ui.plain(self.engineLabel, text)
        fraction = None
        if step is not None and step.stage == "download" and step.total_bytes and step.done_bytes is not None:
            fraction = min(1.0, step.done_bytes / step.total_bytes)
        elif step is not None and step.stage not in ("download", "done"):
            fraction = 1.0  # past the download: unpacking, installing, checking
        self._engine_fraction = fraction
        self.engineBar.set_fraction(fraction)
        _set_text(self.enginePercent, "" if fraction is None else f"{int(fraction * 100)}%")
        if finished:
            result = run.result
            self._engine_run = None
            self._engine_result = result
            if result is not None and result.ok:
                self._guard_until_next_look("engine")  # it finishes when the look asked after it agrees
            # The engine setup saves ENGINE_DEVICE once the engine is in place, even when the test clip then failed: the file
            # is read again, and what it says is told to the running worker (a setup that stopped before that left it alone).
            settings = self._settings_of()
            if settings is not None and settings.engine_device == run.device:
                self._saved({"ENGINE_DEVICE": run.device})
            self.refresh_checks()
            self._refresh()

    # ---- Transcripts folder ----------------------------------------------------------------------------------------------

    def _folder_typed(self) -> None:
        self._folder_touched = True

    def _choose(self) -> None:
        picked = self._choose_folder(self, self.folderEdit.text().strip())
        if picked:
            self.folderEdit.setText(str(Path(picked)))
            self._folder_touched = True

    def _refresh_folder(self) -> None:
        checked = self._display
        settings = checked.settings if checked is not None else None
        mode = self._mode()
        _set_text(self.folderWords, _PANEL_WORDS[f"folder-{mode}"])
        self.folderNote.setVisible(mode == "folder")
        locked = self._mode_locked() and not self._read_only
        text_only = self._read_only or locked  # once setup is done, or a test link has run, the mode is only text
        self._mode_buttons[mode].setChecked(True)
        self._mode_choices.setEnabled(not self._folder_busy)  # a folder job keeps the mode it began with
        self._mode_choices.setVisible(not text_only)
        self.folderModeText.setVisible(text_only)
        _set_text(self.folderModeText, MODE_TEXT[mode] + (f" {_LOCK_WORDS}" if locked else ""))
        self._identity.setVisible(self._identity_asked() and mode == "library")
        self.folderUse.setEnabled(not self._folder_busy)
        self._refresh_folder_git(checked, mode)
        if settings is not None:
            if not self._folder_touched:
                wanted = str(settings.transcripts if checked.folder else self._steps.suggested_folder())
                if self.folderEdit.text() != wanted:
                    self.folderEdit.setText(wanted)
                    self.folderEdit.setCursorPosition(0)
        result = self._folder_result
        if result is not None and not self._folder_busy:
            kept = f" Left as it was: {', '.join(result.kept)}." if result.ok and getattr(result, "kept", ()) else ""
            _show(self.folderResult, result.message + kept, "ok" if result.ok else "bad")

    def _refresh_folder_git(self, checked, mode: str) -> None:
        """A study library needs Git: while it is not found, the folder step names that need and shows Git's install line."""
        git = next((row for row in checked.rows if row.name == "Git"), None) if checked is not None else None
        show = mode == "library" and git is not None and not git.found
        signature = (show, git.winget if git is not None else None, git.why if git is not None else None)
        if signature == self._folder_git_signature:
            return
        self._folder_git_signature = signature
        while self._folder_git_layout.count():
            item = self._folder_git_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        if show:
            required = dataclasses.replace(git, required=True) if dataclasses.is_dataclass(git) else git
            self._folder_git_layout.addWidget(self._program_row(
                required, last=True, name=lambda base: "folderGit" if base == "Row" else f"folderGit{base}"))
        self._folder_git.setVisible(show)
        self._reset_tab_order()

    def _use_folder(self) -> None:
        settings = self._settings()
        if settings is None or self._folder_busy:
            return
        text = self.folderEdit.text().strip()
        if not text or _CONTROL.search(text):
            self._folder_refused = True  # the field shows a folder that is not in use: the saved one is not what it says
            self._folder_say("Type or choose a folder first.", "bad")
            self._refresh()
            return
        identity = None
        if self._identity_asked() and settings.keep_as == "library":
            name, email = self.folderIdentityName.text().strip(), self.folderIdentityEmail.text().strip()
            if not name or not email or _CONTROL.search(name + email):
                self._folder_refused = True
                self._folder_say("Type your name and email first.", "bad")
                self._refresh()
                return
            identity = (name, email)
        if not self._read_only and "mode" not in self._marks():  # a person who kept the suggested folder has chosen too
            self._steps.add_mark(self._line, "mode")
        self._folder_busy = True
        self._folder_refused = False  # decided again when this job ends
        self._folder_submitted = folder_key(self._home / text)  # the folder this job is for (the field may change while it runs)
        self._folder_result = None
        if self.focusWidget() is self.folderUse:
            self._leave_focus("folder")  # (a button that goes off gives its focus away: it stays in this step)
        self.folderUse.setEnabled(False)
        # Design D11: background jobs run one at a time, so behind a running yt-dlp download this job waits; the step says
        # so until the job itself starts (``started`` is set on the job's thread and read here on the timer).
        started = threading.Event()
        self._folder_started = started
        self._folder_waiting = "ytdlp" in self._pending
        self._folder_say(FOLDER_WAITING if self._folder_waiting else FOLDER_PREPARING, "")
        steps, home, folder, mode = self._steps, self._home, Path(text), settings.keep_as

        def job():
            started.set()
            return steps.prepare_folder(home, settings, folder, mode, identity=identity)

        self._start("folder", job, "_folder_done", self._generation)
        self._refresh()

    def _folder_now_preparing(self) -> None:
        """On the timer: a folder job that waited behind the download has started."""
        if self._folder_busy and self._folder_waiting and self._folder_started.is_set():
            self._folder_waiting = False
            self._folder_say(FOLDER_PREPARING, "")

    def _folder_say(self, text: str, kind: str) -> None:
        self._folder_result = None
        self._words_generation = self._generation  # (made under the mode in use now: the look for it does not clear it)
        _show(self.folderResult, text, kind)

    def _folder_done(self, ticket: background.Ticket, generation: int) -> None:
        self._folder_busy = False
        self._words_generation = generation  # the mode this job was made under: a look for it does not clear its words
        if ticket.error is not None:
            self._folder_result = _Plain(False, _UNEXPECTED)
            self._folder_refused = True
        else:
            result = ticket.result
            self._folder_result = result
            self._needs_identity = bool(getattr(result, "needs_identity", False))
            self._identity_generation = generation
            self._folder_refused = not result.ok
            if result.ok:
                self._guard_until_next_look("folder")  # it finishes when the look asked after it agrees
        self.refresh_checks()
        self._refresh()

    # ---- Phone inbox, Shortcut -----------------------------------------------------------------------------------------------

    def _open_phone_pressed(self) -> None:
        self._open_phone()

    def _phone_later(self) -> None:
        self._steps.add_mark(self._line, "phone-later")
        self._refresh()

    def _refresh_phone(self) -> None:
        checked = self._display
        marks = self._marks()
        if checked is not None and checked.phone and checked.settings is not None:
            words = f"Phone inbox saved: {checked.settings.inbox_repo}. The laptop key is saved on this laptop."
        elif "phone-later" in marks:
            words = "Left for later. Links can be pasted here without it; Settings has it any time."
        else:
            words = "Not set up. You can do this any time from Settings."
        _set_text(self.phoneState, words)
        self.phoneLater.setVisible(not (checked is not None and checked.phone) and "phone-later" not in marks)

    def _refresh_shortcut(self) -> None:
        installed = self._installed
        self.shortcutInstalled.setVisible(installed)
        self._shortcut_boxes.setVisible(not installed)
        self.shortcutAdd.setVisible(not installed)
        self.shortcutAdd.setEnabled(not self._shortcut_busy)

    def _add_shortcut(self) -> None:
        if self._shortcut_busy:
            return
        self._shortcut_busy = True
        steps = self._steps
        start_menu, desktop = self.shortcutStart.isChecked(), self.shortcutDesktop.isChecked()
        self._start("shortcut", lambda: steps.make_shortcuts(start_menu, desktop), "_shortcut_done")

    def _shortcut_done(self, ticket: background.Ticket) -> None:
        self._shortcut_busy = False
        if ticket.error is not None:
            _show(self.shortcutMessage, _UNEXPECTED, "bad")
        else:
            result = ticket.result
            _show(self.shortcutMessage, result.message, "ok" if result.ok else "bad")
            if result.ok:
                self._steps.add_mark(self._line, "shortcut")
        self._refresh()

    # ---- Try one link ---------------------------------------------------------------------------------------------------

    def _try_link(self) -> None:
        text = self.testEdit.text().strip()
        if _LINK_START.match(text) is None:
            _show(self.testMessage, "Paste a short public video link first.")
            return
        _ok, left = self._steps.can_finish(self._done_flags())
        if left:
            _show(self.testMessage, f"Finish {', '.join(left)} first.")
            return
        found = self._recheck()  # the start checks again: they start the worker, so the link runs
        if getattr(found, "blocked", False):
            _show(self.testMessage, "Something still holds links back, so the test cannot run yet. Look at the notice on "
                                    "the board, fix it and try again.", "bad")
            return
        failed = self._test_view.kind == "failed" and self._test_url() == text.split()[0]
        words, item_id = self._add_link(text + " again" if failed else text)
        if item_id is None:
            _show(self.testMessage, words, "bad")
            return
        self._test_id = item_id
        self._line.meta_set(self._steps.TEST_ITEM_KEY, str(item_id))
        self._test_since = self._clock()
        self._test_wall = self._wall()  # (for finding its note, if the filing leaves no id: see ``_poll_test``)
        self._test_done_base = self._line.snapshot().done
        self._test_view = _TestView("busy", "starting")
        _show(self.testMessage, "")
        self._poll_test()
        self._refresh()

    def _test_url(self) -> str | None:
        snapshot = self._line.snapshot()
        item = next((i for i in snapshot.failed if i.id == self._test_id), None)
        return item.url if item is not None else None

    def _poll_test(self) -> None:
        """Follow the test link's row by its own id: waiting, running (its step), failed (its own words), or gone, in which
        case the filed note with that same id says what became of it. Once filed it is not looked at again."""
        item_id = self._test_id
        if item_id is None or self._test_view.kind in ("done", "gone"):  # (a link that left unfiled stays so: no other note is its)
            return
        snapshot = self._line.snapshot()
        current = snapshot.current
        waiting = next((i for i in snapshot.waiting if i.id == item_id), None)
        failed = next((i for i in snapshot.failed if i.id == item_id), None)
        seconds = max(0, int(self._clock() - self._test_since))
        clock = f"{seconds // 60}:{seconds % 60:02d}"
        if current is not None and current.id == item_id:
            self._test_view = _TestView("busy", f"{current.step or 'starting'} · {clock}")
        elif waiting is not None:
            self._test_view = _TestView("busy", f"waiting for its turn · {clock}")
        elif failed is not None:
            self._test_view = _TestView("failed", failed.message or "The test link failed. Try another link.")
        else:
            self._test_view = self._left_the_line(item_id, snapshot.done)
            if self._test_view.kind == "done" and "test" not in self._marks():
                self._steps.add_mark(self._line, "test")

    def _left_the_line(self, item_id: int, finished_now: int) -> _TestView:
        """The test link is no longer waiting, running or failed: filed, or taken off the board by hand. The line says which: a
        link that was filed raises its count of finished links (that does not depend on the day or on the note having a filing
        id, which a written X post does not). The note itself is looked for by its filing id, on the day the link was added
        and today; a note with no id is taken only when it is the one such note since the link was added, never on a guess."""
        wall = self._test_wall
        notes: list = []
        for found in (self._line.filed_today(wall) if wall is not None else []) + self._line.filed_today():
            if not any(found.rel == each.rel and found.filed_at == each.filed_at for each in notes):
                notes.append(found)
        note = next((n for n in notes if n.filing_id == item_id), None)
        # (a rise that other links' notes, with ids of their own, already explain is not this link's)
        others = sum(1 for n in notes if n.filing_id not in (None, item_id) and wall is not None and n.filed_at >= wall - 1)
        filed = note is not None or (wall is not None and finished_now - self._test_done_base > others)
        if note is None and filed:
            loose = [n for n in notes if n.filing_id is None and n.filed_at >= wall - 1]
            note = loose[0] if len(loose) == 1 else None
        if note is not None:
            return _TestView("done", f"Filed: {note.title} ({site_name(note.platform)}).", note.rel, note.folder)
        if filed:
            return _TestView("done", "Filed. Its note is in the transcripts folder.")
        if wall is None and "test" in self._marks():  # (only a link of an earlier window: this window's own link was not filed)
            return _TestView("done", "A test link was filed earlier.")
        return _TestView("gone", "The test link left the line without being filed. Try it again.")

    def _refresh_test(self) -> None:
        view = self._test_view
        marked = "test" in self._marks()
        busy = view.kind == "busy"
        ready = self._engine_shown_done()  # until the speech engine is ready, the step only says so
        self.testLocked.setVisible(not ready)
        self._test_row.setVisible(ready)
        self.testBusy.setVisible(busy)
        if busy:
            _set_text(self.testBusy, view.text)
        done = view.kind == "done" or (marked and view.kind == "idle")  # (an earlier filing, until this window tries a link)
        self._test_done_box.setVisible(done)
        if done:
            _set_text(self.testFiled, view.text if view.kind == "done" else "A test link was filed earlier.")
            self.testOpen.setVisible(view.rel is not None and self._open_note is not None)
            # a note filed in another folder than the one in use is not opened from here (the board's own rule)
            settings = self._checked.settings if self._checked is not None else None
            elsewhere = view.folder is not None and settings is not None and view.folder != folder_key(settings.transcripts)
            self.testOpen.setEnabled(not elsewhere)
            if elsewhere and not self.testOpen.toolTip():
                ui.tip(self.testOpen, "Filed in another transcripts folder")
            elif not elsewhere and self.testOpen.toolTip():
                self.testOpen.setToolTip("")
        if view != self._view_shown:  # the words of the row's own state are said once, when it comes (a refusal is not wiped)
            self._view_shown = view
            if view.kind in ("failed", "gone"):
                _show(self.testMessage, view.text, "bad")
            elif view.kind in ("busy", "done"):
                _show(self.testMessage, "")
        _set_text(self.testRun, "Try it again" if view.kind == "failed" else "Try it")
        self.testRun.setEnabled(not busy)

    def _open_test_note(self) -> None:
        view = self._test_view
        if view.rel is not None and self._open_note is not None:
            self._open_note(view.rel, view.folder)  # with the folder it was filed in: the window refuses another folder's

    # ---- Finish ------------------------------------------------------------------------------------------------------------

    def _finish(self) -> None:
        ok, left = self._steps.can_finish(self._done_flags())
        if not ok:
            self._flash = True
            _set_text(self.setupFooterText, f"Still to do: {', '.join(left)}.")
            _tone(self.setupFooterText, "bad")
            return
        self._steps.finish(self._line)
        self.finished.emit()

    # ---- motion ----------------------------------------------------------------------------------------------------------------

    def _spin_check(self) -> None:
        """The working ring's timer runs only while a step works, motion is on and the window is showing and not minimised."""
        working = any(self._rows[key].head.ring.kind == "working" for key in ORDER)
        showing = self.isVisible() and not self.window().isMinimized()
        self._spinner.set_active(working and showing and self._animator.enabled)

    def _turn_rings(self, angle: float) -> None:
        for key in ORDER:
            self._rows[key].head.ring.set_angle(angle)

    def _play_first_open(self) -> None:
        """The heading, the count, each row 60 ms after the one before, the group label and the footer fade in and rise."""
        self._first_open = False  # once per screen
        plan = [(self._heading_rise, 150), (self._count_rise, 200)]
        plan += [(self._rows[key].rise, 250 + 60 * index) for index, key in enumerate(ORDER)]
        plan += [(self._later_rise, 450), (self._footer_rise, 650)]
        for rise, delay in plan:
            self._animator.fade_rise(rise, delay)

    # ---- the timer, showing and closing ---------------------------------------------------------------------------------------

    def _tick(self) -> None:
        for key, (ticket, done, args) in list(self._pending.items()):
            if ticket.done:
                del self._pending[key]
                getattr(self, done)(ticket, *args)
        self._poll_engine()
        self._poll_test()
        self._folder_now_preparing()
        if self.isVisible():
            self._refresh()

    def _start_up(self) -> None:
        """The first time the screen shows. While setup is not done and nobody has chosen how to keep the transcripts, the
        suggested choice (a folder) is saved and the worker told, with no mark: a fresh settings file says library, and Programs
        would list Git as needed before anyone had chosen. If that cannot be saved, the choice shows the mode the file holds. The
        reopened screen (setup done) never saves it."""
        settings = self._settings_of()
        if settings is None:
            self._notice = _NO_SETTINGS  # nothing is saved
            self._mode_unverified = True
        else:
            self._mode_value = settings.keep_as
            self._mode_unverified = False
            if (not self._read_only and not self._mode_locked() and "mode" not in self._marks()
                    and settings.keep_as != "folder"):
                problem = self._steps.save_values(self._home, {"KEEP_AS": "folder"})
                if problem is None:
                    self._mode_value = "folder"
                    self._saved({"KEEP_AS": "folder"})
                else:
                    _show(self.folderModeMessage, problem, "bad")
        self.refresh_checks()
        self._ask_card()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        super().showEvent(event)
        self._animator.enabled = not motion.reduced()  # read each time the screen is shown
        window = self.window()
        if window is not self._watched_window:
            self._watched_window = window
            window.installEventFilter(self)  # to learn that it was minimised
        if not self._started:
            self._started = True
            self._start_up()
            if self._first_open and not self._read_only:
                self._play_first_open()
        else:
            self.refresh_checks()  # shown again (back from the phone page): what was saved over there counts
        self._refresh()

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        self._animator.finish_all()
        self._spin_check()
        super().hideEvent(event)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt's name)
        if obj is self._watched_window and event.type() == QEvent.Type.WindowStateChange:
            if obj.isMinimized():
                self._animator.finish_all()
            self._spin_check()
        return False

    def event(self, event) -> bool:
        """The window coming back to the front looks at the programs again (a program installed in PowerShell meanwhile is then
        seen): once for each time it was left, never for the first activation (the opening), never while a look is out, and
        only while this screen is what is showing and has started. Qt tells a widget inside a window of the window's own
        activation as ``WindowActivate`` and ``WindowDeactivate`` (``ActivationChange`` goes to the top-level window only)."""
        kind = event.type()
        if kind == QEvent.Type.WindowDeactivate:
            self._left = True
        elif kind == QEvent.Type.WindowActivate and self._left:
            self._left = False
            if self.isVisible() and self._started and "checks" not in self._pending:
                self.refresh_checks()
        return super().event(event)

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        self._timer.stop()
        self._spinner.set_active(False)
        self._animator.finish_all()
        self._pending.clear()
        super().closeEvent(event)

    def _indent(self) -> int:
        return 0 if self._narrow else _INDENT

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        super().resizeEvent(event)
        narrow = self.width() < NARROW_BELOW
        if narrow != self._narrow:
            self._narrow = narrow
            side = 16 if narrow else 20
            for sides in (self._sides, self._bar_sides, self._footer_sides):
                sides.setContentsMargins(side, 0, side, 0)
                sides.setStretch(0, 0 if narrow else 1)  # (the list fills the width: nothing is left over beside it)
                sides.setStretch(2, 0 if narrow else 1)
            for part in (self._holder, self._bar_inner, self._footer_rise):
                part.setMaximumWidth(16777215 if narrow else _LIST_MAX)
            for row in self._rows.values():
                row.indent.setFixedWidth(self._indent())
            self._place_count()
        stacked = self.width() < _STACK_BELOW
        if stacked != self._stacked:
            self._stacked = stacked
            for row, button in self._pairs:
                row.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
                row.setAlignment(button, Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag(0))


@dataclasses.dataclass(frozen=True)
class _Plain:
    """A result made here when a job itself broke (the step's own results come from the logic half)."""

    ok: bool
    message: str
    needs_identity: bool = False
    offer_processor: bool = False
    kept: tuple = ()


# ---- Settings' Make it a study library… -------------------------------------------------------------------------------------

class LibraryPreviewDialog(QDialog):
    """What turning the folder into a study library will do, by name, with Convert and Cancel. Plain text throughout: the names
    are the folder's own files. With ``ask_identity`` (git has no name and email on this computer) it also asks for both, as the
    setup's folder step does: Convert stays off until both are filled, and ``identity()`` gives them."""

    def __init__(self, preview, parent=None, ask_identity: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("libraryDialog")
        self.setWindowTitle("Make it a study library")
        self.setModal(True)
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 18, 20, 18)
        column.setSpacing(10)
        self.setMinimumWidth(420)
        title = _label("libraryTitle", theme.sans(15, QFont.Weight.Medium), wrap=True)
        title.setProperty("role", "settingsText")
        ui.plain(title, "Make this folder a study library")
        column.addWidget(title)
        notes = len(preview.notes)
        lines = [f"{notes} note{'' if notes == 1 else 's'} will be saved in its history. Your notes are never changed or "
                 "moved."]
        if preview.scaffold:
            lines.append("Added with them: " + self._names(preview.scaffold) + ".")
        if preview.readme == "replace":
            lines.append("README.md is the folder README Transcript Shelf made, so it will be replaced by the library README.")
        else:
            lines.append("README.md was changed, so it is kept as it is and left out of the history; the library README is "
                         "not written.")
        if preview.untracked:
            lines.append(f"Left out of the history, still in the folder ({len(preview.untracked)}):")
        if preview.resume:
            lines.append("An earlier try was cut short; this will pick up where it stopped.")
        for number, words in enumerate(lines):
            label = _text(f"libraryLine{number}", muted=number > 0)
            ui.plain(label, words)
            column.addWidget(label)
            if preview.untracked and words.startswith("Left out of the history, still in the folder"):
                # every name, one to a line, in a box that scrolls: plain text, so a name is the characters it is
                box = QPlainTextEdit()
                box.setObjectName("libraryUntracked")
                box.setReadOnly(True)
                box.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
                box.setFont(theme.mono(12))
                box.setAccessibleName("Files left out of the history")
                box.setPlainText("\n".join(preview.untracked))
                box.setFixedHeight(120)
                column.addWidget(box)
        self._name: QLineEdit | None = None
        self._email: QLineEdit | None = None
        if ask_identity:
            column.addWidget(_section_label("libraryIdentityLabel", "YOUR NAME AND EMAIL, FOR THIS FOLDER'S HISTORY ONLY"))
            self._name = _field("libraryName", "Name", "Your name")
            self._email = _field("libraryEmail", "Email", "you@example.com")
            column.addWidget(self._name)
            column.addWidget(self._email)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        cancel = _button("libraryCancel", "Cancel")
        cancel.setFixedHeight(34)
        cancel.clicked.connect(self.reject)
        self._convert = _primary("libraryConvert", "Convert")
        self._convert.clicked.connect(self.accept)
        self._convert.setDefault(False)
        buttons.addWidget(cancel)
        buttons.addWidget(self._convert)
        column.addLayout(buttons)
        cancel.setDefault(True)
        if ask_identity:
            self._name.textChanged.connect(self._identity_typed)
            self._email.textChanged.connect(self._identity_typed)
        self._identity_typed()

    def identity(self) -> tuple[str, str] | None:
        """The name and email typed, once both are given (one line each); None when none is asked for or one is missing."""
        if self._name is None:
            return None
        name, email = self._name.text().strip(), self._email.text().strip()
        if not name or not email or _CONTROL.search(name + email):
            return None
        return name, email

    def _identity_typed(self) -> None:
        self._convert.setEnabled(self._name is None or self.identity() is not None)

    @staticmethod
    def _names(names) -> str:
        shown = list(names)[:_LIST_CAP]
        more = len(names) - len(shown)
        return ", ".join(shown) + (f" and {more} more" if more > 0 else "")


def ask_convert(parent, preview, identity_needed: bool = False):
    """The preview and its question: False when it was cancelled; True when Convert was pressed; with ``identity_needed``, the
    ``(name, email)`` typed (a test replaces this; no box opens in a test)."""
    dialog = LibraryPreviewDialog(preview, parent, ask_identity=identity_needed)
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    answer = (dialog.identity() or False) if identity_needed and accepted else accepted
    dialog.deleteLater()
    return answer


class ConversionRun:
    """One conversion on a thread of its own (``steps.make_library`` under the window's gate). Read on a timer by whoever shows
    it: ``done`` and ``result`` take the lock; the thread touches no widget."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._result = None

    @property
    def done(self) -> bool:
        with self._lock:
            return self._result is not None

    @property
    def result(self):
        with self._lock:
            return self._result

    def start(self, job: Callable[[], object]) -> "ConversionRun":
        threading.Thread(target=self._run, args=(job,), name="make-study-library", daemon=True).start()
        return self

    def _run(self, job: Callable[[], object]) -> None:
        try:
            result = job()
        except BaseException:  # nothing may leave the run unfinished: the screen would say "Making" for ever
            result = _Plain(False, "The folder could not be made a study library because of an unexpected problem. Open "
                                   "Settings and try again; what was started is picked up where it stopped.")
        with self._lock:
            self._result = result
