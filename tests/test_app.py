import re
import threading

import pytest

from study_transcriber import app
from study_transcriber.app import ProgressBox, finished_reporter, handle_lines, main, step_reporter, window_loop
from study_transcriber.console import Progress
from study_transcriber.line import MemoryLine
from study_transcriber.linestore import open_line
from study_transcriber.startup import StartupReport
from study_transcriber.worker import Outcome


def test_entry_lines_join_the_line_once_and_say_so():
    ln = MemoryLine()
    msgs, quit_ = handle_lines(["https://a Python", "https://a", "https://b"], ln)
    assert quit_ is False and len(msgs) == 3
    assert "already in the line" in msgs[1]
    assert [i.url for i in ln.snapshot().waiting] == ["https://a", "https://b"]
    assert ln.snapshot().waiting[0].topic == "python"


def test_blank_lines_say_nothing():
    assert handle_lines(["", "   "], MemoryLine()) == ([], False)


def test_refusal_is_a_message_and_adds_nothing():
    ln = MemoryLine()
    msgs, quit_ = handle_lines(["not a link at all"], ln)
    assert quit_ is False and len(msgs) == 1 and "not a link" in msgs[0]
    assert ln.snapshot().waiting == []


def test_retry_puts_failed_links_back():
    ln = MemoryLine(); ln.add("https://a", ""); ln.fail(ln.next().id, "download", "x")
    msgs, quit_ = handle_lines(["retry"], ln)
    assert quit_ is False and "1" in msgs[0]
    assert [i.url for i in ln.snapshot().waiting] == ["https://a"] and ln.snapshot().failed == []


def test_clear_removes_failed_links():
    ln = MemoryLine(); ln.add("https://a", ""); ln.fail(ln.next().id, "download", "x")
    msgs, quit_ = handle_lines(["clear"], ln)
    assert quit_ is False and "1" in msgs[0] and ln.snapshot().failed == []


def test_quit_signals_and_stops_reading_later_lines():
    ln = MemoryLine()
    msgs, quit_ = handle_lines(["https://a", "quit", "https://b"], ln)
    assert quit_ is True
    assert [i.url for i in ln.snapshot().waiting] == ["https://a"]


class FakeClock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t
    def sleep(self, s): self.t += s


def test_the_worker_step_shows_in_the_window_with_the_videos_length():
    box = ProgressBox(); clock = FakeClock(); clock.t = 100.0
    step_reporter(box, clock)("transcribe", 84)
    assert box.get() == Progress("transcribe", 100.0, 84)
    step_reporter(box, clock)("check", None)
    assert box.get() == Progress("check", 100.0, None)


def test_a_finished_link_clears_the_step_and_says_how_it_ended():
    box = ProgressBox(); box.set(Progress("write", 0.0, None))
    finished_reporter(box)(Outcome("filed", None, "Filed youtube/x.md"))
    assert box.get() is None and box.take_messages() == ["Filed youtube/x.md"]
    box.set(Progress("download", 0.0, None))
    finished_reporter(box)(None)  # a failure is shown under Failed, not as a message
    assert box.get() is None and box.take_messages() == []


def test_window_shows_the_worker_messages_once_and_the_step_it_is_on():
    ln = MemoryLine(); clock = FakeClock(); box = ProgressBox()
    ln.add("https://a", ""); ln.next()
    box.set(Progress("transcribe", 0.0, 840)); box.say("Filed youtube/x.md")
    term = FakeTerminal("quit\r")
    window_loop(term, ln, box, clock=clock, sleep=clock.sleep)
    assert "  transcribe, 0:00, getting ready" in term.drawn[0] and "Filed youtube/x.md" in term.drawn[0]
    assert box.take_messages() == []


def test_window_shows_at_of_and_getting_ready():
    ln = MemoryLine(); clock = FakeClock(); box = ProgressBox()
    ln.add("https://a", ""); ln.next()
    box.set(Progress("transcribe", 0.0, 886))
    term = FakeTerminal("")
    stages = []

    def sleep(s):
        clock.sleep(s)
        if clock.t > 42 and not stages:  # the first line from the helper arrives
            stages.append("first")
            box.set_progress(563.4, 886.9)
        if clock.t > 44:
            raise Stop

    try:
        window_loop(term, ln, box, clock=clock, sleep=sleep)
    except Stop:
        pass
    assert "  transcribe, 0:00, getting ready" in term.drawn[0]
    assert re.search(r"  transcribe, 0:4[2-4], at 9:23 of 14:46", term.drawn[-1]) and "getting ready" not in term.drawn[-1]


def test_the_box_keeps_the_position_only_while_a_transcription_is_the_step():
    box = ProgressBox()
    box.set_progress(5.0, 10.0)  # nothing in progress: nothing to attach it to
    assert box.get() is None
    box.set(Progress("download", 1.0, None))
    box.set_progress(5.0, 10.0)  # a download is not a transcription
    assert box.get() == Progress("download", 1.0, None)
    box.set(Progress("transcribe", 2.0, 84))
    box.set_progress(5.0, 10.0)
    assert box.get() == Progress("transcribe", 2.0, 84, None, 5.0, 10.0)
    box.set_progress(9.5, 10.0)
    assert box.get() == Progress("transcribe", 2.0, 84, None, 9.5, 10.0)
    box.set(Progress("check", 3.0, None))
    box.set_progress(10.0, 10.0)  # a late line from a finished transcription is not shown against the next step
    assert box.get() == Progress("check", 3.0, None)
    step_reporter(box, FakeClock())("transcribe", 84)
    assert box.get().at is None and box.get().of is None  # a new transcription starts as "getting ready"


def test_main_hands_the_worker_the_box_for_the_position(start, monkeypatch):
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport([], []))
    assert main([]) == 0 and start.worker_started.wait(2) is True
    start.box.set(Progress("transcribe", 0.0, None))
    start.context.on_progress(12.5, 60.0)
    assert start.box.get().at == 12.5 and start.box.get().of == 60.0


class FakeTerminal:
    """Hands out scripted characters, one per poll, then None; records every draw."""

    def __init__(self, script, width=80):
        self.script = list(script); self.drawn = []; self._width = width
    def read_char(self): return self.script.pop(0) if self.script else None
    def draw(self, text): self.drawn.append(text)
    def width(self): return self._width


def test_window_loop_reads_a_paste_and_quits_cleanly():
    ln = MemoryLine(); clock = FakeClock()
    term = FakeTerminal("https://a one\rhttps://b\rquit\r")
    window_loop(term, ln, ProgressBox(), clock=clock, sleep=clock.sleep)
    assert [i.url for i in ln.snapshot().waiting] == ["https://a", "https://b"]
    assert term.drawn and "Waiting: 2" in term.drawn[-1]


class Stop(Exception):
    pass


def test_window_loop_shows_unfinished_typing_and_redraws_each_second():
    ln = MemoryLine(); clock = FakeClock(); term = FakeTerminal("h")
    def sleep(s):
        clock.sleep(s)
        if clock.t > 3.5: raise Stop
    try:
        window_loop(term, ln, ProgressBox(), clock=clock, sleep=sleep)
    except Stop:
        pass
    assert len(term.drawn) >= 3
    assert all(d.rstrip().endswith("> h") for d in term.drawn)


def test_window_loop_draws_only_on_change_or_each_second():
    ln = MemoryLine(); clock = FakeClock(); term = FakeTerminal("")
    def sleep(s):
        clock.sleep(s)
        if clock.t > 2.5: raise Stop
    try:
        window_loop(term, ln, ProgressBox(), clock=clock, sleep=sleep)
    except Stop:
        pass
    assert 2 <= len(term.drawn) <= 4


def test_window_loop_shows_the_start_up_messages():
    ln = MemoryLine(); clock = FakeClock(); term = FakeTerminal("quit\r")
    window_loop(term, ln, ProgressBox(), clock=clock, sleep=clock.sleep,
                start_messages=["The saved line was damaged.", "1 link picked up again."])
    assert "The saved line was damaged." in term.drawn[0] and "1 link picked up again." in term.drawn[0]


def test_window_loop_lets_ctrl_c_through():
    ln = MemoryLine(); clock = FakeClock(); term = FakeTerminal("")
    def sleep(s): raise KeyboardInterrupt
    try:
        window_loop(term, ln, ProgressBox(), clock=clock, sleep=sleep)
    except KeyboardInterrupt:
        return
    raise AssertionError("KeyboardInterrupt was swallowed")


def test_blocked_start_refuses_links_but_keeps_the_commands():
    ln = MemoryLine(); ln.add("https://old", ""); ln.fail(ln.next().id, "download", "x")
    msgs, quit_ = handle_lines(["https://a Python", "retry", "quit"], ln, blocked=True)
    assert quit_ is True
    assert "Fix the start-up problem first" in msgs[0] and "https://a" in msgs[0]
    assert [i.url for i in ln.snapshot().waiting] == ["https://old"]  # the retry worked, the new link was not added


def test_blocked_start_still_says_not_a_link_for_junk():
    msgs, _ = handle_lines(["not a link"], MemoryLine(), blocked=True)
    assert "not a link" in msgs[0]


def test_window_loop_refuses_pasted_links_when_blocked():
    ln = MemoryLine(); clock = FakeClock()
    term = FakeTerminal("https://a\rquit\r")
    window_loop(term, ln, ProgressBox(), clock=clock, sleep=clock.sleep, blocked=True)
    assert ln.snapshot().waiting == [] and "Fix the start-up problem first" in term.drawn[-1]


class StartRecorder:
    """Stands in for the console, the window and the worker, so main's start-up can be read."""

    def __init__(self, monkeypatch):
        self.window = None
        self.context = None
        self.worker_started = threading.Event()  # the worker runs in a thread
        monkeypatch.setattr(app, "Terminal", lambda: self)
        monkeypatch.setattr(app, "window_loop", self.record_window)
        monkeypatch.setattr(app, "worker_loop", self.record_worker)
        monkeypatch.setattr(app, "repo_problem", lambda settings: None)  # the real laptop's repo is not looked at
    def enable_vt(self): pass
    def restore(self): pass
    def record_window(self, term, line, box, **kwargs): self.window = kwargs; self.box = box
    def record_worker(self, ctx, finished): self.context = ctx; self.worker_started.set()


@pytest.fixture
def start(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDY_TRANSCRIBER_HOME", str(tmp_path))
    return StartRecorder(monkeypatch)


def test_main_contains_the_process_before_anything_else(start, monkeypatch):
    order = []
    monkeypatch.setattr(app, "contain_self", lambda: order.append("contain"))
    monkeypatch.setattr(app, "acquire", lambda home: order.append("acquire"))  # returns None: main stops there
    assert main([]) == 1
    assert order == ["contain", "acquire"]


def test_main_does_not_start_when_the_process_cannot_be_contained(start, monkeypatch, capsys):
    def fail(): raise OSError("no job object")
    seen = []
    monkeypatch.setattr(app, "contain_self", fail)
    monkeypatch.setattr(app, "acquire", lambda home: seen.append(home))
    assert main([]) == 1 and seen == [] and start.window is None
    assert "no job object" in capsys.readouterr().out


def test_main_with_a_missing_program_blocks_links_and_leaves_the_worker_off(start, monkeypatch, tmp_path):
    saved, _ = open_line(tmp_path / "line.db")
    saved.add("https://saved", "")
    saved.close()
    monkeypatch.setattr(app, "check_tools",
                        lambda settings, which: StartupReport(["The speech engine is not set up. Run the engine setup."],
                                                              ["Deno is not installed"]))
    assert main([]) == 0
    assert start.window["blocked"] is True and start.worker_started.wait(0.3) is False
    shown = start.window["start_messages"]
    assert shown[-1] == "The speech engine is not set up. Run the engine setup." and "Deno is not installed" in shown
    again, _ = open_line(tmp_path / "line.db")
    assert [i.url for i in again.snapshot().waiting] == ["https://saved"]  # still saved
    again.close()


def test_main_with_only_a_warning_shows_it_once_and_starts_the_worker(start, monkeypatch):
    monkeypatch.setattr(app, "check_tools",
                        lambda settings, which: StartupReport([], ["YouTube links may fail: Deno is not installed"]))
    assert main([]) == 0
    assert start.window["blocked"] is False and start.worker_started.wait(2) is True
    assert start.window["start_messages"].count("YouTube links may fail: Deno is not installed") == 1


def test_main_hands_the_real_worker_its_settings_tools_and_line(start, monkeypatch):
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport([], []))
    assert main([]) == 0 and start.worker_started.wait(2) is True
    ctx = start.context
    assert ctx.settings.home.name and ctx.tools.ytdlp and ctx.line is not None and callable(ctx.on_step)


def test_main_with_a_repo_problem_blocks_links_like_a_missing_program(start, monkeypatch, tmp_path):
    saved, _ = open_line(tmp_path / "line.db")
    saved.add("https://saved", "")
    saved.close()
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport([], ["Deno is not installed"]))
    monkeypatch.setattr(app, "repo_problem", lambda settings: "The transcripts folder was not found at X.")
    assert main([]) == 0
    assert start.window["blocked"] is True and start.worker_started.wait(0.3) is False
    shown = start.window["start_messages"]
    assert shown[-1] == "The transcripts folder was not found at X." and "Deno is not installed" in shown
    again, _ = open_line(tmp_path / "line.db")
    assert [i.url for i in again.snapshot().waiting] == ["https://saved"]  # still saved for a start that works
    again.close()


def test_main_asks_about_the_repo_with_the_loaded_settings(start, monkeypatch):
    seen = []
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport([], []))
    monkeypatch.setattr(app, "repo_problem", lambda settings: seen.append(settings.transcripts))
    assert main([]) == 0
    assert len(seen) == 1 and seen[0].name == "transcripts"


# -- the backup line -----------------------------------------------------------------------------


def test_the_box_holds_the_backup_count_and_words_it_for_the_window():
    box = ProgressBox()
    assert box.backup_notice() == ""
    box.set_backup(3)
    assert box.backup_notice() == "backup pending: 3 commits"
    box.set_backup(1)
    assert box.backup_notice() == "backup pending: 1 commit"
    box.set_backup(0)
    assert box.backup_notice() == ""


def test_window_shows_the_backup_line_while_commits_are_waiting_and_not_after():
    ln = MemoryLine(); clock = FakeClock(); box = ProgressBox()
    box.set_backup(2)
    term = FakeTerminal("")
    def sleep(s):
        clock.sleep(s)
        if clock.t > 1.5: box.set_backup(0)
        if clock.t > 3.5: raise Stop
    try:
        window_loop(term, ln, box, clock=clock, sleep=sleep)
    except Stop:
        pass
    assert "backup pending: 2 commits" in term.drawn[0] and "backup pending" not in term.drawn[-1]


def test_main_hands_the_worker_ways_to_tell_the_window_about_the_backup(start, monkeypatch):
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport([], []))
    assert main([]) == 0 and start.worker_started.wait(2) is True
    ctx = start.context
    ctx.say("commit: refused")
    ctx.backup(4)
    assert start.box.take_messages() == ["commit: refused"] and start.box.backup_notice() == "backup pending: 4 commits"


# -- the byte count of a download ----------------------------------------------------------------


def test_the_box_keeps_the_byte_count_only_while_a_download_is_the_step():
    box = ProgressBox()
    box.set_bytes(5)  # nothing in progress: nothing to attach it to
    assert box.get() is None
    box.set(Progress("download", 7.0, 84))
    box.set_bytes(1200)
    assert box.get() == Progress("download", 7.0, 84, 1200)
    box.set_bytes(3400000)
    assert box.get() == Progress("download", 7.0, 84, 3400000)
    box.set(Progress("transcribe", 9.0, 84))
    box.set_bytes(5)  # a late count from a finished download is not shown against the next step
    assert box.get() == Progress("transcribe", 9.0, 84)
    step_reporter(box, FakeClock())("download", None)
    assert box.get().downloaded_bytes is None  # a new download starts without the last one's count


def test_main_hands_the_worker_the_box_for_the_byte_count(start, monkeypatch):
    monkeypatch.setattr(app, "check_tools", lambda settings, which: StartupReport([], []))
    assert main([]) == 0 and start.worker_started.wait(2) is True
    start.box.set(Progress("download", 0.0, None))
    start.context.on_bytes(2500000)
    assert start.box.get().downloaded_bytes == 2500000
