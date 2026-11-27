"""One copy at a time: the lock on tool.lock, held by a child process."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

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


# ---- who holds it: a command or the window (Task 17 review finding 11) ---------------------------------------------------

def test_a_command_marks_the_lock_and_clears_it(tmp_path):
    from study_transcriber import lock

    assert lock.command_holds(tmp_path) is False
    lock.mark_command(tmp_path)
    assert lock.command_holds(tmp_path) is True
    assert [path.name for path in tmp_path.iterdir()] == [lock.COMMAND_MARK]  # written whole: no temporary file is left
    lock.clear_command_mark(tmp_path)
    assert lock.command_holds(tmp_path) is False and list(tmp_path.iterdir()) == []
    lock.clear_command_mark(tmp_path)  # clearing what is not there is fine


@pytest.mark.parametrize("content", [b"", b"not json", b'["command"]', b'{"holder": "window"}', b'{"holder": 5}', b"\xff\xfe",
                                     b'{"holder": "command"' + b" " * 10])
def test_only_a_mark_that_says_command_counts(tmp_path, content):
    from study_transcriber import lock

    (tmp_path / lock.COMMAND_MARK).write_bytes(content)
    assert lock.command_holds(tmp_path) is False


def test_a_mark_that_is_a_folder_is_not_a_mark_and_clearing_never_removes_a_folder(tmp_path):
    from study_transcriber import lock

    (tmp_path / lock.COMMAND_MARK).mkdir()
    assert lock.command_holds(tmp_path) is False
    lock.clear_command_mark(tmp_path)
    assert (tmp_path / lock.COMMAND_MARK).is_dir()


def test_marking_an_unusable_folder_raises_oserror(tmp_path):
    from study_transcriber import lock

    with pytest.raises(OSError):
        lock.mark_command(tmp_path / "missing" / "deeper")


# ---- the mark is read safely (Task 17 re-check, 2026-11-27: Ariel's pick A) ------------------------------------------------

@pytest.mark.parametrize("content", [b"someone's own notes\n", b"study-transcriber: a transcriber command holds the lock",
                                     b"study-transcriber: a transcriber command holds the lock\n\n",
                                     b"study-transcriber: a transcriber command holds the lock!"],  # same length, one byte off
                         ids=["other", "shorter", "longer", "same length"])
def test_a_file_the_tool_did_not_write_is_never_overwritten_or_removed(tmp_path, content):
    from study_transcriber import lock

    mark = tmp_path / lock.COMMAND_MARK
    mark.write_bytes(content)
    lock.mark_command(tmp_path)
    assert mark.read_bytes() == content and lock.command_holds(tmp_path) is False
    lock.clear_command_mark(tmp_path)
    assert mark.read_bytes() == content
    assert [path.name for path in tmp_path.iterdir()] == [lock.COMMAND_MARK]  # no temporary file left either


def test_a_large_file_is_judged_by_its_size_and_never_read(tmp_path, monkeypatch):
    import builtins

    from study_transcriber import lock

    (tmp_path / lock.COMMAND_MARK).write_bytes(lock.MARK_TOKEN * 200_000)
    real_open = builtins.open

    def guarded(file, *a, **k):
        if str(file).endswith(lock.COMMAND_MARK):
            raise AssertionError("the large mark was read")
        return real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded)
    assert lock.command_holds(tmp_path) is False
    lock.clear_command_mark(tmp_path)
    assert (tmp_path / lock.COMMAND_MARK).stat().st_size == len(lock.MARK_TOKEN) * 200_000


def test_a_mark_that_is_a_link_is_never_followed(tmp_path, monkeypatch):
    """A link standing where the mark goes (one could point at a file on a share) is looked at without following it: never
    opened, never counted, never removed."""
    import builtins

    from study_transcriber import lock

    target = tmp_path / "elsewhere.txt"
    target.write_bytes(lock.MARK_TOKEN)  # even a link to a perfect copy of the token does not count
    mark = tmp_path / lock.COMMAND_MARK
    try:
        mark.symlink_to(target)
    except OSError:
        pytest.skip("this account cannot make links (Windows needs Developer Mode or an administrator for that)")
    real_open = builtins.open

    def guarded(file, *a, **k):
        if str(file).endswith(lock.COMMAND_MARK):
            raise AssertionError("the link was followed")
        return real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded)
    assert lock.command_holds(tmp_path) is False
    lock.clear_command_mark(tmp_path)
    lock.mark_command(tmp_path)
    assert mark.is_symlink() and target.read_bytes() == lock.MARK_TOKEN


def test_a_mark_windows_reports_as_redirected_is_never_opened(tmp_path, monkeypatch):
    """The same without needing the right to make links: the mark's own entry says it is a redirection (a reparse point), as a
    link to a share would, so it is not opened, counted or removed."""
    import builtins
    import os
    import stat
    from types import SimpleNamespace

    from study_transcriber import lock

    mark = tmp_path / lock.COMMAND_MARK
    mark.write_bytes(lock.MARK_TOKEN)
    real_lstat, real_open = os.lstat, builtins.open

    def redirected(path, *a, **k):
        info = real_lstat(path, *a, **k)
        if str(path).endswith(lock.COMMAND_MARK):
            return SimpleNamespace(st_mode=info.st_mode, st_size=info.st_size,
                                   st_file_attributes=info.st_file_attributes | stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return info

    def guarded(file, *a, **k):
        if str(file).endswith(lock.COMMAND_MARK):
            raise AssertionError("the redirected mark was opened")
        return real_open(file, *a, **k)

    monkeypatch.setattr(lock.os, "lstat", redirected)
    monkeypatch.setattr(builtins, "open", guarded)
    assert lock.command_holds(tmp_path) is False
    lock.clear_command_mark(tmp_path)
    assert mark.exists()


def test_the_mark_is_the_token_exactly(tmp_path):
    from study_transcriber import lock

    lock.mark_command(tmp_path)
    assert (tmp_path / lock.COMMAND_MARK).read_bytes() == lock.MARK_TOKEN
    lock.mark_command(tmp_path)  # marking again leaves the one mark as it is
    assert [path.name for path in tmp_path.iterdir()] == [lock.COMMAND_MARK]
