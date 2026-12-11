"""The Settings screen, shown in place of the board inside the main window (the line keeps running behind it).

One group widget per section, in this order: the transcripts folder, the backup, the phone inbox (its name, the laptop key
and the expiry date), the words that come out wrong, the programs found, the look, what closing the window does, and
updates. The screen holds what the person has typed until Save: the settings file is written only then, by
``settings.write_values`` (comments and order kept, the file replaced in one step), and a hand edit made while the screen
was open is asked about, never overwritten silently.

Every outside call (the backup's Test, the key check, the programs check, the version check) is a job on the one
background thread (``background.py``): the screen's own timer reads the tickets, so a slow answer never freezes the window.
The jobs touch no widget. The laptop key lives in the masked field only until "Check and save" is pressed: it is cleared
from the field at once, checked against the inbox with one call, and kept (in Credential Manager, by ``credential``) only
after GitHub answered 200. It is in no file, log, label, message or tooltip.

The theme is applied at Save without a restart. So are the words and the backup address: Save tells the running worker
(``on_saved``), which uses the words for the next link it starts and checks a new backup address in the background before
it sends anything to it (a cleared one stops the backup at once). The transcripts folder, the inbox and the expiry date
are used the next time Transcript Shelf opens. So is a new backup address while the saved folder is not the one the worker files
into (it would send that library's history to a destination chosen for another): Save writes it and does not tell the worker.

A GitHub address for the library in use is first connected (Task 21f): on the background thread, once the folder is shown
to be the top of a repository of its own with the marker committed (before the network call and again after it) and the
address to be private, ``commit.connect_origin`` adds ``origin`` when there is none (the rule first setup's backup step
shares; git is told not to look above the folder); an ``origin`` that is somebody else's is never changed. Save takes the old
address from the worker at once (nothing can be pushed to it) and tells it the new one only when the job ends, so it never
meets an address without an ``origin``. Any Save, also one that changes nothing, tries again for a saved address whose library
has no ``origin``. The folder, the mode and the address that decide all this are read from the settings file after the write
(a hand edit accepted at the replace prompt counts). A folder (no git call at all), a cleared address (removes nothing, told
at once) and an address that is not a GitHub one skip the connection. A newer Save of the address (``_remote_saved``) makes an
older connection do nothing, tell nothing and take back an ``origin`` it added meanwhile; its telling the worker and a Save's
are each one step with the Save's number, under one lock.

The laptop key is kept for the inbox the settings already name, and only if that name is still the saved one and still the
one on screen when the check ends: a key checked for another name can never replace the working one. The saved name lives in
one ``_InboxGuard`` that the window owns and every Settings screen it opens shares (a Save in any screen changes it), and a
screen that closes drops its own check, so a check left running when Settings was closed cannot store a key after another
screen has saved a different inbox. The check needs a private inbox and a key that can read its issues.

With the transcripts kept in a plain folder (``KEEP_AS=folder``) the whole backup group is hidden (nothing is ever pushed) and
Git is listed as optional. The backup's Test is made in the folder the running app files into, looked at on the background
thread, and says it could not tell when that folder is not there.

Two pages live inside the screen and take the place of its groups while open (``phone_screen.py``): Phone setup and Renew
keys. They save what they save at once, each through this screen: the key check is the same one (``key_check_job``, the same
words), a date or an inbox name goes through ``save_one``/``adopt_saved`` (the settings writer, the shared ``_InboxGuard``,
the running window told as a Save would tell it, and this screen's own fields and "unsaved" baseline brought up to date, so
leaving a page asks nothing and a later Save does not ask about a hand edit it did not make). What this screen has typed and
not saved stays as it was across a visit to a page.

The programs group ends with the speech engine's device: a choice (graphics card or processor) and a Switch button. The
switch is the window's (``switcher.DeviceSwitcher``: its own thread, under the window's reservation of the worker, refused
while a link runs), and this row only starts it and shows its progress in plain words. The choice is not a setting to Save:
only a finished switch writes ``ENGINE_DEVICE``, and the screen then takes the new file as the one it knows, so its own Save
is not asked about a hand edit it did not make.

The transcripts group ends with two buttons (Task 16). Open first setup… (always) asks about unsaved changes as Back does, then
tells the window to put the first setup in this screen's place. Make it a study library… (a folder, with Git found by the
programs check) looks at what the conversion would do on the background thread, shows it (``setup_screen.LibraryPreviewDialog``)
and, on Convert, runs ``steps.make_library`` on a thread of its own under the window's gate (``setup_screen.ConversionRun``),
read on this screen's timer. A conversion still running when the screen is closed is the window's to follow
(``running_conversion``); one that worked tells the running worker through ``on_saved`` (``KEEP_AS=library``).
"""

import dataclasses
import re
import shutil
import threading
from collections.abc import Callable
from datetime import date
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox,
    QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from transcript_shelf import _version, background, credential, net, theme, ui
from transcript_shelf.commit import (
    backup_privacy, connect_origin, marker_committed, origin_state, parse_github_remote, withdraw_origin,
)
from transcript_shelf.engine_setup import engine_problem
from transcript_shelf.line import folder_key
from transcript_shelf.proc import run
from transcript_shelf.repo import repo_problem
from transcript_shelf.settings import (
    THEMES, FileChanged, Settings, SettingsError, _read, _resolved, file_stamp, is_inbox_name, parse_date, write_values,
)
from transcript_shelf.startup import programs_found
from transcript_shelf.switcher import DeviceSwitcher, SwitchRun
from transcript_shelf.window import (
    NARROW_BELOW, _draw_tick, _ElidedLabel, _label, _outlined_button, _set_property, _set_text,
)

FILE_CHANGED_QUESTION = "The settings file changed since you opened Settings. Replace it with what's on screen?"
_UNSAVED_QUESTION = "You have unsaved changes in Settings."
_WORD_LIMIT = 60
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_CHECKING = "Checking…"
# Where "A newer version is out" sends the person: the page's download screen, which shows the warnings and the installer's
# fingerprint before the download. A fixed address: nothing the version check reads (the tag, a field of the answer) and no
# setting ever goes into it (``tests/test_phone_screen.py`` keeps it).
DOWNLOAD_ADDRESS = "https://transcript-shelf.arielmaningas.com/download/"
_DOWNLOAD_NOT_OPENED = "The download page could not be opened."
_BACKUP_NOT_GITHUB = ("That is not a GitHub address. Use https://github.com/owner/name or "
                      "git@github.com:owner/name.git.")
_BACKUP_WORDS = {
    "private": ("Private repository. Backups go here.", "ok"),
    "public": ("This repository is public, so nothing is pushed to it. Make it private first.", "bad"),
    "unknown": ("Could not tell if it is private. Check the internet connection and try again.", "bad"),
    "not_github": (_BACKUP_NOT_GITHUB, "bad"),
}
_KEY_GITHUB_UNUSABLE = "GitHub did not give an answer this can use. Try again."
_STAYS_CURRENT = ("yt-dlp updates itself at each start.\n"
                  "The speech engine is fixed and checked by its fingerprint; a new Transcript Shelf says when it needs a "
                  "newer one and the setup fetches it.\n"
                  "FFmpeg, Git and Deno update through their own installers and are checked at each start.")
_DEVICE_ITEMS = {"Graphics card": "gpu", "Processor": "cpu"}  # what the choice shows, and the device each stands for
_DEVICE_WORDS = {"gpu": "the graphics card", "cpu": "the processor"}
_DEVICE_NOTE = ("A new engine is set up and checked first, and takes the place of the working one only when it passes. "
                "Transcribing on the processor is slower: a 10-minute video takes about 1 to 4 minutes on a recent laptop.")
_TRANSCRIPTS_NOTES = {True: "Notes are written here, as plain files in a folder.",
                      False: "Notes are written here, in a folder that is a git repository of its own."}
_CLOSE_ITEMS = {"Keep running in the tray": "tray", "Quit": "quit"}  # what the choice shows, and the CLOSE_TO each stands for
_CLOSE_NOTE = ("Kept running, it still checks your phone inbox and files links. "
               "To quit, right-click its icon in the tray and choose Quit.")
_SECTIONS = (("transcripts", "TRANSCRIPTS"), ("backup", "BACKUP"), ("phone", "PHONE INBOX"), ("words", "WORDS"),
             ("programs", "PROGRAMS"), ("look", "LOOK"), ("closing", "WHEN I CLOSE THE WINDOW"), ("updates", "UPDATES"))


# ---- the backup address saves, in order ---------------------------------------------------------------------------------

_remote_lock = threading.Lock()
_remote_saves = 0  # how many Saves have changed the backup address in this run, so a slow connection can tell it is out of date


def _remote_saved(tell: Callable[[], None] | None = None) -> int:
    """A Save changed the backup address: its number among them. ``tell`` (what the Save tells the worker) is called before the
    number can be read by anything else, in the same step, so a publication by an older connection is either entirely before
    this Save or finds itself out of date."""
    global _remote_saves
    with _remote_lock:
        _remote_saves += 1
        if tell is not None:
            tell()
        return _remote_saves


def _remote_current() -> int:
    with _remote_lock:
        return _remote_saves


def _remote_is_latest(number: int) -> bool:
    with _remote_lock:
        return number == _remote_saves


def _tell_if_latest(number: int, tell: Callable[[], None]) -> bool:
    """Check that no newer Save has changed the address and tell the worker, as one step (a newer Save's own telling waits
    for this one to end, and one that came first makes this do nothing)."""
    with _remote_lock:
        if number != _remote_saves:
            return False
        tell()
        return True


# ---- the words that come out wrong ----------------------------------------------------------------------------------

def split_words(text: str) -> list[str]:
    """The comma-separated words of ``WORD_LIST`` (the list ends with a full stop, which is not part of a word)."""
    words = [part.strip() for part in text.split(",")]
    words = [word for word in words if word]
    if words and words[-1].endswith("."):
        words[-1] = words[-1][:-1].rstrip()
    return [word for word in words if word]


def join_words(words: list[str]) -> str:
    """The list as ``WORD_LIST`` holds it; no words is an empty value (no prompt for the engine)."""
    return ", ".join(words) + "." if words else ""


_WORDS_HINT = "No words yet. Add a name the transcripts spell wrong, like a course, a person or a product."


class _WordsList(QListWidget):
    """The word list, which says in its own box what it is for while it holds no words (there is no built-in list)."""

    hint = _WORDS_HINT

    def __init__(self) -> None:
        super().__init__()
        self.setAccessibleDescription(self.hint)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.count():
            return
        painter = QPainter(self.viewport())
        painter.setFont(self.font())
        painter.setPen(QColor(theme.tokens()["muted"]))
        area = self.viewport().rect().adjusted(10, 8, -10, -8)
        painter.drawText(area, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
                         self.hint)


# ---- the questions the screen can ask ------------------------------------------------------------------------------

def ask_unsaved(parent) -> str:
    """"save", "discard" or "cancel" (keep editing)."""
    box = QMessageBox(QMessageBox.Icon.Question, "Transcript Shelf", _UNSAVED_QUESTION, parent=parent)
    save = box.addButton("Save", QMessageBox.ButtonRole.AcceptRole)
    discard = box.addButton("Discard", QMessageBox.ButtonRole.DestructiveRole)
    box.addButton("Keep editing", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(save)
    box.exec()
    return "save" if box.clickedButton() is save else "discard" if box.clickedButton() is discard else "cancel"


def ask_replace(parent) -> bool:
    box = QMessageBox(QMessageBox.Icon.Warning, "Transcript Shelf", FILE_CHANGED_QUESTION,
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, parent)
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)
    return box.exec() == QMessageBox.StandardButton.Yes


def choose_folder(parent, start: str) -> str:
    return QFileDialog.getExistingDirectory(parent, "Choose the transcripts folder", start)


# ---- small widgets --------------------------------------------------------------------------------------------------

class _Group(QFrame):
    """One section: a header strip with its capital mono label, then the body the section's widgets go into."""

    def __init__(self, key: str, title: str) -> None:
        super().__init__()
        self.setObjectName(f"{key}Group")
        self.setProperty("role", "settingsGroup")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header = QFrame()
        header.setObjectName(f"{key}Header")
        header.setProperty("role", "settingsHeader")
        strip = QHBoxLayout(header)
        strip.setContentsMargins(14, 8, 14, 8)
        self.label = _label(f"{key}Label", theme.mono(11.5, QFont.Weight.Medium, 0.08))
        self.label.setProperty("role", "settingsLabel")
        ui.plain(self.label, title)
        strip.addWidget(self.label)
        body = QWidget()
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(14, 12, 14, 14)
        self.body.setSpacing(10)
        outer.addWidget(header)
        outer.addWidget(body)


class _ChoiceButton(QPushButton):
    """One choice of a ``_Choice``: the chosen one shows the design's tick as well as its colour."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.isChecked():
            top = (self.height() - 10) / 2
            _draw_tick(QPainter(self), QRectF(9, top, 10, 10), theme.tokens()["accentText"], 3)


class _Choice(QFrame):
    """A few outlined buttons of which exactly one is chosen (a drop-down would need its own drawing in two themes)."""

    changed = Signal()

    def __init__(self, name: str, items: tuple[str, ...]) -> None:
        super().__init__()
        self.setObjectName(name)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for text in items:
            button = _ChoiceButton()
            button.setObjectName(f"{name}{text}")
            button.setProperty("role", "choice")
            button.setCheckable(True)
            ui.plain(button, text)
            button.setFont(theme.sans(12))
            button.setFixedHeight(28)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self._group.addButton(button)
            self._buttons[text] = button
            row.addWidget(button)
            button.toggled.connect(self._toggled)
        row.addStretch(1)
        self._buttons[items[0]].setChecked(True)

    def _toggled(self, on: bool) -> None:
        if on:
            self.changed.emit()

    def count(self) -> int:
        return len(self._buttons)

    def itemText(self, index: int) -> str:
        return list(self._buttons)[index]

    def currentText(self) -> str:
        return next(text for text, button in self._buttons.items() if button.isChecked())

    def setCurrentText(self, text: str) -> None:
        if text in self._buttons:
            self._buttons[text].setChecked(True)


class _InboxGuard:
    """The inbox name the settings file holds now, shared by every Settings screen of one window. A key check's job keeps its
    key only while this is still the inbox it checked it for: it reads the name, and writes the credential, under the lock,
    and a screen changes the name (when it opens, from the file, and when it saves) under the same lock, so a save and a
    credential write never overlap. Only those two moments wait on the lock; typing in a field never does."""

    def __init__(self, inbox: str) -> None:
        self.lock = threading.Lock()
        self.inbox = inbox

    def set(self, inbox: str) -> None:
        with self.lock:
            self.inbox = inbox


class _CheckState:
    """What one screen's key check needs to know from outside it, kept apart from the screen (the job must not hold the
    screen): the inbox name typed in the field now, and whether the screen has been closed. Plain attributes, no lock: the
    window thread sets them and the job reads them, and a stale read is only ever a refusal the person sees."""

    def __init__(self, typed: str) -> None:
        self.typed = typed
        self.closed = threading.Event()


def _field(name: str, accessible: str, placeholder: str = "") -> QLineEdit:
    edit = QLineEdit()
    edit.setObjectName(name)
    edit.setProperty("role", "field")
    edit.setAccessibleName(accessible)
    edit.setFont(theme.sans(13))
    edit.setFixedHeight(32)
    if placeholder:
        edit.setPlaceholderText(placeholder)
    return edit


def _button(name: str, text: str) -> QPushButton:
    button = _outlined_button(name, text)
    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # a settings button is also reached by a click that stays
    return button


def _text(name: str, wrap: bool = True, muted: bool = False) -> QLabel:
    label = _label(name, theme.sans(13), wrap=wrap)
    label.setProperty("role", "settingsMuted" if muted else "settingsText")
    return label


def _row(*items, stretch: int | None = 0) -> QHBoxLayout:
    """A row of widgets; the one at index ``stretch`` takes the spare width (None: none does, and they sit at the left)."""
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(8)
    for index, item in enumerate(items):
        row.addWidget(item, 1 if index == stretch else 0)
    if stretch is None:
        row.addStretch(1)
    return row


def _tone(label: QLabel, kind: str) -> None:
    _set_property(label, "kind", kind)


def _show(label: QLabel, text: str, kind: str = "") -> None:
    """Words under a field: shown with their tone, and gone (no gap) when there are none."""
    ui.plain(label, text)
    _tone(label, kind)
    label.setVisible(bool(text))


# ---- the laptop key's check and the expiry date's words: one home for the Settings group and the two pages ---------------

_KEY_CHECK_FAILED = "Could not check the key right now. Try again."
_SETTINGS_UNWRITABLE = "The settings file could not be written, so nothing was saved."
_FILE_CHANGED_WHILE_SAVING = "The settings file changed while it was being saved. Try again."


def key_check_job(github: Callable, guard: _InboxGuard, state: _CheckState, inbox: str, key: str, *,
                  home: Path | None = None) -> tuple:
    """One check of ``key`` against ``inbox``, to run on the background thread, and the key kept only after GitHub says 200:
    ``(kind, detail, step)`` with kind "ok", "store", "public", "changed", "settings", "net" or "status" (``key_failure_words``
    gives the words). Step 1: the inbox must be a private repository the key can see. Step 2: the key must be able to read
    its issues, which is what collecting the shares needs. (Writing is proven at the first real collection.)

    The key replaces the stored one only if the screen is still open, the name typed is still the one checked, and the
    inbox the settings hold now (any screen may have saved another since) is still that one: the Settings group and the
    Renew page never change the name. With ``home`` (the Phone setup page, whose name field is how the name is changed) a
    different saved name is replaced under the same lock, in the settings file, just before the key is stored, and put back if
    the key then cannot be stored: the name and the key are both kept, or neither."""
    try:
        repo = github("GET", f"/repos/{inbox}", key)
        if repo.status != 200:
            return "status", repo.status, 1
        if not (isinstance(repo.json, dict) and repo.json.get("private") is True):
            return "public", None, 1
        issues = github("GET", f"/repos/{inbox}/issues?per_page=1", key)
    except net.NetError as error:
        return "net", error.status, 0
    if issues.status != 200:
        return "status", issues.status, 2
    with guard.lock:
        if state.closed.is_set() or state.typed != inbox:
            return "changed", None, 0
        previous = guard.inbox
        if previous != inbox:
            if home is None:
                return "changed", None, 0
            try:
                write_values(home, {"INBOX_REPO": inbox}, file_stamp(home))
            except (SettingsError, FileChanged):
                return "settings", None, 0
            guard.inbox = inbox
        try:
            credential.save(key)
        except credential.CredentialError:
            if previous != inbox:
                try:
                    write_values(home, {"INBOX_REPO": previous}, file_stamp(home))
                    guard.inbox = previous
                except (SettingsError, FileChanged):
                    pass  # the name stays the new one, in the file and in the guard alike
            return "store", None, 0
    return "ok", None, 0


def key_failure_words(kind: str, detail: int | None, step: int, inbox: str) -> str:
    """What to say of a key check that did not keep the key (everything ``key_check_job`` returns except "ok")."""
    if kind == "store":
        return "The key could not be saved on this laptop."
    if kind == "settings":
        return _SETTINGS_UNWRITABLE
    if kind == "public":
        return "The inbox must be a private repository"
    if kind == "changed":
        return "The inbox name changed while the key was checked, so the key was not kept. Check it again."
    if kind == "net" and detail is None:
        return "No internet connection"
    if kind == "status" and detail == 401:
        return "The key was refused"
    if kind == "status" and detail in (403, 404):
        return f"The key can't see {inbox}" if step == 1 else f"The key can't read the issues of {inbox}"
    return _KEY_GITHUB_UNUSABLE


def _preview_job(steps, home: Path, settings: Settings, git: Callable) -> tuple:
    """On the background thread: what the conversion would do, and whether git has no name and email on this computer (when the
    logic half can tell: the conversion itself says so too, if it was not asked up front). A refusal comes back as its words."""
    preview = steps.library_preview(home, settings, git=git)
    asker = getattr(steps, "git_identity_missing", None)
    if isinstance(preview, str) or asker is None:
        return preview, False
    try:
        return preview, bool(asker(home, git=git))
    except Exception:  # the question is only an early one: the conversion asks again when it needs the answer
        return preview, False


def days_words(text: str, today: date) -> tuple[str, str]:
    """The words under an expiry date field for what is typed, and their tone ("bad" or "")."""
    text = text.strip()
    if not text:
        return "No date set", ""
    expires = parse_date(text)
    if expires is None:
        return "Use the form YYYY-MM-DD", "bad"
    left = (expires - today).days
    if left > 1:
        return f"{left} days left", ""
    if left == 1:
        return "1 day left", ""
    if left == 0:
        return "Expires today", "bad"
    return f"Expired {-left} day{'' if left == -1 else 's'} ago", "bad"


# ---- the screen -------------------------------------------------------------------------------------------------------

class SettingsScreen(QWidget):
    """``leave`` carries the words for the reply line (empty when nothing was saved): the window then shows the board.
    Everything outside the screen is passed in: ``submit`` (the background thread's), ``github``, ``git``, ``which``,
    ``today``, the two questions and the folder picker, so a test replaces each and no box ever opens. ``inbox_guard`` is
    the window's, shared by its screens (a screen made alone makes its own); ``active_folder`` is the transcripts folder the
    running worker files into, which the backup's Test probes (the saved one takes over at the next start).
    ``device_switcher`` is the window's: with it the programs group has the speech engine's device row, without it that
    row is not there."""

    leave = Signal(str)
    open_setup = Signal()  # Open first setup… (the window shows the setup screen in the screen's place)

    def __init__(self, home: Path, settings: Settings, *, submit: Callable = background.submit,
                 github: Callable = net.github, git: Callable = run, which: Callable = shutil.which,
                 today: Callable[[], date] = date.today, ask_unsaved: Callable = ask_unsaved,
                 ask_replace: Callable = ask_replace, choose_folder: Callable = choose_folder,
                 poll_ms: int = 100, on_saved: Callable[[dict[str, str]], None] | None = None,
                 inbox_guard: _InboxGuard | None = None, active_folder: Path | None = None,
                 device_switcher: DeviceSwitcher | None = None, steps=None, gate=None,
                 ask_convert: Callable | None = None) -> None:
        super().__init__()
        self._steps = steps  # the logic half (None: ``setup_steps``, imported when Make it a study library… is pressed)
        self._gate = gate  # the worker's gate: the conversion runs under the window's reservation of it
        self._ask_convert = ask_convert
        self._conversion = None  # the conversion this screen started, until its end has been shown
        self._library_preview = None  # what it was shown for, to ask again with a name and email if git has none
        self.converted = False  # a conversion finished here: the window then looks at the mode again
        self._switcher = device_switcher
        self._switch_run: SwitchRun | None = None  # the switch this screen started, until its end has been shown
        self._shown_switch_text = ""
        self._on_saved = on_saved  # told what a Save wrote (setting name to new text), so the worker can follow it
        self._inbox_guard = inbox_guard if inbox_guard is not None else _InboxGuard(settings.inbox_repo)
        self._inbox_guard.set(settings.inbox_repo)  # the file as it was read just now is what is saved
        self._check_state = _CheckState(settings.inbox_repo)
        self._active_folder = active_folder if active_folder is not None else settings.transcripts
        self._folder_mode = settings.keep_as == "folder"
        self._home = home
        self._settings = settings
        self._submit = submit
        self._github = github
        self._git = git
        self._which = which
        self._today = today
        self._ask_unsaved = ask_unsaved
        self._ask_replace = ask_replace
        self._choose_folder = choose_folder
        self._stamp = file_stamp(home)  # the file as it was when the screen opened, to notice a hand edit
        self._pending: dict[str, tuple[background.Ticket, str, tuple]] = {}  # see _start: names, never bound methods
        self._narrow = False
        self._poll_ms = poll_ms
        self._link = None  # what the window gives the two pages (``attach_phone``)
        self._page_states: list[_CheckState] = []  # the pages' own key checks' states: closed with this screen
        self.phone_page = None  # the pages, made the first time each is shown
        self.renew_page = None
        self.setObjectName("settingsPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self._stack = QStackedWidget()  # the groups (first), and Phone setup or Renew keys in their place while one is open
        column.addWidget(self._stack)
        main = QWidget()
        main.setObjectName("settingsMain")
        inner = QVBoxLayout(main)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(0)
        inner.addWidget(self._build_bar())
        inner.addWidget(self._build_scroll(), 1)
        inner.addWidget(self._build_footer())
        self._stack.addWidget(main)

        self._initial = self._values_on_screen()
        self._timer = QTimer(self)
        self._timer.setInterval(poll_ms)
        self._timer.timeout.connect(self._poll)
        self._timer.start()
        self._update_days()
        self._refresh_key_status()
        self._check_programs()

    # ---- building ---------------------------------------------------------------------------------------------------

    def _build_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("settingsBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(16, 10, 16, 10)
        row.setSpacing(12)
        self._bar_row = row
        self.backButton = _button("backButton", "← Back")
        self.backButton.setFixedHeight(34)
        self.backButton.clicked.connect(self._back)
        title = _label("settingsTitle", theme.mono(11.5, QFont.Weight.Medium, 0.08))
        title.setProperty("role", "settingsLabel")
        ui.plain(title, "SETTINGS")
        row.addWidget(self.backButton)
        row.addWidget(title)
        row.addStretch(1)
        return bar

    def _build_scroll(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("settingsContent")
        sides = QHBoxLayout(content)
        sides.setContentsMargins(0, 0, 0, 0)
        sides.addStretch(1)
        holder = QWidget()
        holder.setObjectName("settingsColumn")
        holder.setMaximumWidth(760)
        holder.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._groups = QVBoxLayout(holder)
        self._groups.setContentsMargins(16, 14, 16, 14)
        self._groups.setSpacing(12)
        sides.addWidget(holder, 100)
        sides.addStretch(1)
        self.sections: dict[str, _Group] = {}
        builders = (self._build_transcripts, self._build_backup, self._build_phone, self._build_words,
                    self._build_programs, self._build_look, self._build_closing, self._build_updates)
        for (key, title), build in zip(_SECTIONS, builders):
            group = _Group(key, title)
            self.sections[key] = group
            build(group.body)
            self._groups.addWidget(group)
        if self._folder_mode:
            self.sections["backup"].setVisible(False)  # nothing is pushed from a folder: no address, no Test, no notes
        self._groups.addStretch(1)
        scroll.setWidget(content)
        return scroll

    def _build_footer(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("settingsFooter")
        row = QHBoxLayout(footer)
        row.setContentsMargins(16, 10, 16, 10)
        row.setSpacing(8)
        self.statusLine = _text("statusLine", muted=True)
        self.cancelButton = _button("cancelButton", "Cancel")
        self.cancelButton.setFixedHeight(34)
        self.cancelButton.clicked.connect(self._back)
        self.saveButton = QPushButton()
        self.saveButton.setObjectName("saveButton")
        self.saveButton.setProperty("role", "primary")
        ui.plain(self.saveButton, "Save")
        self.saveButton.setFont(theme.sans(13, QFont.Weight.Medium))
        self.saveButton.setFixedHeight(34)
        self.saveButton.setCursor(Qt.CursorShape.PointingHandCursor)
        self.saveButton.clicked.connect(self.save)
        row.addWidget(self.statusLine, 1)
        row.addWidget(self.cancelButton)
        row.addWidget(self.saveButton)
        return footer

    def _build_transcripts(self, body: QVBoxLayout) -> None:
        self.transcriptsEdit = _field("transcriptsEdit", "Transcripts folder")
        self.transcriptsEdit.setText(str(self._settings.transcripts))
        self.transcriptsEdit.setCursorPosition(0)  # a long path shows from its start
        self.transcriptsChoose = _button("transcriptsChoose", "Choose…")
        self.transcriptsChoose.clicked.connect(self._choose)
        body.addLayout(_row(self.transcriptsEdit, self.transcriptsChoose))
        note = _text("transcriptsNote", muted=True)
        ui.plain(note, _TRANSCRIPTS_NOTES[self._folder_mode])
        body.addWidget(note)
        self.transcriptsNote = note
        self.openSetup = _button("openSetup", "Open first setup…")
        self.openSetup.clicked.connect(self._open_setup)
        self.makeLibrary = _button("makeLibrary", "Make it a study library…")
        self.makeLibrary.clicked.connect(self._make_library)
        body.addLayout(_row(self.openSetup, self.makeLibrary, stretch=None))
        self.makeLibrary.hide()  # shown once the programs check has found Git, for a folder

    def _build_backup(self, body: QVBoxLayout) -> None:
        self.backupEdit = _field("backupEdit", "Backup address", "https://github.com/owner/name.git")
        self.backupEdit.setText(self._settings.transcripts_remote)
        self.backupEdit.setCursorPosition(0)
        self.backupEdit.textChanged.connect(self._backup_edited)
        self.backupTest = _button("backupTest", "Test")
        self.backupTest.clicked.connect(self._test_backup)
        body.addLayout(_row(self.backupEdit, self.backupTest))
        self.backupResult = _text("backupResult")
        _show(self.backupResult, "")
        body.addWidget(self.backupResult)
        note = _text("backupNote", muted=True)
        ui.plain(note, "A private GitHub repository. Nothing is pushed until it has been shown to be private. "
                       "Leave empty for no backup.")
        body.addWidget(note)

    def _build_phone(self, body: QVBoxLayout) -> None:
        self.phoneSetup = _button("phoneSetup", "Set up the phone…")
        self.phoneSetup.clicked.connect(self._open_phone)
        body.addLayout(_row(self.phoneSetup, stretch=None))
        self.inboxEdit = _field("inboxEdit", "Inbox name", "owner/name")
        self.inboxEdit.setText(self._settings.inbox_repo)
        self.inboxEdit.textChanged.connect(self._inbox_edited)
        body.addLayout(_row(self.inboxEdit))
        self.keyStatus = _text("keyStatus")
        self.keyReplace = _button("keyReplace", "Replace key…")
        self.keyReplace.clicked.connect(self._show_key_box)
        body.addLayout(_row(self.keyStatus, self.keyReplace))
        self.keyBox = QWidget()
        self.keyBox.setObjectName("keyBox")
        box = QVBoxLayout(self.keyBox)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        self.keyEdit = _field("keyEdit", "Laptop key", "Paste the new key")
        self.keyEdit.setEchoMode(QLineEdit.EchoMode.Password)
        self.keyEdit.setClearButtonEnabled(False)
        self.keyEdit.returnPressed.connect(self._check_key)
        self.keyCheck = _button("keyCheck", "Check and save")
        self.keyCheck.clicked.connect(self._check_key)
        box.addLayout(_row(self.keyEdit, self.keyCheck))
        body.addWidget(self.keyBox)
        self.keyBox.hide()
        self.keyResult = _text("keyResult")
        _show(self.keyResult, "")
        body.addWidget(self.keyResult)
        self.expiryEdit = _field("expiryEdit", "Expiry date", "YYYY-MM-DD")
        self.expiryEdit.setFixedWidth(150)
        expires = self._settings.keys_expire_on
        self.expiryEdit.setText(expires.isoformat() if expires is not None else "")
        self.expiryEdit.textChanged.connect(self._update_days)
        self.expiryDays = _text("expiryDays")
        heading = _text("expiryHeading", muted=True)
        ui.plain(heading, "One date for both keys (this laptop's and the phone's):")
        body.addWidget(heading)
        self.keysRenew = _button("keysRenew", "Renew keys…")
        self.keysRenew.clicked.connect(self._open_renew)
        body.addLayout(_row(self.expiryEdit, self.expiryDays, self.keysRenew, stretch=1))

    def _build_words(self, body: QVBoxLayout) -> None:
        note = _text("wordsNote", muted=True)
        ui.plain(note, "Names and terms the transcriber should spell correctly. Changes apply to new transcripts only.")
        body.addWidget(note)
        self.wordsList = _WordsList()
        self.wordsList.setObjectName("wordsList")
        self.wordsList.setProperty("role", "field")
        self.wordsList.setAccessibleName("Words")
        self.wordsList.setFont(theme.sans(13))
        self.wordsList.setFixedHeight(150)
        self.wordsList.addItems(split_words(self._settings.word_list))
        body.addWidget(self.wordsList)
        self.wordEdit = _field("wordEdit", "Word to add", "A word or name")
        self.wordEdit.returnPressed.connect(self._add_words)
        self.wordAdd = _button("wordAdd", "Add")
        self.wordAdd.clicked.connect(self._add_words)
        self.wordRemove = _button("wordRemove", "Remove")
        self.wordRemove.clicked.connect(self._remove_word)
        body.addLayout(_row(self.wordEdit, self.wordAdd, self.wordRemove))

    def _build_programs(self, body: QVBoxLayout) -> None:
        self.program_rows: dict[str, tuple[QLabel, QLabel]] = {}
        for name in ("FFmpeg", "FFprobe", "yt-dlp", "Git", "Deno", "Speech engine"):
            name_label = _text(f"programName{re.sub(r'[^A-Za-z]', '', name)}", wrap=False)
            optional = name == "Deno" or (name == "Git" and self._folder_mode)  # Git: only a library needs it
            ui.plain(name_label, name + (" (optional)" if optional else ""))
            name_label.setFixedWidth(130)
            # One line, cut with "..." where it does not fit and whole in its tip: a path has no spaces to wrap at, so a
            # wrapping label ran it past the panel's edge, cut mid-letter (the approved drawing ends it with "...").
            where = _ElidedLabel(f"programWhere{re.sub(r'[^A-Za-z]', '', name)}", theme.sans(13))
            where.setProperty("role", "settingsText")
            ui.plain(where, _CHECKING)
            self.program_rows[name] = (name_label, where)
            body.addLayout(_row(name_label, where, stretch=1))
        self.programsCheck = _button("programsCheck", "Check again")
        self.programsCheck.clicked.connect(self._check_programs)
        body.addLayout(_row(self.programsCheck, stretch=None))
        if self._switcher is not None:
            self._build_device(body)

    def _build_device(self, body: QVBoxLayout) -> None:
        """The speech engine's device: the label, the choice with Switch beside it, what it is doing or did, and the note."""
        self.deviceLabel = _text("deviceLabel", wrap=False)
        ui.plain(self.deviceLabel, "Speech engine:")
        body.addWidget(self.deviceLabel)
        self.deviceChoice = _Choice("deviceChoice", tuple(_DEVICE_ITEMS))
        self.deviceChoice.setCurrentText(self._device_item(self._settings.engine_device))
        self.deviceSwitch = _button("deviceSwitch", "Switch")
        self.deviceSwitch.setAccessibleName("Switch the speech engine to the chosen device")
        self.deviceSwitch.clicked.connect(self._switch_device)
        body.addLayout(_row(self.deviceChoice, self.deviceSwitch, stretch=None))
        self.deviceStatus = _text("deviceStatus")
        _show(self.deviceStatus, "")
        body.addWidget(self.deviceStatus)
        note = _text("deviceNote", muted=True)
        ui.plain(note, _DEVICE_NOTE)
        body.addWidget(note)

    def _build_look(self, body: QVBoxLayout) -> None:
        self.themeChoice = _Choice("themeChoice", THEMES)
        self.themeChoice.setCurrentText(self._settings.theme)
        body.addWidget(self.themeChoice)
        note = _text("themeNote", muted=True)
        ui.plain(note, "System follows the Windows app theme. The look changes when you save.")
        body.addWidget(note)

    def _build_closing(self, body: QVBoxLayout) -> None:
        self.closeChoice = _Choice("closeChoice", tuple(_CLOSE_ITEMS))
        chosen = next((item for item, value in _CLOSE_ITEMS.items() if value == self._settings.close_to),
                      "Keep running in the tray")
        self.closeChoice.setCurrentText(chosen)
        body.addWidget(self.closeChoice)
        note = _text("closeNote", muted=True)
        ui.plain(note, _CLOSE_NOTE)
        body.addWidget(note)

    def _build_updates(self, body: QVBoxLayout) -> None:
        self.versionLabel = _text("versionLabel", wrap=False)
        ui.plain(self.versionLabel, f"Transcript Shelf {_version.__version__}")
        self.versionCheck = _button("versionCheck", "Check for a new version")
        self.versionCheck.clicked.connect(self._check_version)
        body.addLayout(_row(self.versionLabel, self.versionCheck))
        self.versionResult = _text("versionResult")
        _show(self.versionResult, "")
        body.addWidget(self.versionResult)
        self.versionDownload = _button("versionDownload", "Open the download page")  # only while a newer version is out
        self.versionDownload.setProperty("tone", "accent")
        self.versionDownload.setAccessibleName("Open the download page for the newer version in your browser")
        self.versionDownload.clicked.connect(self._open_download_page)
        self.versionDownload.setVisible(False)
        body.addLayout(_row(self.versionDownload, stretch=None))
        self.versionOpenResult = _text("versionOpenResult")
        _show(self.versionOpenResult, "")
        body.addWidget(self.versionOpenResult)
        stays = _text("staysCurrent", muted=True)
        ui.plain(stays, _STAYS_CURRENT)
        body.addWidget(stays)

    # ---- what is on the screen --------------------------------------------------------------------------------------

    def _words(self) -> list[str]:
        return [self.wordsList.item(i).text() for i in range(self.wordsList.count())]

    def _values_on_screen(self) -> dict:
        """The values as the settings file would hold them (the folder, the theme and the date as their text)."""
        default_folder = str(self._settings.transcripts)
        return {
            "TRANSCRIPTS_PATH": self.transcriptsEdit.text().strip() or default_folder,
            "TRANSCRIPTS_REMOTE": self.backupEdit.text().strip(),
            "INBOX_REPO": self.inboxEdit.text().strip(),
            "KEYS_EXPIRE_ON": self.expiryEdit.text().strip(),
            "THEME": self.themeChoice.currentText(),
            "CLOSE_TO": _CLOSE_ITEMS[self.closeChoice.currentText()],
            "WORD_LIST": self._words(),
        }

    def has_changes(self) -> bool:
        return self._values_on_screen() != self._initial

    def busy(self) -> bool:
        """Whether a call is still out on the background thread."""
        return bool(self._pending)

    def _say(self, text: str, bad: bool = False) -> None:
        _set_text(self.statusLine, text)
        _tone(self.statusLine, "bad" if bad else "")

    # ---- Save, Cancel and leaving -----------------------------------------------------------------------------------

    def _validate(self) -> tuple[str, QWidget] | None:
        """Why the screen cannot be saved as it is, with the field to look at; None when it can."""
        values = self._values_on_screen()
        for name, field in (("TRANSCRIPTS_PATH", self.transcriptsEdit), ("TRANSCRIPTS_REMOTE", self.backupEdit)):
            if _CONTROL.search(values[name]):
                return "The folder and the backup address must be on one line.", field
        inbox = values["INBOX_REPO"]
        if inbox and not is_inbox_name(inbox):
            return "The inbox name must look like owner/name.", self.inboxEdit
        expiry = values["KEYS_EXPIRE_ON"]
        if expiry and parse_date(expiry) is None:
            return "The expiry date must look like YYYY-MM-DD.", self.expiryEdit
        return None

    def _changes(self) -> dict[str, str]:
        now = self._values_on_screen()
        return {name: join_words(value) if name == "WORD_LIST" else value
                for name, value in now.items() if value != self._initial[name]}

    def save(self) -> bool:
        """Write what changed into the settings file and leave for the board. False (and the screen stays, saying why)
        when something cannot be saved."""
        problem = self._validate()
        if problem is not None:
            self._say(problem[0], bad=True)
            problem[1].setFocus()
            return False
        changes = self._changes()
        if not changes:
            self._connect_saved_backup()  # an address saved earlier that never got its origin is tried again on any Save
            self.leave.emit("Nothing changed, so nothing was saved.")
            return True
        try:
            try:
                write_values(self._home, changes, self._stamp)
            except FileChanged:
                if not self._ask_replace(self):
                    self._say("Not saved: the settings file was changed by hand.", bad=True)
                    return False
                write_values(self._home, changes, self._stamp, replace_changed=True)
        except SettingsError as error:  # its words are our own fixed ones
            self._say(f"{error}.", bad=True)
            return False
        if "INBOX_REPO" in changes:  # the saved inbox is another one now: a key check out for the old one must not store
            self._inbox_guard.set(changes["INBOX_REPO"])
        # The folder, the mode and the address as the file holds them now (a hand edit accepted at the replace prompt stays in
        # the file, so it is the file that says which library this address belongs to, not what the screen opened with).
        folder, keep_as, saved_address = self._saved_values()
        elsewhere = self._saved_folder_is_not_the_workers(folder)
        told = dict(changes)  # what the running worker follows from here on: the words and the backup address
        held_back = bool(told.get("TRANSCRIPTS_REMOTE")) and elsewhere
        if held_back:
            # A new address is for the library in the saved folder; the worker still files into another one until the next
            # start, and would send that library's history to a destination chosen for this one (review finding 11, Task 16c).
            # A cleared address only stops sending, so it is always told.
            del told["TRANSCRIPTS_REMOTE"]
        # An address for a library in use (a folder has no backup, a held-back one is for the next start, one that is not a
        # GitHub address cannot be connected) is first made the library's ``origin`` on the background thread. Meanwhile the
        # worker has no address at all (the old one is taken away in this Save, so no batch can go to it), and is given the new
        # one when the job ends.
        connecting = (keep_as != "folder" and not elsewhere and bool(saved_address)
                      and parse_github_remote(saved_address) is not None)
        if connecting and "TRANSCRIPTS_REMOTE" in told:
            told["TRANSCRIPTS_REMOTE"] = ""

        def tell() -> None:
            if self._on_saved is not None and told:
                self._on_saved(dict(told))

        if "TRANSCRIPTS_REMOTE" in changes:
            wanted = _remote_saved(tell)  # this Save's place among the address saves, and the telling, in one step
        else:
            wanted = _remote_current()
            tell()
        if connecting:
            self._connect_backup(folder, saved_address, wanted, "TRANSCRIPTS_REMOTE" in changes)
        if "THEME" in changes:
            theme.apply(QApplication.instance(), changes["THEME"].lower())
        later = (" The folder, inbox and expiry date are used the next time Transcript Shelf opens."
                 if set(changes) & {"TRANSCRIPTS_PATH", "INBOX_REPO", "KEYS_EXPIRE_ON"} else "")
        if held_back:  # the address waits for the next start too, alone or with the others
            later = (" The folder, inbox, expiry date and backup address are used the next time Transcript Shelf opens."
                     if later else " The backup address is used the next time Transcript Shelf opens.")
        self.leave.emit("Saved." + later)
        return True

    def _saved_values(self) -> tuple[Path, str, str]:
        """The transcripts folder, how it is kept (``folder`` or ``library``) and the backup address as the settings file holds
        them now. The loader's own rule for the folder (a path that is not full is read from the working folder; nothing else is
        expanded), so it is the folder the next start will use; a missing line is what the screen opened with. A file that cannot
        be read gives what is on the screen, which is what was just written."""
        try:
            values = _read(self._home / "settings.env")
        except SettingsError:
            return (_resolved(self._home, self.transcriptsEdit.text().strip()) or self._settings.transcripts,
                    self._settings.keep_as, self.backupEdit.text().strip())
        return (_resolved(self._home, values.get("TRANSCRIPTS_PATH")) or self._settings.transcripts,
                values.get("KEEP_AS") or self._settings.keep_as, values.get("TRANSCRIPTS_REMOTE", ""))

    def _saved_folder_is_not_the_workers(self, saved: Path) -> bool:
        """Whether the transcripts folder as it is saved is not the one the running worker files into."""
        return folder_key(saved) != folder_key(self._active_folder)

    def _connect_saved_backup(self) -> None:
        """A Save that changed nothing: a backup address already saved for the library in use that has no ``origin`` yet (its
        first check could not tell, or it was saved before Settings connected it) is tried again. The job asks nothing of
        GitHub when ``origin`` is there already, and tells the worker only when it has added one."""
        folder, keep_as, address = self._saved_values()
        if (keep_as != "folder" and not self._saved_folder_is_not_the_workers(folder) and address
                and parse_github_remote(address) is not None):
            self._connect_backup(folder, address, _remote_current(), False)

    def _back(self) -> None:
        """Back or Cancel: leave at once with nothing changed, or ask when something is unsaved."""
        if not self.has_changes():
            self.leave.emit("")
            return
        choice = self._ask_unsaved(self)
        if choice == "discard":
            self.leave.emit("")
        elif choice == "save":
            self.save()  # leaves when it worked, stays (saying why) when it did not

    def confirm_leave(self) -> bool:
        """For the window closing: True when nothing is unsaved or the person gave it up; False to stay."""
        if not self.has_changes():
            return True
        choice = self._ask_unsaved(self)
        if choice == "discard":
            return True
        return self.save() if choice == "save" else False

    # ---- the transcripts folder -------------------------------------------------------------------------------------

    def _choose(self) -> None:
        picked = self._choose_folder(self, self.transcriptsEdit.text().strip())
        if picked:
            self.transcriptsEdit.setText(str(Path(picked)))

    # ---- calls on the background thread -----------------------------------------------------------------------------

    def _start(self, key: str, job: Callable[[], object], done: str, *args: object) -> None:
        """Queue ``job``; once it is finished, the method named ``done`` is called with its ticket and ``args``.

        A name, not the method itself or a lambda over ``self``: either would hold the screen from its own ``_pending``, a
        reference cycle that only Python's garbage collector frees, at whatever moment and on whatever thread it next
        runs. A Qt object must be freed on the window's thread at a point Qt expects (once, freed by the collector inside
        Qt's own event handling, it ended the process)."""
        self._pending[key] = (self._submit(job), done, args)

    def _poll(self) -> None:
        for key, (ticket, done, args) in list(self._pending.items()):
            if ticket.done:
                del self._pending[key]
                getattr(self, done)(ticket, *args)
        self._poll_switch()
        self._poll_conversion()

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        """The screen is going (the window closes it on leaving): it stops polling, and answers still out are dropped. A key
        check still out is dropped too, not only its answer: its job will not store the key when it ends. A conversion goes on
        (it is the window's to follow, see ``running_conversion``)."""
        self._timer.stop()
        self._pending.clear()
        self._check_state.closed.set()
        for state in self._page_states:
            state.closed.set()
        for page in (self.phone_page, self.renew_page):
            if page is not None:
                page.shutdown()
        super().closeEvent(event)

    # ---- the backup address -----------------------------------------------------------------------------------------

    def _connect_backup(self, folder: Path, address: str, wanted: int, changed: bool) -> None:
        """Make the saved ``address`` the library's ``origin`` (``commit.connect_origin``, the rule first setup's backup step
        follows too), then tell the worker the address. All of it is one job on the background thread: the folder is looked
        at, and git and GitHub are asked, only there. ``folder`` is touched only while it is the top of a repository of its own
        with the marker committed (checked before the network call and again after it, and git is bound to the folder), only
        when it has no ``origin``, and only once the address is shown private (the check the worker makes before every push).
        An ``origin`` that is somebody else's is never changed. The worker is told the address at the end, whatever happened,
        when the address ``changed`` in this Save (so a public address, a different ``origin`` or a git that cannot run reach
        their own notices), and for an address that did not change only when ``origin`` was added now (so the worker looks
        again). A newer Save of the address (``wanted`` is out of date) makes the job tell nothing, and take back an ``origin``
        it added meanwhile, so the newer address's own connection finds none that is not its own."""
        github, git, on_saved = self._github, self._git, self._on_saved
        library = dataclasses.replace(self._settings, transcripts=folder, keep_as="library", transcripts_remote=address)

        def ready() -> bool:
            return folder.is_dir() and repo_problem(library, git) is None and marker_committed(folder, git)

        def job() -> None:
            announce = changed
            try:
                if (_remote_is_latest(wanted) and ready() and origin_state(folder, address, git) == "none"
                        and backup_privacy(address, github, git, folder) == "private"
                        and _remote_is_latest(wanted) and ready()):
                    if connect_origin(folder, address, git) == "added":
                        announce = True
                        if not _remote_is_latest(wanted):
                            withdraw_origin(folder, address, git)
            except OSError:
                pass  # git could not be started: the worker meets the missing origin itself, as before
            finally:
                if announce and on_saved is not None:
                    _tell_if_latest(wanted, lambda: on_saved({"TRANSCRIPTS_REMOTE": address}))

        self._submit(job)

    def _backup_edited(self) -> None:
        _show(self.backupResult, "")

    def _show_backup(self, text: str, kind: str) -> None:
        _show(self.backupResult, text, kind)

    def _test_backup(self) -> None:
        address = self.backupEdit.text().strip()
        if not address:
            self._show_backup("No backup address, so nothing is pushed.", "")
            return
        if parse_github_remote(address) is None:
            self._show_backup(_BACKUP_NOT_GITHUB, "bad")
            return
        self._show_backup(_CHECKING, "")
        self.backupTest.setEnabled(False)
        github, git = self._github, self._git
        folder = self._active_folder  # the repo the worker pushes from: the probe uses its git configuration

        def job() -> str:  # runs on the background thread: the folder is looked at here, never on the window's thread
            if not folder.is_dir():
                return "unknown"  # never some other folder's git configuration: the repo that matters is not there
            return backup_privacy(address, github, git, folder)

        self._start("backup", job, "_backup_tested", address)

    def _backup_tested(self, ticket: background.Ticket, address: str) -> None:
        self.backupTest.setEnabled(True)
        if self.backupEdit.text().strip() != address:
            return  # the address was edited while the test was out: its answer is about another address, so it is dropped
        if ticket.error is not None:
            self._show_backup("Could not check right now. Try again later.", "bad")
            return
        self._show_backup(*_BACKUP_WORDS.get(ticket.result, _BACKUP_WORDS["unknown"]))

    # ---- the laptop key ---------------------------------------------------------------------------------------------

    def _inbox_edited(self, text: str) -> None:
        self._check_state.typed = text.strip()  # no lock: typing never waits for a credential write

    def _refresh_key_status(self) -> None:
        if not self._settings.inbox_repo:  # no phone inbox: Credential Manager is not asked about a key that has no use
            ui.plain(self.keyStatus, "No phone inbox set up, so no laptop key is used.")
            return
        try:
            saved = credential.exists()
        except credential.CredentialError:
            saved = False
        ui.plain(self.keyStatus, "A laptop key is saved on this laptop." if saved else "No laptop key saved yet.")

    def _show_key(self, text: str, kind: str) -> None:
        _show(self.keyResult, text, kind)

    def _show_key_box(self) -> None:
        self.keyBox.show()
        self.keyEdit.setFocus()

    def _check_key(self) -> None:
        """Check the key in the field against the inbox on the screen, once, and keep it only after GitHub says 200.
        The field is emptied here, before anything else happens, whatever the answer will be."""
        key = self.keyEdit.text().strip()
        self.keyEdit.clear()
        if not self.keyCheck.isEnabled():
            return  # a check is already out
        inbox = self.inboxEdit.text().strip()
        if not is_inbox_name(inbox):
            self._show_key("Type the inbox name (owner/name) first.", "bad")
            return
        if inbox != self._settings.inbox_repo:
            # The key is kept for the inbox the settings name. A key checked for a name that is not saved yet could
            # replace the working key of the saved inbox, so the name is saved first.
            self._show_key("Save the inbox name first, then replace the key.", "bad")
            return
        if not key:
            self._show_key("Paste the new key first.", "bad")
            return
        if not net.valid_key(key):
            self._show_key("That does not look like a GitHub key.", "bad")
            return
        self._show_key(_CHECKING, "")
        self.keyCheck.setEnabled(False)
        github, guard, state = self._github, self._inbox_guard, self._check_state
        # runs on the background thread; the key is kept nowhere but here and in the store
        self._start("key", lambda: key_check_job(github, guard, state, inbox, key), "_key_checked", inbox)

    def _key_checked(self, ticket: background.Ticket, inbox: str) -> None:
        self.keyCheck.setEnabled(True)
        if ticket.error is not None:
            self._show_key(_KEY_CHECK_FAILED, "bad")
            return
        kind, detail, step = ticket.result
        if kind == "ok":
            self._show_key("Laptop key can read the inbox", "ok")
            self.keyBox.hide()
            self._refresh_key_status()
        else:
            self._show_key(key_failure_words(kind, detail, step, inbox), "bad")

    # ---- the expiry date --------------------------------------------------------------------------------------------

    def _update_days(self) -> None:
        words, kind = days_words(self.expiryEdit.text(), self._today())
        ui.plain(self.expiryDays, words)
        _tone(self.expiryDays, kind)

    # ---- the two pages: Phone setup and Renew keys --------------------------------------------------------------------

    def attach_phone(self, **link) -> None:
        """What the window gives the pages (see ``phone_screen.PhoneLink``): the line's meta values and receipts, Check now and
        the state of the checks, the board's phone problem words and reminder sentence, and the way to open things outside.
        Without it the pages still open, with nothing kept and nothing to check."""
        from transcript_shelf.phone_screen import PhoneLink
        self._link = PhoneLink(**link)

    def _page_link(self):
        if self._link is None:
            from transcript_shelf.phone_screen import no_link
            self._link = no_link()  # a screen with no window behind it: the pages work, with nothing kept or checked
        return self._link

    def _open_phone(self) -> None:
        self.show_phone("settings")

    def _open_renew(self) -> None:
        self.show_renew("settings")

    def show_phone(self, origin: str = "settings") -> None:
        """Phone setup in place of the groups. ``origin`` is where its back button goes: "settings" or "board" (leaves)."""
        if self.phone_page is None:
            from transcript_shelf.phone_screen import PhonePage
            self.phone_page = PhonePage(self, self._page_link())
            self.phone_page.back.connect(self._page_back)
            self._stack.addWidget(self.phone_page)
        self.phone_page.show_from(origin)
        self._stack.setCurrentWidget(self.phone_page)

    def show_renew(self, origin: str = "settings") -> None:
        """Renew keys in place of the groups (the board's reminder opens Settings straight here, with origin "board")."""
        if self.renew_page is None:
            from transcript_shelf.phone_screen import RenewPage
            self.renew_page = RenewPage(self, self._page_link())
            self.renew_page.back.connect(self._page_back)
            self._stack.addWidget(self.renew_page)
        self.renew_page.show_from(origin)
        self._stack.setCurrentWidget(self.renew_page)

    def _page_back(self, origin: str) -> None:
        """A page's back button: to the groups, or (opened from the board's reminder) out of Settings. Never asks: what a
        page saves it saved at once, and what Settings has typed and not saved is still on its fields."""
        if origin in ("board", "setup"):  # out of Settings: to the board, or to the first setup that opened the page
            self.leave.emit("")
        else:
            self._show_saved()
            self._stack.setCurrentIndex(0)

    def _show_saved(self) -> None:
        """Back from a page: the key line, the inbox and the date show what is saved now. A field the person edited and did
        not save keeps its text."""
        self._refresh_key_status()
        for name, field, saved in (("INBOX_REPO", self.inboxEdit, self._settings.inbox_repo),
                                   ("KEYS_EXPIRE_ON", self.expiryEdit,
                                    self._settings.keys_expire_on.isoformat() if self._settings.keys_expire_on else "")):
            if field.text().strip() == self._initial[name]:  # not edited since it was last saved or read
                field.setText(saved)
                self._initial[name] = saved

    # What the pages need from this screen.

    @property
    def submit(self) -> Callable:
        return self._submit

    @property
    def github(self) -> Callable:
        return self._github

    @property
    def today(self) -> Callable[[], date]:
        return self._today

    @property
    def poll_ms(self) -> int:
        return self._poll_ms

    @property
    def guard(self) -> _InboxGuard:
        return self._inbox_guard

    @property
    def home(self) -> Path:
        return self._home

    @property
    def check_state(self) -> _CheckState:
        """The state of this screen's own key check (the name typed in its inbox field): the Renew page checks with it."""
        return self._check_state

    def new_check_state(self, typed: str) -> _CheckState:
        """A state for a page's own key check, closed with this screen."""
        state = _CheckState(typed)
        self._page_states.append(state)
        return state

    def saved_settings(self) -> Settings:
        """The settings as they are saved now (what was read when the screen opened, and what a page has saved since)."""
        return self._settings

    def typed_inbox(self) -> str:
        """The inbox name typed in the Settings group, saved or not."""
        return self.inboxEdit.text().strip()

    def save_one(self, name: str, value: str) -> str | None:
        """Save one setting at once (a page's date): None when it is written, else the words to say why not. The file's other
        lines are kept as they are and a hand edit made since this screen opened is not asked about: only this name is
        changed."""
        try:
            write_values(self._home, {name: value}, file_stamp(self._home))
        except FileChanged:
            return _FILE_CHANGED_WHILE_SAVING
        except SettingsError as error:  # its words are our own fixed ones
            return f"{error}."
        self.adopt_saved(name, value)
        return None

    def adopt_saved(self, name: str, value: str) -> None:
        """A page has saved ``name`` (``INBOX_REPO`` or ``KEYS_EXPIRE_ON``): bring this screen up to date as a Save of it
        would, with no change left over for Save or leaving to ask about, and tell the window."""
        field = self.inboxEdit if name == "INBOX_REPO" else self.expiryEdit
        unedited = field.text().strip() == self._initial[name]  # a field the person edited keeps what they typed
        if name == "INBOX_REPO":
            self._settings = dataclasses.replace(self._settings, inbox_repo=value)
            self._inbox_guard.set(value)
        else:
            self._settings = dataclasses.replace(self._settings, keys_expire_on=parse_date(value))
        if unedited:
            field.setText(value)
        self._initial[name] = value
        try:
            self._stamp = file_stamp(self._home)  # the page wrote it: not a hand edit to ask about
        except SettingsError:
            pass
        if self._on_saved is not None:
            self._on_saved({name: value})

    # ---- the words --------------------------------------------------------------------------------------------------

    def _add_words(self) -> None:
        typed = [part.strip() for part in self.wordEdit.text().split(",")]
        typed = [part for part in typed if part]
        if not typed:
            return
        if any(len(word) > _WORD_LIMIT or _CONTROL.search(word) for word in typed):
            self._say(f"A word is one line of up to {_WORD_LIMIT} characters.", bad=True)
            return
        have = {word.lower() for word in self._words()}
        already = []
        for word in typed:
            if word.lower() in have:
                already.append(word)
                continue
            have.add(word.lower())
            self.wordsList.addItem(word)
        self._say(f"{', '.join(already)} {'is' if len(already) == 1 else 'are'} already in the list."
                  if already else "", bad=bool(already))
        self.wordEdit.clear()

    def _remove_word(self) -> None:
        row = self.wordsList.currentRow()
        if row >= 0:
            self.wordsList.takeItem(row)

    # ---- the programs found -----------------------------------------------------------------------------------------

    def _check_programs(self) -> None:
        if "programs" in self._pending:
            return
        for _, where in self.program_rows.values():
            ui.plain(where, _CHECKING)
            where.setToolTip("")  # the last answer's path no longer stands
            _tone(where, "")
        self.programsCheck.setEnabled(False)
        settings, which = self._settings, self._which
        self._start("programs", lambda: programs_found(settings, which), "_programs_checked")

    def _programs_checked(self, ticket: background.Ticket) -> None:
        self.programsCheck.setEnabled(True)
        found = {} if ticket.error is not None else {program.name: program for program in ticket.result}
        git = found.get("Git")  # Make it a study library… needs a folder and Git
        self.makeLibrary.setVisible(self._settings.keep_as == "folder" and git is not None and git.where is not None)
        for name, (_, where) in self.program_rows.items():
            program = found.get(name)
            missing_words = "Not found" + (f": {program.note}" if program is not None and program.note else "")
            shown = program.where if program is not None and program.where else missing_words
            ui.plain(where, shown)
            ui.tip(where, shown)
            missing = program is None or program.where is None
            _tone(where, "bad" if missing and not (program is not None and program.optional) else "")

    # ---- Open first setup… and Make it a study library… ---------------------------------------------------------------

    def _open_setup(self) -> None:
        """The first setup in this screen's place (read only for the mode once setup is done: the window decides). Unsaved
        changes are asked about first, as for Back."""
        if self.confirm_leave():
            self.open_setup.emit()

    def _logic(self):
        if self._steps is None:
            from transcript_shelf import setup_screen
            self._steps = setup_screen._default_steps()
        return self._steps

    def _make_library(self) -> None:
        """Look at what the conversion would do (on the background thread: it runs git), then ask, then convert on a thread of
        its own under the window's reservation of the worker. Nothing is changed before the person says Convert."""
        if self._conversion is not None or "library-preview" in self._pending:
            return
        # The folder shown, the folder saved and the folder the running worker files into must be one: the conversion is of the
        # saved folder, and the worker would otherwise be switched to library mode for a folder that was never converted.
        if self.transcriptsEdit.text().strip() != str(self._settings.transcripts):
            self._say("Save or undo the folder change first.", bad=True)
            return
        if folder_key(self._settings.transcripts) != folder_key(self._active_folder):
            self._say("Restart Transcript Shelf to use the new folder first.", bad=True)
            return
        steps, home, settings, git = self._logic(), self._home, self._settings, self._git
        self.makeLibrary.setEnabled(False)
        self._say("Looking at the folder…")
        self._start("library-preview", lambda: _preview_job(steps, home, settings, git), "_library_previewed")

    def _library_previewed(self, ticket: background.Ticket) -> None:
        if ticket.error is not None:
            self.makeLibrary.setEnabled(True)
            self._say("The folder could not be looked at because of an unexpected problem. Try again.", bad=True)
            return
        preview, identity_missing = ticket.result
        if isinstance(preview, str):  # a refusal, in plain words: nothing was changed
            self.makeLibrary.setEnabled(True)
            self._say(preview, bad=True)
            return
        self._ask_and_convert(preview, identity_missing)

    def _ask_and_convert(self, preview, identity_needed: bool) -> bool:
        """Ask Convert or Cancel (with the name and email when git has none on this computer) and, on Convert, start the
        conversion with them. False when it was cancelled."""
        from transcript_shelf import setup_screen
        ask = self._ask_convert or setup_screen.ask_convert
        answer = ask(self, preview, True) if identity_needed else ask(self, preview)
        if not answer:
            self.makeLibrary.setEnabled(True)
            return False
        identity = answer if isinstance(answer, tuple) else None
        steps, home, settings, gate = self._logic(), self._home, self._settings, self._gate
        on_saved = self._on_saved
        # The step calls this on the conversion's thread, once the mode and the cleared backup address are saved and before the
        # worker is let go: it hands both to the running worker in one call. Only plain attributes and ``LiveSettings`` are
        # touched there, never a widget; the screen's own widgets follow on its timer (``_conversion_worked``).
        publish = ((lambda mode: on_saved({"KEEP_AS": mode, "TRANSCRIPTS_REMOTE": ""})) if on_saved is not None else None)
        self._say("Making a study library…")
        self._library_preview = preview
        self._conversion = setup_screen.ConversionRun().start(
            lambda: steps.make_library(home, settings, preview, gate, identity=identity, publish=publish))
        return True

    def _poll_conversion(self) -> None:
        run = self._conversion
        if run is None or not run.done:
            return
        self._conversion = None
        result = run.result
        self.makeLibrary.setEnabled(True)
        if not result.ok:
            self._say(result.message, bad=True)
            if getattr(result, "needs_identity", False) and self._library_preview is not None:
                # git has no name and email here (nothing was changed): ask for them, then run the same conversion again
                self.makeLibrary.setEnabled(False)
                if not self._ask_and_convert(self._library_preview, True):
                    self.makeLibrary.setEnabled(True)
            return
        self._conversion_worked(result.message)

    def _conversion_worked(self, words: str) -> None:
        """The conversion finished: the running worker follows from its next link (``on_saved``), and the screen takes the new
        file as the one it knows, so its own Save is not asked about a hand edit it did not make."""
        self.converted = True
        self._settings = dataclasses.replace(self._settings, keep_as="library", transcripts_remote="")  # no backup yet
        self.makeLibrary.hide()
        try:
            self._stamp = file_stamp(self._home)
        except SettingsError:
            pass
        if self._on_saved is not None:  # (the step published it already; this covers a step that had nothing to publish to)
            self._on_saved({"KEEP_AS": "library", "TRANSCRIPTS_REMOTE": ""})
        self._show_library_controls()
        self._say(words)

    def _show_library_controls(self) -> None:
        """The controls that depend on the mode, rebuilt for a library: the backup group (with the address empty, as the
        conversion left it, so Save finds nothing changed), the folder's note, and Git no longer optional."""
        self._folder_mode = False
        self.backupEdit.setText("")
        self._initial["TRANSCRIPTS_REMOTE"] = ""
        _show(self.backupResult, "")
        self.sections["backup"].setVisible(True)
        ui.plain(self.transcriptsNote, _TRANSCRIPTS_NOTES[False])
        ui.plain(self.program_rows["Git"][0], "Git")
        self._check_programs()  # Git is looked for as a need now

    def running_conversion(self):
        """The conversion this screen started and has not yet read the end of, finished or not: the window takes it over when the
        screen is closed, so its end (a finished one included, which no timer will read any more) is still said."""
        return self._conversion

    # ---- the speech engine's device ---------------------------------------------------------------------------------

    @staticmethod
    def _device_item(device: str) -> str:
        return next(item for item, value in _DEVICE_ITEMS.items() if value == device)

    def _switch_device(self) -> None:
        """Switch: start the switch the choice names, on the switcher's own thread. Nothing here waits for it."""
        if self._switch_run is not None:
            return  # one is out already
        chosen = _DEVICE_ITEMS[self.deviceChoice.currentText()]
        # Nothing to do only when the setting names this device AND the engine on disk is whole for it. When the settings say
        # the graphics card and the engine is the processor's (the mismatch notice's case, a by-hand --device build), choosing
        # the graphics card is the repair, not a no-op.
        if chosen == self._settings.engine_device and engine_problem(self._settings.engine, chosen) is None:
            _show(self.deviceStatus, f"The speech engine already runs on {_DEVICE_WORDS[chosen]}.")
            return
        run = self._switcher.start(chosen)  # one that cannot begin comes back over, with its reason, shown by the poll
        self._switch_run = run
        self._shown_switch_text = run.text()
        self.deviceSwitch.setEnabled(False)
        self.deviceChoice.setEnabled(False)
        _show(self.deviceStatus, self._shown_switch_text)

    def _poll_switch(self) -> None:
        run = self._switch_run
        if run is None:
            return
        if not run.done:
            text = run.text()
            if text != self._shown_switch_text:  # only a change is drawn
                self._shown_switch_text = text
                _show(self.deviceStatus, text)
            return
        self._switch_run = None
        self.deviceSwitch.setEnabled(True)
        self.deviceChoice.setEnabled(True)
        result = run.result
        if not result.ok:
            self.deviceChoice.setCurrentText(self._device_item(self._settings.engine_device))  # the engine did not change
            _show(self.deviceStatus, result.message, "bad")
            return
        self._settings = dataclasses.replace(self._settings, engine_device=run.device)
        try:
            self._stamp = file_stamp(self._home)  # the switch wrote ENGINE_DEVICE: that is not a hand edit to ask about
        except SettingsError:
            pass
        _show(self.deviceStatus, result.message, "ok")
        self._check_programs()  # the engine is found (or not) for the device it now has

    def running_switch(self) -> SwitchRun | None:
        """The switch this screen started, while it is still running: the window takes it over when the screen is closed, so
        its end is still said."""
        run = self._switch_run
        return run if run is not None and not run.done else None

    # ---- the version ------------------------------------------------------------------------------------------------

    def _show_version(self, text: str, kind: str = "") -> None:
        _show(self.versionResult, text, kind)

    def _check_version(self) -> None:
        if not self.versionCheck.isEnabled():
            return
        self._show_version(_CHECKING)
        self.versionDownload.setVisible(False)  # the last answer no longer stands while a new one is out
        _show(self.versionOpenResult, "")
        self.versionCheck.setEnabled(False)
        github = self._github
        self._start("version", lambda: net.check_release(_version.__version__, github), "_version_checked")

    def _version_checked(self, ticket: background.Ticket) -> None:
        self.versionCheck.setEnabled(True)
        error = ticket.error
        if isinstance(error, net.NetError):
            self._show_version("Could not check: No internet connection." if error.status is None
                               else "Could not check right now. Try again later.", "bad")
            return
        if error is not None:
            self._show_version("Could not check right now. Try again later.", "bad")
            return
        answer = ticket.result
        words = {
            "update": f"A newer version is out: {answer.tag}.",
            "current": "You have the newest version.",
            "ahead": "This version is newer than the newest release.",
            "none": "No releases published yet.",
            "unreadable": "The newest release has a name this version cannot read.",
        }[answer.state]
        self._show_version(words, "ok" if answer.state == "update" else "")
        self.versionDownload.setVisible(answer.state == "update")

    def _open_download_page(self) -> None:
        """The download page, in the person's own browser, through the same opener the phone buttons use. The address is the
        module's constant, never built from the answer."""
        _show(self.versionOpenResult, "")  # a complaint from an earlier press does not outlive a press that works
        try:
            self._page_link().open_outside(DOWNLOAD_ADDRESS)
        except (OSError, ValueError):
            _show(self.versionOpenResult, _DOWNLOAD_NOT_OPENED, "bad")

    # ---- the narrow layout ------------------------------------------------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        narrow = self.width() < NARROW_BELOW
        if narrow != self._narrow:
            self._narrow = narrow
            side = 12 if narrow else 16
            self._groups.setContentsMargins(side, 12 if narrow else 14, side, 12 if narrow else 14)
            self._groups.setSpacing(10 if narrow else 12)
            self._bar_row.setContentsMargins(side, 10, side, 10)
