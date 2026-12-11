"""The desktop app's start-up path (``main_window``), with the window and the theme replaced by recorders. One test
(marked ``# runs after the join``) uses the real ones. Every timer a test starts is owned by the test and stopped when
it ends, so a timer that never fired cannot end a later test's event loop."""

import os
import runpy
import subprocess
import sys
import threading
import time
import types
import uuid
from datetime import date
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QMessageBox

from transcript_shelf import app, mark
from transcript_shelf.commit import BackupState
from transcript_shelf.linestore import open_line
from transcript_shelf.notices import LastOpen, Recheck
from transcript_shelf.progress import Reply, add_reply
from transcript_shelf.startup import StartupReport

HELPERS = Path(__file__).parent / "helpers"
HOLD_LOCK = HELPERS / "hold_lock.py"
FAKE_FIRST_COPY = HELPERS / "fake_first_copy.py"
ASK_SHOW = HELPERS / "ask_show.py"
NOT_ANSWERING = "Transcript Shelf is already running but isn't answering."
NOT_ANSWERING_MORE = ("Wait a minute and open it again. If it still doesn't answer, end Transcript Shelf in Task Manager; "
                      "the line is kept and carries on when you open it.")


class FakeWindow:
    """Records how ``main_window`` builds and drives the window."""

    instances: list["FakeWindow"] = []

    def __init__(self, line, box, notices, blocked, open_outside, **kwargs):
        self.line, self.box, self.notices, self.blocked, self.open_outside = line, box, notices, blocked, open_outside
        self.kwargs = kwargs
        self.shown = False
        self.front = 0
        self.refreshed = 0
        self.replies: list[Reply] = []
        self.attached = None
        FakeWindow.instances.append(self)

    def show(self):
        self.shown = True

    def bring_to_front(self):
        self.front += 1

    def refresh(self):
        self.refreshed += 1

    def show_reply(self, reply):
        self.replies.append(reply)

    def attach_tray(self, tray, notifier, quitting, quit_app):
        self.attached = (tray, notifier, quitting, quit_app)

    def end_with_the_app(self):
        self.ended = getattr(self, "ended", 0) + 1


class Recorder:
    """What the replaced parts saw."""

    def __init__(self):
        self.boxes: list[dict] = []
        self.themes: list[tuple] = []
        self.order: list[str] = []
        self.ctx = None
        self.finished = None
        self.worker_started = threading.Event()  # the worker runs in a thread
        self.needs_setup = False  # what ``steps.needs_setup`` answers, and what it was asked
        self.needs_asked: list[tuple] = []
        self.steps = types.SimpleNamespace(SETUP_DONE_KEY="setup_done", needs_setup=self._needs)

    def _needs(self, line, start_held: bool) -> bool:
        self.needs_asked.append((line, start_held))
        return self.needs_setup

    @property
    def window(self) -> FakeWindow:
        (window,) = FakeWindow.instances
        return window


@pytest.fixture
def start(qapp, tmp_path, monkeypatch):
    """Everything ``main_window`` reaches for is replaced or pointed at a temporary place: the working folder, the
    instance pipe name (never the real one: the real tool may be running), the window, the theme, the message box
    (it would block the run) and the worker."""
    seen = Recorder()
    FakeWindow.instances = []
    monkeypatch.setenv("TRANSCRIPT_SHELF_HOME", str(tmp_path))
    monkeypatch.setattr(app, "server_name", lambda: f"transcript-shelf-test-{uuid.uuid4().hex}"[:60])
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport([], []))
    monkeypatch.setattr(app, "repo_problem", lambda settings: None)  # the real laptop's repo is not looked at

    class RecordingBox(QMessageBox):
        def exec(self):
            seen.boxes.append({"title": self.windowTitle(), "text": self.text(), "more": self.informativeText(),
                               "icon": self.icon(), "buttons": self.standardButtons(), "format": self.textFormat()})
            return 0

    monkeypatch.setattr(app, "QMessageBox", RecordingBox)

    def run_worker(ctx, finished):
        seen.ctx, seen.finished = ctx, finished
        seen.worker_started.set()

    monkeypatch.setattr(app, "worker_loop", run_worker)
    monkeypatch.setattr(app, "MainWindow", FakeWindow)
    monkeypatch.setattr(app, "theme", types.SimpleNamespace(
        apply=lambda application, mode="dark": seen.themes.append((application, mode)) or mode))
    # The logic half of first setup is replaced by a recorder: these tests are of the start-up path, and the setup screens are
    # tested without the real module (tests/test_setup_screen.py).
    monkeypatch.setattr(app, "_steps", lambda: seen.steps)
    seen.qapp = qapp
    return seen


class Timers:
    """Timers a test owns. Each one is stopped when the test ends, so one that never fired (``main_window`` returned
    before its event loop ran) cannot quit the loop of a later test."""

    def __init__(self) -> None:
        self._timers: list[QTimer] = []

    def after(self, milliseconds: int, call) -> QTimer:
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(call)
        timer.start(milliseconds)
        self._timers.append(timer)
        return timer

    def stop_all(self) -> None:
        for timer in self._timers:
            timer.stop()
        self._timers.clear()


_current: list[Timers] = []


@pytest.fixture(autouse=True)
def timers(qapp):
    owned = Timers()
    _current.append(owned)
    try:
        yield owned
    finally:
        owned.stop_all()
        _current.remove(owned)


def run(qapp, argv=None, quit_after_ms=100):
    """``main_window`` with its event loop ended by a timer, so a shown window does not hold the test. The timer is
    stopped when ``main_window`` returns, whether or not the loop ever ran."""
    quit_timer = _current[0].after(quit_after_ms, qapp.quit)
    try:
        return app.main_window(argv or [])
    finally:
        quit_timer.stop()


def spawn(*args) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, *map(str, args)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


def read_line(helper: subprocess.Popen, seconds: float = 15.0) -> str:
    """One line a helper prints, or a failed test once ``seconds`` pass with none: a helper that stalls is ended
    (which ends the read), so the test run never waits on it for ever."""
    got: list[str] = []
    reader = threading.Thread(target=lambda: got.append(helper.stdout.readline()), daemon=True)
    reader.start()
    reader.join(seconds)
    if reader.is_alive():
        helper.kill()
        reader.join(5)
        pytest.fail(f"the helper printed nothing for {seconds:g} s")
    return got[0]


def stop(helper: subprocess.Popen) -> str:
    """End a helper and return what it printed."""
    helper.kill()
    helper.wait()
    out = helper.stdout.read()
    helper.stdout.close()
    helper.stderr.close()
    return out


@pytest.fixture
def holder(tmp_path):
    """A child process holding the tool lock on tmp_path (and listening on nothing)."""
    helper = spawn(HOLD_LOCK, tmp_path)
    assert read_line(helper).strip() == "locked"
    yield helper
    stop(helper)


# -- the start-up order ---------------------------------------------------------------------------


def test_the_theme_is_applied_dark_with_the_application(start, qapp):
    assert run(qapp) == 0
    assert start.themes == [(qapp, "dark")]


def test_the_process_is_contained_before_the_lock_and_everything_else(start, qapp, monkeypatch):
    order = []
    monkeypatch.setattr(app, "contain_self", lambda: order.append("contain"))
    monkeypatch.setattr(app, "acquire", lambda home: order.append("acquire"))  # returns None: the ask comes next
    monkeypatch.setattr(app, "ask_first_to_show", lambda name: order.append("ask") or True)
    assert run(qapp) == 0
    assert order == ["contain", "acquire", "ask"]


def test_a_return_before_the_event_loop_leaves_no_quit_timer_running(start, qapp, monkeypatch, timers):
    monkeypatch.setattr(app, "acquire", lambda home: None)
    monkeypatch.setattr(app, "ask_first_to_show", lambda name: True)  # a second launch: returns without a loop
    assert run(qapp) == 0
    assert timers._timers and not any(timer.isActive() for timer in timers._timers)


def test_the_home_folder_is_made_before_the_lock_is_taken(start, qapp, monkeypatch, tmp_path):
    home = tmp_path / "new" / "home"
    monkeypatch.setenv("TRANSCRIPT_SHELF_HOME", str(home))
    seen = []
    monkeypatch.setattr(app, "acquire", lambda h: seen.append(h.is_dir()))  # returns None
    monkeypatch.setattr(app, "ask_first_to_show", lambda name: True)
    assert run(qapp) == 0 and seen == [True]


def test_a_process_that_cannot_be_contained_says_so_and_does_not_open(start, qapp, monkeypatch):
    def fail():
        raise OSError("no job object")

    seen = []
    monkeypatch.setattr(app, "contain_self", fail)
    monkeypatch.setattr(app, "acquire", lambda home: seen.append(home))
    assert run(qapp) == 1 and seen == [] and FakeWindow.instances == []
    (box,) = start.boxes
    assert box["title"] == "Transcript Shelf" and box["icon"] == QMessageBox.Icon.Critical
    assert box["buttons"] == QMessageBox.StandardButton.Ok
    assert "Transcript Shelf could not set up the clean-up of the programs it starts, so it did not open." in box["text"]
    assert "no job object" not in box["text"] + box["more"]  # the outside error text is not shown


# -- a second launch ------------------------------------------------------------------------------


def test_second_launch_sends_show_and_exits(start, qapp, monkeypatch, tmp_path):
    name = f"transcript-shelf-test-{uuid.uuid4().hex}"
    monkeypatch.setattr(app, "server_name", lambda: name)
    first = spawn(FAKE_FIRST_COPY, tmp_path, name)
    qapp.setWindowIcon(QIcon())  # what main_window sets, from nothing
    try:
        assert read_line(first).strip() == "ready"
        assert app.main_window([]) == 0  # no event loop was started: it returned by itself
        # The mark's tile is every window's icon (title bar, taskbar button), set before anything is shown.
        assert sorted(s.width() for s in qapp.windowIcon().availableSizes()) == list(mark.ICON_SIZES)
        assert read_line(first).strip() == "show"  # the first copy was told once
    finally:
        printed = stop(first)
    assert printed.split() == []  # and not a second time
    assert FakeWindow.instances == [] and start.boxes == [] and start.themes  # no window, no box
    assert start.ctx is None  # and no worker


def test_no_answer_shows_error_box(start, qapp, holder):
    # The real ask, against a lock holder that listens on nothing: it gives up after its three seconds.
    assert app.main_window([]) == 1
    assert FakeWindow.instances == [] and start.ctx is None
    (box,) = start.boxes
    assert box["title"] == "Transcript Shelf" and box["icon"] == QMessageBox.Icon.Critical
    assert box["buttons"] == QMessageBox.StandardButton.Ok  # OK only: it stays until OK
    assert box["format"] == Qt.TextFormat.RichText and box["text"] == f"<b>{NOT_ANSWERING}</b>"
    assert box["more"] == NOT_ANSWERING_MORE


COMMAND_FILING = "A tshelf command is filing links right now. Open Transcript Shelf again when it has finished."


def test_a_window_opened_while_a_command_holds_the_lock_says_so_and_never_asks_the_pipe(start, qapp, monkeypatch, tmp_path,
                                                                                         holder):
    """Task 17 review finding 11: the command has no ``show`` listener, so asking would end in "isn't answering" and advice
    to end Transcript Shelf in Task Manager, which would stop a healthy run."""
    from transcript_shelf import lock

    lock.mark_command(tmp_path)
    monkeypatch.setattr(app, "ask_first_to_show", lambda name: pytest.fail("a command does not answer the pipe"))
    assert app.main_window([]) == 1
    assert FakeWindow.instances == [] and start.ctx is None
    (box,) = start.boxes
    assert box["title"] == "Transcript Shelf" and box["icon"] == QMessageBox.Icon.Critical
    assert box["buttons"] == QMessageBox.StandardButton.Ok and box["format"] == Qt.TextFormat.RichText
    assert box["text"] == f"<b>{COMMAND_FILING}</b>" and box["more"] == ""
    assert "Task Manager" not in box["text"] + box["more"]


def test_a_window_still_asks_the_pipe_when_the_lock_is_held_and_no_command_marked_it(start, qapp, monkeypatch, holder):
    asked = []
    monkeypatch.setattr(app, "ask_first_to_show", lambda name: asked.append(name) or True)
    assert app.main_window([]) == 0 and len(asked) == 1 and start.boxes == []


def test_a_command_mark_left_by_a_run_that_died_is_cleared_when_the_window_takes_the_lock(start, qapp, tmp_path):
    from transcript_shelf import lock

    lock.mark_command(tmp_path)
    assert run(qapp) == 0 and FakeWindow.instances
    assert lock.command_holds(tmp_path) is False


def test_the_ask_is_made_with_this_users_pipe_name(start, qapp, monkeypatch, holder):
    asked = []
    monkeypatch.setattr(app, "ask_first_to_show", lambda name: asked.append(name) or False)
    name = app.server_name()
    monkeypatch.setattr(app, "server_name", lambda: name)
    assert app.main_window([]) == 1 and asked == [name]


def test_the_first_copy_brings_its_window_forward_when_a_second_one_asks(start, qapp, monkeypatch, timers):
    name = f"transcript-shelf-test-{uuid.uuid4().hex}"
    monkeypatch.setattr(app, "server_name", lambda: name)
    asker = {}

    def launch():  # the event loop is running, so the server is already listening
        asker["helper"] = spawn(ASK_SHOW, name, 5)
        timers.after(50, poll)

    def poll():
        if asker["helper"].poll() is not None:
            qapp.quit()
        else:
            timers.after(50, poll)

    timers.after(0, launch)
    timers.after(20000, qapp.quit)  # a stuck helper must not hold the test
    try:
        assert app.main_window([]) == 0
        out = asker["helper"].stdout.read()
    finally:
        timers.stop_all()
        if "helper" in asker:
            stop(asker["helper"])
    assert out.split()[0] == "True" and start.window.front == 1


# -- the worker and what it is given ----------------------------------------------------------------


def test_the_worker_is_started_with_settings_tools_line_and_ways_to_report(start, qapp):
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    ctx = start.ctx
    assert ctx.settings.home.name and ctx.tools.ytdlp and ctx.line is start.window.line and callable(ctx.on_step)
    assert callable(start.finished)
    assert start.window.blocked is False and start.window.notices == []
    assert start.window.open_outside is app.open_outside


def test_the_worker_reports_through_the_box_the_window_reads(start, qapp):
    from transcript_shelf.progress import Progress

    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    box, ctx = start.window.box, start.ctx
    ctx.on_step("download", None)
    ctx.on_info("A talk", "youtube")
    ctx.on_bytes(2_500_000)
    assert box.get().downloaded_bytes == 2_500_000 and box.info() == ("A talk", "YouTube")
    ctx.on_step("transcribe", 84)
    ctx.on_progress(12.5, 60.0)
    assert box.get().at == 12.5 and box.get().of == 60.0
    ctx.say("commit: refused")
    ctx.backup(BackupState("pending", notes=4))
    ctx.on_failed("https://a", "download", "Could not download that link.")
    assert box.take_replies() == [Reply("plain", "commit: refused"), Reply(
        "bad", "Not filed (download): Could not download that link. It's under Needs you.")]
    assert box.backup() == BackupState("pending", notes=4)
    assert isinstance(box.get(), Progress)
    assert ctx.wants_backup() is False
    box.request_backup()  # the window's Try now reaches the worker through the box
    assert ctx.wants_backup() is True and ctx.wants_backup() is False


def test_the_worker_hands_the_hand_changes_and_the_deleted_lists_state_to_the_box(start, qapp):
    from transcript_shelf.commit import HandChanges

    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    box, ctx = start.window.box, start.ctx
    assert box.hand_changes() is None and box.deleted_list_problem() is False
    found = HandChanges(deleted=(("youtube/a.md", "A"),), edited=(("tiktok/b.md", "B"),))
    ctx.on_hand_changes(found)
    ctx.on_deleted_list("not a list")
    assert box.hand_changes() == found and box.deleted_list_problem() is True


# -- what happened since last time, and Check again ------------------------------------------------------------


def test_the_last_open_is_read_at_open_and_given_to_the_window(start, qapp, tmp_path):
    assert run(qapp) == 0
    first = start.window.kwargs["last_open"]
    assert isinstance(first, LastOpen) and first.at is None and first.closed == ""
    FakeWindow.instances = []
    assert run(qapp) == 0  # the fake window never closed cleanly: this open says so
    second = start.window.kwargs["last_open"]
    assert second.at == pytest.approx(first.opened_now) and second.closed == "unexpectedly"


def test_check_again_starts_the_worker_once_the_problem_is_fixed(start, qapp, monkeypatch, tmp_path):
    report = {"blocking": ["FFmpeg is not installed."]}
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport(list(report["blocking"]), []))
    assert run(qapp) == 0
    recheck = start.window.kwargs["recheck"]
    assert start.worker_started.wait(0.3) is False
    still = recheck()
    assert isinstance(still, Recheck) and still.blocked is True and [n.key for n in still.notices] == ["check:ffmpeg"]
    assert start.worker_started.wait(0.3) is False
    report["blocking"] = []
    fixed = recheck()
    assert fixed.blocked is False and fixed.notices == [] and fixed.repo is not None
    assert start.worker_started.wait(2) is True and start.ctx.line is start.window.line


def test_check_again_with_the_worker_running_never_starts_a_second_one(start, qapp, monkeypatch):
    warnings = {"now": ["YouTube links may fail: Deno is not installed"]}
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport([], list(warnings["now"])))
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    start.worker_started.clear()
    warnings["now"] = []
    result = start.window.kwargs["recheck"]()
    assert result.blocked is False and result.notices == []
    assert start.worker_started.wait(0.3) is False


def test_check_again_reads_a_fixed_settings_file(start, qapp, tmp_path):
    settings = tmp_path / "settings.env"
    settings.write_text("ENGINE_PATHS=x\n", encoding="utf-8")
    assert run(qapp) == 0 and start.window.blocked is True
    settings.write_text("# fixed\n", encoding="utf-8")
    result = start.window.kwargs["recheck"]()
    assert result.blocked is False and start.worker_started.wait(2) is True


def test_the_repo_is_asked_about_with_the_loaded_settings(start, qapp, monkeypatch):
    seen = []
    monkeypatch.setattr(app, "repo_problem", lambda settings: seen.append(settings.transcripts))
    assert run(qapp) == 0
    assert len(seen) == 1 and seen[0].name == "transcripts"


# -- a problem at start-up keeps the window open -----------------------------------------------------


def add_saved_link(tmp_path):
    saved, _ = open_line(tmp_path / "line.db")
    saved.add("https://saved", "")
    saved.close()


def waiting(tmp_path) -> list[str]:
    again, _ = open_line(tmp_path / "line.db")
    urls = [i.url for i in again.snapshot().waiting]
    again.close()
    return urls


def test_startup_problem_keeps_window_open_and_links_kept(start, qapp, monkeypatch, tmp_path):
    add_saved_link(tmp_path)
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport(
        ["The speech engine is not set up. Run the engine setup."], ["Deno is not installed"]))
    assert run(qapp) == 0
    window = start.window
    assert window.shown is True and window.blocked is True and start.worker_started.wait(0.3) is False
    assert [(n.level, n.title or n.text) for n in window.notices] == [
        ("WARN", "Deno is not installed"), ("ERROR", "The speech engine needs setting up")]
    assert window.replies == [Reply("plain", "Started with a problem; see the notice.")]
    # A link added from the open window is kept, with the blocked words, and the saved one is still there.
    reply, action = add_reply("https://new Python", window.line, window.blocked, "")
    assert reply == Reply("plain", "Added as number 2. It starts once the problem is fixed.") and action is None
    assert waiting(tmp_path) == ["https://saved", "https://new"]


def test_a_repo_problem_blocks_like_a_missing_program(start, qapp, monkeypatch, tmp_path):
    add_saved_link(tmp_path)
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport([], ["Deno is not installed"]))
    monkeypatch.setattr(app, "repo_problem", lambda settings: "The transcripts folder was not found at X.")
    assert run(qapp) == 0
    window = start.window
    assert window.blocked is True and start.worker_started.wait(0.3) is False
    assert [n.level for n in window.notices] == ["WARN", "ERROR"]
    assert window.notices[-1].title == "The transcripts folder was not found"
    assert waiting(tmp_path) == ["https://saved"]  # still saved for a start that works


def test_bad_settings_line_is_a_notice_window_stays(start, qapp, tmp_path):
    (tmp_path / "settings.env").write_text("# first\nENGINE_PATHS=D:\\typo\n", encoding="utf-8")
    add_saved_link(tmp_path)
    assert run(qapp) == 0
    window = start.window
    assert window.shown and window.blocked is True and start.worker_started.wait(0.3) is False
    (notice,) = window.notices
    assert notice.level == "ERROR" and notice.key == "check:settings"
    assert "line 2" in notice.text and "ENGINE_PATHS" in notice.text  # names the line
    assert (notice.other_label, notice.fix_label) == ("Open settings file", "Check again")
    assert window.replies == [Reply("plain", "Started with a problem; see the notice.")]
    assert waiting(tmp_path) == ["https://saved"]


def test_a_warning_alone_shows_once_and_starts_the_worker(start, qapp, monkeypatch):
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport(
        [], ["YouTube links may fail: Deno is not installed"]))
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    window = start.window
    assert window.blocked is False and window.replies == []
    assert [(n.level, n.title, n.text) for n in window.notices] == [
        ("WARN", "YouTube links may fail", "Deno is not installed. Other sites work as usual.")]


def test_a_damaged_line_and_an_interrupted_link_are_info_notices_before_the_rest(start, qapp, monkeypatch, tmp_path):
    (tmp_path / "line.db").write_bytes(b"this is not a database" * 100)
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport(["blocked"], ["careful"]))
    assert run(qapp) == 0
    levels = [n.level for n in start.window.notices]
    assert levels[0] == "INFO" and levels[-2:] == ["WARN", "ERROR"]
    assert "could not be read" in start.window.notices[0].text


# -- Task 7: a line from a newer version, and what the window is given ------------------------------------

NEWER_LINE = "This line was saved by a newer Transcript Shelf, so it was not opened."
NEWER_LINE_MORE = "Install the newer version, or move line.db out of the working folder to start with an empty line."


def make_newer_line(tmp_path) -> bytes:
    """A line.db whose version is above this tool's, in WAL mode as the tool leaves it; returns its bytes."""
    import sqlite3

    db = tmp_path / "line.db"
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute("PRAGMA journal_mode=WAL")
    raw.execute("CREATE TABLE links (id INTEGER PRIMARY KEY, url TEXT)")
    raw.execute("INSERT INTO links (url) VALUES ('https://kept')")
    raw.execute("PRAGMA user_version = 6")
    raw.close()
    return db.read_bytes()


def test_a_line_from_a_newer_version_says_so_in_a_box_and_does_not_open(start, qapp, tmp_path):
    before = make_newer_line(tmp_path)
    assert run(qapp) == 1
    (box,) = start.boxes
    assert box["title"] == "Transcript Shelf" and box["icon"] == QMessageBox.Icon.Critical
    assert box["buttons"] == QMessageBox.StandardButton.Ok and box["format"] == Qt.TextFormat.RichText
    assert box["text"] == f"<b>{NEWER_LINE}</b>" and box["more"] == NEWER_LINE_MORE
    assert FakeWindow.instances == [] and start.worker_started.wait(0.3) is False  # no window, no worker
    assert (tmp_path / "line.db").read_bytes() == before  # never changed
    assert list(tmp_path.glob("line.db.damaged-*")) == []  # and never moved aside


def test_a_line_from_a_newer_version_leaves_the_lock_and_the_pipe_free(start, qapp, monkeypatch, tmp_path):
    name = f"transcript-shelf-test-{uuid.uuid4().hex}"
    monkeypatch.setattr(app, "server_name", lambda: name)
    make_newer_line(tmp_path)
    assert run(qapp) == 1
    from transcript_shelf.lock import acquire

    again = acquire(tmp_path)
    assert again is not None  # a new copy can start (and say the same thing)
    again.release()


def test_the_window_is_given_the_working_folder_the_repo_and_the_tag_completions(start, qapp, monkeypatch, tmp_path):
    transcripts = tmp_path / "my-transcripts"
    (tmp_path / "settings.env").write_text(f"TRANSCRIPTS_PATH={transcripts}\n", encoding="utf-8")
    asked = []
    monkeypatch.setattr(app, "existing_tags", lambda repo: asked.append(repo) or ["python", "n8n"])
    assert run(qapp) == 0
    window = start.window
    assert window.blocked is False and window.open_outside is app.open_outside
    assert window.kwargs["home"] == tmp_path and window.kwargs["repo"] == transcripts
    assert set(window.kwargs) == {"home", "repo", "tags", "last_open", "recheck", "settings_screen", "keep_as",
                                  "device_switcher", "device_of", "inbox", "settings_now", "setup_screen", "show_setup",
                                  "on_saved"}
    assert asked == []  # nothing is read until the window asks
    assert window.kwargs["tags"]() == ["python", "n8n"] and asked == [transcripts]


def test_the_window_is_given_the_phone_inbox_checks_over_the_settings_in_force(start, qapp, tmp_path):
    from transcript_shelf.inbox import InboxChecks

    (tmp_path / "settings.env").write_text("INBOX_REPO=someone/inbox\nKEYS_EXPIRE_ON=2027-01-31\n", encoding="utf-8")
    assert run(qapp) == 0
    window = start.window
    assert isinstance(window.kwargs["inbox"], InboxChecks)
    found = window.kwargs["settings_now"]()
    assert (found.inbox_repo, found.keys_expire_on) == ("someone/inbox", date(2027, 1, 31))


def test_the_phone_checks_are_over_the_line_the_window_has(start, qapp):
    assert run(qapp) == 0
    window = start.window
    assert window.kwargs["inbox"]._store is window.line  # one line: a collected link is the line's link


def test_a_save_of_the_inbox_or_the_key_date_reaches_the_next_check(tmp_path):
    from transcript_shelf.progress import ProgressBox

    checks = app._Checks(tmp_path, None, ProgressBox(), [])
    checks.apply_saved({"INBOX_REPO": "o/i"})  # no settings read yet (a problem holds the start): nothing to change, no error
    assert checks.settings is None
    checks.settings = app.load_settings(tmp_path, {"USERPROFILE": str(tmp_path)})
    assert (checks.settings.inbox_repo, checks.settings.keys_expire_on) == ("", None)
    checks.apply_saved({"INBOX_REPO": "o/new", "KEYS_EXPIRE_ON": "2027-01-31", "THEME": "Light"})
    assert (checks.settings.inbox_repo, checks.settings.keys_expire_on) == ("o/new", date(2027, 1, 31))
    assert checks.settings.theme == "Dark"  # only the phone's two names follow a save
    checks.apply_saved({"INBOX_REPO": "", "KEYS_EXPIRE_ON": ""})  # cleared
    assert (checks.settings.inbox_repo, checks.settings.keys_expire_on) == ("", None)
    checks.apply_saved({"WORD_LIST": "B."})
    assert (checks.settings.inbox_repo, checks.settings.keys_expire_on) == ("", None)


def test_a_save_of_what_closing_does_reaches_the_next_close(tmp_path):
    from transcript_shelf.progress import ProgressBox

    checks = app._Checks(tmp_path, None, ProgressBox(), [])
    checks.apply_saved({"CLOSE_TO": "quit"})  # no settings read yet: nothing to change, no error
    checks.settings = app.load_settings(tmp_path, {"USERPROFILE": str(tmp_path)})
    assert checks.settings.close_to == "tray"
    checks.apply_saved({"CLOSE_TO": "quit"})
    assert checks.settings.close_to == "quit"  # the window reads it at its next close, with no restart
    checks.apply_saved({"WORD_LIST": "B."})
    assert checks.settings.close_to == "quit"


def test_the_gear_gets_a_settings_screen_made_from_the_file_as_it_is_each_time(start, qapp, tmp_path):
    from transcript_shelf.settings_screen import SettingsScreen

    assert run(qapp) == 0
    make = start.window.kwargs["settings_screen"]
    screens = [make()]
    assert isinstance(screens[0], SettingsScreen) and screens[0].inboxEdit.text() == ""
    (tmp_path / "settings.env").write_text("INBOX_REPO=someone/inbox\n", encoding="utf-8")  # saved earlier, or by hand
    screens.append(make())
    assert screens[1].inboxEdit.text() == "someone/inbox"
    (tmp_path / "settings.env").write_text("NOT_A_NAME=1\n", encoding="utf-8")
    assert make() is None  # a file that cannot be read gives no screen; the window says to fix it first
    for screen in screens:
        screen.deleteLater()


def test_saved_words_and_backup_address_reach_the_running_worker(tmp_path):
    from transcript_shelf.progress import ProgressBox
    from transcript_shelf.settings import LiveSettings

    box = ProgressBox()
    checks = app._Checks(tmp_path, None, box, [])
    checks.apply_saved({"WORD_LIST": "B.", "TRANSCRIPTS_REMOTE": "x"})  # no worker running: nothing to tell, no error
    assert checks.live is None and box.take_backup_request() is False
    checks.live = LiveSettings("A.", "https://github.com/o/n.git")
    checks.apply_saved({"WORD_LIST": "B, C."})  # words alone: the next link uses them, no backup request
    assert checks.live.get() == ("B, C.", "https://github.com/o/n.git") and box.take_backup_request() is False
    checks.apply_saved({"TRANSCRIPTS_REMOTE": "https://github.com/o/new.git", "THEME": "Light"})
    assert checks.live.get() == ("B, C.", "https://github.com/o/new.git")
    assert box.take_backup_request() is True  # the worker is asked to look, so the new address is checked at once
    checks.apply_saved({"TRANSCRIPTS_REMOTE": ""})  # cleared: sending stops
    assert checks.live.get()[1] == "" and box.take_backup_request() is True
    checks.apply_saved({"TRANSCRIPTS_PATH": "D:\\elsewhere", "INBOX_REPO": "o/i"})  # these wait for the next start
    assert checks.live.get() == ("B, C.", "") and box.take_backup_request() is False


def test_the_started_worker_follows_what_settings_saves(tmp_path, monkeypatch):
    """The worker's context is given the live settings the screen's Save updates."""
    from transcript_shelf.progress import ProgressBox

    started = []
    from types import SimpleNamespace

    fake_thread = lambda target, args, daemon: SimpleNamespace(start=lambda: started.append(args[0]))  # noqa: E731
    monkeypatch.setattr(app, "threading", SimpleNamespace(Thread=fake_thread))  # only this module's name, not the real one
    settings = app.load_settings(tmp_path, {"USERPROFILE": str(tmp_path)})
    checks = app._Checks(tmp_path, None, ProgressBox(), [])
    checks._start_worker(settings)
    (ctx,) = started
    assert ctx.live is checks.live and ctx.live.get() == (settings.word_list, settings.transcripts_remote)
    checks.apply_saved({"WORD_LIST": "New."})
    assert ctx.live.get()[0] == "New."


def test_the_theme_in_the_settings_is_applied_at_start(start, qapp, tmp_path):
    (tmp_path / "settings.env").write_text("THEME=Light\n", encoding="utf-8")
    assert run(qapp) == 0
    assert start.themes == [(qapp, "dark"), (qapp, "light")]  # dark for any box shown first, then the chosen look


def test_without_usable_settings_the_window_has_no_repo_and_no_tags(start, qapp, monkeypatch, tmp_path):
    (tmp_path / "settings.env").write_text("ENGINE_PATHS=D:\\typo\n", encoding="utf-8")
    monkeypatch.setattr(app, "existing_tags", lambda repo: pytest.fail("no repo is known, so none is read"))
    assert run(qapp) == 0
    window = start.window
    assert window.blocked is True and window.kwargs["home"] == tmp_path and window.kwargs["repo"] is None
    assert window.kwargs["tags"]() == []


# -- the end ----------------------------------------------------------------------------------------


def test_the_lock_and_the_pipe_are_let_go_when_the_window_closes(start, qapp, monkeypatch, tmp_path):
    name = f"transcript-shelf-test-{uuid.uuid4().hex}"
    monkeypatch.setattr(app, "server_name", lambda: name)
    assert run(qapp) == 0
    from transcript_shelf.lock import acquire

    again = acquire(tmp_path)
    assert again is not None  # a new copy can start
    again.release()
    assert app.ask_first_to_show(name, 0.4) is False  # and nothing listens on the pipe any more


def test_the_server_is_closed_when_the_window_closes_and_listens_for_the_window(start, qapp, monkeypatch):
    made = []
    real = app.InstanceServer

    class Kept(real):  # kept alive here, so only an explicit close can end it
        def __init__(self, name, on_show, *, on_refresh=None):
            super().__init__(name, on_show, on_refresh=on_refresh)
            self.closed = 0
            self.on_show = on_show
            self.on_refresh = on_refresh
            made.append(self)

        def close(self):
            self.closed += 1
            super().close()

    monkeypatch.setattr(app, "InstanceServer", Kept)
    assert run(qapp) == 0
    (server,) = made
    assert server.closed == 1
    server.on_show()
    assert start.window.front == 1  # what the pipe calls is the window's own bring_to_front
    assert start.window.refreshed == 0
    server.on_refresh()  # and its refresh word (the command's) is the window's own refresh
    assert start.window.refreshed == 1 and start.window.front == 1


def test_the_lock_is_let_go_even_when_the_window_cannot_be_built(start, qapp, monkeypatch, tmp_path):
    class Broken:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("window failed")

    monkeypatch.setattr(app, "MainWindow", Broken)
    with pytest.raises(RuntimeError):
        run(qapp)
    from transcript_shelf.lock import acquire

    again = acquire(tmp_path)
    assert again is not None
    again.release()


def test_the_pipe_is_listened_on_while_the_window_runs(start, qapp, monkeypatch, timers):
    name = f"transcript-shelf-test-{uuid.uuid4().hex}"
    monkeypatch.setattr(app, "server_name", lambda: name)
    from PySide6.QtNetwork import QLocalSocket

    seen = []

    def probe():
        socket = QLocalSocket()
        socket.connectToServer(name)
        seen.append(socket.waitForConnected(1000))
        socket.abort()
        qapp.quit()

    timers.after(0, probe)  # in the event loop, after the server is listening
    assert run(qapp, quit_after_ms=20000) == 0 and seen == [True]  # the long timer is only a limit


def test_a_pipe_that_cannot_be_taken_does_not_stop_the_window(start, qapp, monkeypatch):
    class Refusing:
        def __init__(self, name, on_show, *, on_refresh=None):
            pass

        def listen(self):
            return False

        def close(self):
            pass

    monkeypatch.setattr(app, "InstanceServer", Refusing)
    assert run(qapp) == 0 and start.window.shown is True


# -- __main__ ---------------------------------------------------------------------------------------


def test_main_runs_the_window_with_the_arguments_after_the_program_name(monkeypatch):
    seen = []
    monkeypatch.setattr(app, "main_window", lambda argv: seen.append(argv) or 7)
    monkeypatch.setattr(sys, "argv", ["transcript_shelf", "--one", "two"])
    with pytest.raises(SystemExit) as ended:
        runpy.run_module("transcript_shelf", run_name="__main__")
    assert ended.value.code == 7 and seen == [["--one", "two"]]


@pytest.mark.parametrize("command", ["add", "run", "check"])
def test_the_command_words_reach_the_command_and_open_no_window(monkeypatch, command):
    from transcript_shelf import cli

    seen, windows = [], []
    monkeypatch.setattr(cli, "main", lambda argv: seen.append(argv) or 5)
    monkeypatch.setattr(app, "main_window", lambda argv: windows.append(argv) or 0)
    monkeypatch.setattr(sys, "argv", ["transcript_shelf", command, "--", "-x", "https://a.example/v"])
    with pytest.raises(SystemExit) as ended:
        runpy.run_module("transcript_shelf", run_name="__main__")
    assert ended.value.code == 5 and seen == [[command, "--", "-x", "https://a.example/v"]] and windows == []


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_a_help_flag_as_the_first_word_reaches_the_commands_help_and_opens_no_window(monkeypatch, flag):
    from transcript_shelf import cli

    seen, windows = [], []
    monkeypatch.setattr(cli, "main", lambda argv: seen.append(argv) or 0)
    monkeypatch.setattr(app, "main_window", lambda argv: windows.append(argv) or 7)
    monkeypatch.setattr(sys, "argv", ["transcript_shelf", flag])
    with pytest.raises(SystemExit) as ended:
        runpy.run_module("transcript_shelf", run_name="__main__")
    assert ended.value.code == 0 and seen == [[flag]] and windows == []


@pytest.mark.parametrize("argv", [["x", "--help"], ["-hh"], ["--helpme"], ["--Help"], ["-H"], ["--", "-h"]])
def test_only_the_exact_help_flag_as_the_first_word_is_the_commands_help(monkeypatch, argv):
    from transcript_shelf import cli

    seen, windows = [], []
    monkeypatch.setattr(cli, "main", lambda args: seen.append(args) or 0)
    monkeypatch.setattr(app, "main_window", lambda args: windows.append(args) or 7)
    monkeypatch.setattr(sys, "argv", ["transcript_shelf", *argv])
    with pytest.raises(SystemExit) as ended:
        runpy.run_module("transcript_shelf", run_name="__main__")
    assert ended.value.code == 7 and seen == [] and windows == [argv]  # anything else unknown keeps opening the window


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_python_dash_m_with_a_help_flag_prints_the_usage_and_loads_no_qt_widgets(flag):
    code = ("import runpy, sys\n"
            f"sys.argv = ['transcript_shelf', '{flag}']\n"
            "try:\n"
            "    runpy.run_module('transcript_shelf', run_name='__main__')\n"
            "except SystemExit as ended:\n"
            "    print('CODE', ended.code, 'QtWidgets' in ' '.join(sys.modules), 'transcript_shelf.app' in sys.modules,\n"
            "          file=sys.stderr)\n")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                            timeout=60)  # a window that opened would run until this stops it
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("usage: tshelf") and "add" in result.stdout and "check" in result.stdout
    assert result.stderr.split() == ["CODE", "0", "False", "False"]


@pytest.mark.parametrize("argv", [[], ["addx"], ["--add"], ["Add"], ["https://a.example/v"], ["--", "add"]])
def test_anything_but_the_exact_command_words_still_opens_the_window(monkeypatch, argv):
    from transcript_shelf import cli

    seen, windows = [], []
    monkeypatch.setattr(cli, "main", lambda argv: seen.append(argv) or 5)
    monkeypatch.setattr(app, "main_window", lambda args: windows.append(args) or 7)
    monkeypatch.setattr(sys, "argv", ["transcript_shelf", *argv])
    with pytest.raises(SystemExit) as ended:
        runpy.run_module("transcript_shelf", run_name="__main__")
    assert ended.value.code == 7 and windows == [argv] and seen == []


def test_the_open_outside_flag_runs_the_helper_before_the_app_or_qt_is_imported():
    code = ("import runpy, sys\n"
            "sys.argv = ['transcript_shelf', '--open-outside', '--', 'file:///C:/Windows/notepad.exe']\n"
            "try:\n"
            "    runpy.run_module('transcript_shelf', run_name='__main__')\n"
            "except SystemExit as ended:\n"
            "    print(ended.code, 'PySide6' in sys.modules, 'transcript_shelf.app' in sys.modules)\n")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                            timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["1", "False", "False"]


# -- with the real window and theme -------------------------------------------------------------------


def event_loop_runs() -> bool:
    """True when a fresh event loop really processes events (a stray quit leaves every loop returning at once)."""
    from PySide6.QtCore import QEventLoop

    fired = []
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: (fired.append(1), loop.quit()))
    timer.start(50)
    loop.exec()
    timer.stop()
    return bool(fired)


@pytest.fixture
def real_window_guard(qapp):
    """A real window outlives ``main_window`` (it is only released when the call returns). Qt quits the application
    when the last window closes, and a quit with no event loop running leaves every later loop in the process
    returning at once, so the pipe tests that follow never get their events. In the tool the process ends with the
    loop, so only a test run can meet this: the quit-on-last-window rule is off while the real window lives, and
    whatever window is left is closed and deleted before the rule comes back."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    qapp.setQuitOnLastWindowClosed(False)
    try:
        yield
    finally:
        try:
            # Not a popup: the tag completer's list is a top-level window its completer owns and deletes, so
            # deleting it here as well frees it twice.
            for widget in QApplication.topLevelWidgets():
                if widget.windowType() != Qt.WindowType.Popup:
                    widget.close()
                    widget.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        finally:
            qapp.setQuitOnLastWindowClosed(True)
    assert event_loop_runs(), "a stray quit left the event loops of every later test dead"


# runs after the join
def test_the_real_window_opens_with_the_real_theme(qapp, tmp_path, monkeypatch, timers, real_window_guard):
    from PySide6.QtWidgets import QApplication

    monkeypatch.setenv("TRANSCRIPT_SHELF_HOME", str(tmp_path))
    # An explicit transcripts folder with one made-up note: the real window scans it for tag completions, and the
    # default would be the real repo on this laptop.
    transcripts = tmp_path / "test-transcripts"
    (transcripts / "youtube").mkdir(parents=True)
    (transcripts / "youtube" / "made-up.md").write_text(
        "---\ntype: transcript\ntags: [made-up]\nsummary: x\n---\n\nbody\n", encoding="utf-8")
    (tmp_path / "settings.env").write_text(f"TRANSCRIPTS_PATH={transcripts}\n", encoding="utf-8")
    assert app.load_settings(tmp_path, os.environ).transcripts == transcripts
    scanned: list[Path] = []
    real_tags = app.existing_tags
    monkeypatch.setattr(app, "existing_tags", lambda repo: scanned.append(repo) or real_tags(repo))
    monkeypatch.setattr(app, "server_name", lambda: f"transcript-shelf-test-{uuid.uuid4().hex}"[:60])
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport([], []))
    monkeypatch.setattr(app, "repo_problem", lambda settings: None)
    monkeypatch.setattr(app, "worker_loop", lambda ctx, finished: None)
    monkeypatch.setattr(app, "_steps", lambda: types.SimpleNamespace(SETUP_DONE_KEY="setup_done",
                                                                     needs_setup=lambda line, held: False))
    titles: list[str] = []

    def look():  # asks again until the window is on screen, however slow the start was
        titles[:] = [w.windowTitle() for w in QApplication.topLevelWidgets() if w.isVisible()]
        if "Transcript Shelf" in titles:
            qapp.quit()
        else:
            timers.after(50, look)

    timers.after(0, look)
    timers.after(30000, qapp.quit)  # only a limit: a window that never appears fails the assertion below
    try:
        assert app.main_window([]) == 0
    finally:
        timers.stop_all()
    assert "Transcript Shelf" in titles
    assert set(scanned) <= {transcripts}  # whatever the window scanned was the made-up folder, never another repo


# -- the tray, the quit and carrying on (Task 9) ---------------------------------------------------------------


class FakeTray:
    instances: list["FakeTray"] = []

    def __init__(self):
        self.shown = False
        self.was_shown = False
        FakeTray.instances.append(self)

    def show(self):
        self.shown = self.was_shown = True

    def hide(self):
        self.shown = False


def test_the_tray_is_made_and_given_to_the_window_when_the_system_has_one(start, qapp, monkeypatch):
    from transcript_shelf.tray import Notifier

    FakeTray.instances = []
    monkeypatch.setattr(app, "_tray_available", lambda: True)
    monkeypatch.setattr(app, "TrayIcon", FakeTray)
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    tray, notifier, quitting, quit_app = start.window.attached
    assert len(FakeTray.instances) == 1 and tray is FakeTray.instances[0]
    assert tray.was_shown is True and tray.shown is False  # shown for the run, taken away when the run ends
    assert isinstance(notifier, Notifier) and callable(quit_app)
    assert isinstance(quitting, threading.Event) and not quitting.is_set()
    assert start.ctx.quitting is quitting  # the one event the window sets and the worker looks at


def test_the_app_ending_tells_the_window_once_and_lets_go_after_the_run(start, qapp, monkeypatch):
    """Windows ending the session (or any end of the event loop) reaches the window as ``end_with_the_app``, so a window
    hidden in the tray still closes cleanly; the hook is let go when the run ends, so a later run's app is not tied to
    this window."""
    FakeTray.instances = []
    monkeypatch.setattr(app, "_tray_available", lambda: True)
    monkeypatch.setattr(app, "TrayIcon", FakeTray)
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    window = start.window
    assert window.ended == 1
    qapp.aboutToQuit.emit()  # after the run: no longer connected
    assert window.ended == 1


def test_without_a_system_tray_the_window_still_ends_the_worker_cleanly(start, qapp, monkeypatch):
    FakeTray.instances = []
    monkeypatch.setattr(app, "_tray_available", lambda: False)
    monkeypatch.setattr(app, "TrayIcon", FakeTray)
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    tray, _, quitting, quit_app = start.window.attached
    assert tray is None and FakeTray.instances == [] and callable(quit_app)
    assert start.ctx.quitting is quitting


def stop_the_saved_link(tmp_path, times: int, title: str = "A talk") -> None:
    """A link left running by a tool that was stopped ``times`` times (the earlier stops were recovered)."""
    saved, _ = open_line(tmp_path / "line.db")
    saved.add("https://saved", "")
    for number in range(times):
        if number:
            saved.recover()
        entry = saved.next()
        saved.set_info(entry.id, title, "youtube")
    saved.close()


CARRYING = ('Carrying on: "A talk" was running when Transcript Shelf stopped, so it starts again. If it stops again, it goes '
            "to Needs you.")


def test_a_link_a_stop_left_running_is_said_to_start_again_with_its_title(start, qapp, tmp_path):
    stop_the_saved_link(tmp_path, 1)
    assert run(qapp) == 0
    window = start.window
    assert window.replies == [Reply("plain", CARRYING)]
    assert window.notices == []  # recover no longer adds the "will run again" notice
    assert waiting(tmp_path) == ["https://saved"]


def test_a_start_with_nothing_left_running_says_nothing_of_carrying_on(start, qapp, tmp_path):
    add_saved_link(tmp_path)
    assert run(qapp) == 0
    assert start.window.replies == [] and start.window.notices == []


def test_a_link_stopped_twice_goes_to_needs_you_and_is_not_carried_on(start, qapp, tmp_path):
    stop_the_saved_link(tmp_path, 2)
    assert run(qapp) == 0
    window = start.window
    assert window.replies == []
    assert [n.text for n in window.notices] == ["1 link(s) were stopped twice and are now under Needs you."]
    assert waiting(tmp_path) == []


def old_run_folder(home: Path, name: str, days: float = 30) -> Path:
    """A run folder (with a file in it) last changed ``days`` ago."""
    folder = home / "runs" / name
    folder.mkdir(parents=True)
    (folder / "audio.mp3").write_bytes(b"sound")
    stamp = time.time() - days * 24 * 60 * 60
    os.utime(folder, (stamp, stamp))
    return folder


def test_old_run_folders_nobody_needs_are_swept_at_start(start, qapp, tmp_path):
    unreferenced = old_run_folder(tmp_path, "9-20261101-100000")
    waiting, failed = old_run_folder(tmp_path, "1-20261101-100000"), old_run_folder(tmp_path, "2-20261101-100000")
    recent = old_run_folder(tmp_path, "8-20261101-100000", days=2)
    unrelated = old_run_folder(tmp_path, "my-notes")  # not a name the tool makes: never swept, whatever its age
    saved, _ = open_line(tmp_path / "line.db")
    saved.add("https://made-up.invalid/1", "")
    saved.add("https://made-up.invalid/2", "")
    saved.set_run_dir(1, str(waiting))
    saved.set_run_dir(2, str(failed))
    saved.next(only=2)
    saved.fail(2, "transcribe", "made-up failure")
    saved.close()
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    assert not unreferenced.exists()
    assert (waiting / "audio.mp3").is_file() and (failed / "audio.mp3").is_file() and (recent / "audio.mp3").is_file()
    assert (unrelated / "audio.mp3").is_file()


def test_the_sweep_runs_after_recover_and_before_the_worker_can_take_a_link(start, qapp, monkeypatch, tmp_path):
    from transcript_shelf.linestore import LineStore

    order, calls = [], []
    real_recover = LineStore.recover

    def recover(self):
        order.append("recover")
        return real_recover(self)

    def sweep(runs, keep, now, *args, **kwargs):
        order.append("sweep")
        calls.append((runs, keep, now))
        return []

    monkeypatch.setattr(LineStore, "recover", recover)
    monkeypatch.setattr(app, "sweep", sweep)
    monkeypatch.setattr(app, "worker_loop", lambda ctx, finished: order.append("worker") or start.worker_started.set())
    before = time.time()
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    assert order == ["recover", "sweep", "worker"]
    ((runs, keep, now),) = calls
    assert runs == tmp_path / "runs" and keep == set() and before <= now <= time.time()


@pytest.mark.parametrize("fault", [OSError("no access"), RuntimeError("a bug")])
def test_a_sweep_that_fails_never_stops_the_app_from_starting(start, qapp, monkeypatch, tmp_path, fault):
    old = old_run_folder(tmp_path, "9-20261101-100000")

    def broken(*args, **kwargs):
        raise fault

    monkeypatch.setattr(app, "sweep", broken)
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    assert start.window.shown is True and (old / "audio.mp3").is_file()


def test_nothing_is_swept_when_the_line_cannot_say_what_to_keep(start, qapp, monkeypatch, tmp_path):
    from transcript_shelf.linestore import LineStore

    old = old_run_folder(tmp_path, "9-20261101-100000")

    def unreadable(self):
        raise RuntimeError("the line could not be read")

    monkeypatch.setattr(LineStore, "run_dirs_to_keep", unreadable)
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    assert (old / "audio.mp3").is_file()  # no list of what to keep, so nothing is judged old


def test_a_start_with_a_damaged_line_sweeps_nothing(start, qapp, tmp_path):
    """A line that could not be read is replaced by an empty one, which would say that no run folder is needed: the folders hold
    the audio of the links the old line had, so this start leaves every one of them."""
    old = old_run_folder(tmp_path, "9-20261101-100000")
    (tmp_path / "line.db").write_bytes(b"this is not a database " * 200)
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    assert any(path.name.startswith("line.db.damaged-") for path in tmp_path.iterdir())  # the damage was found and said
    assert any("could not be read" in notice.text for notice in start.window.notices)
    assert (old / "audio.mp3").is_file()


def test_carrying_on_is_not_said_while_a_problem_holds_the_link_back(start, qapp, monkeypatch, tmp_path):
    stop_the_saved_link(tmp_path, 1)
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport(["FFmpeg is not installed."], []))
    assert run(qapp) == 0
    assert start.window.replies == [Reply("plain", "Started with a problem; see the notice.")]  # it does not start now


# -- Task 22, half 1: folder mode at start, the shared inbox guard, the filing folder ---------------------------------------

@pytest.mark.parametrize("line, name", [("KEEP_AS=cloud", "KEEP_AS"), ("KEEP_AS=Folder", "KEEP_AS"),
                                        ("ENGINE_DEVICE=npu", "ENGINE_DEVICE"), ("ENGINE_DEVICE=GPU", "ENGINE_DEVICE")])
def test_invalid_values_reported_at_start_and_in_settings(start, qapp, tmp_path, line, name):
    (tmp_path / "settings.env").write_text(f"# first\n{line}\n", encoding="utf-8")
    add_saved_link(tmp_path)
    assert run(qapp) == 0
    window = start.window
    assert window.blocked is True and start.worker_started.wait(0.3) is False  # at start: held back, the window stays
    (notice,) = window.notices
    assert notice.key == "check:settings" and "line 2" in notice.text and name in notice.text
    assert line.partition("=")[2] not in notice.text  # the value is not repeated
    assert window.kwargs["settings_screen"]() is None  # in Settings: no screen, the window says to fix the file first
    assert waiting(tmp_path) == ["https://saved"]


def test_a_folder_mode_start_checks_the_folder_without_git(start, qapp, monkeypatch, tmp_path):
    from transcript_shelf import repo

    folder = tmp_path / "Transcripts"
    folder.mkdir()
    (folder / repo.MARKER).write_bytes(b"")  # a plain folder with the marker: no git repository anywhere
    (tmp_path / "settings.env").write_text(f"KEEP_AS=folder\nTRANSCRIPTS_PATH={folder}\n", encoding="utf-8")
    monkeypatch.setattr(app, "repo_problem", repo.repo_problem)  # the real check, not the fixture's stand-in
    started = []
    real = subprocess.Popen

    class Guard(real):
        def __init__(self, args, *more, **named):
            if args and Path(str(args[0])).stem.lower() == "git":
                started.append(list(args))
            super().__init__(args, *more, **named)

    monkeypatch.setattr(subprocess, "Popen", Guard)
    assert run(qapp) == 0
    assert start.window.blocked is False and start.worker_started.wait(2) is True
    assert started == [] and start.ctx.settings.keep_as == "folder"
    assert start.window.kwargs["keep_as"] == "folder"


def test_a_start_with_no_mode_line_is_a_library(start, qapp):
    assert run(qapp) == 0
    assert start.window.kwargs["keep_as"] == "library" and start.ctx.settings.keep_as == "library"


def test_check_again_tells_the_window_the_mode(start, qapp, tmp_path):
    (tmp_path / "settings.env").write_text("ENGINE_PATHS=typo\n", encoding="utf-8")  # held back: Check again reads the file
    assert run(qapp) == 0 and start.window.blocked is True
    (tmp_path / "settings.env").write_text("KEEP_AS=folder\n", encoding="utf-8")
    result = start.window.kwargs["recheck"]()
    assert result.keep_as == "folder" and result.blocked is False


def test_check_again_with_unreadable_settings_does_not_claim_a_mode(start, qapp, tmp_path):
    (tmp_path / "settings.env").write_text("KEEP_AS=cloud\n", encoding="utf-8")
    assert run(qapp) == 0
    assert start.window.kwargs["recheck"]().keep_as is None


def test_a_folder_mode_save_of_the_backup_address_asks_the_worker_for_nothing(tmp_path):
    from transcript_shelf.progress import ProgressBox
    from transcript_shelf.settings import LiveSettings, Settings

    box = ProgressBox()
    checks = app._Checks(tmp_path, None, box, [])
    checks.settings = Settings(transcripts=tmp_path, transcripts_remote="", engine=tmp_path, ytdlp=tmp_path,
                               word_list="A.", home=tmp_path, keep_as="folder")
    checks.live = LiveSettings("A.", "")
    checks.apply_saved({"TRANSCRIPTS_REMOTE": "https://github.com/o/new.git"})
    assert box.take_backup_request() is False  # there is no backup in a folder: nothing for the worker to look at


def test_every_settings_screen_shares_one_inbox_guard_and_knows_the_folder_the_worker_uses(start, qapp, tmp_path):
    (tmp_path / "settings.env").write_text("INBOX_REPO=someone/inbox\n", encoding="utf-8")
    assert run(qapp) == 0
    make = start.window.kwargs["settings_screen"]
    first, second = make(), make()
    try:
        assert first._inbox_guard is second._inbox_guard
        assert first._inbox_guard.inbox == "someone/inbox"
        assert first._active_folder == second._active_folder == start.ctx.settings.transcripts
        (tmp_path / "settings.env").write_text("INBOX_REPO=other/place\n", encoding="utf-8")  # saved since, or by hand
        third = make()
        assert third._inbox_guard is first._inbox_guard and first._inbox_guard.inbox == "other/place"
        third.deleteLater()
    finally:
        first.deleteLater()
        second.deleteLater()


def test_a_second_window_gets_its_own_guard(start, qapp):
    assert run(qapp) == 0
    first = start.window.kwargs["settings_screen"]
    assert run(qapp) == 0
    second = FakeWindow.instances[-1].kwargs["settings_screen"]
    a, b = first(), second()
    try:
        assert a._inbox_guard is not b._inbox_guard
    finally:
        a.deleteLater()
        b.deleteLater()


def test_the_line_is_opened_with_the_folder_the_upgrade_stamps(start, qapp, tmp_path):
    import sqlite3

    from test_linestore import make_v2

    folder = tmp_path / "Mine"
    folder.mkdir()
    (tmp_path / "settings.env").write_text(f"TRANSCRIPTS_PATH={folder}\n", encoding="utf-8")
    make_v2(tmp_path / "line.db")
    assert run(qapp) == 0
    raw = sqlite3.connect(tmp_path / "line.db")
    try:
        stamped = {row[0] for row in raw.execute("SELECT folder FROM filed")}
    finally:
        raw.close()
    assert stamped == {os.path.normcase(os.path.realpath(folder))}


# -- Task 22, half 2: the device, the gate, and the choice after a switch that was cut short --------------------------------

def test_the_worker_and_the_window_share_one_gate_and_one_switcher(start, qapp):
    from transcript_shelf.gate import WorkerGate
    from transcript_shelf.switcher import DeviceSwitcher

    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    ctx, window = start.ctx, start.window
    assert isinstance(ctx.gate, WorkerGate) and not ctx.gate.paused
    switcher = window.kwargs["device_switcher"]
    assert isinstance(switcher, DeviceSwitcher) and switcher._gate is ctx.gate  # the one the worker takes its links through
    assert window.kwargs["device_of"]() == "gpu"
    assert ctx.settings.engine_device == "gpu" and ctx.live.device() == "gpu"


def test_the_worker_tells_the_box_its_device(start, qapp):
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    box, ctx = start.window.box, start.ctx
    ctx.on_device("cpu")
    assert box.device() == "cpu"


def test_every_settings_screen_gets_the_windows_switcher(start, qapp, tmp_path):
    assert run(qapp) == 0
    switcher = start.window.kwargs["device_switcher"]
    screen = start.window.kwargs["settings_screen"]()
    try:
        assert screen._switcher is switcher and screen.deviceChoice.currentText() == "Graphics card"
    finally:
        screen.deleteLater()


def test_a_switch_tells_the_running_worker_and_the_window_the_new_device(tmp_path):
    from dataclasses import replace

    from transcript_shelf.progress import ProgressBox
    from transcript_shelf.settings import LiveSettings

    checks = app._Checks(tmp_path, None, ProgressBox(), [])
    checks.settings = app.load_settings(tmp_path, {"USERPROFILE": str(tmp_path)})
    assert checks.device() == "gpu"
    checks.apply_saved({"ENGINE_DEVICE": "cpu"})  # no worker yet: the settings it holds follow, the next start reads the file
    assert checks.device() == "cpu" and checks.live is None
    checks.live = LiveSettings("A.", "", "cpu")
    checks.apply_saved({"ENGINE_DEVICE": "gpu"})
    assert checks.live.device() == "gpu" and checks.device() == "gpu" and checks.settings.engine_device == "gpu"
    checks.apply_saved({"WORD_LIST": "B."})  # the other settings leave it alone
    assert checks.live.device() == "gpu"
    assert replace(checks.settings).engine_device == "gpu"


def test_the_started_worker_is_given_the_device_the_settings_name(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from transcript_shelf.gate import WorkerGate
    from transcript_shelf.progress import ProgressBox

    started = []
    fake_thread = lambda target, args, daemon: SimpleNamespace(start=lambda: started.append(args[0]))  # noqa: E731
    monkeypatch.setattr(app, "threading", SimpleNamespace(Thread=fake_thread, Event=threading.Event))
    (tmp_path / "settings.env").write_text("ENGINE_DEVICE=cpu\n", encoding="utf-8")
    settings = app.load_settings(tmp_path, {"USERPROFILE": str(tmp_path)})
    gate = WorkerGate()
    box = ProgressBox()
    checks = app._Checks(tmp_path, None, box, [], gate=gate)
    checks._start_worker(settings)
    (ctx,) = started
    assert ctx.live.device() == "cpu" and ctx.settings.engine_device == "cpu" and ctx.gate is gate
    assert ctx.on_device == box.set_device


# The state a crash between the swap and the write leaves: the processor's engine in place, the graphics card's kept as
# engine.old, and the setting (no line) still saying the graphics card.

def crash_state(tmp_path):
    from test_engine_setup import make_engine_for, make_old_engine, mark

    make_engine_for(tmp_path / "engine", "cpu", exe=b"NEW", marker=True)  # a swapped-in engine carries its staging marker
    make_old_engine(mark(tmp_path / "engine.old"), exe=b"OLD")


def engine_only_check(monkeypatch, check_result=0):
    """The start check, reduced to what is under test: the engine as its own check reads it for the settings' device. The
    engine's own self-check (run by "keep" before it discards the backup) is replaced by one answering ``check_result``."""
    from transcript_shelf import engine_setup
    from transcript_shelf.proc import Result

    monkeypatch.setattr(app, "_run_program", lambda *args, **kwargs: Result(check_result, "", ""))
    def check(settings, which):
        problem = engine_setup.engine_problem(settings.engine, settings.engine_device)
        return StartupReport([problem] if problem else [], [])

    monkeypatch.setattr(app, "check_tools", check)


def test_a_switch_cut_short_asks_before_the_worker_starts_and_keep_writes_the_setting(start, qapp, tmp_path, monkeypatch):
    crash_state(tmp_path)
    engine_only_check(monkeypatch)
    asked = []
    monkeypatch.setattr(app, "_ask_switch_choice",
                        lambda device, other: asked.append((device, other, start.worker_started.is_set())) or "keep")
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    assert asked == [("cpu", "gpu", False)]  # asked once, with no worker started yet: before it can take a link
    assert "ENGINE_DEVICE=cpu" in (tmp_path / "settings.env").read_text(encoding="utf-8")
    assert not (tmp_path / "engine.old").exists()
    assert start.ctx.settings.engine_device == "cpu" and start.ctx.live.device() == "cpu"
    assert start.window.blocked is False and start.window.notices == []
    assert not start.ctx.gate.paused  # the window's reservation was given back


def test_a_switch_cut_short_and_go_back_restores_the_old_engine_and_leaves_the_setting(start, qapp, tmp_path, monkeypatch):
    from test_engine_setup import engine_files

    crash_state(tmp_path)
    before = engine_files(tmp_path / "engine.old")
    engine_only_check(monkeypatch)
    monkeypatch.setattr(app, "_ask_switch_choice", lambda device, other: "back")
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    assert engine_files(tmp_path / "engine") == before and not (tmp_path / "engine.old").exists()
    assert not (tmp_path / "settings.env").exists()  # never written: the setting always said the graphics card
    assert start.ctx.settings.engine_device == "gpu" and start.window.blocked is False


def test_deciding_later_changes_nothing_blocks_with_the_mismatch_and_asks_again_at_check_again(start, qapp, tmp_path,
                                                                                               monkeypatch):
    from test_engine_setup import engine_files

    crash_state(tmp_path)
    before = (engine_files(tmp_path / "engine"), engine_files(tmp_path / "engine.old"))
    engine_only_check(monkeypatch)
    answers = [None, "keep"]
    asked = []
    monkeypatch.setattr(app, "_ask_switch_choice", lambda device, other: asked.append(device) or answers.pop(0))
    assert run(qapp) == 0
    window = start.window
    assert window.blocked is True and start.worker_started.is_set() is False
    [notice] = window.notices
    assert notice.key == "check:engine:device"
    assert "set up for the processor, but the settings use the graphics card" in notice.text
    assert (engine_files(tmp_path / "engine"), engine_files(tmp_path / "engine.old")) == before
    found = window.kwargs["recheck"]()  # Check again: asked again, and this time answered
    assert asked == ["cpu", "cpu"] and found.blocked is False and start.worker_started.wait(2) is True
    assert "ENGINE_DEVICE=cpu" in (tmp_path / "settings.env").read_text(encoding="utf-8")


def test_a_choice_that_cannot_be_carried_out_is_said_and_the_start_stays_blocked(start, qapp, tmp_path, monkeypatch):
    crash_state(tmp_path)
    (tmp_path / "engine.old" / "libs" / "cublas64_12.dll").unlink()  # the old engine is not whole: going back is refused
    engine_only_check(monkeypatch)
    monkeypatch.setattr(app, "_ask_switch_choice", lambda device, other: "back")
    assert run(qapp) == 0
    window = start.window
    assert window.blocked is True and start.worker_started.is_set() is False
    assert [n.text for n in window.notices][0] == (
        "The old speech engine is incomplete, so it cannot be put back. Keep the new one.")  # why it was not done, first
    assert any("set up for the processor" in n.text for n in window.notices)  # and the mismatch that still holds links back


def test_nothing_is_asked_when_no_switch_was_cut_short(start, qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "_ask_switch_choice", lambda device, other: pytest.fail("no switch was cut short"))
    assert run(qapp) == 0 and start.worker_started.wait(2) is True


def test_the_question_has_the_agreed_words_and_three_buttons(start, qapp):
    assert app._ask_switch_choice("cpu", "gpu") is None  # the recording box is never answered
    [box] = start.boxes
    assert box["text"] == ("The speech engine was being switched to the processor when Transcript Shelf closed. "
                           "Keep the processor, or go back to the graphics card?")
    assert box["icon"] == QMessageBox.Icon.Question
    start.boxes.clear()
    app._ask_switch_choice("gpu", "cpu")
    assert start.boxes[0]["text"] == ("The speech engine was being switched to the graphics card when Transcript Shelf closed. "
                                      "Keep the graphics card, or go back to the processor?")


@pytest.mark.parametrize("pressed, answer", [("Keep the processor", "keep"), ("Go back to the graphics card", "back"),
                                             ("Decide later", None)])
def test_each_button_of_the_question_gives_its_answer(start, qapp, monkeypatch, pressed, answer):
    class Clicking(QMessageBox):
        def exec(self):
            next(b for b in self.buttons() if b.text() == pressed).click()
            return 0

    monkeypatch.setattr(app, "QMessageBox", Clicking)
    assert app._ask_switch_choice("cpu", "gpu") == answer


# -- fix round: keep checks first; a missing engine is put back; a nameless engine path ------------------------------------

def test_keep_at_start_runs_the_engines_own_check_and_a_failing_one_changes_nothing(start, qapp, tmp_path, monkeypatch):
    """Finding 3: the crash may have come before the in-place check ever ran. "Keep" must not throw the working backup away
    for an engine that does not pass it."""
    from test_engine_setup import engine_files

    def files(folder):  # (the check's own log is the one thing it writes)
        return {name: data for name, data in engine_files(folder).items() if name != "self-check.log"}

    crash_state(tmp_path)
    before = (files(tmp_path / "engine"), files(tmp_path / "engine.old"))
    assert len(before[0]) == 5 and len(before[1]) == 7
    engine_only_check(monkeypatch, check_result=30)
    monkeypatch.setattr(app, "_ask_switch_choice", lambda device, other: "keep")
    assert run(qapp) == 0
    window = start.window
    assert window.blocked is True and start.worker_started.is_set() is False
    assert window.notices[0].text == "The processor could not be used, so the new engine was not installed."
    assert (files(tmp_path / "engine"), files(tmp_path / "engine.old")) == before
    assert not (tmp_path / "settings.env").exists()


def test_an_engine_that_is_missing_with_its_backup_whole_is_put_back_before_the_worker_starts(start, qapp, tmp_path,
                                                                                               monkeypatch):
    from test_engine_setup import make_old_engine, mark

    make_old_engine(mark(tmp_path / "engine.old"), exe=b"OLD")
    engine_only_check(monkeypatch)
    monkeypatch.setattr(app, "_ask_switch_choice", lambda device, other: pytest.fail("nothing to choose between"))
    assert run(qapp) == 0 and start.worker_started.wait(2) is True
    assert (tmp_path / "engine" / "python" / "python.exe").read_bytes() == b"OLD" and not (tmp_path / "engine.old").exists()
    assert start.window.blocked is False and not start.ctx.gate.paused


def test_an_engine_path_with_no_name_is_a_settings_problem_and_the_window_still_opens(start, qapp, tmp_path):
    (tmp_path / "settings.env").write_text("ENGINE_PATH=C:\\\n", encoding="utf-8")
    assert run(qapp) == 0
    window = start.window
    assert window.blocked is True and start.worker_started.is_set() is False
    [notice] = window.notices
    assert notice.key == "check:settings" and "ENGINE_PATH that is not a folder with a name of its own" in notice.text


# -- first setup: where the window opens, what the screens are given, what a conversion reaches (Task 16, the screens) ----------


def test_the_window_opens_on_the_setup_screen_when_the_logic_says_it_is_needed(start, qapp):
    start.needs_setup = True
    assert run(qapp) == 0
    window = start.window
    assert window.kwargs["show_setup"] is True and callable(window.kwargs["setup_screen"])
    (asked,) = start.needs_asked
    assert asked == (window.line, False)  # the line, and whether the start checks hold links back (they passed)


def test_a_start_that_is_held_back_asks_with_that_and_a_working_install_opens_on_the_board(start, qapp, monkeypatch):
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport(["FFmpeg is not installed."], []))
    assert run(qapp) == 0
    (asked,) = start.needs_asked
    assert asked[1] is True and start.window.kwargs["show_setup"] is False  # the logic half said no: the board opens


def test_settings_that_cannot_be_read_never_ask_for_setup(start, qapp, tmp_path):
    (tmp_path / "settings.env").write_text("NOT_A_NAME=1\n", encoding="utf-8")
    start.needs_setup = True
    assert run(qapp) == 0
    assert start.needs_asked == [] and start.window.kwargs["show_setup"] is False


def test_the_setup_screen_is_made_with_the_gate_the_fresh_settings_and_the_running_worker_hook(start, qapp, tmp_path,
                                                                                               monkeypatch):
    made: list[dict] = []

    class Recording:
        def __init__(self, home, line, settings_of, gate, **kwargs):
            made.append(dict(home=home, line=line, settings_of=settings_of, gate=gate, **kwargs))

    monkeypatch.setattr(app, "SetupScreen", Recording)
    assert run(qapp) == 0
    window = start.window
    hooks = dict(recheck=lambda: None, add_link=lambda text: ("", None), open_phone=lambda: None, open_note=lambda rel: None)
    window.kwargs["setup_screen"](**hooks)
    window.line.meta_set("setup_done", "1")  # setup was finished earlier: reopened from Settings it shows the mode as text
    window.kwargs["setup_screen"](**hooks)
    first, second = made
    assert (first["read_only_mode"], second["read_only_mode"]) == (False, True)
    assert (first["first_open"], second["first_open"]) == (True, False)  # only the first screen of a run, while not done
    assert {"active_folder", "confirm_push", "github"}.isdisjoint(first)  # (the backup left setup)
    assert first["home"] == tmp_path and first["line"] is window.line and first["steps"] is start.steps
    assert first["recheck"] is hooks["recheck"] and first["add_link"] is hooks["add_link"]
    screen = window.kwargs["settings_screen"]()
    assert first["gate"] is screen._gate and first["gate"] is not None  # one gate: the worker's, the window's, both screens'
    screen.deleteLater()
    (tmp_path / "settings.env").write_text("KEEP_AS=folder\n", encoding="utf-8")
    assert first["settings_of"]().keep_as == "folder"  # read from the file each time, not the start's copy
    (tmp_path / "settings.env").write_text("NOT_A_NAME=1\n", encoding="utf-8")
    assert first["settings_of"]() is None
    assert first["on_saved"] == window.kwargs["on_saved"]  # both are the running app's ``_Checks.apply_saved``


def test_only_the_first_screen_made_in_a_run_while_setup_is_not_done_plays_the_first_open(start, qapp, monkeypatch):
    made: list[dict] = []

    class Recording:
        def __init__(self, home, line, settings_of, gate, **kwargs):
            made.append(kwargs)

    monkeypatch.setattr(app, "SetupScreen", Recording)
    assert run(qapp) == 0
    window = start.window
    hooks = dict(recheck=lambda: None, add_link=lambda text: ("", None), open_phone=lambda: None, open_note=lambda rel: None)
    for _ in range(3):  # the factory is shared with the read-only reopen: each call is another screen
        window.kwargs["setup_screen"](**hooks)
    assert [each["first_open"] for each in made] == [True, False, False]


def test_a_screen_made_after_setup_is_done_never_plays_the_first_open(start, qapp, monkeypatch):
    made: list[dict] = []

    class Recording:
        def __init__(self, home, line, settings_of, gate, **kwargs):
            made.append(kwargs)

    monkeypatch.setattr(app, "SetupScreen", Recording)
    assert run(qapp) == 0
    window = start.window
    window.line.meta_set("setup_done", "1")  # setup was finished earlier: this is the reopen from Settings
    hooks = dict(recheck=lambda: None, add_link=lambda text: ("", None), open_phone=lambda: None, open_note=lambda rel: None)
    window.kwargs["setup_screen"](**hooks)
    window.kwargs["setup_screen"](**hooks)
    assert [(each["read_only_mode"], each["first_open"]) for each in made] == [(True, False), (True, False)]


def test_settings_screens_are_given_the_gate_and_the_logic_half(start, qapp, tmp_path):
    assert run(qapp) == 0
    screen = start.window.kwargs["settings_screen"]()
    assert screen._gate is not None and screen._steps is start.steps
    screen.deleteLater()


def test_a_conversion_to_a_library_reaches_the_worker_and_the_next_check(tmp_path, monkeypatch):
    from transcript_shelf.progress import ProgressBox

    from transcript_shelf.settings import LiveSettings

    calls: list = []

    class Live(LiveSettings):
        def set(self, *args, **kwargs):
            calls.append((args, kwargs))
            super().set(*args, **kwargs)

    (tmp_path / "settings.env").write_text("KEEP_AS=folder\nTRANSCRIPTS_REMOTE=https://github.com/o/old.git\n", encoding="utf-8")
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport([], []))
    checks = app._Checks(tmp_path, None, ProgressBox(), [])
    checks.settings = app.load_settings(tmp_path, {"USERPROFILE": str(tmp_path)})
    checks.apply_saved({"KEEP_AS": "library"})  # no worker yet: the settings in hand are the ones the next start reads
    assert checks.settings.keep_as == "library" and calls == []
    checks.settings = app.load_settings(tmp_path, {"USERPROFILE": str(tmp_path)})
    checks.live, checks.running = Live("A.", "https://github.com/o/old.git", keep_as="folder"), True
    # what a conversion publishes, from its own thread: the mode and the cleared address reach the worker in one call
    worker = threading.Thread(target=checks.apply_saved, args=({"KEEP_AS": "library", "TRANSCRIPTS_REMOTE": ""},))
    worker.start()
    worker.join(5)
    assert len(calls) == 1 and checks.live.keep_as() == "library" and checks.live.get()[1] == ""
    assert checks.settings.keep_as == "library" and checks.settings.transcripts_remote == ""
    assert checks.recheck().keep_as == "library"  # and Check again shows a library's controls, with the worker running
    checks.apply_saved({"WORD_LIST": "B."})
    assert checks.live.keep_as() == "library"  # only a mode that was saved is passed on


def test_the_started_worker_is_told_the_mode_it_was_started_in(tmp_path, monkeypatch):
    from transcript_shelf.progress import ProgressBox

    seen: list[str] = []

    class Live:
        def __init__(self, word_list, remote, device="gpu", keep_as="library"):
            seen.append(keep_as)

    started: list = []
    monkeypatch.setattr(app, "LiveSettings", Live)
    monkeypatch.setattr(app, "threading", types.SimpleNamespace(
        Thread=lambda target, args, daemon: types.SimpleNamespace(start=lambda: started.append(args[0]))))
    (tmp_path / "settings.env").write_text("KEEP_AS=folder\n", encoding="utf-8")
    checks = app._Checks(tmp_path, None, ProgressBox(), [])
    checks._start_worker(app.load_settings(tmp_path, {"USERPROFILE": str(tmp_path)}))
    assert seen == ["folder"] and len(started) == 1  # a folder's worker makes no git call from its first link
