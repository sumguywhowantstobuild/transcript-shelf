"""Running outside programs: the job object that ends them with the tool, ``run`` and ``run_watched``.

Every program is started from an argument list, never through a shell, with no console window of its
own (``CREATE_NO_WINDOW``) and standard handles given explicitly, so the windowed app flashes nothing and
never hands a child an invalid handle. ``contain_self`` puts the tool's own process in a job object that
kills everything in it when the tool's last handle to it closes (the tool ending, however it ends), so a
child or grandchild never outlives the tool: children inherit the job when they are created, so there is
no moment before they are inside it. A program named by a bare name is started from its full path, found with the current
folder left out (``trusted_command``, after ``harden_environment`` at every entry point), and no child is given
``SSLKEYLOGFILE``.

``run`` is for short calls under a time limit. ``run_watched`` is for the long ones (a download, a
transcription): it has no time limit, it stops the program only when it has shown no progress for as long
as the caller allows.
"""

import ctypes
import errno
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, MutableMapping
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from transcript_shelf import opener

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9  # the information class for SetInformationJobObject
_KILL_ON_JOB_CLOSE = 0x2000
# The job also allows breakaway, so that only a process started with CREATE_BREAKAWAY_FROM_JOB (``start_outside``)
# leaves it; every other child still dies with the tool.
_BREAKAWAY_OK = 0x800
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_ERROR_ACCESS_DENIED = 5
_DRAIN_SECONDS = 5  # how long to wait for the output after a timed-out program was killed
_KILL_SECONDS = 10
_MAX_LINE = 65536  # a line longer than this reaches the caller in pieces, so a program that never ends a line cannot fill memory
_QUEUE_LINES = 1000  # lines waiting between the reader thread and the watcher; past this the reader waits
_MAX_BATCH = 100  # lines the watcher hands on before it looks at the clock again, so a flood cannot hide the limit
_PUT_SECONDS = 0.05  # how long the reader waits on a full queue before it looks at whether the runner has stopped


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
    when Windows refuses, and the tool then does not start (``app.main_window``)."""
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
    limits.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE | _BREAKAWAY_OK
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


# Windows looks for a program given by a bare name in the current folder before ``PATH`` (``CreateProcess``, and Python's
# ``shutil.which``, which asks ``NeedCurrentDirectoryForExePath``), so a folder the person's shell happens to be in could
# supply the ``git`` or ``ffprobe`` the tool runs with the person's rights. This variable switches that search off for the
# process and, being inherited, for every program it starts (yt-dlp's own lookups of FFmpeg and Deno included).
_NO_CURRENT_FOLDER = "NoDefaultCurrentDirectoryInExePath"
_KEY_LOG = "SSLKEYLOGFILE"  # makes a program write its TLS session secrets to a file; ``net.py`` refuses it for its own calls


def harden_environment(environ: MutableMapping[str, str] | None = None) -> None:
    """Switch the current-folder search for programs off for this process and its children. Called first thing by every entry
    point (the window, the command, the engine helper), before any program is looked for. ``environ`` is the process's own
    environment unless a test gives another mapping."""
    (os.environ if environ is None else environ)[_NO_CURRENT_FOLDER] = "1"


def trusted_command(cmd: list[str]) -> list[str]:
    """A copy of ``cmd`` whose first word, when it is a bare program name (no folder part), is the full path of the program
    of that name in an absolute folder of ``PATH``. The search is this one and not the standard library's, so it never meets
    the current folder (an empty entry, a ``.`` or any other relative entry of ``PATH`` is skipped, with
    ``NoDefaultCurrentDirectoryInExePath`` set or not) and finds a program, never a script: as ``CreateProcess`` does, the name
    gets ``.exe`` (when it does not end in it already) and only that file is taken, so a ``git.cmd`` or ``git.bat`` earlier on
    ``PATH`` is not run through ``cmd.exe``. A word with a folder part is left as it is. A name found nowhere there is a
    ``FileNotFoundError`` (errno 2, the name as ``filename``), the error a missing program always gave, raised before anything
    starts, so Windows is never asked to search for it."""
    if not cmd or not isinstance(cmd[0], str) or not cmd[0] or os.path.split(cmd[0])[0]:
        return list(cmd)
    name = cmd[0] if cmd[0].lower().endswith(".exe") else cmd[0] + ".exe"
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')  # Windows reads a quoted entry
        if folder and os.path.isabs(folder) and os.path.isfile(candidate := os.path.join(folder, name)):
            return [candidate, *cmd[1:]]
    raise FileNotFoundError(errno.ENOENT, "The program was not found in a folder of PATH", cmd[0])


def _child_environment(env: Mapping[str, str] | None) -> dict[str, str]:
    """A copy of the environment a child gets (``env``, or the process's own when None) without ``SSLKEYLOGFILE``, in any
    spelling Windows reads as the same name, so no child program writes its TLS secrets to a file. The caller's mapping and
    ``os.environ`` are never changed."""
    return {name: value for name, value in (os.environ if env is None else env).items() if name.upper() != _KEY_LOG}


def run(cmd: list[str], env: dict | None = None, cwd: Path | None = None, input_text: str | None = None,
        timeout: float | None = None) -> Result:
    """Run a program from an argument list and wait for it. ``input_text`` goes to its stdin as
    UTF-8, then stdin is closed (stdin is empty when None). Output is decoded as UTF-8, bad bytes
    replaced. Past ``timeout`` seconds the program and its children are killed and the result says
    ``timed_out`` instead of raising. Its output comes back as far as it can be collected within a few
    seconds of the kill, so a timeout never hangs on a stray program that still holds the pipes."""
    process = subprocess.Popen(
        trusted_command(cmd), env=_child_environment(env), cwd=cwd, shell=False,
        stdin=subprocess.DEVNULL if input_text is None else subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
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


def start_outside(cmd: list[str]) -> subprocess.Popen:
    """Start a program that must outlive the tool (the person's own app): it leaves the job object, so quitting the
    tool does not close it. If Windows refuses the breakaway (the tool itself was started inside a job that forbids
    it), the program starts again without it and then closes with the tool, rather than not opening at all."""
    handles = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    cmd, env = trusted_command(cmd), _child_environment(None)
    try:
        return subprocess.Popen(cmd, env=env, shell=False, **handles,
                                creationflags=_CREATE_BREAKAWAY_FROM_JOB | subprocess.CREATE_NO_WINDOW)
    except OSError as error:
        if getattr(error, "winerror", None) != _ERROR_ACCESS_DENIED:
            raise
    return subprocess.Popen(cmd, env=env, shell=False, **handles, creationflags=subprocess.CREATE_NO_WINDOW)


def open_outside(target: str | Path) -> None:
    """Open a note, a folder, an ``obsidian://`` or ``https://`` address in the person's own app, outside the job
    (so quitting the tool does not close it). Does not wait. ValueError when ``opener.allowed`` refuses the target;
    OSError when the helper cannot start. This is the only way the tool opens the person's apps."""
    if not opener.allowed(target):
        raise ValueError("That target is not one the tool opens.")
    helper = [sys.executable, "--open-outside"] if getattr(sys, "frozen", False) else [
        sys.executable, "-m", "transcript_shelf.opener"]
    start_outside([*helper, "--", str(target)])


SETTINGS_NAME = "settings.env"


def open_settings_file(path: Path) -> None:
    """The tool's own ``settings.env`` in Windows' Notepad, named by its full path, outside the job. Not through
    ``open_outside``: its allow-list is for notes, folders and addresses built from outside text, and a fresh Windows
    account has no program for ``.env`` files anyway. Only a plain file called ``settings.env`` is opened; anything else
    is a ValueError, and OSError when Notepad cannot start."""
    path = Path(path)
    if path.name != SETTINGS_NAME or not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError("Only the tool's own settings file is opened this way.")
    notepad = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "notepad.exe"
    start_outside([str(notepad), str(path)])


WINDOWS_SECURITY_PAGE = "windowsdefender://ransomwareprotection"  # its Ransomware protection page (an unknown page opens its home)


def open_windows_security() -> None:
    """Windows Security at its Ransomware protection page, through Windows' own Explorer named by its full path, outside
    the job. Only this one fixed address is ever opened this way. OSError when Explorer cannot start."""
    explorer = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "explorer.exe"
    start_outside([str(explorer), WINDOWS_SECURITY_PAGE])


def _text(raw: bytes | None) -> str:
    return (raw or b"").decode("utf-8", errors="replace")


@dataclass(frozen=True)
class WatchedResult:
    code: int | None  # the exit code; None when the program had not exited when the runner returned
    stalled: bool  # stopped at the limit
    unstoppable: bool  # killed, but its exit or the end of its output did not come within ``kill_wait``


def run_watched(cmd: list[str], env: dict | None, cwd: Path | None, stderr_path: Path,
                on_line: Callable[[str], bool], stall_seconds: float,
                clock: Callable[[], float] = time.monotonic, tick: float = 1.0, kill_wait: float = 60.0,
                alive: Callable[[], bool] | None = None) -> WatchedResult:
    """Run a long program and stop it only when it has shown no progress for ``stall_seconds``.

    Its stdout is read line by line on a thread and handed to ``on_line`` on the calling thread (which is
    also the watcher), so the caller needs no locks; its stderr goes to the file ``stderr_path``, which a
    program can fill without ever blocking on it. Progress is an ``on_line`` that answers True, or an
    ``alive`` (asked once a wake-up when no line made progress) that answers True; anything else counts
    silence. Silence is counted in whole ticks of ``clock``: at most one tick for each wake-up however long
    the gap since the last (a laptop that slept, a clock that jumped), so sleep never adds up to a stall.
    Memory and the limit hold against a flood: the queue between the reader and the watcher is bounded (the
    reader waits when it is full, and the program's pipe then fills and holds it back), and the watcher
    hands on at most ``_MAX_BATCH`` lines before it checks the clock.

    At the limit the program and everything it started are killed, and then up to ``kill_wait`` seconds in
    all are given for its exit and for its output to end. If either does not come in time the result says
    ``unstoppable`` and returns at once (the reader thread is a daemon and is left behind). An ``OSError``
    from starting the program is raised, as ``run`` does. If ``on_line`` or ``alive`` raises, the program is
    killed before the error goes on."""
    with open(stderr_path, "wb") as stderr_file:
        process = subprocess.Popen(
            trusted_command(cmd), env=_child_environment(env), cwd=cwd, shell=False, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=stderr_file, creationflags=subprocess.CREATE_NO_WINDOW)
    lines: queue.Queue[str | None] = queue.Queue(maxsize=_QUEUE_LINES)
    stop = threading.Event()  # set when the runner is done with the queue, so a reader waiting on it gives up
    reader = threading.Thread(target=_read_lines, args=(process.stdout, lines, stop), daemon=True)
    reader.start()
    try:
        try:
            stalled = _watch(process, lines, on_line, stall_seconds, clock, tick, alive)
        except BaseException:
            _kill_tree(process)
            raise
        if not stalled:
            reader.join()
            process.stdout.close()
            return WatchedResult(process.poll(), False, False)
        _kill_tree(process)
        # The reader may be waiting on a full queue, so the lines still coming are drained and thrown away
        # while the program's exit and the end of its output are awaited.
        deadline = time.monotonic() + kill_wait
        while (process.poll() is None or reader.is_alive()) and time.monotonic() < deadline:
            try:
                lines.get(timeout=_PUT_SECONDS)
            except queue.Empty:
                pass
        code = process.poll()
        unstoppable = code is None or reader.is_alive()
        if not unstoppable:
            process.stdout.close()
        return WatchedResult(code, True, unstoppable)
    finally:
        stop.set()


def _put(lines: "queue.Queue[str | None]", item: str | None, stop: threading.Event) -> bool:
    """Put ``item`` on the queue, waiting while it is full. False when ``stop`` is set before there is room."""
    while not stop.is_set():
        try:
            lines.put(item, timeout=_PUT_SECONDS)
            return True
        except queue.Full:
            pass
    return False


def _read_lines(stream, lines: "queue.Queue[str | None]", stop: threading.Event) -> None:
    """The reader thread: each line of ``stream`` goes into the queue as text; None marks the end. When the
    queue is full it waits, and it gives up for good once ``stop`` is set."""
    try:
        for raw in iter(lambda: stream.readline(_MAX_LINE), b""):
            if not _put(lines, raw.decode("utf-8", errors="replace").rstrip("\r\n"), stop):
                return
    except (OSError, ValueError):
        pass
    _put(lines, None, stop)


def _watch(process: subprocess.Popen, lines: "queue.Queue[str | None]", on_line: Callable[[str], bool],
           stall_seconds: float, clock: Callable[[], float], tick: float,
           alive: Callable[[], bool] | None) -> bool:
    """Hand the lines to ``on_line`` and count silent ticks. True: the limit came; False: the program ended
    (its output came to an end and it exited) before that."""
    now = last_tick = clock()
    silent_ticks = 0
    output_ended = False
    while True:
        wait = min(tick, max(0.0, last_tick + tick - now))  # until the next tick is due, never longer than one
        batch: list[str | None] = []
        if output_ended:  # nothing more can come on the queue: wait on the program instead
            try:
                process.wait(timeout=wait)
            except subprocess.TimeoutExpired:
                pass
        else:
            try:
                batch.append(lines.get(timeout=wait))
                while len(batch) < _MAX_BATCH:  # the rest waits for the next wake-up, after the clock is read
                    batch.append(lines.get_nowait())
            except queue.Empty:
                pass
        now = clock()
        progress = False
        for line in batch:
            if line is None:
                output_ended = True
            elif on_line(line):
                progress = True
        if not progress and alive is not None and alive():
            progress = True
        if progress:
            silent_ticks, last_tick = 0, now
        elif now - last_tick >= tick:
            silent_ticks, last_tick = silent_ticks + 1, now  # one tick, however long the gap
        if output_ended and process.poll() is not None:
            return False
        if silent_ticks * tick >= stall_seconds:
            return True


def _kill_tree(process: subprocess.Popen) -> None:
    """End the program and everything it started. ``taskkill /T`` follows the parent links down the
    tree; the program itself is also killed directly in case taskkill could not run."""
    taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
    try:
        subprocess.run([str(taskkill), "/T", "/F", "/PID", str(process.pid)], shell=False,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=_KILL_SECONDS, check=False, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass
