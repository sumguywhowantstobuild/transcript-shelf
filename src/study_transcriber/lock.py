"""One copy at a time: a lock on the first byte of ``tool.lock`` in the working folder.

Windows drops the lock when the holding process ends, however it ends, so a crash never
leaves the tool locked out. The file itself stays; only the lock on it matters.
"""

import msvcrt
import os
from pathlib import Path


class Lock:
    """The held lock. Keep it alive for as long as the tool runs."""

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def release(self) -> None:
        os.lseek(self._fd, 0, os.SEEK_SET)
        msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
        os.close(self._fd)


def acquire(home: Path) -> Lock | None:
    """Take the lock, or return None when another copy holds it."""
    fd = os.open(home / "tool.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError:
        os.close(fd)
        return None
    return Lock(fd)
