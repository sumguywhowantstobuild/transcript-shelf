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

import os
import shutil
import threading
import time
from collections.abc import Callable
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from study_transcriber import theme
from study_transcriber.instance import InstanceServer, ask_first_to_show, server_name
from study_transcriber.linestore import NewerFile, open_line
from study_transcriber.lock import acquire
from study_transcriber.notices import Notice, Recheck, read_last_open, startup_notices
from study_transcriber.proc import contain_self, open_outside
from study_transcriber.progress import (
    ProgressBox, Reply, failed_reporter, finished_reporter, info_reporter, step_reporter,
)
from study_transcriber.repo import existing_tags, repo_problem
from study_transcriber.settings import LiveSettings, Settings, SettingsError, home_dir, load_settings
from study_transcriber.settings_screen import SettingsScreen
from study_transcriber.startup import check_tools, tools_from
from study_transcriber.tray import Notifier, TrayIcon, carrying_words
from study_transcriber.window import MainWindow
from study_transcriber.worker import Context, worker_loop

_TITLE = "Transcriber"
_NO_CLEANUP = "Transcriber could not set up the clean-up of the programs it starts, so it did not open."
_NOT_ANSWERING = "Transcriber is already running but isn't answering."
_NOT_ANSWERING_MORE = ("Wait a minute and open it again. If it still doesn't answer, end Transcriber in Task Manager; "
                       "the line is kept and carries on when you open it.")
_STARTED_WITH_PROBLEM = "Started with a problem; see the notice."
_NEWER_LINE = "This line was saved by a newer Transcriber, so it was not opened."
_NEWER_LINE_MORE = "Install the newer version, or move line.db out of the working folder to start with an empty line."


def _error_box(text: str, more: str = "") -> None:
    """A critical box with OK only, modal, that stays until OK. ``text`` is our own fixed words, shown in bold."""
    box = QMessageBox(QMessageBox.Icon.Critical, _TITLE, "", QMessageBox.StandardButton.Ok)
    box.setTextFormat(Qt.TextFormat.RichText)
    box.setText(f"<b>{text}</b>")
    if more:
        box.setInformativeText(more)
    box.exec()


class _Checks:
    """The start-up checks, and the worker they let start. Run once at start and again by each Check again: while
    links are held back every check runs (the settings are read again, so a fixed settings file is seen); once the
    worker runs, only the warnings are looked at again with the settings it was started with, and a second worker is
    never started."""

    def __init__(self, home, line, box: ProgressBox, infos: list[str],
                 quitting: threading.Event | None = None) -> None:
        self._home = home
        self._line = line
        self._box = box
        self._infos = infos  # what the start recovered: shown once, never checked again
        self._quitting = quitting  # set by the window when the app quits; the worker then records nothing more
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
            report = check_tools(settings, shutil.which)
            problem = repo_problem(settings)
            blocking = report.blocking + ([problem] if problem else [])
            warnings = report.warnings
            self.settings = settings
        found = startup_notices(settings_error, blocking, warnings, self._infos if first else [])
        held = settings is None or bool(blocking)
        if not held:
            self._start_worker(settings)
        return found, held

    def apply_saved(self, changes: dict[str, str]) -> None:
        """Settings saved ``changes`` (setting name to its new text). The words reach the worker for the next link it
        starts; a new or cleared backup address reaches it now: the worker checks a new one in the background before it
        sends anything, and a cleared one stops sending at once (the worker is asked to look, once the line is idle).
        Anything else is used from the next start."""
        live = self.live
        if live is None:  # the worker is not running (a problem holds links back): the next start reads the file
            return
        live.set(changes.get("WORD_LIST"), changes.get("TRANSCRIPTS_REMOTE"))
        if "TRANSCRIPTS_REMOTE" in changes:
            self._box.request_backup()

    def recheck(self) -> Recheck:
        found, held = self.run()
        return Recheck(found, held, self.settings.transcripts if self.settings is not None else None)

    def _start_worker(self, settings: Settings) -> None:
        box = self._box
        self.live = LiveSettings(settings.word_list, settings.transcripts_remote)
        ctx = Context(settings, tools_from(settings, shutil.which), self._line, date.today, step_reporter(box),
                      say=box.say, backup=box.set_backup, on_bytes=box.set_bytes, on_progress=box.set_progress,
                      on_info=info_reporter(box), on_failed=failed_reporter(box),
                      wants_backup=box.take_backup_request, quitting=self._quitting,
                      on_hand_changes=box.set_hand_changes, on_deleted_list=box.set_deleted_list_problem,
                      live=self.live)
        threading.Thread(target=worker_loop, args=(ctx, finished_reporter(box)), daemon=True).start()
        self.running = True


def _tray_available() -> bool:
    return QSystemTrayIcon.isSystemTrayAvailable()


def _settings_screen(home, checks: _Checks) -> Callable[[], SettingsScreen | None]:
    """The gear's Settings: the file is read afresh each time it is opened (a save earlier in this run, or a hand edit,
    is then what the screen shows); a file that cannot be read gives None, and the window says to fix it first. What the
    screen saves reaches the running worker through ``checks.apply_saved``."""
    def make() -> SettingsScreen | None:
        try:
            settings = load_settings(home, os.environ)
        except SettingsError:
            return None
        return SettingsScreen(home, settings, on_saved=checks.apply_saved)
    return make


def _tags_of(checks: _Checks) -> Callable[[], list[str]]:
    def tags() -> list[str]:
        return existing_tags(checks.settings.transcripts) if checks.settings is not None else []
    return tags


def main_window(argv: list[str] | None = None) -> int:
    """Start the desktop app and run it until the window closes. Returns 0 (also for a second launch that brought
    the first copy to the front) or 1 (a box said why it did not open)."""
    application = QApplication.instance() or QApplication([_TITLE, *(argv or [])])
    theme.apply(application, "dark")
    try:
        contain_self()  # first: every program started later is then inside the job from its first instant
    except OSError:
        _error_box(_NO_CLEANUP)
        return 1
    home = home_dir(os.environ)
    home.mkdir(parents=True, exist_ok=True)
    lock = acquire(home)
    if lock is None:
        if ask_first_to_show(server_name()):
            return 0
        _error_box(_NOT_ANSWERING, _NOT_ANSWERING_MORE)
        return 1
    server = None
    tray = None
    try:
        box = ProgressBox()
        try:
            line, damaged = open_line(home / "line.db")
        except NewerFile:
            _error_box(_NEWER_LINE, _NEWER_LINE_MORE)
            return 1
        last_open = read_last_open(line, time.time())  # before anything else can close the window
        # The link a stop left running starts again once; the window says so with its title (recover does not).
        carrying = carrying_words(line.snapshot().current)
        quitting = threading.Event()  # the window sets it when quitting; the worker looks at it
        checks = _Checks(home, line, box, ([damaged] if damaged else []) + line.recover(), quitting)
        # Links already in the line stay saved and wait for a start that works.
        notices, blocked = checks.run(first=True)
        settings = checks.settings
        if settings is not None and settings.theme != "Dark":  # the look the settings ask for (dark is already on);
            theme.apply(application, settings.theme.lower())  # "System" follows Windows' app theme as of now
        window = MainWindow(line, box, notices, blocked=blocked, open_outside=open_outside, home=home,
                            repo=settings.transcripts if settings else None, tags=_tags_of(checks),
                            last_open=last_open, recheck=checks.recheck, settings_screen=_settings_screen(home, checks))
        # The lock is held before this listens, and the second copy retries, so the order is safe; it is listened to
        # last because what it calls is the window.
        server = InstanceServer(server_name(), window.bring_to_front)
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
        application.exec()
        return 0
    finally:
        if tray is not None:
            tray.hide()
        if server is not None:
            server.close()
        lock.release()
