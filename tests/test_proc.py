"""The program runner and the job object that keeps every started program inside the tool's life."""

import ctypes
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pid_guard
import pytest

from transcript_shelf import proc
from transcript_shelf.proc import run

SPAWN_CHILD = Path(__file__).parent / "helpers" / "spawn_child.py"
FAKE_STALL = Path(__file__).parent / "fakes" / "fake_stall.py"
BASE_PYTHON = Path(sys.base_prefix) / "python.exe"  # no launcher between the test and the program
ECHO_ARGS = "import json, sys; print(json.dumps(sys.argv[1:]))"
# Starts a grandchild that holds the same output pipes and writes its pid to the file named by the
# first argument; a test then adds time.sleep(30) to keep the child alive, or nothing to let it exit.
HOLDS_PIPES = ("import subprocess, sys, time; "
               "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
               "open(sys.argv[1], 'w').write(str(g.pid)); ")

_SYNCHRONIZE = 0x00100000
_PROCESS_TERMINATE = 0x0001
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenProcess.restype = ctypes.c_void_p
_kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
_kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
_kernel32.CloseHandle.argtypes = [ctypes.c_void_p]


def open_process(pid: int):
    """Only for a process known to be running now (its number just came from it, and it is waiting): the handle then
    holds that very process. A number read later from a file goes through ``pid_guard`` instead, since Windows may have
    given it to another process by then."""
    return _kernel32.OpenProcess(_SYNCHRONIZE | _PROCESS_TERMINATE, 0, pid)


def wait_until_gone(handle, seconds: float) -> bool:
    return _kernel32.WaitForSingleObject(handle, int(seconds * 1000)) == 0


def stop_and_close(handle) -> None:
    if handle:
        _kernel32.TerminateProcess(handle, 1)
        _kernel32.CloseHandle(handle)


def test_run_has_no_shell_and_keeps_args():
    args = ["a & b", "c d", "%PATH%", '"quoted"', "x|y>z", "$(echo)"]
    result = run([sys.executable, "-c", ECHO_ARGS, *args])
    assert result.code == 0 and result.timed_out is False
    assert json.loads(result.out) == args


def test_run_sends_input_and_closes_stdin():
    text = "héllo — 日本語\nsecond line"
    code = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"  # returns only at end of input
    result = run([sys.executable, "-c", code], input_text=text)
    assert result.out == text


def test_run_without_input_gives_the_program_no_stdin():
    result = run([sys.executable, "-c", "import sys; print(len(sys.stdin.read()))"])
    assert result.out.strip() == "0"


def test_run_decodes_utf8_and_replaces_bad_bytes():
    code = "import sys; sys.stdout.buffer.write(b'\\xff ok'); sys.stderr.buffer.write(b'\\xc3\\xa9')"
    result = run([sys.executable, "-c", code])
    assert result.out == "� ok" and result.err == "é"


def test_run_reports_the_exit_code_and_passes_env_and_cwd(tmp_path):
    code = "import os, sys; print(os.getcwd()); print(os.environ['FAKE_VALUE']); sys.exit(3)"
    result = run([sys.executable, "-c", code], env={**os.environ, "FAKE_VALUE": "v"}, cwd=tmp_path)
    assert result.code == 3
    assert result.out.splitlines() == [str(tmp_path.resolve()), "v"]


def test_run_timeout_kills_and_reports():
    started = time.monotonic()
    result = run([sys.executable, "-c", "import time; time.sleep(60)"], timeout=1)
    assert result.timed_out is True
    assert time.monotonic() - started < 4


def test_run_timeout_kills_a_child_that_holds_the_output_pipes(tmp_path):
    pid_file = tmp_path / "pid"
    started = time.monotonic()
    # START_ROOM: the limit runs from the start, and the child must have started its grandchild before it is reached.
    result = run([sys.executable, "-c", HOLDS_PIPES + "time.sleep(30)", str(pid_file)], timeout=START_ROOM)
    elapsed = time.monotonic() - started
    grandchild = pid_guard.open_one(pid_file)
    try:
        assert result.timed_out is True
        assert elapsed < 12  # the 3 s limit, the tree kill and room for load; a plain subprocess.run would wait 30 s
        assert grandchild is None or wait_until_gone(grandchild, 3)
    finally:
        stop_and_close(grandchild)


def test_run_timeout_gives_up_on_a_grandchild_that_outlives_its_parent(monkeypatch, tmp_path):
    monkeypatch.setattr(proc, "_DRAIN_SECONDS", 1)
    pid_file = tmp_path / "pid"
    started = time.monotonic()
    # The child exits at once; the grandchild keeps the pipes open and is out of reach of the tree kill. The limit gets
    # START_ROOM: it runs from the start, and the child must be up and have started its grandchild before it ends.
    result = run([sys.executable, "-c", HOLDS_PIPES, str(pid_file)], timeout=START_ROOM)
    elapsed = time.monotonic() - started
    stop_and_close(pid_guard.open_one(pid_file))
    assert result.timed_out is True
    assert elapsed < 12  # the 3 s limit, the 1 s drain and room for load; waiting for the pipes would take 30 s


# -- run_watched: a program that is stopped when it goes quiet ---------------------------------------

# The limit runs from the start, so it also covers the fake program's Python starting up, which takes several
# seconds on a cold start under load (seen 2026-11-20: these tests failed twice that way and passed alone). A limit
# meant to be reached after the program's first lines gets this much room.
START_ROOM = 3.0


def watch(tmp_path, *args, on_line=None, stall=1.0, tick=0.05, kill_wait=5.0, python=None, **extra):
    """Run fake_stall.py through ``run_watched``; returns the result, every line seen and the seconds taken."""
    seen: list[str] = []

    def record(line: str) -> bool:
        seen.append(line)
        return on_line(line) if on_line else False

    started = time.monotonic()
    result = proc.run_watched([python or sys.executable, str(FAKE_STALL), *args], None, None, tmp_path / "stderr.txt",
                              record, stall, tick=tick, kill_wait=kill_wait, **extra)
    return result, seen, time.monotonic() - started


class JumpClock:
    """A clock the test drives: ``alive`` (called once per wake-up) moves it on by one tick, and the first call
    also jumps it ahead by a long time, as a laptop that slept would. Dyadic numbers keep the sums exact."""

    def __init__(self, tick: float) -> None:
        self.now = 0.0
        self.tick = tick
        self.alive_calls = 0

    def __call__(self) -> float:
        return self.now

    def alive(self) -> bool:
        self.alive_calls += 1
        if self.alive_calls == 1:
            self.now += 2 ** 20
        self.now += self.tick
        return False


def test_watched_progress_resets_the_limit(tmp_path):
    result, seen, elapsed = watch(tmp_path, "steady", "10", "0.2", on_line=lambda line: True, stall=1.5)
    assert result == proc.WatchedResult(0, False, False)
    assert seen == [f"line {n}" for n in range(1, 11)]
    assert elapsed > 1.5  # it ran for longer than the limit, so the limit really was reset


def test_watched_silent_child_stopped(tmp_path):
    result, seen, elapsed = watch(tmp_path, "silent", "2", on_line=lambda line: True, stall=START_ROOM)
    assert seen == ["line 1", "line 2"]
    assert result.stalled is True and result.unstoppable is False and result.code is not None
    assert elapsed < 15


def test_watched_rubbish_lines_do_not_count(tmp_path):
    result, seen, elapsed = watch(tmp_path, "rubbish", on_line=lambda line: False, stall=START_ROOM)
    assert result.stalled is True and result.unstoppable is False
    assert len(seen) > 20 and elapsed < 15  # many lines came, and none of them held the limit off


def test_watched_repeated_value_does_not_count(tmp_path):
    best = [-1]

    def only_a_bigger_value(line: str) -> bool:
        value = int(line.split()[1])
        if value > best[0]:
            best[0] = value
            return True
        return False

    result, seen, elapsed = watch(tmp_path, "repeat", "7", on_line=only_a_bigger_value, stall=START_ROOM)
    assert result.stalled is True and result.unstoppable is False
    assert len(seen) > 20 and elapsed < 15  # the same value again and again is not progress


def test_watched_a_flood_faster_than_the_callback_is_stopped_with_bounded_buffering(tmp_path, monkeypatch):
    bound = 50
    monkeypatch.setattr(proc, "_QUEUE_LINES", bound, raising=False)
    monkeypatch.setattr(proc, "_MAX_BATCH", 10, raising=False)
    biggest = [0]
    real_queue = queue.Queue

    class Recording(real_queue):
        def put(self, item, block=True, timeout=None):
            super().put(item, block, timeout)
            biggest[0] = max(biggest[0], self.qsize())

    monkeypatch.setattr(proc.queue, "Queue", Recording)

    def slow(line: str) -> bool:
        time.sleep(0.001)  # slower than the program prints, so the lines pile up
        return False

    result, seen, elapsed = watch(tmp_path, "flood", on_line=slow, stall=START_ROOM, kill_wait=10)
    assert result.stalled is True and result.unstoppable is False and result.code is not None
    assert elapsed < 20  # stopped at the limit although it never stopped printing
    assert 0 < biggest[0] <= bound  # nothing past the bound was ever held
    assert len(seen) > bound


def test_the_reader_gives_up_a_put_once_the_runner_is_stopping():
    full: queue.Queue = queue.Queue(maxsize=1)
    stop = threading.Event()
    assert proc._put(full, "a", stop) is True
    stop.set()
    started = time.monotonic()
    assert proc._put(full, "b", stop) is False  # the queue is full and nobody is draining it
    assert time.monotonic() - started < 1


def test_watched_kills_children_too(tmp_path):
    pid_file = tmp_path / "pid"
    # The base interpreter has no launcher, so the grandchild's pid is that of the program itself.
    result, seen, _ = watch(tmp_path, "tree", str(pid_file), on_line=lambda line: True, stall=START_ROOM,
                            python=str(BASE_PYTHON))
    grandchild = pid_guard.open_one(pid_file)
    try:
        assert result.stalled is True and result.unstoppable is False and result.code is not None
        assert grandchild is None or wait_until_gone(grandchild, 3)
    finally:
        stop_and_close(grandchild)


def test_watched_clock_jump_counts_one_tick(tmp_path):
    tick = 0.0625
    clock = JumpClock(tick)
    result, _, _ = watch(tmp_path, "silent", "0", stall=3 * tick, tick=tick, clock=clock, alive=clock.alive)
    assert result.stalled is True and result.unstoppable is False
    # The jump counted as one tick: the limit of three came on the fourth wake-up, not the second.
    assert clock.alive_calls == 4


def test_watched_unstoppable_when_child_holds_stdout(tmp_path):
    pid_file = tmp_path / "pid"
    # START_ROOM: the limit runs from the start, and the program must have started its child before it is reached.
    result, _, elapsed = watch(tmp_path, "orphan", str(pid_file), stall=START_ROOM, kill_wait=0.5,
                               python=str(BASE_PYTHON))
    stop_and_close(pid_guard.open_one(pid_file))
    assert result == proc.WatchedResult(0, True, True)  # the program had exited; its child kept stdout open
    assert elapsed < 15  # the runner came back: the 3 s limit, the kill wait and room for load, not the child's minute


def test_watched_stderr_goes_to_file_and_never_blocks(tmp_path):
    result, seen, _ = watch(tmp_path, "stderr", stall=10)
    assert result == proc.WatchedResult(0, False, False) and seen == ["done"]
    assert (tmp_path / "stderr.txt").stat().st_size == 1_000_000  # a pipe nobody read would have stopped it at 64 KB


def test_watched_lines_reach_on_line_on_the_calling_thread(tmp_path):
    threads = set()

    def note(line: str) -> bool:
        threads.add(threading.get_ident())
        return True

    watch(tmp_path, "steady", "3", "0.01", on_line=note)
    assert threads == {threading.get_ident()}


def test_watched_a_program_that_cannot_start_raises_os_error(tmp_path):
    with pytest.raises(OSError):
        proc.run_watched([str(tmp_path / "nope.exe")], None, None, tmp_path / "stderr.txt", lambda line: True, 1.0)


def test_watched_decodes_utf8_and_replaces_bad_bytes(tmp_path):
    seen: list[str] = []
    code = "import sys; sys.stdout.buffer.write('caf\\u00e9 \\u65e5\\r\\n'.encode() + b'\\xff bad\\n' + b'no newline at the end')"
    result = proc.run_watched([sys.executable, "-c", code], None, None, tmp_path / "stderr.txt",
                              lambda line: seen.append(line) is None, 5.0, tick=0.05)
    assert result.code == 0 and seen == ["café 日", "� bad", "no newline at the end"]


def test_watched_passes_env_and_cwd_and_returns_the_exit_code(tmp_path):
    seen: list[str] = []
    code = "import os, sys; print(os.getcwd()); print(os.environ['FAKE_VALUE']); sys.exit(3)"
    result = proc.run_watched([sys.executable, "-c", code], {**os.environ, "FAKE_VALUE": "v"}, tmp_path,
                              tmp_path / "stderr.txt", lambda line: seen.append(line) is None, 5.0, tick=0.05)
    assert result == proc.WatchedResult(3, False, False)
    assert seen == [str(tmp_path.resolve()), "v"]


def test_watched_a_program_that_closes_stdout_but_keeps_running_is_still_watched(tmp_path):
    code = "import os, time; os.close(1); time.sleep(60)"
    started = time.monotonic()
    result = proc.run_watched([sys.executable, "-c", code], None, None, tmp_path / "stderr.txt", lambda line: True, 0.5,
                              tick=0.05, kill_wait=5.0)
    assert result.stalled is True and result.unstoppable is False and time.monotonic() - started < 8


def test_watched_a_failing_on_line_stops_the_program(tmp_path):
    pid_file = tmp_path / "pid"

    def explode(line: str) -> bool:
        raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        watch(tmp_path, "tree", str(pid_file), on_line=explode, python=str(BASE_PYTHON))
    grandchild = pid_guard.open_one(pid_file)
    try:
        assert grandchild is None or wait_until_gone(grandchild, 3)  # nothing is left running
    finally:
        stop_and_close(grandchild)


class RecordedPopen:
    """Records what every ``subprocess.Popen`` is given (the program still starts)."""

    def __init__(self, monkeypatch) -> None:
        self.calls: list[dict] = []
        recorder = self
        real = subprocess.Popen

        class Recording(real):
            def __init__(self, *args, **kwargs):
                recorder.calls.append({"args": args, "kwargs": kwargs})
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(subprocess, "Popen", Recording)


def test_children_get_no_window_and_explicit_handles(monkeypatch, tmp_path):
    recorded = RecordedPopen(monkeypatch)
    run([sys.executable, "-c", "pass"])
    run([sys.executable, "-c", "pass"], input_text="x")
    proc.run_watched([sys.executable, "-c", "pass"], None, None, tmp_path / "stderr.txt", lambda line: True, 5.0)
    plain, with_input, watched = (call["kwargs"] for call in recorded.calls)
    for kwargs in (plain, with_input, watched):
        assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW
        assert kwargs["shell"] is False and kwargs["stdout"] == subprocess.PIPE
    assert plain["stdin"] == subprocess.DEVNULL and plain["stderr"] == subprocess.PIPE
    assert with_input["stdin"] == subprocess.PIPE and with_input["stderr"] == subprocess.PIPE
    assert watched["stdin"] == subprocess.DEVNULL
    assert hasattr(watched["stderr"], "write")  # the file the runner opened, not a pipe nobody reads
    assert watched["stderr"].closed  # and the runner closed it again


def test_children_stdin_is_not_a_console(tmp_path):
    assert run([sys.executable, str(FAKE_STALL), "stdin"]).out.strip() == "False"
    seen: list[str] = []
    proc.run_watched([sys.executable, str(FAKE_STALL), "stdin"], None, None, tmp_path / "stderr.txt",
                     lambda line: seen.append(line) is None, 5.0, tick=0.05)
    assert seen == ["False"]


def test_the_tree_kill_has_no_window_either(monkeypatch):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    recorded = RecordedPopen(monkeypatch)
    try:
        proc._kill_tree(child)
        child.wait(timeout=10)
    finally:
        child.kill()
    (taskkill,) = [c["kwargs"] for c in recorded.calls if str(c["args"][0][0]).lower().endswith("taskkill.exe")]
    assert taskkill["creationflags"] == subprocess.CREATE_NO_WINDOW


def test_job_limit_structure_has_the_windows_size():
    assert ctypes.sizeof(proc._ExtendedLimits) == 144  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, 64-bit


def test_killed_parent_takes_child_and_grandchild():
    # The venv's python.exe is a launcher that runs the interpreter inside a job object of its own, and
    # ending the interpreter makes the launcher close that job and end the whole tree, with or without
    # the tool's job. So the helper runs on the base interpreter, which has no launcher, and finds the
    # package through PYTHONPATH.
    base_python = Path(sys.base_prefix) / "python.exe"
    env = {**os.environ, "PYTHONPATH": str(Path(proc.__file__).parent.parent)}
    top = subprocess.Popen([str(base_python), str(SPAWN_CHILD)], env=env, stdout=subprocess.PIPE, text=True)
    handles = []
    try:
        pids = [int(p) for p in top.stdout.readline().split()]
        assert len(pids) == 3 and pids[0] == top.pid  # no launcher between the test and the top process
        handles = [open_process(pid) for pid in pids[1:]]  # the child and the grandchild
        assert all(handles)
        top.kill()
        top.wait()
        deadline = time.monotonic() + 5
        gone = [wait_until_gone(h, max(deadline - time.monotonic(), 0)) for h in handles]
        assert gone == [True, True]
    finally:
        for h in handles:
            stop_and_close(h)
        top.kill()
        top.wait()
        top.stdout.close()


# -- programs that outlive the tool: the job allows breakaway, and only start_outside uses it ---------


OUTSIDE_TREE = Path(__file__).parent / "helpers" / "outside_tree.py"
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_ERROR_ACCESS_DENIED = 5


def helper_env() -> dict:
    return {**os.environ, "PYTHONPATH": str(Path(proc.__file__).parent.parent)}


def test_the_job_allows_breakaway_and_still_kills_on_close():
    assert proc._BREAKAWAY_OK == 0x800
    base_python = Path(sys.base_prefix) / "python.exe"
    result = run([str(base_python), str(OUTSIDE_TREE), "flags"], env=helper_env(), timeout=30)
    assert result.code == 0, result.err
    assert int(result.out.strip()) & (proc._KILL_ON_JOB_CLOSE | proc._BREAKAWAY_OK) == (
        proc._KILL_ON_JOB_CLOSE | proc._BREAKAWAY_OK)


def start_outside_tree(seconds: int) -> tuple[subprocess.Popen, list]:
    """Run the helper on the base interpreter (no launcher) and open handles to the child and the app it started."""
    base_python = Path(sys.base_prefix) / "python.exe"
    top = subprocess.Popen([str(base_python), str(OUTSIDE_TREE), str(seconds)], env=helper_env(),
                           stdout=subprocess.PIPE, text=True)
    pids = [int(p) for p in top.stdout.readline().split()]
    assert len(pids) == 3 and pids[0] == top.pid
    handles = [open_process(pid) for pid in pids[1:]]
    assert all(handles)
    return top, handles


def finish_outside_tree(top: subprocess.Popen, handles: list) -> None:
    for handle in handles:
        stop_and_close(handle)
    top.kill()
    top.wait()
    top.stdout.close()


def test_opened_app_outlives_the_tool():
    # A long-running app started through start_outside inside the helper's own contain_self job is still running
    # after the helper is killed and its job has closed.
    top, handles = start_outside_tree(60)
    try:
        child, app = handles
        top.kill()
        top.wait()
        assert wait_until_gone(child, 10) is True  # the job closed: that is proved by the ordinary child going
        assert wait_until_gone(app, 1) is False  # and the app is still running
    finally:
        finish_outside_tree(top, handles)


def test_work_programs_still_die_with_the_tool():
    # With breakaway allowed, an ordinary child (what run and run_watched start) is still inside the job.
    top, handles = start_outside_tree(60)
    try:
        child, _ = handles
        assert wait_until_gone(child, 0.3) is False
        top.kill()
        top.wait()
        assert wait_until_gone(child, 10) is True
    finally:
        finish_outside_tree(top, handles)


def test_work_programs_started_by_run_are_not_given_the_breakaway_flag(monkeypatch):
    recorded = RecordedPopen(monkeypatch)
    run([sys.executable, "-c", "pass"])
    assert recorded.calls[0]["kwargs"]["creationflags"] & _CREATE_BREAKAWAY_FROM_JOB == 0


def breakaway_refused_here() -> bool:
    """True when this test process sits in a job that forbids breakaway (GitHub's Windows runner does; the laptop's
    shells don't), found by asking Windows directly rather than guessing from the machine."""
    try:
        subprocess.Popen([sys.executable, "-c", "pass"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         creationflags=_CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW).wait(timeout=30)
    except OSError as error:
        if getattr(error, "winerror", None) == _ERROR_ACCESS_DENIED:
            return True
        raise
    return False


def test_start_outside_leaves_the_job_with_no_window_and_explicit_handles(monkeypatch):
    refused = breakaway_refused_here()
    recorded = RecordedPopen(monkeypatch)
    child = proc.start_outside([sys.executable, "-c", "pass"])
    assert child.wait(timeout=30) == 0
    outside = _CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW
    # It always asks to leave the job first; only where Windows refuses that does the fallback start follow.
    expected = [outside, subprocess.CREATE_NO_WINDOW] if refused else [outside]
    assert [call["kwargs"]["creationflags"] for call in recorded.calls] == expected
    for call in recorded.calls:
        assert call["kwargs"]["shell"] is False
        assert [call["kwargs"][name] for name in ("stdin", "stdout", "stderr")] == [subprocess.DEVNULL] * 3
        assert call["args"][0] == [sys.executable, "-c", "pass"]  # an argument list, passed as it was


def test_start_outside_starts_again_inside_the_job_when_windows_refuses_the_breakaway(monkeypatch):
    real = subprocess.Popen
    flags = []

    class Refusing(real):
        def __init__(self, args, **kwargs):
            flags.append(kwargs["creationflags"])
            if kwargs["creationflags"] & _CREATE_BREAKAWAY_FROM_JOB:
                raise PermissionError(13, "Access is denied", None, _ERROR_ACCESS_DENIED)
            super().__init__(args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", Refusing)
    child = proc.start_outside([sys.executable, "-c", "pass"])
    assert child.wait(timeout=30) == 0  # it ran, so the person still gets their app
    assert flags == [_CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW, subprocess.CREATE_NO_WINDOW]


def test_start_outside_raises_any_other_error_without_starting_again(monkeypatch):
    calls = []

    def missing(args, **kwargs):
        calls.append(kwargs["creationflags"])
        raise FileNotFoundError(2, "The system cannot find the file specified", None, 2)

    monkeypatch.setattr(subprocess, "Popen", missing)
    with pytest.raises(OSError):
        proc.start_outside([r"C:\no\such\folder\no-such-program.exe"])  # a folder part: started as given, and refused
    assert len(calls) == 1


# -- programs start only from trusted places, never from the current folder; children never get SSLKEYLOGFILE -------------

EXE_SEARCH = "NoDefaultCurrentDirectoryInExePath"
KEYLOG = "SSLKEYLOGFILE"
SRC = Path(proc.__file__).parent


class RefusedPopen:
    """Replaces ``subprocess.Popen`` with a function that records the call and refuses to start anything (a
    ``FileNotFoundError``, the error an unknown program gives), so no program of any name ever runs in these tests, a planted
    stand-in included."""

    def __init__(self, monkeypatch) -> None:
        self.calls: list[dict] = []
        recorder = self

        def refuse(*args, **kwargs):
            recorder.calls.append({"args": args, "kwargs": kwargs})
            raise FileNotFoundError(2, "refused by the test", None, 2)

        monkeypatch.setattr(subprocess, "Popen", refuse)

    @property
    def command(self) -> list[str]:
        (call,) = self.calls
        return call["args"][0]


def _start_run(cmd, env=None, cwd=None, tmp_path=None):
    return run(cmd, env=env, cwd=cwd)


def _start_watched(cmd, env=None, cwd=None, tmp_path=None):
    return proc.run_watched(cmd, env, cwd, tmp_path / "stderr.txt", lambda line: True, 1.0)


def _start_outside(cmd, env=None, cwd=None, tmp_path=None):
    return proc.start_outside(cmd)


STARTERS = pytest.mark.parametrize("start", [_start_run, _start_watched, _start_outside],
                                   ids=["run", "run_watched", "start_outside"])


@pytest.fixture
def planted(monkeypatch, tmp_path):
    """The shell's current folder holds files named like the programs the tool starts (empty stand-ins that are never
    executed: ``Popen`` is replaced in every test that starts anything), and ``PATH`` holds one trusted folder with the real
    names. The current-folder search is switched off, as every entry point does."""
    here, trusted = tmp_path / "shell-folder", tmp_path / "trusted"
    for folder in (here, trusted):
        folder.mkdir()
        for name in ("git.exe", "ffprobe.exe"):
            (folder / name).write_bytes(b"")
    monkeypatch.chdir(here)
    monkeypatch.setenv("PATH", str(trusted))
    monkeypatch.setenv(EXE_SEARCH, "1")
    return here, trusted


@STARTERS
@pytest.mark.parametrize("name", ["git", "ffprobe"])
def test_a_bare_program_name_starts_from_the_trusted_path_never_the_current_folder(monkeypatch, tmp_path, planted, start, name):
    here, trusted = planted
    refused = RefusedPopen(monkeypatch)
    with pytest.raises(OSError):
        start([name, "--version"], tmp_path=tmp_path)
    first, *rest = refused.command
    assert os.path.normcase(first) == os.path.normcase(trusted / f"{name}.exe") and rest == ["--version"]  # the trusted file
    assert os.path.normcase(first) != os.path.normcase(here / f"{name}.exe") and Path(first).is_absolute()


@pytest.mark.parametrize("name", ["git", "ffprobe", "git.exe"])
def test_the_resolved_command_is_a_copy_and_only_its_first_word_changes(planted, name):
    _, trusted = planted
    original = [name, "-C", "somewhere", "git"]
    resolved = proc.trusted_command(original)
    expected = trusted / (name if name.endswith(".exe") else f"{name}.exe")
    assert os.path.normcase(resolved[0]) == os.path.normcase(expected) and resolved[1:] == ["-C", "somewhere", "git"]
    assert original == [name, "-C", "somewhere", "git"] and resolved is not original


def test_the_current_folder_is_never_searched_even_when_the_variable_is_missing(monkeypatch, tmp_path, planted):
    """Only the absolute folders of ``PATH`` are searched, by this code and not by the standard library, so the answer is the
    trusted file with the variable on or off."""
    here, trusted = planted
    monkeypatch.delenv(EXE_SEARCH)
    refused = RefusedPopen(monkeypatch)
    with pytest.raises(OSError):
        run(["git", "--version"])
    assert os.path.normcase(refused.command[0]) == os.path.normcase(trusted / "git.exe")


@pytest.mark.parametrize("path_of", [lambda trusted: "", lambda trusted: ";", lambda trusted: "." + os.pathsep,
                                     lambda trusted: os.pathsep + ".", lambda trusted: "relative" + os.pathsep + "..",
                                     lambda trusted: str(trusted) + "-nowhere" + os.pathsep])
@STARTERS
def test_with_no_absolute_folder_holding_it_a_name_is_not_found_and_nothing_is_started(monkeypatch, tmp_path, planted, start,
                                                                                       path_of):
    """An empty entry (a trailing or doubled ``;``) or a ``.`` means the current folder, which holds a planted ``git.exe``:
    it is not used, and the bare name is not handed to Windows either."""
    here, trusted = planted
    monkeypatch.setenv("PATH", path_of(trusted))
    refused = RefusedPopen(monkeypatch)
    with pytest.raises(FileNotFoundError) as raised:
        start(["git", "--version"], tmp_path=tmp_path)
    assert refused.calls == [] and raised.value.errno == 2 and raised.value.filename == "git"
    assert (here / "git.exe").exists()  # the planted file was there to be found


def test_quotes_round_a_path_entry_are_read_as_windows_reads_them(monkeypatch, tmp_path, planted):
    _, trusted = planted
    monkeypatch.setenv("PATH", f'"{trusted}"')
    assert os.path.normcase(proc.trusted_command(["git"])[0]) == os.path.normcase(trusted / "git.exe")


@pytest.mark.parametrize("planted_name", ["git.cmd", "git.bat", "git.com", "git.exe.cmd"])
def test_a_bare_name_resolves_only_to_an_exe_never_to_a_script_earlier_on_path(monkeypatch, tmp_path, planted, planted_name):
    """``CreateProcess`` adds only ``.exe`` to a bare name; a ``git.cmd`` shim earlier on ``PATH`` would otherwise be run by
    ``cmd.exe``, which does not read quotes the way the tool's argument lists assume."""
    _, trusted = planted
    shims = tmp_path / "shims"
    shims.mkdir()
    (shims / planted_name).write_bytes(b"")
    monkeypatch.setenv("PATH", os.pathsep.join([str(shims), str(trusted)]))
    refused = RefusedPopen(monkeypatch)
    with pytest.raises(OSError):
        run(["git", "--version"])
    assert os.path.normcase(refused.command[0]) == os.path.normcase(trusted / "git.exe")
    (trusted / "git.exe").unlink()
    monkeypatch.setenv("PATH", str(shims))
    with pytest.raises(FileNotFoundError):  # a script alone is not a program found
        proc.trusted_command(["git"])


@STARTERS
@pytest.mark.parametrize("first", [r"C:\Windows\System32\notepad.exe", r"C:\Windows\System32\taskkill.exe", "tools\\git.exe",
                                   "./git.exe", "C:git.exe"])
def test_a_first_word_with_a_folder_part_is_left_as_it_is(monkeypatch, tmp_path, planted, start, first):
    refused = RefusedPopen(monkeypatch)
    with pytest.raises(OSError):
        start([first, "x"], tmp_path=tmp_path)
    assert refused.command == [first, "x"]


@STARTERS
def test_a_name_that_cannot_be_found_is_the_error_callers_already_handle(monkeypatch, tmp_path, planted, start):
    """The same ``FileNotFoundError`` a start of a missing program gives, raised before anything is started (the bare name is
    not handed to Windows to search)."""
    refused = RefusedPopen(monkeypatch)
    with pytest.raises(FileNotFoundError) as raised:
        start(["no-such-program-MU", "x"], tmp_path=tmp_path)
    assert refused.calls == [] and raised.value.errno == 2 and raised.value.filename == "no-such-program-MU"


def test_an_empty_command_is_not_changed_here(monkeypatch):
    refused = RefusedPopen(monkeypatch)
    with pytest.raises(OSError):
        run([])
    assert refused.command == []


def test_the_harden_function_sets_the_variable_on_the_mapping_it_is_given_and_nothing_else():
    environ: dict[str, str] = {"PATH": "x"}
    proc.harden_environment(environ)
    assert environ == {"PATH": "x", EXE_SEARCH: "1"}
    environ[EXE_SEARCH] = "0"
    proc.harden_environment(environ)
    assert environ[EXE_SEARCH] == "1"
    assert EXE_SEARCH not in os.environ  # the test process was not changed (the conftest fixture put it back anyway)


def test_the_harden_function_changes_the_real_environment_by_default():
    proc.harden_environment()
    assert os.environ[EXE_SEARCH] == "1"


def _ask_windows_in_a_new_process(harden: bool) -> str:
    """The real thing, in a child Python (so this process is not touched): whether Windows would search the current folder
    for a program called ``git`` and what the standard library finds when the current folder holds one."""
    code = ("import os, shutil, sys, tempfile, _winapi\n"
            "from transcript_shelf import proc\n"
            "if sys.argv[1] == 'yes':\n"
            "    proc.harden_environment()\n"
            "folder = tempfile.mkdtemp()\n"
            "open(os.path.join(folder, 'git.exe'), 'wb').close()\n"
            "os.chdir(folder)\n"
            "os.environ['PATH'] = folder + '-nowhere'\n"
            "print(_winapi.NeedCurrentDirectoryForExePath('git'), shutil.which('git'))\n"
            "os.remove('git.exe'); os.chdir('..'); os.rmdir(folder)\n")
    env = {name: value for name, value in os.environ.items() if name.upper() != EXE_SEARCH.upper()}
    env["PYTHONPATH"] = str(SRC.parent)
    result = run([sys.executable, "-c", code, "yes" if harden else "no"], env=env, timeout=60)
    assert result.code == 0, result.err
    return result.out.strip()


def test_with_the_variable_set_windows_and_the_standard_library_skip_the_current_folder():
    """Python 3.14's ``shutil.which`` asks Windows (``_winapi.NeedCurrentDirectoryForExePath``) and puts the current folder
    first only when it says True; ``harden_environment`` makes it say False, and the stand-in in the current folder is then
    not found. (Without the call it is found: the control, so the check is shown able to fail.)"""
    without = _ask_windows_in_a_new_process(harden=False)
    assert without.startswith("True ") and "git.exe" in without.lower().split(" ", 1)[1]  # found in the current folder
    assert _ask_windows_in_a_new_process(harden=True) == "False None"


def test_the_command_hardens_first():
    from transcript_shelf import cli

    assert cli.main(["--cleanup"]) != 0  # refused before anything else happens, and says so
    assert os.environ[EXE_SEARCH] == "1"


def test_the_window_hardens_before_anything_else(monkeypatch):
    from transcript_shelf import app

    class Stop(Exception):
        pass

    def stop(*args, **kwargs):
        raise Stop

    monkeypatch.setattr(app, "hold_mutex", stop)  # the first thing the window did before this change
    with pytest.raises(Stop):
        app.main_window([])
    assert os.environ[EXE_SEARCH] == "1"


def test_the_module_entry_hardens_before_it_routes_anything(monkeypatch):
    import runpy

    class Stop(Exception):
        pass

    def stop(*args, **kwargs):
        raise Stop

    called = []
    monkeypatch.setattr(proc, "harden_environment", lambda *a, **k: called.append("harden"))
    monkeypatch.setattr("transcript_shelf.app.main_window", stop)
    monkeypatch.setattr(sys, "argv", ["transcript_shelf"])
    with pytest.raises(Stop):
        runpy.run_module("transcript_shelf", run_name="__main__")
    assert called == ["harden"]


def test_no_program_is_started_outside_proc_except_the_engine_helpers_own_ffmpeg():
    """Every start of a program in the package goes through ``proc`` (which resolves a bare name to its trusted full path),
    except the engine helper's ffmpeg: that file runs under the engine's own Python and imports only the standard library."""
    pattern = re.compile(r"subprocess\.(?:run|Popen|call|check_call|check_output|getoutput|getstatusoutput)\(|"
                         r"os\.(?:system|popen|startfile|spawn\w*|exec\w*)\(|\bPopen\(")
    found = {path.name: len(pattern.findall(path.read_text(encoding="utf-8"))) for path in SRC.glob("*.py")}
    assert found["proc.py"] >= 5 and found["engine_helper.py"] == 1  # the search sees what it should
    assert {name for name, count in found.items() if count} == {"proc.py", "engine_helper.py"}


def test_the_engine_helper_hardens_its_own_process_too(monkeypatch):
    from transcript_shelf import engine_helper

    monkeypatch.delenv(engine_helper.DEVICE_VARIABLE, raising=False)
    assert engine_helper.main(["--self-check"]) == engine_helper.EXIT_USAGE  # the wrong call it answers before the engine
    assert os.environ[EXE_SEARCH] == "1"


@pytest.fixture
def keylog(monkeypatch):
    monkeypatch.setenv(KEYLOG, "MU-keylog.txt")
    return os.environ.copy()


@STARTERS
def test_a_child_started_with_no_environment_given_gets_a_copy_without_sslkeylogfile(monkeypatch, tmp_path, keylog, start):
    refused = RefusedPopen(monkeypatch)
    with pytest.raises(OSError):
        start([sys.executable, "-c", "pass"], tmp_path=tmp_path)
    (call,) = refused.calls
    env = call["kwargs"]["env"]
    assert env is not None and KEYLOG not in {name.upper() for name in env}
    kept = {name: value for name, value in keylog.items() if name not in (KEYLOG, "PYTEST_CURRENT_TEST")}
    assert {name: value for name, value in env.items() if name != "PYTEST_CURRENT_TEST"} == kept and len(env) > 3  # the rest
    assert os.environ[KEYLOG] == "MU-keylog.txt"  # the process's own environment is as it was


@pytest.mark.parametrize("start", [_start_run, _start_watched], ids=["run", "run_watched"])
@pytest.mark.parametrize("spelling", ["SSLKEYLOGFILE", "SslKeyLogFile", "sslkeylogfile"])
def test_a_given_environment_is_copied_without_sslkeylogfile_whatever_its_case(monkeypatch, tmp_path, start, spelling):
    given = {"PATH": "p", spelling: "MU-keylog.txt", "GIT_TERMINAL_PROMPT": "0"}
    before = dict(given)
    refused = RefusedPopen(monkeypatch)
    with pytest.raises(OSError):
        start([sys.executable, "-c", "pass"], env=given, tmp_path=tmp_path)
    (call,) = refused.calls
    assert call["kwargs"]["env"] == {"PATH": "p", "GIT_TERMINAL_PROMPT": "0"}
    assert given == before  # the caller's mapping is not changed
    assert call["kwargs"]["env"] is not given


def test_an_environment_that_never_held_the_variable_is_passed_on_whole(monkeypatch):
    refused = RefusedPopen(monkeypatch)
    with pytest.raises(OSError):
        run([sys.executable, "-c", "pass"], env={"PATH": "p"})
    assert refused.calls[0]["kwargs"]["env"] == {"PATH": "p"}
