"""The two pages inside Settings that guide a key into place: Phone setup (the inbox name and laptop key of this laptop, then
six steps, the last of which ticks itself when the first share arrives) and Renew keys (four steps, opened by the board's key
reminder or from Settings). ``SettingsScreen`` makes them (``show_phone``, ``show_renew``) and they take the place of its
groups while open.

Each page saves what it saves at once, through the screen (``save_one``, ``adopt_saved``, the one key check
``key_check_job``), so leaving a page never asks anything: a date is written to the settings file by the screen's own writer,
and the inbox name and the laptop key are kept together only after GitHub has answered the one check (the name first, put back
if the key then cannot be stored). The key lives in the masked field until the button is pressed, is cleared from it at once,
and is in no file, log, label, message or tooltip. All outside calls run on the one background thread; the page's own timer
reads its tickets and the window's side, and only the Qt thread touches a widget.

The window's side (the line's receipts and the steps kept in its ``meta`` table, Check now, whether a check is out, the
seconds to the next one, the board's phone problem words and reminder sentence, how to open things outside) comes in one
``PhoneLink``. The steps of Phone setup are kept across restarts in the line's ``meta`` (key ``phone_setup_done``, the numbers
of steps 1 to 5); step 6 is worked out from the receipts and never stored. Renew's progress is kept nowhere.

Every piece of text is set as plain text (``ui.plain``): the inbox name is the person's own typing, the problem words are
the board's.
"""

import hmac
import math
import re
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QBoxLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from transcript_shelf import background, credential, net, resources, theme, ui
from transcript_shelf.settings import is_inbox_name, parse_date
from transcript_shelf.settings_screen import (
    _KEY_CHECK_FAILED, _button, _field, _Group, _show, _text, _tone, days_words, key_check_job, key_failure_words,
)
from transcript_shelf.window import NARROW_BELOW, _draw_tick, _FlowLayout, _label, _link_button, _set_property, _Tick

# The phone guide on GitHub (``docs/PHONE.md``, written by Task 21), at the anchor of each section the buttons name (a test
# keeps the six anchors and the file's headings together). The repository is the one the release check reads
# (``net.RELEASES_PATH``; a test keeps the two together).
GUIDE_ADDRESS = "https://github.com/sumguywhowantstobuild/transcript-shelf/blob/main/docs/PHONE.md"
# The first four are the steps' own buttons (by position); the last two are THIS LAPTOP's "How to make these" (design D10).
GUIDE_SECTIONS = ("making-the-phone-key", "installing-http-shortcuts", "importing-the-shortcut", "renewing-keys",
                  "making-the-inbox", "making-the-laptop-key")
SHORTCUT_FILE = "phone/send-to-transcript-shelf.json"
# The import link for the shortcut is published only once the repository is public; while it was private the file was sent to
# the phone by hand (the phone try). The repository went public on 2026-12-07 (plan 3, Task 12b), so the button opens the
# guide's import section; False brings back the by-hand path.
REPO_IS_PUBLIC = True
STEPS_KEY = "phone_setup_done"  # the line's meta key: "1,3,5", the steps of Phone setup ticked by hand
_PRIVATE_NOTE = "Send this file to the phone yourself (for example by email), then open it with HTTP Shortcuts."
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MARKS = re.compile(r"[1-5]", re.ASCII)
_BAD_DATE = "The expiry date must look like YYYY-MM-DD."
_NO_ROUTE = "Save the inbox name and laptop key above first."
_NO_ROUTE_RENEW = "Save the inbox name and laptop key first."

# (title, where, text) of the six steps of Phone setup, as the approved canvas words them.
PHONE_STEPS = (
    ("Make the phone key", "PHONE'S BROWSER",
     "Signed in to GitHub: a key for the inbox only, with Issues read and write, lasting 366 days. GitHub shows it once."),
    ("Install HTTP Request Shortcuts", "GOOGLE PLAY OR F-DROID",
     "On Google Play it's called HTTP Request Shortcuts; once installed it shows as HTTP Shortcuts. Free and open source."),
    ('Import "Send to Transcript Shelf"', "IN THE APP",
     "Import the ready-made shortcut from the guide, then fill in the inbox name and paste the key into its secret value. "
     "Turn on the app lock. Afterwards copy something else, so the key leaves the clipboard."),
    ("Write down when the key expires", "HERE", "The date GitHub showed when you made the key."),
    ("Share one post", "PHONE",
     'In TikTok, Facebook, Instagram or X: Share, then "Send to Transcript Shelf". "Saved to inbox" should follow.'),
    ("See it arrive here", "HERE", "The laptop checks the inbox when the app opens and every 5 minutes while it runs, "
                                   "in the tray too."),
)
KEY_PLACEHOLDER = "Paste the key you made for this laptop"
KEY_SAVED_PLACEHOLDER = "•••••••••••• Saved. Paste a new key only to replace it."
LAPTOP_INTRO = "First make a private, empty repository on GitHub for your inbox, then a key that can read it."
DONE_WORDS = "Phone setup is done. Share a post any time; it arrives here."
NOT_READY_WORDS = ("The steps are ticked, but the inbox name and laptop key below aren't saved yet, so shares can't "
                   "arrive.")
_PHONE_REPLIES = {1: "Phone key made.", 2: "App installed.", 3: "Shortcut imported.", 4: "Expiry date saved.",
                  5: "Share marked done."}
_HELP = (
    ('"Send to Transcript Shelf" isn\'t in the Share menu.',
     'Tick "Allow Receiving Value from Share Dialog" on the shared_text variable, and "Show as app shortcut on launcher" '
     "on the shortcut (the guide shows both). The first time, Android may put it under More."),
    ('"Key not accepted" on the first share.',
     "The message says whether the key was refused or the inbox can't be found; the guide has both fixes."),
)
RENEW_STEPS = (
    ("New phone key", "PHONE'S BROWSER",
     "Make it with the same settings (inbox only, Issues read and write, 366 days), paste it into the shortcut, then delete "
     "the old key on GitHub."),
    ("New laptop key", "HERE",
     "Make it on GitHub the same way and paste it here. It is checked against the inbox once, then kept in Credential "
     "Manager in place of the old one."),
    ("The new expiry date", "HERE", "One date for both keys, as GitHub showed it."),
    ("Share one post", "PHONE", "Checks the phone side end to end."),
)
_RENEW_DEFAULT = "Do the steps in order; each ticks when it works."
_STACK_BELOW = 520  # narrower than this, a field's button goes under it


def guide_address(section: str) -> str:
    """The guide at one of its six sections. ValueError for anything else, so only these addresses are ever opened."""
    if section not in GUIDE_SECTIONS:
        raise ValueError("not a section of the phone guide")
    return f"{GUIDE_ADDRESS}#{section}"


def short_date(day: date) -> str:
    return f"{day.day} {_MONTHS[day.month - 1]}"


def long_date(day: date) -> str:
    return f"{short_date(day)} {day.year}"


def countdown(seconds: float | None) -> str:
    """" Next check in N minutes." (whole minutes, rounded up, never fewer than one), or nothing when it cannot be said."""
    if seconds is None:
        return ""
    minutes = max(1, math.ceil(seconds / 60))
    return f" Next check in {minutes} minute{'' if minutes == 1 else 's'}."


@dataclass(frozen=True)
class PhoneLink:
    """The window's side of the pages, each a plain call: ``meta_get``/``meta_set`` the line's text values;
    ``received_since(at)`` how many phone shares were recorded at or after ``at`` (wall-clock seconds); ``check_now()``
    asks for a check of the inbox at once; ``checking()`` whether one is out; ``next_check_in()`` seconds to the next
    scheduled one (None when it cannot say); ``problem()`` the board's phone notice words for the last check's problem
    ("" when it had none); ``reminder()`` the board's key reminder sentence ("" when none); ``open_outside(target)``
    ``proc.open_outside``; ``wall()`` the wall clock; ``listed()`` how many checks have finished having read the inbox's list
    (a page compares it with what it was when its step began, to say "nothing in the inbox yet")."""

    meta_get: Callable[[str], str | None]
    meta_set: Callable[[str, str], None]
    received_since: Callable[[float], int]
    check_now: Callable[[], None]
    checking: Callable[[], bool]
    next_check_in: Callable[[], float | None]
    problem: Callable[[], str]
    reminder: Callable[[], str]
    open_outside: Callable[[object], None]
    wall: Callable[[], float]
    listed: Callable[[], int]


def no_link() -> PhoneLink:
    """For a Settings screen with no window behind it: nothing is kept, nothing is checked and nothing is opened."""
    meta: dict[str, str] = {}
    return PhoneLink(meta_get=meta.get, meta_set=meta.__setitem__, received_since=lambda at: 0, check_now=lambda: None,
                     checking=lambda: False, next_check_in=lambda: None, problem=lambda: "", reminder=lambda: "",
                     open_outside=lambda target: None, wall=lambda: 0.0, listed=lambda: 0)


# ---- small widgets ----------------------------------------------------------------------------------------------------

class _StepMark(QWidget):
    """The 24-pixel mark of a step: its number in a thin box, or the green tick (box and tick in the ok colour) when done. A
    spoken name says which, so state is never colour alone."""

    clicked = Signal()

    def __init__(self, number: int) -> None:
        super().__init__()
        self.setFixedSize(24, 24)
        self._number = number
        self._done = False
        self._name()

    def _name(self) -> None:
        self.setAccessibleName(f"Step {self._number}, {'done' if self._done else 'not done'}")

    def set_done(self, done: bool) -> None:
        if done != self._done:
            self._done = done
            self._name()
            self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        self.clicked.emit()

    def paintEvent(self, event) -> None:
        t = theme.tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(t["ok"] if self._done else t["line"]), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(0.5, 0.5, 23, 23), 3, 3)
        if self._done:
            _draw_tick(painter, QRectF(5, 5, 14, 14), t["ok"], 2.6)
        else:
            painter.setPen(QColor(t["muted"]))
            painter.setFont(theme.mono(12, QFont.Weight.Medium))
            painter.drawText(QRectF(0, 0, 24, 24), int(Qt.AlignmentFlag.AlignCenter), str(self._number))
        painter.end()


def _flow(*items: QWidget, hspacing: int = 8, vspacing: int = 6) -> QWidget:
    """Widgets on one line while they fit, wrapping under each other when the window is narrow."""
    holder = QWidget()
    flow = _FlowLayout(holder, hspacing=hspacing, vspacing=vspacing)
    flow.setContentsMargins(0, 0, 0, 0)
    for item in items:
        flow.addWidget(item)
    return holder


def _mono_line(name: str) -> QLabel:
    """A wrapping mono line, its tone set by ``_show`` / ``_tone`` ("ok" or "bad")."""
    label = _text(name, muted=True)
    label.setFont(theme.mono(12))
    return label


def _panel(name: str, header: str, header_name: str) -> tuple[QFrame, QVBoxLayout]:
    """A bordered panel with a capital mono header strip, and the layout the rows go into (no margins: rows draw their own)."""
    frame = QFrame()
    frame.setObjectName(name)
    frame.setProperty("role", "settingsGroup")
    outer = QVBoxLayout(frame)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)
    strip = QFrame()
    strip.setProperty("role", "settingsHeader")
    row = QHBoxLayout(strip)
    row.setContentsMargins(14, 8, 14, 8)
    label = _label(header_name, theme.mono(11.5, QFont.Weight.Medium, 0.08))
    label.setProperty("role", "settingsLabel")
    ui.plain(label, header)
    row.addWidget(label)
    outer.addWidget(strip)
    return frame, outer


class _Page(QWidget):
    """What both pages share: the bar with its back button, a scrolling column of at most 760 pixels, a footer; the tickets
    of the background thread (read by the page's own timer, named, never bound methods, as in Settings); and the narrow
    layout. ``back`` carries where it was opened from ("settings", "board", or "setup" for the first setup's Phone step)."""

    back = Signal(str)

    def __init__(self, screen, link: PhoneLink, prefix: str, title: str) -> None:
        super().__init__()
        # A weak reference: the screen holds its pages, and a page holding the screen back would be a reference cycle that only
        # Python's garbage collector frees, at a moment and on a thread Qt does not expect (see ``SettingsScreen._start``).
        # A page is a Qt child of the screen and never outlives it.
        self._screen_ref = weakref.ref(screen)
        self._link = link
        self._prefix = prefix
        self._origin = "settings"
        self._narrow = False
        self._pending: dict[str, tuple[background.Ticket, str, tuple]] = {}
        self._pairs: list[tuple[QHBoxLayout, QPushButton]] = []
        self._stacked = False
        self._press: int | None = None  # ``listed()`` when Check now was pressed, until that check's outcome has been said
        self._press_busy = False  # a check was seen running since the press
        self.setObjectName(f"{prefix}Page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_bar(title))
        column.addWidget(self._build_scroll(), 1)
        self._footer = self._build_footer()
        column.addWidget(self._footer)
        self._timer = QTimer(self)
        self._timer.setInterval(screen.poll_ms)
        self._timer.timeout.connect(self._tick)

    @property
    def _screen(self):
        return self._screen_ref()

    # -- building --

    def _build_bar(self, title: str) -> QFrame:
        bar = QFrame()
        bar.setObjectName("pageBar")
        self._bar_row = QHBoxLayout(bar)
        self._bar_row.setContentsMargins(16, 10, 16, 10)
        self._bar_row.setSpacing(12)
        self.backButton = _button(f"{self._prefix}Back", "‹ Settings")
        self.backButton.setFixedHeight(34)
        self.backButton.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.backButton.clicked.connect(self._back_pressed)
        self._title = _label(f"{self._prefix}Title", theme.mono(11.5, QFont.Weight.Medium, 0.08))
        self._title.setProperty("role", "pageTitle")
        ui.plain(self._title, title)
        self._bar_row.addWidget(self.backButton)
        self._bar_row.addWidget(self._title)
        if self._prefix == "renew":
            self._bar_row.addStretch(1)  # (Phone setup's progress words take the rest of the bar)
        return bar

    def _build_scroll(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("pageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("pageContent")
        sides = QHBoxLayout(content)
        sides.setContentsMargins(0, 0, 0, 0)
        sides.addStretch(1)
        holder = QWidget()
        holder.setMaximumWidth(760)
        holder.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._column = QVBoxLayout(holder)
        self._column.setContentsMargins(16, 14, 16, 14)
        self._column.setSpacing(12)
        sides.addWidget(holder, 100)
        sides.addStretch(1)
        scroll.setWidget(content)
        return scroll

    def _build_footer(self) -> QFrame:
        footer = QFrame()
        footer.setObjectName("pageFooter")
        self._footer_row = QHBoxLayout(footer)
        self._footer_row.setContentsMargins(16, 10, 16, 10)
        self._footer_row.setSpacing(8)
        return footer

    def _step_row(self, number: int, title: str, where: str, last: bool = False,
                  optional: bool = False) -> tuple[QFrame, _StepMark, QVBoxLayout]:
        """One step: its mark, the title and the mono where-tag (wrapping under each other when narrow), and a column for the
        text and the controls. ``optional`` adds the small bordered OPTIONAL tag after the where-tag, on the same line."""
        prefix = self._prefix
        row = QFrame()
        row.setObjectName(f"{prefix}Step{number}")
        row.setProperty("role", "stepRow")
        row.setProperty("last", "true" if last else "false")
        outer = QHBoxLayout(row)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(12)
        mark = _StepMark(number)
        mark.setObjectName(f"{prefix}Mark{number}")
        outer.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
        body = QVBoxLayout()
        body.setSpacing(6)
        name = _text(f"{prefix}Title{number}", wrap=False)
        name.setFont(theme.sans(14, QFont.Weight.Medium))
        ui.plain(name, title)
        tag = _text(f"{prefix}Where{number}", wrap=False, muted=True)
        tag.setFont(theme.mono(11, spacing_em=0.04))
        ui.plain(tag, where)
        heading = [name, tag]
        if optional:
            chip = _text(f"{prefix}Optional{number}", wrap=False)
            chip.setProperty("role", "optionalTag")
            chip.setFont(theme.mono(10.5, spacing_em=0.06))
            chip.setFixedHeight(17)
            ui.plain(chip, "OPTIONAL")
            heading.append(chip)
        body.addWidget(_flow(*heading, hspacing=10, vspacing=2))
        outer.addLayout(body, 1)
        return row, mark, body

    def _back_pressed(self) -> None:
        self.back.emit(self._origin)

    def _nothing_yet(self) -> str:
        return "Checked: nothing in the inbox yet." + countdown(self._link.next_check_in())

    def _pressed(self) -> None:
        """Check now was pressed: its outcome is said on the footer line when that check ends."""
        self._press = self._link.listed()
        self._press_busy = False

    def _say_outcome(self, arrived: bool, say: Callable[[str, str], None]) -> None:
        """The footer line for the check Check now asked for, once it has ended: what arrived says itself; a check that read
        the list and found nothing new says so (with the countdown); one that ended without reading it says its problem."""
        if self._press is None:
            return
        link = self._link
        if link.checking():
            self._press_busy = True
        if arrived or link.listed() > self._press:
            self._press = None
            if not arrived:
                problem = link.problem()  # a list read, but the key may not close issues: that is still said
                say(problem or self._nothing_yet(), "bad" if problem else "")
        elif self._press_busy:
            if not link.checking():
                self._press = None
                problem = link.problem()
                if problem:
                    say(problem, "bad")

    # -- tickets --

    def _start(self, key: str, job: Callable[[], object], done: str, *args: object) -> None:
        """Queue ``job`` on the background thread; when it is finished the method named ``done`` is called with its ticket
        and ``args`` (a name, as in the Settings screen: a method held from ``_pending`` would be a reference cycle)."""
        self._pending[key] = (self._screen.submit(job), done, args)

    def busy(self) -> bool:
        return bool(self._pending)

    def _tick(self) -> None:
        for key, (ticket, done, args) in list(self._pending.items()):
            if ticket.done:
                del self._pending[key]
                getattr(self, done)(ticket, *args)
        if self.isVisible():
            self._refresh()

    def _refresh(self) -> None:
        raise NotImplementedError

    def show_from(self, origin: str) -> None:
        """Shown again (or first): its back button leads to ``origin``; the timer runs while it is the page in view."""
        self._origin = origin
        ui.plain(self.backButton, {"board": "‹ Board", "setup": "‹ First setup"}.get(origin, "‹ Settings"))
        self._key_saved = self._key_exists()  # the Settings group may have replaced or saved the key since the last visit
        self._timer.start()
        self._refresh()

    def shutdown(self) -> None:
        """Settings is closing: no more polling, and the answers still out are dropped."""
        self._timer.stop()
        self._pending.clear()

    # -- what the pages know of the laptop --

    def _key_exists(self) -> bool:
        try:
            return credential.exists()
        except credential.CredentialError:
            return False

    def _open(self, target: object) -> bool:
        try:
            self._link.open_outside(target)
        except (OSError, ValueError):
            return False
        return True

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        super().resizeEvent(event)
        narrow = self.width() < NARROW_BELOW
        if narrow != self._narrow:
            self._narrow = narrow
            side = 12 if narrow else 16
            self._column.setContentsMargins(side, 12 if narrow else 14, side, 12 if narrow else 14)
            self._column.setSpacing(10 if narrow else 12)
            self._bar_row.setContentsMargins(side, 10, side, 10)
            self._footer_row.setContentsMargins(side, 10, side, 10)
        stacked = self.width() < _STACK_BELOW
        if stacked != self._stacked:
            self._stacked = stacked
            for row, button in self._pairs:
                row.setDirection(QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight)
                row.setAlignment(button, Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag(0))

    def _stretchy(self, field: QLineEdit) -> QLineEdit:
        """A field that shrinks to the width but is never under 200 pixels."""
        field.setMinimumWidth(200)
        field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return field

    def _pair(self, field: QLineEdit, button: QPushButton) -> QHBoxLayout:
        """A field with its button beside it; on a narrow window the button drops under the field (a field of at least 200
        pixels and its button would not fit one line)."""
        row = _row_of(field, button)
        self._pairs.append((row, button))
        return row


def _row_of(*items, stretch: int | None = 0) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(8)
    for index, item in enumerate(items):
        row.addWidget(item, 1 if index == stretch else 0)
    return row


# ---- Phone setup ------------------------------------------------------------------------------------------------------

class PhonePage(_Page):
    """THIS LAPTOP (the inbox name, the laptop key), then the six steps and what to do if it does not work."""

    def __init__(self, screen, link: PhoneLink) -> None:
        super().__init__(screen, link, "phone", "PHONE SETUP")
        saved = screen.saved_settings()
        self._done = self._read_steps()
        self._state = screen.new_check_state(saved.inbox_repo)
        self._key_saved = self._key_exists()
        self._seen = link.received_since(0)
        self._base = link.listed()  # checks that finished before this are not "since" the page opened or the share
        self.phoneProgress = _label("phoneProgress", theme.mono(12), wrap=True)  # wraps, so a narrow bar never holds it wide
        self.phoneProgress.setProperty("role", "settingsMuted")
        self._bar_row.addWidget(self.phoneProgress, 1)
        # The line over THIS LAPTOP at 5 of 5: a green tick and the done words once shares can arrive, else the words alone.
        self.phoneDoneLine = _text("phoneDoneLine")
        _show(self.phoneDoneLine, "")
        self._done_tick = _Tick()
        self._done_tick.setObjectName("phoneDoneTick")
        self._done_row = QWidget()
        done_row = QHBoxLayout(self._done_row)
        done_row.setContentsMargins(0, 0, 0, 0)
        done_row.setSpacing(6)
        done_row.addWidget(self._done_tick, 0, Qt.AlignmentFlag.AlignTop)
        done_row.addWidget(self.phoneDoneLine, 1)
        self._done_row.hide()
        self.phoneReply = _mono_line("phoneReply")
        self._footer_row.addWidget(self.phoneReply, 1)
        self._column.addWidget(self._done_row)
        self._column.addWidget(self._build_laptop(saved.inbox_repo))
        self._column.addWidget(self._build_steps())
        self._column.addWidget(self._build_help())
        self._column.addStretch(1)
        self._refresh()

    # -- building --

    def _build_laptop(self, inbox: str) -> QFrame:
        group = _Group("phoneLaptop", "THIS LAPTOP")
        body = group.body
        self.phoneLaptopIntro = _text("phoneLaptopIntro")
        ui.plain(self.phoneLaptopIntro, LAPTOP_INTRO)
        self.phoneLaptopGuide = _link_button("phoneLaptopGuide", "How to make these", True, QFont.Weight.Medium)
        self.phoneLaptopGuide.setProperty("section", "making-the-inbox")  # read back by the one slot, like the steps' guides
        self.phoneLaptopGuide.clicked.connect(self._guide_pressed)
        # The link follows the sentence on its line, and goes under it only where the window is too narrow for both.
        self._laptop_intro_row = _flow(self.phoneLaptopIntro, self.phoneLaptopGuide, hspacing=8, vspacing=2)
        body.addWidget(self._laptop_intro_row)
        self.phoneInbox = self._stretchy(_field("phoneInbox", "Inbox name", "you/transcript-shelf-inbox"))
        self.phoneInbox.setText(inbox)
        self.phoneInbox.textChanged.connect(self._inbox_typed)
        self.phoneInboxCopy = _button("phoneInboxCopy", "Copy")
        self.phoneInboxCopy.clicked.connect(self._copy_typed)
        body.addLayout(self._pair(self.phoneInbox, self.phoneInboxCopy))
        self.phoneKey = self._stretchy(_field("phoneKey", "Laptop key", KEY_PLACEHOLDER))
        self.phoneKey.setEchoMode(QLineEdit.EchoMode.Password)
        self.phoneKey.setClearButtonEnabled(False)
        self.phoneKey.returnPressed.connect(self._check_key)
        self.phoneKeyCheck = _button("phoneKeyCheck", "Check and save")
        self.phoneKeyCheck.clicked.connect(self._check_key)
        body.addLayout(self._pair(self.phoneKey, self.phoneKeyCheck))
        self.phoneKeyStatus = _text("phoneKeyStatus")
        body.addWidget(self.phoneKeyStatus)
        self.phoneKeyResult = _text("phoneKeyResult")
        _show(self.phoneKeyResult, "")
        body.addWidget(self.phoneKeyResult)
        note = _text("phoneKeyNote", muted=True)
        ui.plain(note, "Kept in Windows Credential Manager, never in a file or on screen. The guide shows how to make it: "
                       "inbox only, issues read and write, 366 days.")
        body.addWidget(note)
        self._refresh_key_status()
        self.phoneInboxCopy.setEnabled(bool(inbox))
        return group

    def _build_steps(self) -> QFrame:
        panel, outer = _panel("phoneSteps", "STEPS", "phoneStepsLabel")
        self._marks: dict[int, _StepMark] = {}
        self._toggles: dict[int, QPushButton] = {}
        for number, (title, where, text) in enumerate(PHONE_STEPS, start=1):
            # Step 6 ticks itself when a share arrives and is not counted: it carries the OPTIONAL tag (design D10).
            row, mark, body = self._step_row(number, title, where, last=number == 6, optional=number == 6)
            self._marks[number] = mark
            words = _text(f"phoneText{number}", muted=True)
            ui.plain(words, text)
            body.addWidget(words)
            if number == 3:
                self._text3 = words
            controls: list[QWidget] = []
            if number <= 3:
                guide = _button(f"phoneGuide{number}", ("Open the guide", "Where to get it", "Get the shortcut")[number - 1])
                if number == 3:
                    guide.clicked.connect(self._get_shortcut)
                else:
                    guide.setProperty("section", GUIDE_SECTIONS[number - 1])  # read back by the one slot, from its sender
                    guide.clicked.connect(self._guide_pressed)
                controls.append(guide)
            if number == 4:
                self._build_date(body)
            if number == 3:
                self._build_copy_box(body)
            if number <= 5:
                toggle = _button(f"phoneDone{number}", "Mark done")
                toggle.setProperty("step", number)
                toggle.clicked.connect(self._toggle_pressed)
                self._toggles[number] = toggle
                controls.append(toggle)
            else:
                body.addWidget(self._build_status_box())
            if controls:
                body.addWidget(_flow(*controls))
            if number == 6:
                mark.clicked.connect(self._mark_clicked)
            outer.addWidget(row)
        return panel

    def _build_date(self, body: QVBoxLayout) -> None:
        self.phoneExpiry = _field("phoneExpiry", "Key expiry date", "YYYY-MM-DD")
        self.phoneExpiry.setFixedWidth(170)
        expires = self._screen.saved_settings().keys_expire_on
        self.phoneExpiry.setText(expires.isoformat() if expires is not None else "")
        self.phoneExpiry.setFont(theme.mono(12))
        self.phoneExpiry.textChanged.connect(self._expiry_typed)
        self.phoneExpiryDays = _text("phoneExpiryDays")
        body.addLayout(_row_of(self.phoneExpiry, self.phoneExpiryDays, stretch=1))
        hint = _text("phoneExpiryHint", muted=True)
        ui.plain(hint, "One date for both keys; the board reminds you 14 days before.")
        body.addWidget(hint)
        self._expiry_typed()

    def _build_copy_box(self, body: QVBoxLayout) -> None:
        self.phoneInboxName = _text("phoneInboxName")
        self.phoneInboxName.setProperty("role", "settingsText")
        self.phoneInboxName.setFont(theme.mono(12))
        copy = _button("phoneCopy3", "Copy")
        copy.setFixedHeight(28)
        copy.clicked.connect(self._copy_saved)
        box = QFrame()
        box.setProperty("role", "statusBox")
        row = QHBoxLayout(box)
        row.setContentsMargins(10, 6, 6, 6)
        row.setSpacing(8)
        row.addWidget(self.phoneInboxName, 1)
        row.addWidget(copy)
        self.phoneCopy3 = copy
        body.addWidget(box)

    def _build_status_box(self) -> QFrame:
        box = QFrame()
        box.setProperty("role", "statusBox")
        row = QHBoxLayout(box)
        row.setContentsMargins(10, 8, 8, 8)
        row.setSpacing(10)
        self.phoneStatus = _mono_line("phoneStatus")
        self.phoneCheckNow = _button("phoneCheckNow", "Check now")
        self.phoneCheckNow.setProperty("tone", "accent")
        self.phoneCheckNow.setFont(theme.sans(12, QFont.Weight.Medium))
        self.phoneCheckNow.clicked.connect(self._check_now)
        row.addWidget(self.phoneStatus, 1)
        row.addWidget(self.phoneCheckNow, 0, Qt.AlignmentFlag.AlignTop)
        return box

    def _build_help(self) -> QFrame:
        group = _Group("phoneHelp", "IF IT DOESN'T WORK")
        for number, (bold, muted) in enumerate(_HELP, start=1):
            heading = _text(f"phoneHelp{number}")
            heading.setFont(theme.sans(13, QFont.Weight.Medium))
            ui.plain(heading, bold)
            words = _text(f"phoneHelp{number}Text", muted=True)
            ui.plain(words, muted)
            group.body.addWidget(heading)
            group.body.addWidget(words)
        return group

    # -- the steps --

    def _read_steps(self) -> set[int]:
        raw = self._link.meta_get(STEPS_KEY) or ""
        return {int(part) for part in raw.split(",") if _MARKS.fullmatch(part)}

    def step_done(self, number: int) -> bool:
        """Steps 1 to 5 as ticked by hand; step 6 once any share has been recorded."""
        if number == 6:
            return self._link.received_since(0) > 0
        return number in self._done

    def _reply(self, text: str, kind: str = "") -> None:
        ui.plain(self.phoneReply, f"› {text}")
        _tone(self.phoneReply, kind)

    def _toggle_pressed(self) -> None:
        self._toggle(self.sender().property("step"))

    def _guide_pressed(self) -> None:
        self.open_guide(self.sender().property("section"))

    def _toggle(self, number: int) -> None:
        if number in self._done:
            self._done.discard(number)
            self._reply("Marked not done.")
        else:
            if number == 4 and not self._mark_date():
                return
            self._done.add(number)
            if number == 5:
                self._base = self._link.listed()  # "not checked since your share" counts from here
            self._reply(_PHONE_REPLIES[number])
        self._link.meta_set(STEPS_KEY, ",".join(str(n) for n in sorted(self._done)))
        self._refresh()

    def _mark_date(self) -> bool:
        """Step 4's Mark done: the date is saved at once (the settings writer), and a bad one ticks nothing."""
        text = self.phoneExpiry.text().strip()
        if parse_date(text) is None:
            self._reply(_BAD_DATE, "bad")
            return False
        problem = self._screen.save_one("KEYS_EXPIRE_ON", text)
        if problem is not None:
            self._reply(problem, "bad")
            return False
        return True

    def _mark_clicked(self) -> None:
        self._reply("This step ticks itself when a share arrives.")

    def _expiry_typed(self) -> None:
        words, kind = days_words(self.phoneExpiry.text(), self._screen.today())
        ui.plain(self.phoneExpiryDays, words)
        _tone(self.phoneExpiryDays, kind)

    # -- the guide, the shortcut file and the copy buttons --

    def open_guide(self, section: str) -> None:
        """The phone guide on GitHub at ``section`` (one of ``GUIDE_SECTIONS``), in the person's own browser."""
        if not self._open(guide_address(section)):
            self._reply("The guide could not be opened.", "bad")

    def _get_shortcut(self) -> None:
        """While the repository is private the file itself is shown, in the folder window; once public, the guide's import
        section opens."""
        if REPO_IS_PUBLIC:
            self.open_guide("importing-the-shortcut")
            return
        shortcut = resources.path(SHORTCUT_FILE)
        if not shortcut.is_file():
            self._reply("The shortcut file could not be found.", "bad")
        elif self._open(shortcut.parent):
            self._reply(f"The shortcut file is in the folder that opened: {shortcut.name}")
        else:
            self._reply("The shortcut file's folder could not be opened.", "bad")

    def _copy(self, name: str) -> None:
        QGuiApplication.clipboard().setText(name)
        self._reply(f"Inbox name copied: {name}")

    def _copy_typed(self) -> None:
        name = self.phoneInbox.text().strip()
        if name:
            self._copy(name)

    def _copy_saved(self) -> None:
        name = self._screen.saved_settings().inbox_repo
        if name:
            self._copy(name)

    # -- the inbox name and the laptop key --

    def _inbox_typed(self, text: str) -> None:
        self._state.typed = text.strip()  # no lock: typing never waits for a credential write
        self.phoneInboxCopy.setEnabled(bool(text.strip()))

    def _refresh_key_status(self) -> None:
        ui.plain(self.phoneKeyStatus,
                 "A laptop key is saved on this laptop." if self._key_saved else "No laptop key saved yet.")
        _tone(self.phoneKeyStatus, "ok" if self._key_saved else "")  # a saved key is said in green (drawing 17)
        # Design D10: a saved key shows as dots in the placeholder only (the field stays empty, so nothing is ever sent
        # from it), and the first box's "make these first" line goes once a key is saved.
        self.phoneKey.setPlaceholderText(KEY_SAVED_PLACEHOLDER if self._key_saved else KEY_PLACEHOLDER)
        self.phoneLaptopIntro.setVisible(not self._key_saved)
        self.phoneLaptopGuide.setVisible(not self._key_saved)
        self._laptop_intro_row.setVisible(not self._key_saved)  # (their line too, so no gap is left where they were)

    def _show_key(self, text: str, kind: str = "") -> None:
        _show(self.phoneKeyResult, text, kind)

    def _check_key(self) -> None:
        """Check the key in the field against the typed inbox, once, and keep both (the inbox name in the settings, the key in
        Credential Manager) only after GitHub says 200. The field is emptied first, whatever the answer will be."""
        key = self.phoneKey.text().strip()
        self.phoneKey.clear()
        if not self.phoneKeyCheck.isEnabled():
            return  # a check is already out
        inbox = self.phoneInbox.text().strip()
        if not is_inbox_name(inbox):
            self._show_key("Type the inbox name (owner/name) first.", "bad")
            return
        if not key:
            self._show_key("Paste the laptop key first.", "bad")
            return
        if not net.valid_key(key):
            self._show_key("That does not look like a GitHub key.", "bad")
            return
        self._show_key("Checking…")
        self.phoneKeyCheck.setEnabled(False)
        screen, state = self._screen, self._state
        github, guard, home = screen.github, screen.guard, screen.home
        # runs on the background thread; the key is kept nowhere but here and in the store
        self._start("key", lambda: key_check_job(github, guard, state, inbox, key, home=home), "_key_checked", inbox)

    def _key_checked(self, ticket: background.Ticket, inbox: str) -> None:
        self.phoneKeyCheck.setEnabled(True)
        if ticket.error is not None:
            self._show_key(_KEY_CHECK_FAILED, "bad")
            return
        kind, detail, step = ticket.result
        if kind != "ok":
            self._show_key(key_failure_words(kind, detail, step, inbox), "bad")
            return
        if self._screen.saved_settings().inbox_repo != inbox:
            self._screen.adopt_saved("INBOX_REPO", inbox)  # the job wrote it (and the key) together; the screen follows
        self._key_saved = True
        self._refresh_key_status()
        self._show_key(f"Laptop key works: it can read {inbox}. Saved in Credential Manager.", "ok")
        self._refresh()

    # -- Check now and the arrival of the first share --

    def _route(self) -> bool:
        return bool(self._screen.saved_settings().inbox_repo) and self._key_saved

    def _check_now(self) -> None:
        self._pressed()
        self._link.check_now()
        self._reply("Checking the phone inbox now.")

    def _status(self, received: int) -> tuple[str, str]:
        if not self._route():
            return _NO_ROUTE, ""
        link = self._link
        if link.checking():
            return "Checking…", ""
        problem = link.problem()
        if problem:
            return problem, "bad"
        if received:
            return f"{received} picked up from your phone. The phone route works.", "ok"
        if link.listed() > self._base:
            return self._nothing_yet(), ""
        lead ="Not checked since your share." if 5 in self._done else "Waiting for your first share."
        return lead + countdown(link.next_check_in()), ""

    def _refresh(self) -> None:
        self._refresh_key_status()
        received = self._link.received_since(0)
        arrived = self._route() and received > self._seen
        if arrived:
            self._reply(f"Picked up {received - self._seen} from your phone. It is in the line now.")
        self._seen = received
        self._say_outcome(arrived, self._reply)
        for number, mark in self._marks.items():
            done = received > 0 if number == 6 else number in self._done
            mark.set_done(done)
            if number in self._toggles:
                ui.plain(self._toggles[number], "Done" if done else "Mark done")
                _set_property(self._toggles[number], "tone", "ok" if done else "")
        count = len(self._done)  # steps 1 to 5; step 6 is optional and ticks itself (design D10)
        # (how long it takes is said until the last step is ticked: at 5 of 5 nothing is left to take it)
        ui.plain(self.phoneProgress, f"{count} of 5 done" + ("" if count == 5 else " · about 10 minutes, Android"))
        if count == 5:
            ready = bool(self._screen.saved_settings().inbox_repo) and self._key_saved
            _show(self.phoneDoneLine, DONE_WORDS if ready else NOT_READY_WORDS, "ok" if ready else "")
            self._done_tick.setVisible(ready)
        else:
            _show(self.phoneDoneLine, "")
        self._done_row.setVisible(count == 5)
        saved = self._screen.saved_settings().inbox_repo
        ui.plain(self.phoneInboxName, saved or "Save the inbox name above first.")
        self.phoneCopy3.setEnabled(bool(saved))
        text, kind = self._status(received)
        ui.plain(self.phoneStatus, text)
        _tone(self.phoneStatus, kind)
        self.phoneCheckNow.setEnabled(self._route())
        note = "" if REPO_IS_PUBLIC else " " + _PRIVATE_NOTE
        wanted = PHONE_STEPS[2][2] + note
        if self._text3.text() != wanted:
            ui.plain(self._text3, wanted)


# ---- Renew keys -------------------------------------------------------------------------------------------------------

class RenewPage(_Page):
    """The board's reminder sentence, then the four steps for renewing both keys, and a footer with Finish. Nothing here is
    kept across a restart: a step ticks when it works (the phone key and the test share by hand and by a receipt, the laptop
    key and the date when saved)."""

    def __init__(self, screen, link: PhoneLink) -> None:
        super().__init__(screen, link, "renew", "SETTINGS · KEYS")
        saved = screen.saved_settings()
        self._old_expiry = saved.keys_expire_on  # the date a key left old stops on, as it was when the page opened
        self._step1_at: float | None = None
        self._key_done = False
        self._date_done = False
        self._new_date: date | None = None
        self._finished = False
        self._key_saved = self._key_exists()
        self._was_done4 = False
        self._was_all = False
        self._seen = 0  # the shares recorded since step 1, as last drawn
        self._base = link.listed()
        self._build_banner()
        self._column.addWidget(self._build_steps())
        self._column.addStretch(1)
        self.renewMessage = _mono_line("renewMessage")
        self._footer_row.addWidget(self.renewMessage, 1)
        self.renewFinish = QPushButton()
        self.renewFinish.setObjectName("renewFinish")
        self.renewFinish.setProperty("role", "primary")
        ui.plain(self.renewFinish, "Finish")
        self.renewFinish.setFont(theme.sans(13, QFont.Weight.Medium))
        self.renewFinish.setFixedHeight(34)
        self.renewFinish.setCursor(Qt.CursorShape.PointingHandCursor)
        self.renewFinish.clicked.connect(self._finish)
        self._footer_row.addWidget(self.renewFinish)
        self._say(_RENEW_DEFAULT)
        self._refresh()

    # -- building --

    def _build_banner(self) -> None:
        self.renewBanner = QFrame()
        self.renewBanner.setObjectName("renewBanner")
        self.renewBanner.setProperty("role", "banner")
        row = QHBoxLayout(self.renewBanner)
        row.setContentsMargins(14, 10, 14, 10)
        row.setSpacing(10)
        self._banner_tick = _Tick()
        self._banner_tick.hide()
        self.renewBannerText = _text("renewBannerText")
        row.addWidget(self._banner_tick, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.renewBannerText, 1)
        self._column.addWidget(self.renewBanner)

    def _build_steps(self) -> QFrame:
        panel, outer = _panel("renewSteps", "RENEW BOTH KEYS · 0 OF 4", "renewHeader")
        self._marks: dict[int, _StepMark] = {}
        for number, (title, where, text) in enumerate(RENEW_STEPS, start=1):
            row, mark, body = self._step_row(number, title, where, last=number == 4)
            self._marks[number] = mark
            words = _text(f"renewText{number}", muted=True)
            ui.plain(words, text)
            body.addWidget(words)
            if number == 1:
                guide = _button("renewGuide1", "Open the guide")
                guide.clicked.connect(self._open_guide)
                self.renewDone1 = _button("renewDone1", "Mark done")
                self.renewDone1.clicked.connect(self._toggle_phone_key)
                body.addWidget(_flow(guide, self.renewDone1))
            elif number == 2:
                self.renewKey = self._stretchy(_field("renewKey", "New laptop key", "Paste the new laptop key"))
                self.renewKey.setEchoMode(QLineEdit.EchoMode.Password)
                self.renewKey.setClearButtonEnabled(False)
                self.renewKey.returnPressed.connect(self._check_key)
                self.renewKeyCheck = _button("renewKeyCheck", "Check and save")
                self.renewKeyCheck.setProperty("tone", "accent")
                self.renewKeyCheck.clicked.connect(self._check_key)
                body.addLayout(self._pair(self.renewKey, self.renewKeyCheck))
            elif number == 3:
                self.renewDate = _field("renewDate", "New expiry date", "YYYY-MM-DD")
                self.renewDate.setFixedWidth(170)
                self.renewDate.setFont(theme.mono(12))
                self.renewDate.textChanged.connect(self._date_typed)
                self.renewSaveDate = _button("renewSaveDate", "Save date")
                self.renewSaveDate.clicked.connect(self._save_date)
                body.addWidget(_flow(self.renewDate, self.renewSaveDate))
            else:
                box = QFrame()
                box.setProperty("role", "statusBox")
                line = QHBoxLayout(box)
                line.setContentsMargins(10, 8, 8, 8)
                line.setSpacing(10)
                self.renewStatus = _mono_line("renewStatus")
                self.renewCheckNow = _button("renewCheckNow", "Check now")
                self.renewCheckNow.setProperty("tone", "accent")
                self.renewCheckNow.setFont(theme.sans(12, QFont.Weight.Medium))
                self.renewCheckNow.clicked.connect(self._check_now)
                line.addWidget(self.renewStatus, 1)
                line.addWidget(self.renewCheckNow, 0, Qt.AlignmentFlag.AlignTop)
                body.addWidget(box)
            outer.addWidget(row)
        self._header = panel.findChild(QLabel, "renewHeader")
        return panel

    # -- the steps --

    def step_done(self, number: int) -> bool:
        if number == 1:
            return self._step1_at is not None
        if number == 2:
            return self._key_done
        if number == 3:
            return self._date_done
        return self._step1_at is not None and self._link.received_since(self._step1_at) > 0

    def _say(self, text: str, kind: str = "") -> None:
        ui.plain(self.renewMessage, text)
        _tone(self.renewMessage, kind)

    def _open_guide(self) -> None:
        if not self._open(guide_address("renewing-keys")):
            self._say("The guide could not be opened.", "bad")

    def _toggle_phone_key(self) -> None:
        self._step1_at = None if self._step1_at is not None else self._link.wall()
        self._base = self._link.listed()  # only a check that ends after this says anything about the phone's new key
        self._refresh()

    def _check_key(self) -> None:
        """Check the new key against the saved inbox, once, and keep it in place of the old only after GitHub says 200."""
        key = self.renewKey.text().strip()
        self.renewKey.clear()
        if not self.renewKeyCheck.isEnabled():
            return  # a check is already out
        typed, saved = self._screen.typed_inbox(), self._screen.saved_settings().inbox_repo
        if not is_inbox_name(typed):
            self._say("Type the inbox name (owner/name) first.", "bad")
            return
        if typed != saved:
            # The key is kept for the inbox the settings name; a key checked for a name not saved yet could replace the
            # working key of the saved one (the Settings group says the same).
            self._say("Save the inbox name first, then replace the key.", "bad")
            return
        if not key:
            self._say("Paste the new laptop key first.", "bad")
            return
        if not net.valid_key(key):
            self._say("That does not look like a GitHub key.", "bad")
            return
        if self._is_saved_key(key):
            # a renewal must bring a different key; the old one would still read the inbox and tick the step
            self._say("That is the key already saved. Paste the new one.", "bad")
            return
        self._say("Checking…")
        self.renewKeyCheck.setEnabled(False)
        screen = self._screen
        github, guard, state = screen.github, screen.guard, screen.check_state
        self._start("key", lambda: key_check_job(github, guard, state, saved, key), "_key_checked", saved)

    def _is_saved_key(self, key: str) -> bool:
        """Whether ``key`` is the one already kept for this laptop (compared in constant time; the key is shown nowhere)."""
        try:
            stored = credential.load()
        except credential.CredentialError:
            return False  # nothing readable to be equal to: the save after the check says if the store is broken
        return stored is not None and hmac.compare_digest(stored.encode("utf-8"), key.encode("utf-8"))

    def _key_checked(self, ticket: background.Ticket, inbox: str) -> None:
        self.renewKeyCheck.setEnabled(True)
        if ticket.error is not None:
            self._say(_KEY_CHECK_FAILED, "bad")
            return
        kind, detail, step = ticket.result
        if kind != "ok":
            self._say(key_failure_words(kind, detail, step, inbox), "bad")
            return
        self._key_done = True
        self._key_saved = True
        self._say("Laptop key works. The old one was replaced.")
        self._refresh()

    def _date_typed(self) -> None:
        if self._date_done:
            self._date_done = False  # what is typed is not what was saved
            self._refresh()

    def _save_date(self) -> None:
        text = self.renewDate.text().strip()
        day = parse_date(text)
        if day is None:
            self._say("Pick a date.", "bad")
            return
        problem = self._screen.save_one("KEYS_EXPIRE_ON", text)
        if problem is not None:
            self._say(problem, "bad")
            return
        self._date_done = True
        self._new_date = day
        self._say(f"Date saved: {long_date(day)}.")
        self._refresh()

    def _route(self) -> bool:
        return bool(self._screen.saved_settings().inbox_repo) and self._key_saved

    def _check_now(self) -> None:
        if self._step1_at is None:
            self._say("The phone still has the old key; renew it first.", "bad")
            return
        self._pressed()
        self._link.check_now()
        self._say("Checking the phone inbox now.")

    def _status(self) -> tuple[str, str]:
        link = self._link
        if not self._route():
            return _NO_ROUTE_RENEW, ""
        if self._step1_at is None:
            return "Renew the phone key first.", ""
        if link.checking():
            return "Checking…", ""
        problem = link.problem()
        if problem:
            return problem, "bad"
        found = link.received_since(self._step1_at)
        if found:
            return f"Picked up {found}: the phone key works.", "ok"
        if link.listed() > self._base:
            return self._nothing_yet(), ""
        return "Share a post from the phone, then check.", ""

    def _left_words(self) -> str:
        """The steps still to do, named, with the date a key left old stops on; empty when all four are done."""
        left = [title.lower() for number, (title, _, _) in enumerate(RENEW_STEPS, start=1) if not self.step_done(number)]
        if not left:
            return ""
        warning = f" A key left old stops on {short_date(self._old_expiry)}." if self._old_expiry is not None else ""
        return f"Not finished: {', '.join(left)}.{warning}"

    def _finish(self) -> None:
        """All four ticked: both keys are renewed (the page stays open). Otherwise nothing closes: the steps left are named,
        with the date a key left old stops on (the date in force when the page opened)."""
        left = self._left_words()
        if left:
            self._say(left, "bad")
            return
        self._finished = True
        self._say("Both keys renewed.")
        self._refresh()

    def _refresh(self) -> None:
        done = {number: self.step_done(number) for number in range(1, 5)}
        for number, mark in self._marks.items():
            mark.set_done(done[number])
        ui.plain(self.renewDone1, "Done" if done[1] else "Mark done")
        _set_property(self.renewDone1, "tone", "ok" if done[1] else "")
        ui.plain(self._header, f"RENEW BOTH KEYS · {sum(done.values())} OF 4")
        text, kind = self._status()
        ui.plain(self.renewStatus, text)
        _tone(self.renewStatus, kind)
        self.renewCheckNow.setEnabled(self._route())
        found = self._link.received_since(self._step1_at) if self._step1_at is not None else 0
        arrived = found > self._seen
        self._seen = found
        self._say_outcome(arrived, self._say)
        if done[4] and not self._was_done4:
            self._say("Phone side works.")
        self._was_done4 = done[4]
        everything = all(done.values())
        if everything and not self._was_all:
            self._say("All four done.")  # whichever step finished last
        elif self._was_all and not everything:
            self._say(self._left_words())  # one was un-ticked: "All four done." / "Both keys renewed." no longer hold
        self._was_all = everything
        self._finished = self._finished and everything  # a step un-ticked after Finish: not renewed any more
        self._draw_banner()

    def _draw_banner(self) -> None:
        if self._finished and self._new_date is not None:
            words = (f"Both keys renewed. They expire on {long_date(self._new_date)}; the reminder starts 14 days "
                     "before.")
        else:
            words = self._link.reminder()
        self.renewBanner.setVisible(bool(words))
        ui.plain(self.renewBannerText, words)
        self._banner_tick.setVisible(self._finished)
        _set_property(self.renewBanner, "tone", "ok" if self._finished else "")
