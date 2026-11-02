"""Process tree for the containment test: puts itself in the tool's job object, starts a child
that at once starts a grandchild, and prints "<own pid> <child pid> <grandchild pid>" (the pids of
the Python processes themselves, as each one reports them). All three then sleep until the parent
test ends this process; the job object must take the other two with it.

Usage: python spawn_child.py            (the top process)
       python spawn_child.py child      (started by the top process)
       python spawn_child.py sleep      (started by the child)
"""

import os
import subprocess
import sys
import time

from study_transcriber.proc import contain_self

_SLEEP_SECONDS = 60


def sleep_forever() -> None:
    time.sleep(_SLEEP_SECONDS)


def sleeper() -> None:
    print(os.getpid(), flush=True)
    sleep_forever()


def start(mode: str) -> tuple[subprocess.Popen, str]:
    """Start another copy of this script in ``mode`` and return it with the first line it prints."""
    started = subprocess.Popen([sys.executable, __file__, mode], stdout=subprocess.PIPE, text=True)
    return started, started.stdout.readline().strip()


def child() -> None:
    _, grandchild_pid = start("sleep")
    print(os.getpid(), grandchild_pid, flush=True)
    sleep_forever()


def top() -> None:
    contain_self()
    _, pids = start("child")
    print(os.getpid(), pids, flush=True)
    sleep_forever()


if __name__ == "__main__":
    {"child": child, "sleep": sleeper}.get(sys.argv[1] if len(sys.argv) > 1 else "", top)()
