"""One copy at a time: a lock on the first byte of ``tool.lock`` in the working folder.

Windows drops the lock when the holding process ends, however it ends, so a crash never
leaves the tool locked out. The file itself stays; only the lock on it matters.
"""

import msvcrt
import os
import secrets
import stat
from pathlib import Path

COMMAND_MARK = "tool.lock.command"  # beside the lock: present while a command (``tshelf run``), not the window, holds it
# The mark's whole content; nothing else counts. A fixed format label, not the product's name: a mark written before the rename
# is still read as a mark.
MARK_TOKEN = b"study-transcriber: a transcriber command holds the lock\n"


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


def _is_mark(path: Path) -> bool:
    """Whether ``path`` is the tool's own mark: a plain file (not a link or any other redirection, looked at without following
    it) of exactly the token's size holding exactly the token. Nothing larger is read. Never raises."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or info.st_size != len(MARK_TOKEN)):
        return False
    try:
        with open(path, "rb") as handle:
            return handle.read(len(MARK_TOKEN) + 1) == MARK_TOKEN
    except OSError:
        return False


def mark_command(home: Path) -> None:
    """Say that a command holds the lock: the token written whole, then put in place in one step, only where nothing of that
    name is (a file the tool did not write is left as it is, and then the window simply asks the pipe as before). Raises
    OSError. The command writes it after it has the lock and clears it before it lets the lock go; a command that dies leaves
    it, and the window clears it the next time it takes the lock, so a stale mark never says more than "a command was here"."""
    path = home / COMMAND_MARK
    if os.path.lexists(path):
        return  # ours already (a stale one, still true now) or not ours: either way it is left alone
    temporary = home / f".{COMMAND_MARK}.{secrets.token_hex(6)}.tmp"
    try:
        temporary.write_bytes(MARK_TOKEN)
        try:
            os.rename(temporary, path)  # never replaces: a file that appeared meanwhile is kept
        except FileExistsError:
            temporary.unlink(missing_ok=True)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def clear_command_mark(home: Path) -> None:
    """Remove the mark, only when it is the tool's own (a folder, a link or a file the tool did not write is never touched).
    Never raises."""
    path = home / COMMAND_MARK
    try:
        if _is_mark(path):
            path.unlink()
    except OSError:
        pass


def command_holds(home: Path) -> bool:
    """Whether the tool's own mark is there, so a command holds the lock."""
    return _is_mark(home / COMMAND_MARK)
