"""One copy at a time: the lock on tool.lock, held by a child process."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

from study_transcriber.app import main
from study_transcriber.lock import acquire

HELPER = Path(__file__).parent / "helpers" / "hold_lock.py"


@pytest.fixture
def holder(tmp_path):
    """A child process holding the lock on tmp_path; killed at the end of the test."""
    proc = subprocess.Popen([sys.executable, str(HELPER), str(tmp_path)], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "locked"
        yield proc
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()


def test_second_copy_refused(tmp_path, holder):
    assert acquire(tmp_path) is None


def test_lock_free_after_holder_killed(tmp_path, holder):
    holder.kill()
    holder.wait()
    deadline = time.monotonic() + 2  # Windows frees a dead process's locks soon, not always at once
    while (lock := acquire(tmp_path)) is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert lock is not None
    lock.release()


def test_lock_released_can_be_taken_again(tmp_path):
    first = acquire(tmp_path)
    assert first is not None
    first.release()
    second = acquire(tmp_path)
    assert second is not None
    second.release()


def test_main_refuses_a_second_copy(tmp_path, holder, monkeypatch, capsys):
    monkeypatch.setenv("STUDY_TRANSCRIBER_HOME", str(tmp_path))
    assert main([]) == 1
    assert capsys.readouterr().out.strip() == "Study transcriber is already open in another window."
