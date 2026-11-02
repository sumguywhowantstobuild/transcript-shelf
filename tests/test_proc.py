"""The program runner and the job object that keeps every started program inside the tool's life."""

import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from study_transcriber import proc
from study_transcriber.proc import run

SPAWN_CHILD = Path(__file__).parent / "helpers" / "spawn_child.py"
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
    result = run([sys.executable, "-c", HOLDS_PIPES + "time.sleep(30)", str(pid_file)], timeout=1)
    elapsed = time.monotonic() - started
    grandchild = open_process(int(pid_file.read_text()))
    try:
        assert result.timed_out is True
        assert elapsed < 4  # a plain subprocess.run would wait the grandchild's 30 s
        assert grandchild is None or wait_until_gone(grandchild, 3)
    finally:
        stop_and_close(grandchild)


def test_run_timeout_gives_up_on_a_grandchild_that_outlives_its_parent(monkeypatch, tmp_path):
    monkeypatch.setattr(proc, "_DRAIN_SECONDS", 1)
    pid_file = tmp_path / "pid"
    started = time.monotonic()
    # The child exits at once; the grandchild keeps the pipes open and is out of reach of the tree kill.
    result = run([sys.executable, "-c", HOLDS_PIPES, str(pid_file)], timeout=1)
    elapsed = time.monotonic() - started
    stop_and_close(open_process(int(pid_file.read_text())))
    assert result.timed_out is True and elapsed < 6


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
