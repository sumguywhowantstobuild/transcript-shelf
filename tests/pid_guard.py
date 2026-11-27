"""Opening a helper program that a test knows only by the process number a program wrote to a file, without opening
someone else's.

Windows hands a freed process number to a new process within moments. A test that reads the number of a helper that
has already ended (often the very thing it checks) and then stops "that" process could stop an unrelated one: another
test's program, or a pytest worker, which then dies with no crash report ("node down: Not properly terminated") and
leaves the run hanging. The program wrote the number after the helper existed, so a process with that number that was
created after the file was written is not the helper, and is left alone.
"""

import ctypes
import os
from ctypes import wintypes
from pathlib import Path

SYNCHRONIZE = 0x00100000
PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_INVALID_PARAMETER = 87  # what OpenProcess says when no process has the number
_EPOCH_AS_FILETIME = 116_444_736_000_000_000  # 1970-01-01 in 100 ns steps since 1601-01-01
_SLACK = 0.02  # seconds: the two clocks tick in steps of up to about 16 ms

_k = ctypes.WinDLL("kernel32", use_last_error=True)
_k.OpenProcess.restype = ctypes.c_void_p
_k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k.GetProcessTimes.restype = wintypes.BOOL
_k.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(wintypes.FILETIME)] * 4
_k.TerminateProcess.argtypes = [ctypes.c_void_p, wintypes.UINT]
_k.CloseHandle.argtypes = [ctypes.c_void_p]


def created_at(handle) -> float | None:
    """When the process behind ``handle`` was created, in seconds since 1970 (the clock of ``os.stat``)."""
    times = [wintypes.FILETIME() for _ in range(4)]
    if not _k.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
        return None
    ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    return (ticks - _EPOCH_AS_FILETIME) / 10_000_000


def open_if_ours(pid: int, written: float, access: int = SYNCHRONIZE | PROCESS_TERMINATE):
    """A handle to process ``pid`` when it existed by ``written`` (seconds since 1970), else None: no such process, or
    a later one that was given the number after the one meant had ended. Any other failure (no access, the creation
    time unreadable) raises, so a test never takes it for a helper that has ended."""
    handle = _k.OpenProcess(access | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error == _ERROR_INVALID_PARAMETER:
            return None  # no process has this number
        raise OSError(error, f"process {pid} could not be opened")
    created = created_at(handle)
    if created is None:
        error = ctypes.get_last_error()
        _k.CloseHandle(handle)
        raise OSError(error, f"process {pid}: its creation time could not be read")
    if created > written + _SLACK:
        _k.CloseHandle(handle)
        return None
    return handle


def open_listed(pid_file: Path) -> list:
    """A handle (or None) for each process number in ``pid_file``, judged against the time the file was written. An
    empty list when the file is missing (the program was stopped before it wrote it)."""
    try:
        text = pid_file.read_text(encoding="utf-8")
        written = os.stat(pid_file).st_mtime
    except FileNotFoundError:
        return []
    return [open_if_ours(int(word), written) for word in text.split()]


def open_one(pid_file: Path):
    """The handle (or None, when that helper has ended) for the one process number in ``pid_file``; a plain failure
    when the file was never written, since then the helper never started and the test proves nothing."""
    handles = open_listed(pid_file)
    assert len(handles) == 1, f"{pid_file.name} was never written: the program was stopped before it started its helper"
    return handles[0]


def stop_and_close(handle) -> None:
    if handle:
        _k.TerminateProcess(handle, 1)
        _k.CloseHandle(handle)


def stop_listed(pid_file: Path) -> None:
    """Stop each process in ``pid_file`` that is still the one meant; leave any other alone."""
    for handle in open_listed(pid_file):
        stop_and_close(handle)
