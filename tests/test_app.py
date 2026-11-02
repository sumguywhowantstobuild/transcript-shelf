import threading

import pytest

from study_transcriber import app
from study_transcriber.app import ProgressBox, handle_lines, main, process_one, window_loop, worker_loop
from study_transcriber.line import MemoryLine
from study_transcriber.linestore import open_line
from study_transcriber.startup import StartupReport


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


def test_fake_worker_runs_download_then_transcribe_then_done():
    ln = MemoryLine(); box = ProgressBox(); clock = FakeClock(); seen = []
    ln.add("https://a", "")
    def sleep(s):
        seen.append((ln.snapshot().current.step, s, box.get().step)); clock.sleep(s)
    assert process_one(ln, box, sleep=sleep, clock=clock) is True
    assert seen == [("download", 2, "download"), ("transcribe", 3, "transcribe")]
    snap = ln.snapshot()
    assert snap.done == 1 and snap.current is None and snap.failed == [] and box.get() is None


def test_fake_worker_fails_a_link_containing_fail_at_download():
    ln = MemoryLine(); box = ProgressBox(); clock = FakeClock()
    ln.add("https://example.com/fail-me", "")
    assert process_one(ln, box, sleep=clock.sleep, clock=clock) is True
    snap = ln.snapshot()
    assert snap.done == 0 and [(i.step, i.state) for i in snap.failed] == [("download", "failed")]
    assert snap.failed[0].message and box.get() is None


def test_fake_worker_with_an_empty_line_does_nothing():
    clock = FakeClock()
    assert process_one(MemoryLine(), ProgressBox(), sleep=clock.sleep, clock=clock) is False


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
    assert "Fix the missing program first" in msgs[0] and "https://a" in msgs[0]
    assert [i.url for i in ln.snapshot().waiting] == ["https://old"]  # the retry worked, the new link was not added


def test_blocked_start_still_says_not_a_link_for_junk():
    msgs, _ = handle_lines(["not a link"], MemoryLine(), blocked=True)
    assert "not a link" in msgs[0]


def test_window_loop_refuses_pasted_links_when_blocked():
    ln = MemoryLine(); clock = FakeClock()
    term = FakeTerminal("https://a\rquit\r")
    window_loop(term, ln, ProgressBox(), clock=clock, sleep=clock.sleep, blocked=True)
    assert ln.snapshot().waiting == [] and "Fix the missing program first" in term.drawn[-1]


def test_worker_updates_ytdlp_once_before_the_first_link(monkeypatch):
    seen = []
    monkeypatch.setattr(app, "update_ytdlp", lambda tools: seen.append(("update", tools)))
    def one_link(line, box):
        seen.append(("link",))
        if len(seen) > 3:
            raise Stop
        return False
    monkeypatch.setattr(app, "process_one", one_link)
    monkeypatch.setattr(app.time, "sleep", lambda s: None)
    with pytest.raises(Stop):
        worker_loop(MemoryLine(), ProgressBox(), "the tools")
    assert seen[0] == ("update", "the tools") and [s[0] for s in seen].count("update") == 1
    assert len(seen) == 4


class StartRecorder:
    """Stands in for the console, the window and the worker, so main's start-up can be read."""

    def __init__(self, monkeypatch):
        self.window = None
        self.worker_started = threading.Event()  # the worker runs in a thread
        monkeypatch.setattr(app, "Terminal", lambda: self)
        monkeypatch.setattr(app, "window_loop", self.record_window)
        monkeypatch.setattr(app, "worker_loop", self.record_worker)
    def enable_vt(self): pass
    def restore(self): pass
    def record_window(self, term, line, box, **kwargs): self.window = kwargs
    def record_worker(self, line, box, tools): self.worker_started.set()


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
                        lambda settings, which: StartupReport(["Buzz was not found at X."], ["Deno is not installed"]))
    assert main([]) == 0
    assert start.window["blocked"] is True and start.worker_started.wait(0.3) is False
    shown = start.window["start_messages"]
    assert shown[-1] == "Buzz was not found at X." and "Deno is not installed" in shown
    again, _ = open_line(tmp_path / "line.db")
    assert [i.url for i in again.snapshot().waiting] == ["https://saved"]  # still saved
    again.close()


def test_main_with_only_a_warning_shows_it_once_and_starts_the_worker(start, monkeypatch):
    monkeypatch.setattr(app, "check_tools",
                        lambda settings, which: StartupReport([], ["YouTube links may fail: Deno is not installed"]))
    assert main([]) == 0
    assert start.window["blocked"] is False and start.worker_started.wait(2) is True
    assert start.window["start_messages"].count("YouTube links may fail: Deno is not installed") == 1
