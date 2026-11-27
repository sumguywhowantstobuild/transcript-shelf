"""First setup: the screen that takes the board's place on the first open and from Settings (Task 16, the screens).

``SetupScreen`` asks first how the transcripts are kept (a folder or a study library; the answer is saved at once and every
step checks itself again when it changes), then shows six steps in any order (Programs, Speech engine, Transcripts folder, Phone
inbox, Shortcut, Try one link), each kept when the window closes: Programs, Engine and Folder by their checks (so a step that
breaks later shows again), the others by marks on the line. Reopened from Settings once setup is done, the mode is text only.

What each step does is the logic half's (``setup_steps``, given as ``steps``; its default is imported inside the default, so
this module does not import it): the screen only asks, shows the answer in plain words and keeps no state of its own beyond what
is on screen. Threads: only the Qt main thread touches a widget. The engine setup runs on its own thread (``steps.start_engine``)
and the screen reads its ``EngineRun`` on its own timer; every other outside call (the step checks, nvidia-smi, git, GitHub,
PowerShell, the yt-dlp download) is a job on the one background thread, its ticket read on the same timer. Outside text (a
graphics card's name, a title, a failure's words, a file name) is set through ``ui.plain``.

``LibraryPreviewDialog`` and ``ConversionRun`` are Settings' Make it a study library…: the list of what will be saved, and the
conversion on a thread of its own, read on a timer by whoever shows it.
"""

import dataclasses
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QBoxLayout, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from study_transcriber import background, credential, engine_setup, net, search_path, theme, ui
from study_transcriber.engine_setup import engine_problem
from study_transcriber.line import folder_key
from study_transcriber.progress import site_name
from study_transcriber.proc import run
from study_transcriber.repo import repo_problem
from study_transcriber.settings_screen import (
    _BACKUP_WORDS, _CONTROL, _Choice, _ChoiceButton, _button, _field, _show, _text, _tone, choose_folder,
)
from study_transcriber.window import NARROW_BELOW, BlockBar, _draw_tick, _label, _set_property, _set_text, _Tick

INTRO = ("You need Windows 10 or 11 and about 2 GB free for the speech engine. A GitHub account is needed only for the "
         "backup and the phone; pasting links works without one.")
QUESTION = "How do you want to keep transcripts?"
MODE_CARDS = (
    ("folder", "A folder", "Plain note files in a folder you pick. Nothing else to install. Delete a note and its link can "
                           "be filed again.", "Keep as a folder"),
    ("library", "A study library", "A folder with its own history (Git), an optional private backup on GitHub, and a table "
                                   "for Obsidian. Needs Git.", "Keep as a study library"),
)
MODE_TEXT = {"folder": "Transcripts are kept as a folder.", "library": "Transcripts are kept as a study library."}
STEP_NAMES = {"programs": "Programs", "engine": "Speech engine", "folder": "Transcripts folder", "phone": "Phone inbox",
              "shortcut": "Shortcut", "test": "Try one link"}
STATE_WORDS = {"done": "DONE", "problem": "NEEDS YOU", "busy": "WORKING", "todo": "TO DO", "later": "LATER",
               "optional": "OPTIONAL", "recommended": "RECOMMENDED"}
_STATE_TONES = {"done": "ok", "later": "ok", "problem": "bad", "busy": "busy"}
_SETTLED = ("done", "later")  # a step finished, or put off on purpose: both show the tick and count in "N of 6 done"
_PANEL_WORDS = {
    "programs": "Free programs the tool runs to download videos and read their sound. Each is checked where Windows looks "
                "for programs.",
    "engine": "Turns speech into text on this laptop; nothing is sent anywhere. Downloaded once, and every file is checked "
              "against a fingerprint before use. After this, it never goes online.",
    "folder-folder": "Where your notes are written, one folder per site, as plain note files. Open it in Obsidian as a vault "
                     "if you like.",
    "folder-library": "Where your notes are written, one folder per site. Open it in Obsidian as a vault. It keeps its own "
                      "history, so a note can always be brought back.",
    "phone": "Share a post from your phone and it is waiting here next time. The shares sit in a private GitHub repository, "
             "the inbox, until this laptop collects them. Needs a GitHub account.",
    "shortcut": "So you can open Transcriber like any other app. Opening it a second time brings this window to the front.",
    "test": "Recommended: a first link tried here shows that the whole path works. Paste a short public video, a minute or "
            "two long. It is filed as a real note, which you can delete afterwards.",
}
_GIT_OPTIONAL = "optional: needed for a study library"
_PASTE_WORDS = "Paste it into PowerShell (press the Windows key, type PowerShell, press Enter), then come back here."
_NOT_CHECKED = "Could not check just now. Try again."
_NO_SETTINGS = "The settings file could not be read. Fix the problem in the notice first."
_UNEXPECTED = "That could not be done because of an unexpected problem. Try again."
_LINK_START = re.compile(r"https?://", re.IGNORECASE | re.ASCII)
_GIB = 1024 ** 3
_MIB = 1024 ** 2
_STACK_BELOW = 520  # narrower than this, a field's button goes under it
_LIST_CAP = 20  # names shown in the library preview before "and N more"


def _default_steps():
    from study_transcriber import setup_steps  # imported only when the screen is made without a ``steps`` argument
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


def _heading(name: str, text: str) -> QLabel:
    label = _label(name, theme.sans(18, QFont.Weight.Medium), wrap=True)
    label.setProperty("role", "settingsText")
    ui.plain(label, text)
    return label


def _mono_text(name: str, muted: bool = True) -> QLabel:
    label = _text(name, muted=muted)
    label.setFont(theme.mono(12))
    return label


def _section_label(name: str, text: str) -> QLabel:
    label = _label(name, theme.mono(11.5, QFont.Weight.Medium, 0.08), wrap=True)  # wraps: a long one never widens the window
    label.setProperty("role", "settingsLabel")
    ui.plain(label, text)
    return label


# ---- the step list ----------------------------------------------------------------------------------------------------

class _StepMark(QWidget):
    """The 22-pixel box at the left of a step: its number, or the tick when done. Its colour says the state (ok, danger,
    selected), and the button's spoken name says it in words as well."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(22, 22)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._number = 1
        self._kind = "plain"

    def set(self, number: int, kind: str) -> None:
        if (number, kind) != (self._number, self._kind):
            self._number, self._kind = number, kind
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        t = theme.tokens()
        colour = {"done": t["ok"], "problem": t["danger"], "selected": t["accentText"]}.get(self._kind, t["muted"])
        box = {"done": t["ok"], "problem": t["danger"], "selected": t["accentText"]}.get(self._kind, t["line"])
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(box), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(0.5, 0.5, 21, 21), 3, 3)
        if self._kind == "done":
            _draw_tick(painter, QRectF(4, 4, 14, 14), colour, 2.6)
        else:
            painter.setPen(QColor(colour))
            painter.setFont(theme.mono(12))
            painter.drawText(QRectF(0, 0, 22, 22), int(Qt.AlignmentFlag.AlignCenter), str(self._number))
        painter.end()


class _StepButton(QPushButton):
    def __init__(self, key: str, number: int) -> None:
        super().__init__()
        self.key = key
        self.number = number
        self.setObjectName(f"step{key.capitalize()}")
        self.setProperty("role", "step")
        self.setProperty("selected", "false")
        self.setProperty("step", key)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(13, 10, 13, 10)
        row.setSpacing(12)
        self.mark = _StepMark()
        row.addWidget(self.mark, 0, Qt.AlignmentFlag.AlignVCenter)
        column = QVBoxLayout()
        column.setSpacing(2)
        self.name = _label(f"stepName{key.capitalize()}", theme.sans(14, QFont.Weight.Medium), wrap=True)
        self.name.setProperty("role", "stepName")
        self.name.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        ui.plain(self.name, STEP_NAMES[key])
        self.state = _label(f"stepState{key.capitalize()}", theme.mono(11.5, spacing_em=0.04))
        self.state.setProperty("role", "stepState")
        self.state.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        column.addWidget(self.name)
        column.addWidget(self.state)
        row.addLayout(column, 1)
        self.setMinimumHeight(62)


# ---- the screen -------------------------------------------------------------------------------------------------------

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


def _resolved(folder: Path) -> str:
    """A folder as one string to compare: links resolved, letter case folded (as the line keeps the folder a note was filed in)."""
    return folder_key(folder)


def push_question(address: str, notes: int) -> str:
    """The question before the test push: it sends the library's whole history, so the words say so. ``notes`` is the count of
    notes in the library now (0 also when it could not be read, and then it is left out)."""
    count = f" ({notes} now)" if notes > 0 else ""
    return (f"Send a test to the backup? This sends the library's whole history to {address}: the notes in it{count}, "
            f"their earlier versions and every note deleted before.")


def _backup_job(steps, address: str, folder: Path, github: Callable, git: Callable) -> tuple[str, int]:
    """On the background thread: the privacy answer, and (only for ``private``) how many committed notes a first push would
    send, for the question's words."""
    answer = steps.check_backup(address, folder, github=github, git=git)
    notes = steps.library_note_count(folder, git=git) if answer == "private" else 0
    return answer, notes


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
    (told what a step saved that the running worker follows: ``KEEP_AS`` and ``ENGINE_DEVICE``), the background ``submit``,
    ``github``, ``git``, the folder picker and the question before the test push."""

    finished = Signal()
    leave = Signal()

    def __init__(self, home: Path, line, settings_of: Callable, gate, *, recheck: Callable, add_link: Callable,
                 open_phone: Callable, read_only_mode: bool = False, steps=None, poll_ms: int = 250,
                 submit: Callable = background.submit, github: Callable = net.github, git: Callable = run,
                 choose_folder: Callable = choose_folder, confirm_push: Callable | None = None,
                 open_note: Callable[[str, str | None], None] | None = None,
                 on_saved: Callable[[dict], None] | None = None, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, active_folder: Callable[[], Path | None] | None = None,
                 refresh_path: Callable[[], list[str]] = search_path.refresh) -> None:
        super().__init__()
        self._refresh_path = refresh_path  # the saved search path read again; always on the main thread (see refresh_checks)
        self._left = False  # the window was left (another one took the front) since it last came to the front
        # The folder the running worker files into (None: not known). A backup address tested here reaches the running worker
        # only when it is for that folder; one tested for a folder saved for the next start waits for that start.
        self._active_folder = active_folder or (lambda: None)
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
        self._github = github
        self._git = git
        self._choose_folder = choose_folder
        self._confirm_push = confirm_push or _ask_push
        self._open_note = open_note
        self._on_saved = on_saved
        self._clock = clock
        self._pending: dict[str, tuple[background.Ticket, str, tuple]] = {}  # names, never bound methods (see _start)
        self._checked: _Checked | None = None
        self._selected = "programs"
        self._asking = not read_only_mode and "mode" not in self._marks()
        self._changing = False
        self._narrow = False
        self._stacked = False
        self._pairs: list[tuple[QHBoxLayout, QPushButton]] = []
        self._shown_once = False
        # the engine step
        self._engine_run = None
        self._engine_result = None
        self._engine_label_shown = ""
        self._card: tuple[str | None, str] | None = None  # (the card's name, the suggested device), once asked
        self._device_touched = False
        self._setting_device = False
        # the folder step
        self._folder_busy = False
        self._folder_result = None
        self._folder_touched = False
        self._needs_identity = False
        self._backup_touched = False
        self._backup_filled = False
        self._backup_asked: str | None = None  # the address a check is out for
        self._backup_context: tuple[str, str] | None = None  # the mode and the (resolved) folder it was made for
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

        self.setObjectName("setupPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_bar())
        self._pages = QWidget()
        self._pages_layout = QVBoxLayout(self._pages)
        self._pages_layout.setContentsMargins(0, 0, 0, 0)
        self._pages_layout.setSpacing(0)
        self._mode_page = self._build_mode_page()
        self._steps_page = self._build_steps_page()
        self._pages_layout.addWidget(self._mode_page, 1)
        self._pages_layout.addWidget(self._steps_page, 1)
        column.addWidget(self._pages, 1)
        self._footer = self._build_footer()
        column.addWidget(self._footer)

        self._timer = QTimer(self)
        self._timer.setInterval(poll_ms)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self.select("programs")
        self._show_page()
        if not self._asking:
            self.refresh_checks()
            self._ask_card()
        self._poll_test()
        self._refresh()

    # ---- building ----------------------------------------------------------------------------------------------------

    def _build_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("setupBar")
        column = QVBoxLayout(bar)
        column.setContentsMargins(20, 14, 20, 14)
        column.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(12)
        self.setupBack = _button("setupBack", "‹ Board")
        self.setupBack.setFixedHeight(30)
        self.setupBack.clicked.connect(self.leave)
        self.setupBack.setVisible(self._read_only)
        top.addWidget(self.setupBack)
        label = _label("setupLabel", theme.mono(11.5, spacing_em=0.08))
        label.setProperty("role", "pageTitle")
        ui.plain(label, "FIRST SETUP")
        self.setupCount = _label("setupCount", theme.mono(12))
        self.setupCount.setProperty("role", "settingsMuted")
        top.addWidget(label)
        top.addWidget(self.setupCount)
        top.addStretch(1)
        self.setupMode = _label("setupMode", theme.mono(11.5, spacing_em=0.08))
        self.setupMode.setProperty("role", "settingsMuted")
        self.setupChange = _button("setupChange", "Change")
        self.setupChange.setFixedHeight(26)
        self.setupChange.clicked.connect(self._change_mode)
        top.addWidget(self.setupMode)
        top.addWidget(self.setupChange)
        column.addLayout(top)
        self.setupIntro = _text("setupIntro", muted=True)
        ui.plain(self.setupIntro, INTRO)
        column.addWidget(self.setupIntro)
        self.setupModeText = _text("setupModeText")
        column.addWidget(self.setupModeText)
        return bar

    def _build_mode_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("modePage")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setObjectName("setupPanelScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("setupModePage")
        sides = QHBoxLayout(content)
        sides.setContentsMargins(0, 0, 0, 0)
        sides.addStretch(1)
        holder = QWidget()
        holder.setMaximumWidth(760)
        holder.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        column = QVBoxLayout(holder)
        column.setContentsMargins(16, 20, 16, 20)
        column.setSpacing(14)
        sides.addWidget(holder, 100)
        sides.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        column.addWidget(_heading("modeTitle", QUESTION))
        for key, title, words, button_text in MODE_CARDS:
            column.addWidget(self._mode_card(key, title, words, button_text))
        self.modeMessage = _text("modeMessage")
        column.addWidget(self.modeMessage)
        _show(self.modeMessage, "")
        self.modeKeep = _button("modeKeep", "Keep it as it is")
        self.modeKeep.clicked.connect(self._keep_mode)
        self.modeKeep.hide()
        column.addWidget(self.modeKeep, 0, Qt.AlignmentFlag.AlignLeft)
        column.addStretch(1)
        self._mode_column = column
        return page

    def _mode_card(self, key: str, title: str, words: str, button_text: str) -> QFrame:
        card = QFrame()
        card.setObjectName(f"mode{key.capitalize()}Card")
        card.setProperty("role", "optionCard")
        card.setProperty("suggested", "true" if key == "folder" else "false")
        column = QVBoxLayout(card)
        column.setContentsMargins(16, 14, 16, 14)
        column.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(10)
        name = _label(f"mode{key.capitalize()}Title", theme.sans(14, QFont.Weight.Medium))
        name.setProperty("role", "settingsText")
        ui.plain(name, title)
        head.addWidget(name)
        if key == "folder":
            tag = _label("modeFolderTag", theme.mono(10.5, spacing_em=0.06))
            tag.setProperty("role", "optionTag")
            tag.setFixedHeight(18)
            ui.plain(tag, "SUGGESTED")
            head.addWidget(tag)
        head.addStretch(1)
        column.addLayout(head)
        body = _text(f"mode{key.capitalize()}Text", muted=True)
        ui.plain(body, words)
        column.addWidget(body)
        button = _primary(f"mode{key.capitalize()}", button_text) if key == "folder" else _button(
            f"mode{key.capitalize()}", button_text)
        if key != "folder":
            button.setFixedHeight(34)
        button.setProperty("mode", key)
        button.clicked.connect(self._mode_pressed)
        column.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        return card

    def _build_steps_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("stepsPage")
        self._body = QBoxLayout(QBoxLayout.Direction.LeftToRight, page)
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(0)
        self._list = QFrame()
        self._list.setObjectName("setupList")
        self._list.setProperty("narrow", "false")
        self._list.setFixedWidth(300)
        self._grid = QGridLayout(self._list)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(0)
        self._buttons: dict[str, _StepButton] = {}
        for number, key in enumerate(STEP_NAMES, start=1):
            button = _StepButton(key, number)
            button.clicked.connect(self._step_pressed)
            self._buttons[key] = button
        self._arrange_list()
        self._list_stretch_row = len(STEP_NAMES)
        self._grid.setRowStretch(self._list_stretch_row, 1)
        scroll = QScrollArea()
        scroll.setObjectName("setupPanelScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("setupPanel")
        self._panels_column = QVBoxLayout(content)
        self._panels_column.setContentsMargins(24, 20, 24, 20)
        self._panels_column.setSpacing(14)
        scroll.setWidget(content)
        self._panels: dict[str, QWidget] = {}
        for key, build in (("programs", self._build_programs), ("engine", self._build_engine),
                           ("folder", self._build_folder), ("phone", self._build_phone),
                           ("shortcut", self._build_shortcut), ("test", self._build_test)):
            panel = QWidget()
            panel.setObjectName(f"panel{key.capitalize()}")
            body = QVBoxLayout(panel)
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(14)
            build(body)
            self._panels[key] = panel
            self._panels_column.addWidget(panel)
            panel.hide()
        self._panels_column.addStretch(1)
        self._body.addWidget(self._list)
        self._body.addWidget(scroll, 1)
        return page

    def _arrange_list(self) -> None:
        columns = 2 if self._narrow else 1
        for button in self._buttons.values():
            self._grid.removeWidget(button)
        for index, button in enumerate(self._buttons.values()):
            self._grid.addWidget(button, index // columns, index % columns)
            button.setMinimumHeight(52 if self._narrow else 62)
        for column in range(2):
            self._grid.setColumnStretch(column, 1 if column < columns else 0)

    def _build_footer(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("setupFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(20, 12, 20, 12)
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
        self._footer_row = row
        return footer

    # -- the panels --

    def _pair(self, field: QLineEdit, button: QPushButton) -> QHBoxLayout:
        field.setMinimumWidth(200)
        field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(field, 1)
        row.addWidget(button, 0)
        self._pairs.append((row, button))
        return row

    def _build_programs(self, body: QVBoxLayout) -> None:
        body.addWidget(_heading("programsTitle", STEP_NAMES["programs"]))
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
        body.addWidget(_heading("engineTitle", STEP_NAMES["engine"]))
        words = _text("engineWords", muted=True)
        ui.plain(words, _PANEL_WORDS["engine"])
        body.addWidget(words)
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
        start = QHBoxLayout()
        self.engineStart = _primary("engineStart", "Download the engine")
        self.engineStart.clicked.connect(self._start_engine_pressed)
        self.engineProcessor = _button("engineProcessor", "Use the processor instead")
        self.engineProcessor.setFixedHeight(34)
        self.engineProcessor.clicked.connect(self._use_processor)
        start.addWidget(self.engineStart)
        start.addWidget(self.engineProcessor)
        start.addStretch(1)
        body.addLayout(start)
        self.engineProcessor.hide()
        self._engine_box = QFrame()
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
        self.engineResult = _mono_text("engineResult", muted=False)
        body.addWidget(self.engineResult)
        _show(self.engineResult, "")

    def _build_folder(self, body: QVBoxLayout) -> None:
        body.addWidget(_heading("folderTitle", STEP_NAMES["folder"]))
        self.folderWords = _text("folderWords", muted=True)
        body.addWidget(self.folderWords)
        body.addWidget(_section_label("folderLabel", "FOLDER"))
        self.folderEdit = _field("folderEdit", "Transcripts folder")
        self.folderEdit.setFont(theme.mono(12.5))
        self.folderEdit.textEdited.connect(self._folder_typed)
        self.folderChoose = _button("folderChoose", "Choose folder…")
        self.folderChoose.setFixedHeight(32)
        self.folderChoose.clicked.connect(self._choose)
        body.addLayout(self._pair(self.folderEdit, self.folderChoose))
        self.folderNote = _text("folderNote", muted=True)
        ui.plain(self.folderNote, self._steps.OTHER_SOFTWARE)
        body.addWidget(self.folderNote)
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
        self.backupGroup = QWidget()
        self.backupGroup.setObjectName("backupGroup")
        backup = QVBoxLayout(self.backupGroup)
        backup.setContentsMargins(0, 0, 0, 0)
        backup.setSpacing(6)
        backup.addWidget(_section_label("backupLabel", "BACKUP ON GITHUB (OPTIONAL)"))
        self.backupEdit = _field("backupEdit", "Backup address", "https://github.com/you/transcripts.git")
        self.backupEdit.setFont(theme.mono(12.5))
        self.backupEdit.textEdited.connect(self._backup_typed)
        self.backupTest = _button("backupTest", "Test backup")
        self.backupTest.setFixedHeight(32)
        self.backupTest.clicked.connect(self._test_backup)
        backup.addLayout(self._pair(self.backupEdit, self.backupTest))
        note = _text("backupNote", muted=True)
        ui.plain(note, "Make it a private repository. Your notes stay on this laptop either way.")
        backup.addWidget(note)
        self.backupResult = _mono_text("backupResult", muted=False)
        backup.addWidget(self.backupResult)
        _show(self.backupResult, "")
        body.addWidget(self.backupGroup)
        self.backupGroup.hide()
        self.folderResult = _mono_text("folderResult", muted=False)
        body.addWidget(self.folderResult)
        _show(self.folderResult, "")
        self.folderUse = _primary("folderUse", "Use this folder")
        body.addWidget(self.folderUse, 0, Qt.AlignmentFlag.AlignLeft)
        self.folderUse.clicked.connect(self._use_folder)

    def _build_phone(self, body: QVBoxLayout) -> None:
        body.addWidget(_heading("phoneTitle", STEP_NAMES["phone"]))  # as the other panels (the side list says OPTIONAL or LATER)
        words = _text("phoneWords", muted=True)
        ui.plain(words, _PANEL_WORDS["phone"])
        body.addWidget(words)
        self.phoneState = _text("phoneState")
        body.addWidget(self.phoneState)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.phoneOpen = _primary("phoneOpen", "Set up the phone inbox…")
        self.phoneOpen.clicked.connect(self._open_phone_pressed)
        self.phoneLater = _button("phoneLater", "Later, paste links only")
        self.phoneLater.setFixedHeight(34)
        self.phoneLater.clicked.connect(self._phone_later)
        buttons.addWidget(self.phoneOpen)
        buttons.addWidget(self.phoneLater)
        buttons.addStretch(1)
        body.addLayout(buttons)

    def _build_shortcut(self, body: QVBoxLayout) -> None:
        body.addWidget(_heading("shortcutTitle", STEP_NAMES["shortcut"]))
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
        body.addWidget(_heading("testTitle", STEP_NAMES["test"]))
        words = _text("testWords", muted=True)
        ui.plain(words, _PANEL_WORDS["test"])
        body.addWidget(words)
        self.testEdit = _field("testEdit", "Test link", "Paste a short public video link")
        self.testRun = _primary("testRun", "Try it")
        self.testRun.clicked.connect(self._try_link)
        self.testEdit.returnPressed.connect(self._try_link)
        body.addLayout(self._pair(self.testEdit, self.testRun))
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
        return settings

    def _saved(self, changes: dict[str, str]) -> None:
        if self._on_saved is not None:
            self._on_saved(dict(changes))

    def _done_flags(self) -> dict[str, bool]:
        checked = self._checked
        return {"programs": bool(checked and checked.programs), "engine": self._engine_done(),
                "folder": bool(checked and checked.folder)}  # (Try one link is recommended, not needed to finish)

    def _engine_failed(self) -> bool:
        """The last run of the engine setup in this window ended badly (its test clip, for one, did not come out right even
        though the engine's files are whole). That result stands until a new run replaces it: it decides the step's state,
        its buttons and Finish, whatever ``engine_problem`` says of the files."""
        return self._engine_result is not None and not self._engine_result.ok

    def _engine_done(self) -> bool:
        return bool(self._checked and self._checked.engine) and not self._engine_failed()

    # ---- the question ------------------------------------------------------------------------------------------------

    def _mode_pressed(self) -> None:
        self._pick_mode(self.sender().property("mode"))

    def _pick_mode(self, mode: str) -> None:
        """The answer is saved at once; only then is the question marked answered, and every step looks again."""
        problem = self._steps.save_values(self._home, {"KEEP_AS": mode})
        if problem is not None:
            _show(self.modeMessage, problem, "bad")
            return
        if "mode" not in self._marks():
            self._steps.add_mark(self._line, "mode")
        self._saved({"KEEP_AS": mode})
        self._mode_value = mode
        self._checked = None  # what was found under the other mode no longer stands: not for the steps, not for Finish
        self._drop_backup_check()
        _show(self.modeMessage, "")
        self._asking = False
        self._changing = False
        self._folder_result = None
        self._needs_identity = False
        _show(self.backupResult, "")
        self._show_page()
        self.refresh_checks()
        self._ask_card()
        self._refresh()

    def _mode_locked(self) -> bool:
        """The mode cannot change once Try one link has put a link in the line: the worker is running then, and a mode that
        changed under it would be used by half a filing."""
        return self._test_id is not None

    def _change_mode(self) -> None:
        if self._mode_locked():
            return
        self._changing = True
        self._asking = True
        self._show_page()

    def _keep_mode(self) -> None:
        self._changing = False
        self._asking = False
        _show(self.modeMessage, "")
        self._show_page()
        self._refresh()

    def _show_page(self) -> None:
        self._mode_page.setVisible(self._asking)
        self._steps_page.setVisible(not self._asking)
        self._footer.setVisible(not self._asking)
        self.modeKeep.setVisible(self._asking and self._changing)
        self._refresh_header()

    def _refresh_header(self) -> None:
        mode = self._mode()
        steps_shown = not self._asking
        self.setupMode.setVisible(steps_shown and not self._read_only)
        self.setupChange.setVisible(steps_shown and not self._read_only)
        locked = self._mode_locked()
        self.setupChange.setEnabled(not locked)
        if locked and not self.setupChange.toolTip():
            ui.tip(self.setupChange, "The mode can't change once a test link has run.")
        elif not locked and self.setupChange.toolTip():
            self.setupChange.setToolTip("")
        _set_text(self.setupMode, "KEEP AS " + ("FOLDER" if mode == "folder" else "LIBRARY"))
        self.setupModeText.setVisible(steps_shown and self._read_only)
        _set_text(self.setupModeText, MODE_TEXT[mode])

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
        self._start("checks", lambda: _check_job(settings_of, steps), "_checked_in")

    def _checked_in(self, ticket: background.Ticket) -> None:
        # Only a successful look at the mode in use now counts. A look that broke, or one begun under the mode that was
        # changed since, leaves nothing standing: Finish needs a good look at the current settings.
        found = ticket.result if ticket.error is None else None
        stale = found is not None and found.settings is not None and found.settings.keep_as != self._mode_value
        if stale:
            found = None
        self._checked = found
        if not stale:  # a look made under the mode that was changed since says nothing: the look after it will
            _show(self.programsChecked, _checked_words(found))
        if self._again:
            self.refresh_checks()
        self._refresh()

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

    # ---- selecting a step ------------------------------------------------------------------------------------------------

    def _step_pressed(self) -> None:
        self.select(self.sender().property("step"))

    def select(self, key: str) -> None:
        """Show the panel of step ``key`` (one of the six)."""
        self._selected = key
        for name, panel in self._panels.items():
            panel.setVisible(name == key)
        self._refresh()

    def current_step(self) -> str:
        return self._selected

    # ---- the status of every step --------------------------------------------------------------------------------------------

    def _status(self) -> dict[str, str]:
        checked = self._checked
        marks = self._marks()
        engine = "todo"
        if self._engine_run is not None:
            engine = "busy"
        elif self._engine_failed():
            engine = "problem"
        elif checked is not None and checked.engine:
            engine = "done"
        folder = "todo"
        if self._folder_busy:
            folder = "busy"
        elif checked is not None and checked.folder:
            folder = "done"
        elif self._folder_result is not None and not self._folder_result.ok and not self._folder_result.needs_identity:
            folder = "problem"
        phone = "done" if checked is not None and checked.phone else "later" if "phone-later" in marks else "optional"
        test = "recommended"  # not tried yet: advised, never needed
        if "test" in marks:
            test = "done"
        elif self._test_view.kind == "busy":
            test = "busy"
        elif self._test_view.kind == "failed":
            test = "problem"
        return {
            "programs": "todo" if checked is None else "done" if checked.programs else "problem",
            "engine": engine, "folder": folder, "phone": phone,
            "shortcut": "done" if self._installed or "shortcut" in marks else "optional", "test": test,
        }

    def _refresh(self) -> None:
        status = self._status()
        self._refresh_header()
        for number, key in enumerate(STEP_NAMES, start=1):
            self._refresh_step(self._buttons[key], number, status[key])
        done = sum(1 for each in status.values() if each in _SETTLED)
        _set_text(self.setupCount, f"{done} of 6 done")
        ok, left = self._steps.can_finish(self._done_flags())
        signature = tuple(status.values())
        if signature != self._status_seen:
            self._status_seen = signature
            self._flash = False
        if self._notice is not None:
            words, kind = self._notice, "bad"
        elif ok:
            words, kind = "Everything needed is done.", "ok"
        else:
            words, kind = f"Still to do: {', '.join(left)}.", "bad" if self._flash else ""
        _set_text(self.setupFooterText, words)
        _tone(self.setupFooterText, kind)
        _set_property(self.setupFinish, "ready", "true" if ok else "false")
        self._refresh_programs()
        self._refresh_engine()
        self._refresh_folder()
        self._refresh_phone()
        self._refresh_shortcut()
        self._refresh_test()

    def _refresh_step(self, button: _StepButton, number: int, state: str) -> None:
        selected = button.key == self._selected
        _set_property(button, "selected", "true" if selected else "false")
        kind = "done" if state in _SETTLED else "problem" if state == "problem" else "selected" if selected else "plain"
        button.mark.set(number, kind)
        _set_text(button.state, STATE_WORDS[state])
        _set_property(button.state, "tone", _STATE_TONES.get(state, ""))
        button.setAccessibleName(f"Step {number}, {STEP_NAMES[button.key]}, {STATE_WORDS[state]}"
                                 + (", selected" if selected else ""))

    # ---- Programs ------------------------------------------------------------------------------------------------------

    def _refresh_programs(self) -> None:
        checked = self._checked
        rows = checked.rows if checked is not None else ()
        keep_as = checked.settings.keep_as if checked is not None and checked.settings is not None else "library"
        signature = (keep_as, tuple((r.name, r.found, r.required, r.why, r.winget) for r in rows))
        if signature != self._programs_signature:
            self._programs_signature = signature
            self._build_program_rows(rows)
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
            self._programs_layout.addWidget(self._program_row(index, row, last=index == len(rows) - 1))

    def _program_row(self, index: int, row, last: bool) -> QFrame:
        frame = QFrame()
        frame.setObjectName(f"programRow{index}")
        frame.setProperty("role", "programRow")
        frame.setProperty("last", "true" if last else "false")
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(12)
        tag = _label(f"programTag{index}", theme.mono(11, QFont.Weight.Medium))
        tag.setProperty("role", "programTag")
        tag.setFixedWidth(64)
        word, tone = ("FOUND", "") if row.found else ("MISSING", "bad") if row.required else ("OPTIONAL", "warn")
        ui.plain(tag, word)
        _set_property(tag, "tone", tone)
        layout.addWidget(tag, 0, Qt.AlignmentFlag.AlignTop)
        column = QVBoxLayout()
        column.setSpacing(2)
        name = _label(f"programName{index}", theme.sans(13, QFont.Weight.Medium), wrap=True)
        name.setProperty("role", "settingsText")
        ui.plain(name, row.name)
        why = _label(f"programWhy{index}", theme.sans(12), wrap=True)
        why.setProperty("role", "settingsMuted")
        ui.plain(why, _GIT_OPTIONAL if row.name == "Git" and not row.required else row.why)
        column.addWidget(name)
        column.addWidget(why)
        if not row.found and row.winget:
            command = f"winget install --id {row.winget} -e"
            line = QHBoxLayout()
            line.setSpacing(8)
            text = _label(f"programWinget{index}", theme.mono(12), wrap=True)
            text.setProperty("role", "command")
            text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            ui.plain(text, command)
            copy = _button(f"programCopy{index}", "Copy")
            copy.setProperty("command", command)
            copy.clicked.connect(self._copy_command)
            line.addWidget(text, 1)
            line.addWidget(copy, 0, Qt.AlignmentFlag.AlignTop)
            column.addLayout(line)
            paste = _label(f"programPaste{index}", theme.sans(12), wrap=True)  # where to run the line, and what to do after
            paste.setProperty("role", "settingsMuted")
            ui.plain(paste, _PASTE_WORDS)
            column.addWidget(paste)
        layout.addLayout(column, 1)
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
        self._refresh_engine()

    def _device_changed(self) -> None:
        if not self._setting_device:
            self._device_touched = True
        self._refresh_engine()

    def _refresh_engine(self) -> None:
        done = self._engine_done()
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
        self.engineNote.setVisible(device == "cpu")
        _set_text(self.engineStart, f"Download the engine ({size_words(engine_setup.download_total(device))})")
        self.engineStart.setVisible(not done and not running)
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
        if self._engine_run is not None:
            return  # one engine setup at a time in this window (the gate refuses a second one as well)
        settings = self._settings()
        if settings is None:
            return
        self._engine_result = None
        self._engine_label_shown = ""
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
        self.engineBar.set_fraction(fraction)
        _set_text(self.enginePercent, "" if fraction is None else f"{int(fraction * 100)}%")
        if finished:
            result = run.result
            self._engine_run = None
            self._engine_result = result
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

    def _backup_typed(self) -> None:
        self._backup_touched = True
        self._drop_backup_check()
        _show(self.backupResult, "")

    def _drop_backup_check(self) -> None:
        """A backup check that is out (or a question waiting on its answer) is about an address, a mode and a folder: when any
        of them changes its answer is thrown away, so a yes is never given to something else."""
        self._backup_asked = None
        self._backup_context = None

    def _choose(self) -> None:
        picked = self._choose_folder(self, self.folderEdit.text().strip())
        if picked:
            self.folderEdit.setText(str(Path(picked)))
            self._folder_touched = True

    def _refresh_folder(self) -> None:
        checked = self._checked
        settings = checked.settings if checked is not None else None
        mode = self._mode()
        _set_text(self.folderWords, _PANEL_WORDS[f"folder-{mode}"])
        self.folderNote.setVisible(mode == "folder")
        self.backupGroup.setVisible(mode == "library")
        self._identity.setVisible(self._needs_identity and mode == "library")
        self.folderUse.setEnabled(not self._folder_busy)
        if settings is not None:
            if not self._folder_touched:
                wanted = str(settings.transcripts if checked.folder else self._steps.suggested_folder())
                if self.folderEdit.text() != wanted:
                    self.folderEdit.setText(wanted)
                    self.folderEdit.setCursorPosition(0)
            if not self._backup_touched and not self._backup_filled:  # the saved address is put in once, never over typing
                self._backup_filled = True
                self.backupEdit.setText(settings.transcripts_remote)
                self.backupEdit.setCursorPosition(0)
        result = self._folder_result
        if result is not None and not self._folder_busy:
            kept = f" Left as it was: {', '.join(result.kept)}." if result.ok and getattr(result, "kept", ()) else ""
            _show(self.folderResult, result.message + kept, "ok" if result.ok else "bad")

    def _use_folder(self) -> None:
        settings = self._settings()
        if settings is None or self._folder_busy:
            return
        text = self.folderEdit.text().strip()
        if not text or _CONTROL.search(text):
            self._folder_say("Type or choose a folder first.", "bad")
            return
        self._drop_backup_check()  # a folder is about to be used: a check made for the one before is not for this one
        identity = None
        if self._needs_identity:
            name, email = self.folderIdentityName.text().strip(), self.folderIdentityEmail.text().strip()
            if not name or not email or _CONTROL.search(name + email):
                self._folder_say("Type your name and email first.", "bad")
                return
            identity = (name, email)
        self._folder_busy = True
        self._folder_result = None
        self.folderUse.setEnabled(False)
        self._folder_say("Preparing the folder…", "")
        steps, home, folder, mode = self._steps, self._home, Path(text), settings.keep_as
        self._start("folder", lambda: steps.prepare_folder(home, settings, folder, mode, identity=identity),
                    "_folder_done")
        self._refresh()

    def _folder_say(self, text: str, kind: str) -> None:
        self._folder_result = None
        _show(self.folderResult, text, kind)

    def _folder_done(self, ticket: background.Ticket) -> None:
        self._folder_busy = False
        self._drop_backup_check()
        if ticket.error is not None:
            self._folder_result = _Plain(False, _UNEXPECTED)
        else:
            result = ticket.result
            self._folder_result = result
            self._needs_identity = bool(getattr(result, "needs_identity", False))
        self.refresh_checks()
        self._refresh()

    def _test_backup(self) -> None:
        address = self.backupEdit.text().strip()
        if not address:
            _show(self.backupResult, "No backup address, so nothing is pushed.")
            return
        checked = self._checked
        if checked is None or not checked.folder or checked.settings is None:
            _show(self.backupResult, "Use this folder first, then test the backup.", "bad")
            return
        if "backup" in self._pending or "push" in self._pending or self._folder_busy:
            return
        _show(self.backupResult, "Checking…")
        self.backupTest.setEnabled(False)
        self._backup_asked = address
        folder = checked.settings.transcripts  # the folder this check, the question and the push are all for
        self._backup_context = (self._mode(), _resolved(folder))
        steps, github, git = self._steps, self._github, self._git
        self._start("backup", lambda: _backup_job(steps, address, folder, github, git), "_backup_checked", address, folder)

    def _backup_checked(self, ticket: background.Ticket, address: str, folder: Path) -> None:
        self.backupTest.setEnabled(True)
        if self.backupEdit.text().strip() != address or self._backup_asked != address or self._backup_context is None:
            return  # edited, or the mode or folder changed, while the check was out: its answer is about something else
        if ticket.error is not None:
            _show(self.backupResult, "Could not check right now. Try again later.", "bad")
            return
        answer, notes = ticket.result
        answer = str(answer).replace("-", "_")
        if answer != "private":
            _show(self.backupResult, *_BACKUP_WORDS.get(answer, _BACKUP_WORDS["unknown"]))
            return
        # What the test really sends is the library's whole history: its notes now, and every note deleted or changed before.
        # The count is of the notes now; a count that could not be read (0) is left out rather than shown as "0 notes".
        question = push_question(address, notes)
        if not self._confirm_push(self, question):
            _show(self.backupResult, "Private repository. Nothing was sent.")
            return
        settings = self._settings_of()
        if settings is None:
            _show(self.backupResult, _NO_SETTINGS, "bad")
            return
        if self._backup_context != (self._mode(), _resolved(folder)) or self._backup_asked != address:
            return  # changed while the question was up (it is modal, but a test or a tray click may get in)
        _show(self.backupResult, "Sending the test…")
        self.backupTest.setEnabled(False)
        steps, git, github, home = self._steps, self._git, self._github, self._home
        # The step is given the folder the check was made for and refuses, changing nothing, when the settings no longer name
        # it, no longer keep it as a library, or it no longer passes the repository check.
        self._start("push", lambda: steps.test_push(home, settings, address, folder=folder, git=git, github=github),
                    "_push_done", address, folder)

    def _push_done(self, ticket: background.Ticket, address: str, folder: Path) -> None:
        self.backupTest.setEnabled(True)
        if ticket.error is not None:
            _show(self.backupResult, _UNEXPECTED, "bad")
            return
        result = ticket.result
        _show(self.backupResult, result.message, "ok" if result.ok else "bad")
        active = self._active_folder()
        if result.ok and active is not None and _resolved(active) == _resolved(folder):
            # The step saved it, and it is for the folder the running worker files into: the worker uses it from now on. For a
            # folder saved for the next start it waits for that start, so another library's history is never sent to it.
            self._saved({"TRANSCRIPTS_REMOTE": address})
        self.refresh_checks()

    # ---- Phone inbox, Shortcut -----------------------------------------------------------------------------------------------

    def _open_phone_pressed(self) -> None:
        self._open_phone()

    def _phone_later(self) -> None:
        self._steps.add_mark(self._line, "phone-later")
        self._refresh()

    def _refresh_phone(self) -> None:
        checked = self._checked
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
        if item_id is None or self._test_view.kind == "done":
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
        if "test" in self._marks():
            return _TestView("done", "A test link was filed earlier.")
        return _TestView("gone", "The test link left the line without being filed. Try it again.")

    def _refresh_test(self) -> None:
        view = self._test_view
        marked = "test" in self._marks()
        busy = view.kind == "busy"
        self.testBusy.setVisible(busy)
        if busy:
            _set_text(self.testBusy, view.text)
        done = view.kind == "done" or (marked and view.kind != "busy")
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

    # ---- the timer, showing and closing ---------------------------------------------------------------------------------------

    def _tick(self) -> None:
        for key, (ticket, done, args) in list(self._pending.items()):
            if ticket.done:
                del self._pending[key]
                getattr(self, done)(ticket, *args)
        self._poll_engine()
        self._poll_test()
        if self.isVisible():
            self._refresh()

    def showEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        super().showEvent(event)
        if self._shown_once and not self._asking:
            self.refresh_checks()  # shown again (back from the phone page): what was saved over there counts
        self._shown_once = True

    def event(self, event) -> bool:
        """The window coming back to the front looks at the programs again (a program installed in PowerShell meanwhile is then
        seen): once for each time it was left, never for the first activation (the opening), never while a look is out, and
        only while this screen is what is showing and has asked its question. Qt tells a widget inside a window of the window's
        own activation as ``WindowActivate`` and ``WindowDeactivate`` (``ActivationChange`` goes to the top-level window only)."""
        kind = event.type()
        if kind == QEvent.Type.WindowDeactivate:
            self._left = True
        elif kind == QEvent.Type.WindowActivate and self._left:
            self._left = False
            if self.isVisible() and not self._asking and "checks" not in self._pending:
                self.refresh_checks()
        return super().event(event)

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        self._timer.stop()
        self._pending.clear()
        super().closeEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        super().resizeEvent(event)
        narrow = self.width() < NARROW_BELOW
        if narrow != self._narrow:
            self._narrow = narrow
            self._body.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
            if narrow:
                self._list.setMinimumWidth(0)
                self._list.setMaximumWidth(16777215)
            else:
                self._list.setFixedWidth(300)
            _set_property(self._list, "narrow", "true" if narrow else "false")
            self._arrange_list()
            side = 12 if narrow else 20
            self._panels_column.setContentsMargins(side, 14 if narrow else 20, side, 14 if narrow else 20)
            self._footer_row.setContentsMargins(side, 12, side, 12)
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


def _ask_push(parent, text: str) -> bool:
    box = QMessageBox(QMessageBox.Icon.Question, "Transcriber", "", QMessageBox.StandardButton.Yes
                      | QMessageBox.StandardButton.No, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    return box.exec() == QMessageBox.StandardButton.Yes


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
            lines.append("README.md is the folder README Transcriber made, so it will be replaced by the library README.")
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
