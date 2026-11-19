"""The desktop app: start-up, the worker thread and the window (``window.py``).

``main_window`` is the one start-up path: contain the process, take the lock (or ask the copy that holds it to come to
the front), read the settings, check the programs, open the saved line, start the worker, show the window. The worker
reaches the window only through the ``ProgressBox`` (``progress.py``); the window reads the box on a timer, so the
worker thread never touches a widget. The worker is a daemon thread, so the process ends with the window.

A problem at start-up never closes the window: links are added and kept, the worker stays off, and the problem shows
as a notice. The one start-up failure that does end the run is a process that cannot be contained, because a program
the tool starts could then outlive it.
"""

import os
import shutil
import threading
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from study_transcriber import theme
from study_transcriber.instance import InstanceServer, ask_first_to_show, server_name
from study_transcriber.linestore import NewerFile, open_line
from study_transcriber.lock import acquire
from study_transcriber.proc import contain_self, open_outside
from study_transcriber.progress import (
    ProgressBox, Reply, failed_reporter, finished_reporter, info_reporter, step_reporter,
)
from study_transcriber.repo import existing_tags, repo_problem
from study_transcriber.settings import SettingsError, home_dir, load_settings
from study_transcriber.startup import check_tools, tools_from
from study_transcriber.window import MainWindow, StartNotice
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
    try:
        notices: list[StartNotice] = []
        blocking: list[str] = []
        settings = None
        try:
            settings = load_settings(home, os.environ)
        except SettingsError as error:
            blocking.append(str(error))
        warnings: list[str] = []
        if settings is not None:
            report = check_tools(settings, shutil.which)
            problem = repo_problem(settings)
            blocking = report.blocking + ([problem] if problem else [])
            warnings = report.warnings
        box = ProgressBox()
        try:
            line, damaged = open_line(home / "line.db")
        except NewerFile:
            _error_box(_NEWER_LINE, _NEWER_LINE_MORE)
            return 1
        notices += [StartNotice("INFO", text) for text in ([damaged] if damaged else []) + line.recover()]
        notices += [StartNotice("WARN", text) for text in warnings]
        notices += [StartNotice("ERROR", text) for text in blocking]  # last, so they are the ones still showing
        if not blocking:  # links already in the line stay saved and wait for a start that works
            ctx = Context(settings, tools_from(settings, shutil.which), line, date.today, step_reporter(box),
                          say=box.say, backup=box.set_backup, on_bytes=box.set_bytes, on_progress=box.set_progress,
                          on_info=info_reporter(box), on_failed=failed_reporter(box))
            threading.Thread(target=worker_loop, args=(ctx, finished_reporter(box)), daemon=True).start()
        window = MainWindow(line, box, notices, blocked=bool(blocking), open_outside=open_outside, home=home,
                            repo=settings.transcripts if settings else None,
                            tags=(lambda: existing_tags(settings.transcripts)) if settings else list)
        # The lock is held before this listens, and the second copy retries, so the order is safe; it is listened to
        # last because what it calls is the window.
        server = InstanceServer(server_name(), window.bring_to_front)
        server.listen()  # a pipe that cannot be taken is ignored: the window still works
        window.show()
        if blocking:
            window.show_reply(Reply("plain", _STARTED_WITH_PROBLEM))
        application.exec()
        return 0
    finally:
        if server is not None:
            server.close()
        lock.release()
