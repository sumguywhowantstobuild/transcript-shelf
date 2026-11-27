import os
import subprocess
import sys
import time

import pytest
from pid_guard import created_at, open_listed, open_if_ours, stop_and_close, stop_listed

SLEEP = [sys.executable, "-c", "import time; time.sleep(30)"]


def _sleeper() -> subprocess.Popen:
    return subprocess.Popen(SLEEP, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_a_process_written_down_after_it_started_is_ours_and_is_stopped(tmp_path):
    helper = _sleeper()
    try:
        pid_file = tmp_path / "pid"
        pid_file.write_text(str(helper.pid), encoding="utf-8")
        [handle] = open_listed(pid_file)
        assert handle
        stop_and_close(handle)
        assert helper.wait(10) == 1  # the exit code TerminateProcess gives
    finally:
        helper.kill()
        helper.wait()


def test_a_process_created_after_the_file_was_written_is_left_alone(tmp_path):
    # As when Windows gives the number of a helper that has ended to a new process: the file is older than the process.
    other = _sleeper()
    try:
        pid_file = tmp_path / "pid"
        pid_file.write_text(str(other.pid), encoding="utf-8")
        before = time.time() - 60
        os.utime(pid_file, (before, before))
        assert open_listed(pid_file) == [None]
        stop_listed(pid_file)
        time.sleep(0.2)
        assert other.poll() is None  # still running: nothing stopped it
    finally:
        other.kill()
        other.wait()


def test_a_missing_file_or_number_opens_nothing(tmp_path):
    assert open_listed(tmp_path / "never-written") == []
    assert open_if_ours(0xFFFFFFF0, time.time()) is None  # no process has this number


def test_a_process_that_cannot_be_opened_is_a_failure_not_taken_for_one_that_ended():
    # The System process (number 4) is always there and never opens for terminating: a refusal must not read as "gone".
    with pytest.raises(OSError):
        open_if_ours(4, time.time())


def test_the_creation_time_is_on_the_same_clock_as_the_file(tmp_path):
    before = time.time()
    helper = _sleeper()
    try:
        [handle] = [open_if_ours(helper.pid, time.time() + 1)]
        assert handle
        created = created_at(handle)
        stop_and_close(handle)
        assert before - 1 < created < time.time() + 1
    finally:
        helper.kill()
        helper.wait()
