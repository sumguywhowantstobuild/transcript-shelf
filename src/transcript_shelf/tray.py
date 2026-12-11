"""The tray, the notifications, the close question and the words for carrying on.

Everything that decides something is plain Python with no window in it: ``tray_state`` and ``status_line`` say what
the tray icon shows, ``Watcher`` turns what the line does between two looks into the notifications that are due, and
``Notifier`` says whether one is told (never while the window is in front) and in which words. The Qt parts are small:
``TrayIcon`` (the icon drawn in code, its menu, its pop-up, which is one method a test replaces) and ``CloseQuestion``
(the box asked when the tray's Quit, or a close with the Quit setting, comes while links run or wait). ``window.py`` owns
what closing, hiding and quitting do; this module imports nothing from it.

The words are the approved canvases' (``Notify`` and ``Carry``); the places they differ from the frozen connection are
named in the builder's report.
"""

import ctypes
import re
import urllib.parse
import winreg
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QMenu, QPushButton, QSystemTrayIcon, QVBoxLayout,
)

from transcript_shelf import captions, mark, theme, ui
from transcript_shelf.progress import Progress, clock_text, is_unstoppable, row_title

IDLE_STATUS = "Idle. Nothing waiting."
_BLOCKED_STATUS = "Waiting for the problem to be fixed"
_POPUP_MS = 10000
_NAME = "Transcript Shelf"

TrayState = str  # "idle" | "working" | "needs"
STATES = ("idle", "working", "needs")


# ---- what the tray shows -------------------------------------------------------------------------------------------

def is_busy(snapshot, blocked: bool) -> bool:
    """A link runs, or links wait and the worker is going to take them (it is not held back by a start-up problem)."""
    return snapshot.current is not None or (bool(snapshot.waiting) and not blocked)


def tray_state(snapshot, blocked: bool = False) -> TrayState:
    """``needs`` when any link failed (it wins over working), else ``working`` while a link runs or waits for a worker
    that runs, else ``idle``. ``blocked`` is the window's: the worker is held back, so waiting links are not work."""
    if snapshot.failed:
        return "needs"
    return "working" if is_busy(snapshot, blocked) else "idle"


def step_words(progress: Progress | None) -> str:
    """The step on show in a few words, as the Now panel shows it (``Transcribing 9:23 of 14:46``)."""
    if progress is None:
        return "Starting"
    if progress.route == "post":
        return "Getting the post" if progress.step == "details" else "Filing"
    if progress.step == "download":
        return "Downloading"
    if progress.step == "transcribe":
        length = progress.of or progress.seconds
        if progress.at is not None and length:
            return f"Transcribing {clock_text(progress.at)} of {clock_text(length)}"
        return "Transcribing"
    return "Filing"


def _need_words(count: int) -> str:
    return f"{count} needs you" if count == 1 else f"{count} need you"


def status_line(snapshot, progress: Progress | None, blocked: bool) -> str:
    """The tray menu's first line and its tooltip: what is going on in a sentence."""
    running = snapshot.current is not None
    waiting = len(snapshot.waiting)
    if snapshot.failed:
        return f"{_need_words(len(snapshot.failed))} · {step_words(progress) if running else 'nothing running'}"
    if blocked and not running and waiting:
        return f"{_BLOCKED_STATUS} · {waiting} waiting"
    if running or (waiting and not blocked):
        return step_words(progress) + (f" · {waiting} waiting" if waiting else "")
    return IDLE_STATUS


def carrying_words(item) -> str | None:
    """The reply line at open for the link a stop left running (read before the line's recovery, so ``interrupted`` is
    what it was): it starts again once. None when there is no such link, or it had already been stopped once (it goes
    to Needs you instead, with its own notice)."""
    if item is None or item.interrupted >= 1:
        return None
    return (f'Carrying on: "{row_title(item)}" was running when Transcript Shelf stopped, so it starts again. '
            "If it stops again, it goes to Needs you.")


# ---- when a notification is due, and its words ---------------------------------------------------------------------

@dataclass(frozen=True)
class Emptied:
    """The line emptied after links ran: how many were filed in the run, how many need you now, the first of those
    (its title, or a few words about its link: never the link), and whether the backup is up to date. ``stuck`` is
    ``"stall"`` or ``"unstoppable"`` when the last link's failure was a stuck run: its instructions then ride in this
    one notification."""
    filed: int
    failed: int
    first_failure: str
    backup_up_to_date: bool
    stuck: str = ""


@dataclass(frozen=True)
class NewNeed:
    title: str  # the link's title, or a few words about its link (``link_words``): never the link itself
    reason: str


@dataclass(frozen=True)
class Stuck:
    """A run that could not go on: the engine's stall (no new text; its audio is kept), or, with ``unstoppable``, a
    run whose program could not be stopped (the window's ``take_stuck`` signal)."""
    unstoppable: bool = False


@dataclass(frozen=True)
class StillWorking:
    """The window was hidden to the tray while links run or wait."""


@dataclass(frozen=True)
class InTray:
    """The window was closed and the app kept running in the tray, told the first time ever (the line's ``told_tray``)."""


@dataclass(frozen=True)
class PhoneRefused:
    """The phone inbox's check has newly turned to "the laptop key was refused" (the one before it was not)."""


_SCHEME = re.compile(r"^https?://", re.IGNORECASE | re.ASCII)
_WHOLE_LINK = re.compile(r"https?://\S*", re.IGNORECASE | re.ASCII)
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,78}[a-z0-9])?", re.ASCII)
# A link's host (any subdomain too) names its site; the same sites the Now panel and the lists name.
_SITE_WORDS = (("tiktok.com", "a TikTok link"), ("youtube.com", "a YouTube link"), ("youtu.be", "a YouTube link"),
               ("facebook.com", "a Facebook link"), ("fb.watch", "a Facebook link"),
               ("instagram.com", "an Instagram link"), ("x.com", "an X link"), ("twitter.com", "an X link"))
_STUCK_BODY = "Transcribe stopped: no new text for 10 minutes. The audio is kept; retry when you like."
UNSTOPPABLE_BODY = ("A run could not be stopped. Close Transcript Shelf and open it again; if links still fail, restart "
                    "the laptop.")
_STILL_WORKING_BODY = "Transcript Shelf keeps going in the tray and tells you when all is done."
_IN_TRAY_BODY = "It keeps checking your phone inbox and filing links. To quit, right-click its icon here and choose Quit."
_PHONE_REFUSED_BODY = "The laptop key was refused, so shares are not being collected. They are safe on GitHub."
_TITLE_LIMIT = 60  # Windows shows about 255 characters of a notification
_REASON_LIMIT = 120
_STALL_START = captions.STALL_MESSAGE.partition("{")[0]  # "No new text for "


def is_stall(message: str) -> bool:
    """A failure message that is the engine's stall: no new text for the limit, the run stopped, the audio kept."""
    return message.startswith(_STALL_START)


def link_words(url: str) -> str:
    """A few words about a link for a notification, which Windows shows outside the app (a lock screen, a shared
    screen): the site's name, or its host, and nothing else. Never the path, query, fragment or user information (a
    signed link carries a token there)."""
    try:
        host = urllib.parse.urlsplit(url).hostname or ""  # the host alone: user information and port are dropped
    except ValueError:
        host = ""
    for domain, words in _SITE_WORDS:
        if host == domain or host.endswith("." + domain):
            return words
    return f"a link on {host}" if _HOST.fullmatch(host) else "a link"


def _name(entry) -> str:
    """What a notification calls a link: its title once known, else ``link_words``."""
    return entry.title or link_words(entry.url)


def _cut(text: str, limit: int) -> str:
    text = " ".join(text.split())
    text = link_words(text) if _WHOLE_LINK.fullmatch(text) else _SCHEME.sub("", text, count=1)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


class Notifier:
    """Whether a notification is told, and its words. Only these six events are ever told (nothing for a filed link
    on its own), and none while the window is in front: the board already shows it."""

    _EVENTS = (Emptied, NewNeed, Stuck, StillWorking, InTray, PhoneRefused)

    def should_notify(self, event: object, window_active: bool) -> bool:
        return isinstance(event, self._EVENTS) and not window_active

    def words(self, event: object) -> tuple[str, str, str]:
        """``(title, body, target)``; the target is ``"needs"`` (the click shows Needs you) or ``"board"``."""
        if isinstance(event, Emptied):
            return "All done", self._emptied_body(event), "needs" if event.failed else "board"
        if isinstance(event, NewNeed):
            return "A link needs you", f"{_cut(event.title, _TITLE_LIMIT)}: {_cut(event.reason, _REASON_LIMIT)}", "needs"
        if isinstance(event, Stuck):
            return "A link needs you", UNSTOPPABLE_BODY if event.unstoppable else _STUCK_BODY, "needs"
        if isinstance(event, StillWorking):
            return "Still working", _STILL_WORKING_BODY, "board"
        if isinstance(event, InTray):
            return "Still running in the tray", _IN_TRAY_BODY, "board"
        if isinstance(event, PhoneRefused):
            return "Phone inbox", _PHONE_REFUSED_BODY, "needs"
        raise TypeError(f"no words for {event!r}")

    @staticmethod
    def _emptied_body(event: Emptied) -> str:
        filed = f"{event.filed} filed." if event.filed else ""
        hint = {"stall": f" {_STUCK_BODY}", "unstoppable": f" {UNSTOPPABLE_BODY}"}.get(event.stuck, "")
        if event.failed == 1:
            return f"{filed} 1 needs you: {_cut(event.first_failure, _TITLE_LIMIT)}.{hint}".strip()
        if event.failed:
            return f"{filed} {event.failed} need you.{hint}".strip()
        if not filed:
            return "Nothing new was filed."
        return f"{filed} Backup up to date." if event.backup_up_to_date else filed


class Watcher:
    """Turns each look at the line into the notifications that are due. One per window, fed every poll.

    A link that ran and now nothing runs or waits is "the line emptied": one ``Emptied`` once the empty line has stood
    for a moment and the backup has either settled or waited long enough, so the words can say whether it is up to
    date. A link that fails while others still wait is one ``NewNeed`` (or ``Stuck`` for the engine's stall). The last
    link's failure is told by ``Emptied`` alone, never twice. What stood at the first look (failed links from before)
    is shown by the window and told to nobody."""

    SETTLE = 1.0  # seconds the line stays empty before it is called empty (the backup state needs a moment to follow)
    HOLD = 30.0  # the longest the empty notification waits for a backup that is still going out

    def __init__(self, filed_since: Callable[[float], int]) -> None:
        self._filed_since = filed_since
        self._started = False
        self._known: set[tuple[int, int]] = set()  # failed attempts seen: (row id, attempts), so a retry that fails
        #                                            again is a new failure though it is the same row
        self._done = 0
        self._ran = False  # a link actually ran in this busy spell (seen running, or done, or failed)
        self._spell_wall = 0.0  # the last look before the spell began: filed notes are counted from here
        self._pending: list[_Empty] = []  # empty lines seen and not told yet (waiting for their backup result)

    def update(self, snapshot, blocked: bool, backup_state: str, now: float, wall: float,
               stuck: bool = False) -> list:
        """``stuck`` is the window's ``take_stuck()`` for this look: a run that could not be stopped has just failed."""
        busy = is_busy(snapshot, blocked)
        failed = list(snapshot.failed)
        if not self._started:
            self._started = True
            self._known = {(entry.id, entry.attempts) for entry in failed}
            self._done = snapshot.done
            self._ran = snapshot.current is not None
            self._spell_wall = wall
            return []
        new = [entry for entry in failed if (entry.id, entry.attempts) not in self._known]
        self._known = {(entry.id, entry.attempts) for entry in failed}
        ended = snapshot.done - self._done
        self._done = snapshot.done
        if snapshot.current is not None or ended > 0 or new:  # waiting alone is not a run: it can be taken out again
            self._ran = True
        signalled = None  # the failed attempt the stuck signal belongs to: the unstoppable one, else the first new
        if stuck and new:
            signalled = next((entry for entry in new if is_unstoppable(entry.message)), new[0])
        kinds = [self._kind(entry, entry is signalled) for entry in new]
        events: list = []
        if busy:
            events += self._release(backup_state, now, resumed=True)  # more work: an empty line seen is told now
            events += [self._need(entry, kind) for entry, kind in zip(new, kinds)]
            if not self._ran:
                self._spell_wall = wall
            return events
        if stuck and not new and self._pending:  # the signal came a look after its failure was seen
            late = next((p for p in reversed(self._pending) if p.failed), None)
            if late is not None and not late.stuck:
                late.stuck = "unstoppable"
        if self._ran:  # this empty line is seen once, whatever comes next
            self._pending.append(_Empty(now, self._filed_since(self._spell_wall), len(failed),
                                        _name(failed[0]) if failed else "",
                                        next((kind for kind in kinds if kind), "")))
            self._ran = False
        self._spell_wall = wall
        return self._release(backup_state, now)

    def _release(self, backup_state: str, now: float, resumed: bool = False) -> list:
        """Tell the empty lines that are ready: their backup settled after a moment, or the hold ran out, or more work
        began (the backup then waits for the next empty line, so it is told with what is known)."""
        settled = backup_state not in ("after_line", "pushing")
        told, kept = [], []
        for empty in self._pending:
            waited = now - empty.since
            ready = resumed or (waited >= self.SETTLE and (settled or waited >= self.HOLD))
            (told if ready else kept).append(empty)
        self._pending = kept
        return [Emptied(e.filed, e.failed, e.first, backup_state == "up_to_date", e.stuck) for e in told]

    @staticmethod
    def _kind(entry, signalled: bool) -> str:
        """``"unstoppable"`` for the attempt the stuck signal is for (or whose message says it), ``"stall"`` for the
        engine's stall, else ``""``."""
        if signalled or is_unstoppable(entry.message):
            return "unstoppable"
        return "stall" if is_stall(entry.message) else ""

    @staticmethod
    def _need(entry, kind: str) -> object:
        if kind:
            return Stuck(unstoppable=kind == "unstoppable")
        return NewNeed(_name(entry), entry.message)


@dataclass
class _Empty:
    """An empty line seen, with what it held at that moment, until it is told."""
    since: float
    filed: int
    failed: int
    first: str
    stuck: str


# ---- the icon ---------------------------------------------------------------------------------------------------

def icon_pixmap(state: TrayState, size: int, light_taskbar: bool = False, high_contrast: str | None = None) -> QPixmap:
    """The tray icon for ``state`` at ``size`` px: the mark's shelf and spines (``mark.tray_image``), plain when idle,
    with an amber dot top right while working or a red one when something needs you. The colours are the design's for
    the taskbar's own light or dark scheme (a taskbar is not the window's theme); on a light taskbar the amber is the
    darker ``fill``, since ``accent`` is about 2:1 there. In high contrast (``high_contrast`` is the system's text
    colour) everything is that one colour and the states differ by shape: a ring while working, a filled dot when
    something needs you."""
    if high_contrast is not None:
        dot = {"working": ("ring", high_contrast), "needs": ("fill", high_contrast)}.get(state)
        return QPixmap.fromImage(mark.tray_image(size, high_contrast, high_contrast, dot))
    t = theme.TOKENS["light" if light_taskbar else "dark"]
    amber = t["fill" if light_taskbar else "accent"]
    dot = {"working": ("fill", amber), "needs": ("fill", t["danger"])}.get(state)
    return QPixmap.fromImage(mark.tray_image(size, t["text"], amber, dot))


_COLOR_WINDOWTEXT = 8  # GetSysColor's index for the text colour high contrast themes set


def _system_text_colour() -> str:
    """Windows' own text colour (``GetSysColor``), as ``#rrggbb``: the colour a high contrast theme gives text."""
    value = ctypes.windll.user32.GetSysColor(_COLOR_WINDOWTEXT)  # 0x00BBGGRR
    return f"#{value & 0xFF:02x}{(value >> 8) & 0xFF:02x}{(value >> 16) & 0xFF:02x}"


class _HighContrast(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwFlags", ctypes.c_uint), ("lpszDefaultScheme", ctypes.c_wchar_p)]


_SPI_GETHIGHCONTRAST = 0x0042
_HCF_HIGHCONTRASTON = 0x0001


def _high_contrast_on() -> bool:
    """Windows' high contrast setting (``SystemParametersInfo``), read directly: the taskbar's ``SystemUsesLightTheme``
    says nothing about it. False when it cannot be read."""
    state = _HighContrast(cbSize=ctypes.sizeof(_HighContrast))
    if not ctypes.windll.user32.SystemParametersInfoW(_SPI_GETHIGHCONTRAST, state.cbSize, ctypes.byref(state), 0):
        return False
    return bool(state.dwFlags & _HCF_HIGHCONTRASTON)


def _high_contrast_ink() -> str | None:
    """The colour to draw the tray in when Windows' high contrast is on (its text colour), else None."""
    return _system_text_colour() if _high_contrast_on() else None


_PERSONALIZE = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"


def _taskbar_is_light() -> bool:
    """The taskbar's own shade: Windows' system theme, which is apart from the apps' theme. Not Qt's colour scheme, which
    ``theme.apply`` sets to the app's own theme for the title bars; that is the answer only when Windows' cannot be read."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PERSONALIZE) as key:
            return winreg.QueryValueEx(key, "SystemUsesLightTheme")[0] == 1
    except OSError:
        return QApplication.styleHints().colorScheme() == Qt.ColorScheme.Light


_ASK_WINDOWS = object()  # tray_icon's default: read high contrast from Windows


def tray_icon(state: TrayState, light_taskbar: bool | None = None, high_contrast=_ASK_WINDOWS) -> QIcon:
    """Every tray size Windows may ask for (16 to 48 px, 100% to 300% display scaling). ``light_taskbar`` and
    ``high_contrast`` are read from Windows unless given."""
    light = _taskbar_is_light() if light_taskbar is None else light_taskbar
    ink = _high_contrast_ink() if high_contrast is _ASK_WINDOWS else high_contrast
    icon = QIcon()
    for size in mark.TRAY_SIZES:
        icon.addPixmap(icon_pixmap(state, size, light, ink))
    return icon


class TrayIcon(QSystemTrayIcon):
    """The icon in the notification area. It tells the window what was asked (``openRequested``, ``quitRequested``,
    ``notificationClicked`` with the target of the notification that was clicked) and does nothing else of its own."""

    openRequested = Signal()
    quitRequested = Signal()
    notificationClicked = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.state: TrayState | None = None
        self._status = ""
        self._target = "board"
        self._menu = QMenu()
        self.statusAction = QAction(IDLE_STATUS, self._menu)
        self.statusAction.setEnabled(False)  # the status line is read, not clicked
        self.statusAction.setFont(theme.mono(12))
        self.openAction = QAction("Open Transcript Shelf", self._menu)
        self.openAction.setFont(theme.sans(13, QFont.Weight.DemiBold))
        self.quitAction = QAction("Quit", self._menu)
        self.quitAction.setFont(theme.sans(13))
        for action in (self.statusAction, self.openAction, self.quitAction):
            self._menu.addAction(action)
        self._menu.setMinimumWidth(290)
        self.setContextMenu(self._menu)
        self.openAction.triggered.connect(self.openRequested)
        self.quitAction.triggered.connect(self.quitRequested)
        self.activated.connect(self._activated)
        self.messageClicked.connect(self._clicked)
        # High contrast turned on or off while the app runs: drawn again at once, since the colours cannot carry it. The
        # style hints are held: PySide drops the accessibility hints' handle when its parent's handle is let go.
        self._style_hints = QApplication.styleHints()
        self._style_hints.accessibility().contrastPreferenceChanged.connect(self._redraw)
        self.set_state("idle", IDLE_STATUS)

    def set_state(self, state: TrayState, status: str) -> None:
        if state != self.state:
            self.state = state
            self._redraw()
        if status != self._status:
            self._status = status
            self.setToolTip(f"{_NAME}: {status}")
            self.statusAction.setText(status)

    def _redraw(self, *_changed) -> None:
        """The icon for the current state, in the taskbar's colours (or high contrast's) as Windows says now."""
        self.setIcon(tray_icon(self.state))

    def popup(self, title: str, body: str, target: str) -> None:
        """A Windows notification; clicking it reports ``target``. The one place a notification is raised."""
        self._target = target
        self._show(title, body)

    def _show(self, title: str, body: str) -> None:
        self.showMessage(title, body, QSystemTrayIcon.MessageIcon.NoIcon, _POPUP_MS)  # replaced in tests

    def _activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.openRequested.emit()

    def _clicked(self) -> None:
        self.notificationClicked.emit(self._target)


# ---- the close question -----------------------------------------------------------------------------------------

def close_title(running: int, waiting: int) -> str:
    parts = ([f"{running} running"] if running else []) + ([f"{waiting} waiting"] if waiting else [])
    return "Still working: " + ", ".join(parts) if parts else "Still working"


class CloseQuestion(QDialog):
    """Asked when the tray's Quit is pressed (or the window closed with the Quit setting) while a link runs or waits.
    ``choice`` is ``"keep"`` (Keep working in the tray), ``"quit"`` (Quit now) or ``"cancel"`` (Cancel, Escape, the
    close button)."""

    BODY = ("Keep going in the tray and you'll get a notification when all is done. Or quit now: the line is kept, "
            "and it carries on next time you open it.")

    def __init__(self, running: int, waiting: int, parent=None) -> None:
        super().__init__(parent)
        self.choice = "cancel"
        self.setObjectName("closeQuestion")
        self.setWindowTitle(_NAME)
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setFixedWidth(400)
        column = QVBoxLayout(self)
        column.setContentsMargins(16, 16, 16, 16)
        column.setSpacing(12)
        self.titleLabel = self._label("closeTitle", close_title(running, waiting), theme.sans(15, QFont.Weight.DemiBold))
        self.bodyLabel = self._label("closeBody", self.BODY, theme.sans(13))
        self.bodyLabel.setWordWrap(True)
        column.addWidget(self.titleLabel)
        column.addWidget(self.bodyLabel)
        self.keepButton = self._button("keepButton", "Keep working in the tray", QFont.Weight.DemiBold)
        self.keepButton.setDefault(True)
        self.quitButton = self._button("quitButton", "Quit now")
        self.cancelButton = self._button("cancelButton", "Cancel")
        for button in (self.quitButton, self.cancelButton):
            button.setProperty("role", "outlined")
        column.addWidget(self.keepButton)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.quitButton, 1)
        row.addWidget(self.cancelButton, 1)
        column.addLayout(row)
        self.keepButton.clicked.connect(self._keep)
        self.quitButton.clicked.connect(self._quit)
        self.cancelButton.clicked.connect(self.reject)
        self.keepButton.setFocus()

    @staticmethod
    def _label(name: str, text: str, font: QFont) -> QLabel:
        label = QLabel()
        label.setObjectName(name)
        label.setFont(font)
        ui.plain(label, text)
        return label

    @staticmethod
    def _button(name: str, text: str, weight: QFont.Weight = QFont.Weight.Normal) -> QPushButton:
        button = QPushButton()
        button.setObjectName(name)
        ui.plain(button, text)
        button.setFont(theme.sans(13, weight))
        button.setFixedHeight(34)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _keep(self) -> None:
        self.choice = "keep"
        self.accept()

    def _quit(self) -> None:
        self.choice = "quit"
        self.accept()

    def reject(self) -> None:  # Cancel, Escape and the close button all land here
        self.choice = "cancel"
        super().reject()
