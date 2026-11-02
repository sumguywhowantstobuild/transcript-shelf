"""Running outside programs: the job object that ends them with the tool, and ``run``.

Every program is started from an argument list, never through a shell. ``contain_self``
puts the tool's own process in a job object that kills everything in it when the tool's
last handle to it closes (the tool ending, however it ends), so a child or grandchild never
outlives the tool: children inherit the job when they are created, so there is no moment
before they are inside it.
"""

import ctypes
import os
import subprocess
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9  # the information class for SetInformationJobObject
_KILL_ON_JOB_CLOSE = 0x2000
_DRAIN_SECONDS = 5  # how long to wait for the output after a timed-out program was killed
_KILL_SECONDS = 10


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_job: int | None = None  # the handle stays open for the life of the process: closing it would end the tool


def contain_self() -> None:
    """Put this process in a job object that kills all of it when the tool ends. Raises OSError
    when Windows refuses, and the tool then does not start (``app.main``)."""
    global _job
    if _job is not None:
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
    if (not kernel32.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                             ctypes.byref(limits), ctypes.sizeof(limits))
            or not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess())):
        error = ctypes.get_last_error()
        kernel32.CloseHandle(job)
        raise ctypes.WinError(error)
    _job = job


@dataclass(frozen=True)
class Result:
    code: int
    out: str
    err: str
    timed_out: bool = False


def run(cmd: list[str], env: dict | None = None, cwd: Path | None = None, input_text: str | None = None,
        timeout: float | None = None) -> Result:
    """Run a program from an argument list and wait for it. ``input_text`` goes to its stdin as
    UTF-8, then stdin is closed (stdin is empty when None). Output is decoded as UTF-8, bad bytes
    replaced. Past ``timeout`` seconds the program and its children are killed and the result says
    ``timed_out`` instead of raising. Its output comes back as far as it can be collected within a few
    seconds of the kill, so a timeout never hangs on a stray program that still holds the pipes."""
    process = subprocess.Popen(
        cmd, env=env, cwd=cwd, shell=False,
        stdin=subprocess.DEVNULL if input_text is None else subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    data = None if input_text is None else input_text.encode("utf-8")
    timed_out = False
    try:
        out, err = process.communicate(data, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(process)
        try:
            out, err = process.communicate(timeout=_DRAIN_SECONDS)
        except subprocess.TimeoutExpired:  # something outside the tree still holds the pipes: give up on them
            out, err = None, None
    code = process.poll()
    return Result(-1 if code is None else code, _text(out), _text(err), timed_out)


def _text(raw: bytes | None) -> str:
    return (raw or b"").decode("utf-8", errors="replace")


def _kill_tree(process: subprocess.Popen) -> None:
    """End the program and everything it started. ``taskkill /T`` follows the parent links down the
    tree; the program itself is also killed directly in case taskkill could not run."""
    taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
    try:
        subprocess.run([str(taskkill), "/T", "/F", "/PID", str(process.pid)], shell=False,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=_KILL_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass
