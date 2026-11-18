"""The window: reads pasted and typed lines, shows the line, and starts the worker (``worker.py``).

The loop logic is kept apart from the real console (``handle_lines`` and ``window_loop`` take what they
need as arguments) so it is tested without one. The worker reaches the window only through the
``ProgressBox``: the step it is on, and the short messages it wants shown.

One shutdown path: ``quit`` returns from the loop, Ctrl+C is a ``KeyboardInterrupt`` in
the main thread (the console keeps processed input), and both end in ``main`` restoring
the console mode and exiting with code 0. The worker is a daemon thread, so the process
ends with the window.
"""

import os
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import date

from study_transcriber.console import LineEditor, Progress, Terminal, render
from study_transcriber.line import Line
from study_transcriber.linestore import open_line
from study_transcriber.linkline import Command, Entry, Refusal, parse_line
from study_transcriber.lock import acquire
from study_transcriber.proc import contain_self
from study_transcriber.repo import repo_problem
from study_transcriber.settings import SettingsError, home_dir, load_settings
from study_transcriber.startup import check_tools, tools_from
from study_transcriber.worker import Context, Outcome, worker_loop

_MAX_MESSAGES = 4
_POLL_SECONDS = 0.02
_REDRAW_SECONDS = 1.0


class ProgressBox:
    """What the worker hands to the window: the step it is on, and messages to show once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._progress: Progress | None = None
        self._messages: list[str] = []
        self._backup = 0

    def set_backup(self, commits: int) -> None:
        """How many commits GitHub does not have yet (0 clears the standing line)."""
        with self._lock:
            self._backup = commits

    def backup_notice(self) -> str:
        with self._lock:
            commits = self._backup
        if commits <= 0:
            return ""
        return f"backup pending: {commits} commit{'' if commits == 1 else 's'}"

    def set(self, progress: Progress | None) -> None:
        with self._lock:
            self._progress = progress

    def get(self) -> Progress | None:
        with self._lock:
            return self._progress

    def set_bytes(self, count: int) -> None:
        """How many bytes the download has fetched. Kept only while a download is the step on show, so a late
        count never lands on the next step."""
        with self._lock:
            if self._progress is not None and self._progress.step == "download":
                self._progress = replace(self._progress, downloaded_bytes=count)

    def set_progress(self, at: float, of: float) -> None:
        """How far through the audio the engine says it is, and the audio's length. Kept only while a transcription
        is the step on show, for the same reason as ``set_bytes``."""
        with self._lock:
            if self._progress is not None and self._progress.step == "transcribe":
                self._progress = replace(self._progress, at=at, of=of)

    def say(self, message: str) -> None:
        with self._lock:
            self._messages.append(message)

    def take_messages(self) -> list[str]:
        with self._lock:
            taken, self._messages = self._messages, []
            return taken


def step_reporter(box: ProgressBox, clock: Callable[[], float] = time.monotonic) -> Callable[[str, int | None], None]:
    """The worker's ``on_step``: the window shows the step and how long it has run. A download's byte count and a
    transcription's position arrive separately (``set_bytes``, ``set_progress``), so a new step starts without them."""
    return lambda step, seconds: box.set(Progress(step, clock(), seconds))


def finished_reporter(box: ProgressBox) -> Callable[[Outcome | None], None]:
    """The worker's ``finished``: clear the step, and say how a link that did not fail ended. A failure shows
    under Failed with its step and message, so it needs no message here."""
    def finished(outcome: Outcome | None) -> None:
        box.set(None)
        if outcome is not None:
            box.say(outcome.message)
    return finished


def handle_lines(lines: list[str], line: Line, blocked: bool = False) -> tuple[list[str], bool]:
    """Act on completed lines. Returns the messages to show and whether to quit.
    When ``blocked`` (a needed program or the transcripts repo is not usable) pasted links are refused;
    commands still work."""
    messages: list[str] = []
    for text in lines:
        parsed = parse_line(text)
        if parsed is None:
            continue
        if isinstance(parsed, Entry):
            if blocked:
                messages.append(f"Fix the start-up problem first. Not added: {parsed.url}")
            else:
                messages.append(f"{parsed.url}: {line.add(parsed.url, parsed.topic)}")
        elif isinstance(parsed, Refusal):
            messages.append(f"Refused ({parsed.reason}): {parsed.text}")
        elif parsed.name == "retry":
            messages.append(f"Put {line.retry_failed()} failed link(s) back in the line")
        elif parsed.name == "clear":
            messages.append(f"Cleared {len(line.clear_failed())} failed link(s)")
        elif parsed.name == "quit":
            return messages, True
    return messages, False


def window_loop(term, line: Line, box: ProgressBox, clock=time.monotonic, sleep=time.sleep,
                start_messages: list[str] | None = None, blocked: bool = False) -> None:
    """Read keys, act on completed lines, redraw on any change and at least once a second.
    ``start_messages`` (what happened while starting) show in the message area at first, then what the
    worker says through the box; ``blocked`` refuses pasted links. Returns on ``quit``; a
    KeyboardInterrupt passes through to the caller."""
    editor = LineEditor()
    messages: list[str] = list(start_messages or [])[-_MAX_MESSAGES:]
    last_text = None
    last_drawn = 0.0
    while True:
        completed: list[str] = []
        while (ch := term.read_char()) is not None:
            completed += editor.feed(ch)
        new_messages, quitting = handle_lines(completed, line, blocked)
        messages = (messages + new_messages + box.take_messages())[-_MAX_MESSAGES:]
        now = clock()
        text = render(line.snapshot(), box.get(), messages, editor.buffer, now, term.width() - 1,
                      box.backup_notice())
        if text != last_text or now - last_drawn >= _REDRAW_SECONDS:
            term.draw(text)
            last_text, last_drawn = text, now
        if quitting:
            return
        sleep(_POLL_SECONDS)


def main(argv: list[str] | None = None) -> int:
    """Start-up path: contain the process, working folder, lock, settings, the program check, the
    saved line, then the window. A second copy, a bad settings file or a process that cannot be
    contained prints why and exits 1 before the window opens. A missing program does not stop the
    window: it is named there, pasted links are refused and the worker stays off until a restart. The same
    goes for a transcripts folder that is missing, unwritable, or not a git repo of its own."""
    try:
        contain_self()  # first: every program started later is then inside the job from its first instant
    except OSError as error:
        print(f"Could not set up the clean-up of programs the tool starts ({error}).")
        return 1
    home = home_dir(os.environ)
    home.mkdir(parents=True, exist_ok=True)
    lock = acquire(home)
    if lock is None:
        print("Study transcriber is already open in another window.")
        return 1
    try:
        try:
            settings = load_settings(home, os.environ)
        except SettingsError as error:
            print(error)
            return 1
        report = check_tools(settings, shutil.which)
        problem = repo_problem(settings)
        blocking = report.blocking + ([problem] if problem else [])
        tools = tools_from(settings, shutil.which)
        term = Terminal()
        box = ProgressBox()
        line, damaged = open_line(home / "line.db")
        # Blocking problems last, so they are the ones still showing if there are more than fit.
        start_messages = ([damaged] if damaged else []) + line.recover() + report.warnings + blocking
        term.enable_vt()
        try:
            if not blocking:  # links already in the line stay saved and wait for a start that works
                ctx = Context(settings, tools, line, date.today, step_reporter(box), say=box.say,
                              backup=box.set_backup, on_bytes=box.set_bytes, on_progress=box.set_progress)
                threading.Thread(target=worker_loop, args=(ctx, finished_reporter(box)), daemon=True).start()
            window_loop(term, line, box, start_messages=start_messages, blocked=bool(blocking))
        except KeyboardInterrupt:
            pass
        finally:
            term.restore()
        return 0
    finally:
        lock.release()
