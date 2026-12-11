"""The desktop app: start-up, the worker thread and the window (``window.py``).

``main_window`` is the one start-up path: contain the process, take the lock (or ask the copy that holds it to come to
the front), read the settings, check the programs, open the saved line, start the worker, show the window. The worker
reaches the window only through the ``ProgressBox`` (``progress.py``); the window reads the box on a timer, so the
worker thread never touches a widget. The worker is a daemon thread, so the process ends with the window.

A problem at start-up never closes the window: links are added and kept, the worker stays off, and the problem shows
as a notice with its fix and "Check again", which runs these checks once more and starts the worker once nothing
holds links back. The one start-up failure that does end the run is a process that cannot be contained, because a
program the tool starts could then outlive it.
"""

import dataclasses
import os
import shutil
import threading
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from transcript_shelf import engine_setup, mark, theme
from transcript_shelf.cleanup import sweep
from transcript_shelf.gate import WindowReservation, WorkerGate
from transcript_shelf.inbox import InboxChecks
from transcript_shelf.instance import InstanceServer, ask_first_to_show, server_name
from transcript_shelf.linestore import NewerFile, open_line
from transcript_shelf.lock import acquire, clear_command_mark, command_holds
from transcript_shelf.mutex import APP_MUTEX, create_mutex
from transcript_shelf.notices import Notice, Recheck, read_last_open, startup_notices
from transcript_shelf.proc import contain_self, harden_environment, open_outside
from transcript_shelf.proc import run as _run_program  # the engine's own check at a start (replaced in tests)
from transcript_shelf.progress import (
    ProgressBox, Reply, failed_reporter, finished_reporter, info_reporter, step_reporter,
)
from transcript_shelf.repo import existing_tags, repo_problem
from transcript_shelf.settings import (
    LiveSettings, Settings, SettingsError, folder_in_force, home_dir, load_settings, parse_date,
)
from transcript_shelf.settings_screen import SettingsScreen, _InboxGuard
from transcript_shelf.setup_screen import SetupScreen
from transcript_shelf.startup import check_tools, tools_from
from transcript_shelf.switcher import DeviceSwitcher
from transcript_shelf.tray import Notifier, TrayIcon, carrying_words
from transcript_shelf.window import MainWindow
from transcript_shelf.worker import Context, worker_loop

_TITLE = "Transcript Shelf"
# The mutex the running app holds is ``mutex.APP_MUTEX`` (the installer's AppMutex looks for it, and a running ``tshelf
# run`` holds it too); it is made by ``mutex.create_mutex``, here under the names the app and its tests have always used.
_held = None  # the mutex handle, kept for the life of the process (the system closes it when the process ends)
_NO_CLEANUP = "Transcript Shelf could not set up the clean-up of the programs it starts, so it did not open."
_NOT_ANSWERING = "Transcript Shelf is already running but isn't answering."
_NOT_ANSWERING_MORE = ("Wait a minute and open it again. If it still doesn't answer, end Transcript Shelf in Task Manager; "
                       "the line is kept and carries on when you open it.")
_COMMAND_FILING = "A tshelf command is filing links right now. Open Transcript Shelf again when it has finished."
_STARTED_WITH_PROBLEM ="Started with a problem; see the notice."
_NEWER_LINE = "This line was saved by a newer Transcript Shelf, so it was not opened."
_NEWER_LINE_MORE = "Install the newer version, or move line.db out of the working folder to start with an empty line."


def hold_mutex() -> None:
    """Create ``APP_MUTEX`` once and keep its handle for the rest of the process. A failure leaves the app running
    without it (the installer then cannot tell it runs, and says nothing)."""
    global _held
    if _held is None:
        _held = create_mutex(APP_MUTEX)


def _error_box(text: str, more: str = "") -> None:
    """A critical box with OK only, modal, that stays until OK. ``text`` is our own fixed words, shown in bold."""
    box = QMessageBox(QMessageBox.Icon.Critical, _TITLE, "", QMessageBox.StandardButton.Ok)
    box.setTextFormat(Qt.TextFormat.RichText)
    box.setText(f"<b>{text}</b>")
    if more:
        box.setInformativeText(more)
    box.exec()


_DEVICE_WORDS = {"gpu": "the graphics card", "cpu": "the processor"}


def _ask_switch_choice(device: str, other: str) -> str | None:
    """The question after a switch of the speech engine was cut short (Transcript Shelf closed between the swap and the write): keep
    the engine now in place (for ``device``), or go back to the one for ``other``. ``"keep"``, ``"back"``, or None for Decide
    later, which changes nothing: the start then says in plain words what does not match, and asks again at Check again."""
    keep, back = _DEVICE_WORDS[device], _DEVICE_WORDS[other]
    box = QMessageBox(QMessageBox.Icon.Question, _TITLE, f"The speech engine was being switched to {keep} when Transcript Shelf "
                      f"closed. Keep {keep}, or go back to {back}?")
    keep_button = box.addButton(f"Keep {keep}", QMessageBox.ButtonRole.AcceptRole)
    back_button = box.addButton(f"Go back to {back}", QMessageBox.ButtonRole.DestructiveRole)
    later = box.addButton("Decide later", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(keep_button)
    box.setEscapeButton(later)
    box.exec()
    clicked = box.clickedButton()
    return "keep" if clicked is keep_button else "back" if clicked is back_button else None


class _Checks:
    """The start-up checks, and the worker they let start. Run once at start and again by each Check again: while
    links are held back every check runs (the settings are read again, so a fixed settings file is seen); once the
    worker runs, only the warnings are looked at again with the settings it was started with, and a second worker is
    never started."""

    def __init__(self, home, line, box: ProgressBox, infos: list[str],
                 quitting: threading.Event | None = None, gate: WorkerGate | None = None,
                 ask_switch: Callable[[str, str], str | None] | None = None) -> None:
        self._home = home
        self._line = line
        self._box = box
        self._infos = infos  # what the start recovered: shown once, never checked again
        self._quitting = quitting  # set by the window when the app quits; the worker then records nothing more
        self._gate = gate  # the worker takes its links through it; the window's reservation pauses it
        self._ask_switch = ask_switch  # the question after a switch was cut short (replaced in tests)
        self.settings: Settings | None = None
        self.running = False
        self.live: LiveSettings | None = None  # what the running worker follows of what Settings saves

    def run(self, first: bool = False) -> tuple[list[Notice], bool]:
        """The notices that stand now, and whether links are still held back."""
        if self.running:
            warnings = check_tools(self.settings, shutil.which).warnings
            return startup_notices(None, [], warnings, []), False
        settings_error = None
        settings = None
        try:
            settings = load_settings(self._home, os.environ)
        except SettingsError as error:
            settings_error = str(error)
        blocking: list[str] = []
        warnings: list[str] = []
        if settings is not None:
            settings, not_done = self._settle_interrupted_switch(settings)  # before the worker can take a link
            report = check_tools(settings, shutil.which)
            problem = repo_problem(settings)
            blocking = ([not_done] if not_done else []) + report.blocking + ([problem] if problem else [])
            warnings = report.warnings
            self.settings = settings
        found = startup_notices(settings_error, blocking, warnings, self._infos if first else [])
        held = settings is None or bool(blocking)
        if not held:
            self._start_worker(settings)
        return found, held

    def _settle_interrupted_switch(self, settings: Settings) -> tuple[Settings, str | None]:
        """A switch of the speech engine's device that was cut short (the engine for the other device in place, the old one kept
        beside it) is put to the person before anything else: keep the new device, or go back. Both are done under the window's
        reservation and before the worker exists, so no link can be taken meanwhile. Returns the settings as they stand after
        (read again when the setting was written) and, when the choice could not be carried out, the plain words saying so.
        Decide later changes nothing; the engine check then blocks with the mismatch, and the question comes again."""
        if self._gate is None:
            return settings, None
        # A swap or a rollback that stopped between its two renames leaves no engine and a whole one beside it: it goes back
        # in place first, under the same reservation, before the worker exists.
        restored = engine_setup.restore_missing_engine(self._home, settings.engine, WindowReservation(self._gate))
        if restored is not None and not restored.ok:
            return settings, restored.message
        device = engine_setup.interrupted_switch(settings.engine, settings.engine_device)
        if device is None:
            return settings, None
        choice = (self._ask_switch or _ask_switch_choice)(device, settings.engine_device)
        if choice not in ("keep", "back"):
            return settings, None
        reservation = WindowReservation(self._gate)
        if choice == "keep":
            result = engine_setup.keep_switched_device(self._home, settings.engine, reservation, run=_run_program)
        else:
            result = engine_setup.undo_switch(self._home, settings.engine, reservation)
        if not result.ok:
            return settings, result.message
        try:
            return load_settings(self._home, os.environ), None
        except SettingsError:
            return settings, None

    def device(self) -> str:
        """The device the speech engine runs on now: the running worker's, else the settings' last read."""
        if self.live is not None:
            return self.live.device()
        return self.settings.engine_device if self.settings is not None else "gpu"

    def apply_saved(self, changes: dict[str, str]) -> None:
        """Settings saved ``changes`` (setting name to its new text), or a switch changed the device (``ENGINE_DEVICE``). The
        words reach the worker for the next link it starts, and so does the device; a new or cleared backup address reaches it
        now: the worker checks a new one in the background before it sends anything, and a cleared one stops sending at once
        (the worker is asked to look, once the line is idle). A new inbox name or key expiry date is used by the next phone
        inbox check and the key reminder, and what closing does by the next close. Anything else is used from the next
        start."""
        if "ENGINE_DEVICE" in changes and self.settings is not None:
            self.settings = dataclasses.replace(self.settings, engine_device=changes["ENGINE_DEVICE"])
        # The mode: picked in the first setup or changed by Make it a study library…. Check again then reads it (the window's
        # board shows a library's controls) and the running worker is told below.
        if "KEEP_AS" in changes and self.settings is not None:
            self.settings = dataclasses.replace(self.settings, keep_as=changes["KEEP_AS"])
        if "TRANSCRIPTS_REMOTE" in changes and self.settings is not None:
            self.settings = dataclasses.replace(self.settings, transcripts_remote=changes["TRANSCRIPTS_REMOTE"])
        # What closing the window does: the window reads it at each close, so a save is followed at the next one.
        if "CLOSE_TO" in changes and self.settings is not None:
            self.settings = dataclasses.replace(self.settings, close_to=changes["CLOSE_TO"])
        # The phone inbox and the keys' expiry date are read by the window's checks and reminder from these settings: each
        # check starts from the inbox as it is saved now, and the reminder from the date.
        if self.settings is not None and ("INBOX_REPO" in changes or "KEYS_EXPIRE_ON" in changes):
            self.settings = dataclasses.replace(
                self.settings, inbox_repo=changes.get("INBOX_REPO", self.settings.inbox_repo),
                keys_expire_on=(parse_date(changes["KEYS_EXPIRE_ON"]) if "KEYS_EXPIRE_ON" in changes
                                else self.settings.keys_expire_on))
        live = self.live
        if live is None:  # the worker is not running (a problem holds links back): the next start reads the file
            return
        # One call, so a conversion's mode and its cleared backup address reach the worker together (a conversion publishes
        # this from its own thread, before the worker is let go: only plain attributes and ``LiveSettings`` are touched here,
        # never a widget).
        live.set(changes.get("WORD_LIST"), changes.get("TRANSCRIPTS_REMOTE"), changes.get("ENGINE_DEVICE"),
                 keep_as=changes.get("KEEP_AS"))
        # A folder has no backup, so there is nothing for the worker to look at when the address is saved.
        if "TRANSCRIPTS_REMOTE" in changes and not (self.settings is not None and self.settings.keep_as == "folder"):
            self._box.request_backup()

    def recheck(self) -> Recheck:
        found, held = self.run()
        settings = self.settings
        return Recheck(found, held, settings.transcripts if settings is not None else None,
                       settings.keep_as if settings is not None else None)

    def _start_worker(self, settings: Settings) -> None:
        box = self._box
        self.live = LiveSettings(settings.word_list, settings.transcripts_remote, settings.engine_device,
                                 keep_as=settings.keep_as)
        ctx = Context(settings, tools_from(settings, shutil.which), self._line, date.today, step_reporter(box),
                      say=box.say, backup=box.set_backup, on_bytes=box.set_bytes, on_progress=box.set_progress,
                      on_info=info_reporter(box), on_failed=failed_reporter(box),
                      wants_backup=box.take_backup_request, wants_push=box.take_push_request, quitting=self._quitting,
                      on_hand_changes=box.set_hand_changes, on_deleted_list=box.set_deleted_list_problem,
                      live=self.live, gate=self._gate, on_device=box.set_device)
        threading.Thread(target=worker_loop, args=(ctx, finished_reporter(box)), daemon=True).start()
        self.running = True


def _tray_available() -> bool:
    return QSystemTrayIcon.isSystemTrayAvailable()


def _engine_folder(home, checks: _Checks) -> Path | None:
    """The engine folder the worker uses (the settings as the start read them), else the one the file names now; None when the
    settings cannot be read, so no switch is started on a guess."""
    if checks.settings is not None:
        return checks.settings.engine
    try:
        return load_settings(home, os.environ).engine
    except SettingsError:
        return None


def _steps():
    """The logic half of first setup, imported when the app starts (a test replaces this: the screens are tested without it)."""
    from transcript_shelf import setup_steps
    return setup_steps


def _fresh_settings(home) -> Settings | None:
    """The settings as the file holds them now, for the first setup's checks and actions; None when it cannot be read."""
    try:
        return load_settings(home, os.environ)
    except SettingsError:
        return None


def _setup_screen(home, line, checks: _Checks, gate: WorkerGate, steps) -> Callable[..., SetupScreen]:
    """The window's first setup: made with the window's side of it (its start checks again, the paste bar's add, the phone page
    and opening a note). Opened once setup is done (from Settings), it shows the mode as text only. What a step saves that the
    running worker follows (the mode, the device) reaches it through ``checks.apply_saved``. The first-open motion is for the
    first screen made in a run while setup is not done: the factory is shared with the read-only reopen from Settings, which
    never plays it."""
    made: list[bool] = []

    def make(recheck, add_link, open_phone, open_note) -> SetupScreen:
        done = line.meta_get(steps.SETUP_DONE_KEY) == "1"
        first_open = not done and not made
        made.append(True)
        return SetupScreen(home, line, lambda: _fresh_settings(home), gate, recheck=recheck, add_link=add_link,
                           open_phone=open_phone, read_only_mode=done, steps=steps, on_saved=checks.apply_saved,
                           open_note=open_note, first_open=first_open)
    return make


def _settings_screen(home, checks: _Checks, switcher: DeviceSwitcher | None = None, gate: WorkerGate | None = None,
                     steps=None) -> Callable[[], SettingsScreen | None]:
    """The gear's Settings: the file is read afresh each time it is opened (a save earlier in this run, or a hand edit,
    is then what the screen shows); a file that cannot be read gives None, and the window says to fix it first. What the
    screen saves reaches the running worker through ``checks.apply_saved``. The one inbox guard made here belongs to the
    window this factory is given to, and every screen it makes shares it (a key check left running by a screen that was
    closed can then never store a key for an inbox another screen has saved over); each screen is told the folder the
    worker files into, which the backup's Test probes. Every screen gets the window's one device switcher, so a switch started
    from Settings and one started from a failed row are never out at the same time."""
    guard = _InboxGuard("")

    def make() -> SettingsScreen | None:
        try:
            settings = load_settings(home, os.environ)
        except SettingsError:
            return None
        active = checks.settings.transcripts if checks.settings is not None else None
        return SettingsScreen(home, settings, on_saved=checks.apply_saved, inbox_guard=guard, active_folder=active,
                              device_switcher=switcher, steps=steps, gate=gate)
    return make


def _tags_of(checks: _Checks) -> Callable[[], list[str]]:
    def tags() -> list[str]:
        return existing_tags(checks.settings.transcripts) if checks.settings is not None else []
    return tags


def _sweep_old_runs(home: Path, line) -> None:
    """Remove the run folders older than 7 days that no link needs (``cleanup.sweep``), once at start. The folders the line
    still points to (waiting, in progress, failed, or filed with no captions result yet) are kept. Done inline: old folders are
    few. Never stops the app from starting: with no list of what to keep nothing is swept, and a folder that will not go is left
    for the next start."""
    try:
        sweep(home / "runs", line.run_dirs_to_keep(), time.time())
    except Exception:
        pass


def main_window(argv: list[str] | None = None) -> int:
    """Start the desktop app and run it until the window closes. Returns 0 (also for a second launch that brought
    the first copy to the front) or 1 (a box said why it did not open)."""
    harden_environment()  # first: no program is looked for in the current folder, by this process or by anything it starts
    hold_mutex()  # then, before anything else: the installer must see the app as soon as it starts
    application = QApplication.instance() or QApplication([_TITLE, *(argv or [])])
    theme.apply(application, "dark")
    application.setWindowIcon(mark.app_icon())  # every window's title bar and taskbar button
    try:
        contain_self()  # first: every program started later is then inside the job from its first instant
    except OSError:
        _error_box(_NO_CLEANUP)
        return 1
    home = home_dir(os.environ)
    home.mkdir(parents=True, exist_ok=True)
    lock = acquire(home)
    if lock is None:
        if command_holds(home):  # the command has no pipe to answer, and what it is doing is healthy work
            _error_box(_COMMAND_FILING)
            return 1
        if ask_first_to_show(server_name()):
            return 0
        _error_box(_NOT_ANSWERING, _NOT_ANSWERING_MORE)
        return 1
    clear_command_mark(home)  # a command that died left its mark behind: the lock is ours, so no command holds it
    server = None
    tray = None
    try:
        box = ProgressBox()
        try:
            line, damaged = open_line(home / "line.db", folder=folder_in_force(home, os.environ))
        except NewerFile:
            _error_box(_NEWER_LINE, _NEWER_LINE_MORE)
            return 1
        last_open = read_last_open(line, time.time())  # before anything else can close the window
        # The link a stop left running starts again once; the window says so with its title (recover does not).
        carrying = carrying_words(line.snapshot().current)
        quitting = threading.Event()  # the window sets it when quitting; the worker looks at it
        gate = WorkerGate()  # the worker takes its links through it; the window pauses it to change the speech engine
        checks = _Checks(home, line, box, ([damaged] if damaged else []) + line.recover(), quitting, gate)
        if not damaged:  # a line that could not be read was replaced by an empty one: it would call every old folder unneeded
            _sweep_old_runs(home, line)  # after recover (what a stop left is in its place), before the worker can take a link
        switcher = DeviceSwitcher(home, lambda: _engine_folder(home, checks), gate,
                                  lambda device: checks.apply_saved({"ENGINE_DEVICE": device}))
        # Links already in the line stay saved and wait for a start that works.
        notices, blocked = checks.run(first=True)
        settings = checks.settings
        # The first setup opens in the board's place on a first open; an install that already works is marked done by this
        # call without the screen. With the settings unreadable nothing can be set up: the notice says what to fix.
        steps = _steps()
        show_setup = settings is not None and bool(steps.needs_setup(line, blocked))
        if settings is not None and settings.theme != "Dark":  # the look the settings ask for (dark is already on);
            theme.apply(application, settings.theme.lower())  # "System" follows Windows' app theme as of now
        window = MainWindow(line, box, notices, blocked=blocked, open_outside=open_outside, home=home,
                            repo=settings.transcripts if settings else None, tags=_tags_of(checks),
                            last_open=last_open, recheck=checks.recheck,
                            settings_screen=_settings_screen(home, checks, switcher, gate, steps),
                            keep_as=settings.keep_as if settings else "library", device_switcher=switcher,
                            device_of=checks.device, inbox=InboxChecks(line, lambda: checks.settings),
                            settings_now=lambda: checks.settings,
                            setup_screen=_setup_screen(home, line, checks, gate, steps), show_setup=show_setup,
                            on_saved=checks.apply_saved)
        # The lock is held before this listens, and the second copy retries, so the order is safe; it is listened to
        # last because what it calls is the window.
        server = InstanceServer(server_name(), window.bring_to_front, on_refresh=window.refresh)
        server.listen()  # a pipe that cannot be taken is ignored: the window still works
        # With no system tray there is nowhere to keep working, so closing never asks; the quit is still clean.
        tray = TrayIcon() if _tray_available() else None
        window.attach_tray(tray, Notifier(), quitting, application.quit)
        if tray is not None:
            tray.show()
        window.show()
        if blocked:
            window.show_reply(Reply("plain", _STARTED_WITH_PROBLEM))
        elif carrying:
            window.show_reply(Reply("plain", carrying))
        # Any end of the event loop reaches the window: Windows ending the session (Qt says the app is about to quit) while
        # the window is hidden in the tray closes it as cleanly as a Quit does. Let go after the run.
        application.aboutToQuit.connect(window.end_with_the_app)
        try:
            application.exec()
        finally:
            application.aboutToQuit.disconnect(window.end_with_the_app)
        return 0
    finally:
        if tray is not None:
            tray.hide()
        if server is not None:
            server.close()
        lock.release()
