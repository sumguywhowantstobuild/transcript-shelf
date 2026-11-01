from study_transcriber.app import ProgressBox, handle_lines, home_folder, process_one, window_loop
from study_transcriber.line import MemoryLine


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


def test_home_folder_uses_the_override_and_creates_it(tmp_path, monkeypatch):
    target = tmp_path / "custom" / "home"
    monkeypatch.setenv("STUDY_TRANSCRIBER_HOME", str(target))
    assert home_folder() == target and target.is_dir()


def test_home_folder_defaults_to_local_app_data(tmp_path, monkeypatch):
    monkeypatch.delenv("STUDY_TRANSCRIBER_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert home_folder() == tmp_path / "study-transcriber" and (tmp_path / "study-transcriber").is_dir()


def test_window_loop_lets_ctrl_c_through():
    ln = MemoryLine(); clock = FakeClock(); term = FakeTerminal("")
    def sleep(s): raise KeyboardInterrupt
    try:
        window_loop(term, ln, ProgressBox(), clock=clock, sleep=sleep)
    except KeyboardInterrupt:
        return
    raise AssertionError("KeyboardInterrupt was swallowed")
