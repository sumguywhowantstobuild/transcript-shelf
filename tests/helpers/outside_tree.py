"""For the breakaway tests: puts itself in the tool's job object, starts one ordinary child (it joins the job) and one
long-running "app" through ``start_outside`` (it leaves the job), and prints "<own pid> <child pid> <app pid>". All
three then sleep until the parent test ends this process; the job must take the ordinary child and not the app.

Usage: python outside_tree.py <seconds the app and the child sleep>
       python outside_tree.py flags     (prints the limit flags of the job this process is in, as a number)
"""

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

from study_transcriber import proc


def sleeper_command(seconds: str) -> list[str]:
    # The base interpreter has no launcher, so the pid printed is the pid of the program that sleeps.
    return [str(Path(sys.base_prefix) / "python.exe"), "-c", f"import time; time.sleep({seconds})"]


def flags() -> None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.QueryInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
                                                   ctypes.c_void_p]
    limits = proc._ExtendedLimits()
    if not kernel32.QueryInformationJobObject(None, 9, ctypes.byref(limits), ctypes.sizeof(limits), None):
        raise ctypes.WinError(ctypes.get_last_error())
    print(limits.BasicLimitInformation.LimitFlags, flush=True)


def main(seconds: str) -> None:
    proc.contain_self()
    inside = subprocess.Popen(sleeper_command(seconds), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    outside = proc.start_outside(sleeper_command(seconds))
    print(os.getpid(), inside.pid, outside.pid, flush=True)
    time.sleep(float(seconds))


if __name__ == "__main__":
    if sys.argv[1] == "flags":
        proc.contain_self()
        flags()
    else:
        main(sys.argv[1])
