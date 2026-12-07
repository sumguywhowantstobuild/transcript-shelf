"""Opens one thing in the person's own app: a note, a folder, an ``obsidian://`` or ``https://`` address.

``proc.open_outside`` starts this module as its own program, outside the tool's job object, so the app it opens is
not closed when the tool quits. It uses the standard library only (no Qt, no other module of the tool), so it starts
at once and a frozen build can run it from the same executable (``--open-outside``).

What may be opened is an allow-list: an address of a known scheme made of printable ASCII, an existing folder, or an
existing ``.md`` file, each on a local drive. Everything else is refused, here and again in the helper, because the
target is built from outside text (a note path from a title, an address from a site).
"""

import ctypes
import re
import sys
from ctypes import wintypes
from pathlib import Path

_MAX_ADDRESS = 2048
# https:// or obsidian://, then one or more printable ASCII characters (no whitespace, no control characters, no
# non-ASCII). The scheme comes first, so the target never starts with "-". re.ASCII keeps the case-insensitive match
# to ASCII letters. The pattern is linear, so a long target cannot make it hang.
_ADDRESS = re.compile(r"(?:https|obsidian)://[\x21-\x7e]+", re.IGNORECASE | re.ASCII)
# A local drive path: a drive letter and a root, then no further colon (a stream name), no wildcard and no control
# character. A network share (\\host\...) and a device path (\\?\ or \\.\) do not match.
_LOCAL_PATH = re.compile(r"[A-Za-z]:[\\/][^:*?\"<>|\x00-\x1f]*", re.ASCII)
_NOTE_SUFFIXES = (".md", ".MD")

_SEE_MASK_NOASYNC = 0x00000100  # the call finishes before the helper exits; no FLAG_NO_UI, so Windows speaks (below)
_SW_SHOWNORMAL = 1
_COINIT_APARTMENTTHREADED = 0x2
_COINIT_DISABLE_OLE1DDE = 0x4


def allowed(target: str | Path) -> bool:
    """True for an https:// or obsidian:// address, an absolute existing folder or an absolute existing ``.md``
    file on a local drive; False for everything else (a relative path, an .exe, a file:// address, a network path,
    an address starting with ``-``)."""
    if isinstance(target, str) and _ADDRESS.fullmatch(target) is not None:
        return len(target) <= _MAX_ADDRESS
    text = str(target)
    if _LOCAL_PATH.fullmatch(text) is None:
        return False
    try:
        path = Path(text)
        if path.is_dir():
            return True
        return path.suffix in _NOTE_SUFFIXES and path.is_file()
    except (OSError, ValueError):
        return False


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", ctypes.c_ulong),
        ("hwnd", ctypes.c_void_p),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.c_void_p),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", ctypes.c_void_p),
        ("hProcess", ctypes.c_void_p),
    ]


def _shell_open(target: str) -> bool:
    """``ShellExecuteExW`` with the verb ``open``, waiting for the shell's answer. Windows tells the person itself
    when it cannot open the target: its "How do you want to open this file?" picker for a file with no app, its own
    error box for any other failure (the helper is a background program the tool does not wait for, so this is the
    only place the person can hear it). True when Windows handed the target to an app."""
    ole32 = ctypes.WinDLL("ole32")
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    ready = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED | _COINIT_DISABLE_OLE1DDE) >= 0
    try:
        info = _ShellExecuteInfo()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = _SEE_MASK_NOASYNC
        info.lpVerb = "open"
        info.lpFile = target
        info.nShow = _SW_SHOWNORMAL
        return bool(shell32.ShellExecuteExW(ctypes.byref(info)))
    finally:
        if ready:
            ole32.CoUninitialize()


def main(argv: list[str]) -> int:
    """``["--", target]``: open the target if it is allowed. 0 when it opened, 1 otherwise. Prints nothing (a target
    Windows cannot open is explained by Windows' own box, see ``_shell_open``; a refused one never reaches it)."""
    if len(argv) != 2 or argv[0] != "--" or not allowed(argv[1]):
        return 1
    return 0 if _shell_open(argv[1]) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
