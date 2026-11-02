"""The window: reads pasted and typed lines, shows the line, and runs a fake worker.

The fake worker stands in for the real pipeline (Task 9); it does run the real once-per-session
yt-dlp update first. The loop logic is kept
apart from the real console (``handle_lines``, ``process_one``, ``window_loop`` take
what they need as arguments) so it is tested without one.

One shutdown path: ``quit`` returns from the loop, Ctrl+C is a ``KeyboardInterrupt`` in
the main thread (the console keeps processed input), and both end in ``main`` restoring
the console mode and exiting with code 0. The worker is a daemon thread, so the process
ends with the window.
"""

import os
import shutil
import threading
import time

from study_transcriber.console import LineEditor, Progress, Terminal, render
from study_transcriber.download import update_ytdlp
from study_transcriber.line import Line
from study_transcriber.linestore import open_line
from study_transcriber.linkline import Command, Entry, Refusal, parse_line
from study_transcriber.lock import acquire
from study_transcriber.proc import contain_self
from study_transcriber.settings import SettingsError, home_dir, load_settings
from study_transcriber.startup import Tools, check_tools, tools_from

_MAX_MESSAGES = 4
_POLL_SECONDS = 0.02
_REDRAW_SECONDS = 1.0
_IDLE_SECONDS = 0.2
_FAKE_DOWNLOAD_SECONDS = 2
_FAKE_TRANSCRIBE_SECONDS = 3
_FAKE_VIDEO_SECONDS = 84  # about 3 s of transcribing at 28 times real time


class ProgressBox:
    """The step the worker is on, handed from the worker thread to the window."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._progress: Progress | None = None

    def set(self, progress: Progress | None) -> None:
        with self._lock:
            self._progress = progress

    def get(self) -> Progress | None:
        with self._lock:
            return self._progress


def handle_lines(lines: list[str], line: Line, blocked: bool = False) -> tuple[list[str], bool]:
    """Act on completed lines. Returns the messages to show and whether to quit.
    When ``blocked`` (a needed program is missing) pasted links are refused; commands still work."""
    messages: list[str] = []
    for text in lines:
        parsed = parse_line(text)
        if parsed is None:
            continue
        if isinstance(parsed, Entry):
            if blocked:
                messages.append(f"Fix the missing program first. Not added: {parsed.url}")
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


def process_one(line: Line, box: ProgressBox, sleep=time.sleep, clock=time.monotonic) -> bool:
    """Fake worker: take the next link, show download then transcribe, then done.
    A link containing "fail" fails at download. Returns False when the line was empty."""
    item = line.next()
    if item is None:
        return False
    line.set_step(item.id, "download")
    box.set(Progress("download", clock(), None))
    sleep(_FAKE_DOWNLOAD_SECONDS)
    if "fail" in item.url:
        box.set(None)
        line.fail(item.id, "download", "the fake worker was told to fail here")
        return True
    line.set_step(item.id, "transcribe")
    box.set(Progress("transcribe", clock(), _FAKE_VIDEO_SECONDS))
    sleep(_FAKE_TRANSCRIBE_SECONDS)
    box.set(None)
    line.done(item.id)
    return True


def worker_loop(line: Line, box: ProgressBox, tools: Tools) -> None:
    update_ytdlp(tools)  # once per session, before the first link; a failed update changes nothing
    while True:
        if not process_one(line, box):
            time.sleep(_IDLE_SECONDS)


def window_loop(term, line: Line, box: ProgressBox, clock=time.monotonic, sleep=time.sleep,
                start_messages: list[str] | None = None, blocked: bool = False) -> None:
    """Read keys, act on completed lines, redraw on any change and at least once a second.
    ``start_messages`` (what happened while starting) show in the message area at first; ``blocked``
    refuses pasted links. Returns on ``quit``; a KeyboardInterrupt passes through to the caller."""
    editor = LineEditor()
    messages: list[str] = list(start_messages or [])[-_MAX_MESSAGES:]
    last_text = None
    last_drawn = 0.0
    while True:
        completed: list[str] = []
        while (ch := term.read_char()) is not None:
            completed += editor.feed(ch)
        new_messages, quitting = handle_lines(completed, line, blocked)
        messages = (messages + new_messages)[-_MAX_MESSAGES:]
        now = clock()
        text = render(line.snapshot(), box.get(), messages, editor.buffer, now, term.width() - 1)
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
    window: it is named there, pasted links are refused and the worker stays off until a restart."""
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
        tools = tools_from(settings, shutil.which)
        term = Terminal()
        box = ProgressBox()
        line, damaged = open_line(home / "line.db")
        # Blocking problems last, so they are the ones still showing if there are more than fit.
        start_messages = ([damaged] if damaged else []) + line.recover() + report.warnings + report.blocking
        term.enable_vt()
        try:
            if not report.blocking:  # links already in the line stay saved and wait for a start that works
                threading.Thread(target=worker_loop, args=(line, box, tools), daemon=True).start()
            window_loop(term, line, box, start_messages=start_messages, blocked=bool(report.blocking))
        except KeyboardInterrupt:
            pass
        finally:
            term.restore()
        return 0
    finally:
        lock.release()
