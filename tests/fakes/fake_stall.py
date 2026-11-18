"""Stands in for a program that goes quiet, floods, or leaves something behind. What it does comes from its
arguments (``fake_stall.py <mode> [arguments]``), so one script covers every case of the watched runner.

steady N PAUSE          print N lines ("line 1" ...) PAUSE seconds apart, then exit 0
silent N                print N lines at once, then go silent for a minute
rubbish                 print lines of rubbish for ever, a few hundred a second
repeat VALUE            print the line "value VALUE" for ever, a few hundred a second
flood                   print lines of rubbish for ever as fast as the pipe takes them (no pause at all)
tree PIDFILE            start a grandchild that sleeps a minute, write its pid to PIDFILE, print "ready", then
                        sleep a minute too: the runner must end both
orphan PIDFILE          start a grandchild that holds this program's output open for a minute, write its pid to
                        PIDFILE, then exit 0 at once: nothing is left for a tree kill to follow
stderr                  write 1,000,000 bytes to stderr, print "done", exit 0
stdin                   print whether stdin is a console ("True" or "False"), exit 0
"""

import subprocess
import sys
import time
from pathlib import Path

_MINUTE = 60


def _sleep_child(hold_output: bool = False) -> subprocess.Popen:
    """A program that sleeps a minute. With ``hold_output`` it is handed this program's stdout and stderr, so
    the pipe stays open for as long as it lives (without it, Windows gives the child no inherited handles)."""
    held = {"stdout": sys.stdout, "stderr": sys.stderr} if hold_output else {}
    return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({_MINUTE})"], **held)


def _stdin_is_a_console() -> bool:
    """True when stdin is a real console (the NUL device is not one, though ``isatty`` says so for it)."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    handle = kernel32.GetStdHandle(0xFFFFFFF6)  # -10, the standard input
    return bool(handle) and kernel32.GetConsoleMode(handle, ctypes.byref(wintypes.DWORD())) != 0


def main(argv: list[str]) -> int:
    mode, args = argv[0], argv[1:]
    if mode == "steady":
        for number in range(1, int(args[0]) + 1):
            print(f"line {number}", flush=True)
            time.sleep(float(args[1]))
    elif mode == "silent":
        for number in range(1, int(args[0]) + 1):
            print(f"line {number}", flush=True)
        time.sleep(_MINUTE)
    elif mode == "rubbish":
        number = 0
        while True:
            number += 1
            print(f"rubbish {number} " + "#" * 50, flush=True)
            time.sleep(0.003)
    elif mode == "flood":
        line = b"flood " + b"#" * 60 + b"\n"
        while True:
            sys.stdout.buffer.write(line * 100)
    elif mode == "repeat":
        while True:
            print(f"value {args[0]}", flush=True)
            time.sleep(0.003)
    elif mode == "tree":
        child = _sleep_child()
        Path(args[0]).write_text(str(child.pid), encoding="utf-8")
        print("ready", flush=True)
        time.sleep(_MINUTE)
    elif mode == "orphan":
        child = _sleep_child(hold_output=True)
        Path(args[0]).write_text(str(child.pid), encoding="utf-8")
    elif mode == "stderr":
        sys.stderr.buffer.write(b"e" * 1_000_000)
        sys.stderr.flush()
        print("done", flush=True)
    elif mode == "stdin":
        print(_stdin_is_a_console(), flush=True)
    else:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
