"""The named mutex that tells the installer Transcriber is working.

Inno Setup's ``AppMutex`` makes setup and uninstall refuse while a mutex of this name exists. The window holds it from its
first moment (``app.hold_mutex``) and a running ``transcriber run`` holds it for as long as it works (``cli``), so an upgrade
or an uninstall never replaces the program's files underneath either of them. Creating a mutex that already exists opens it
(Windows still gives a handle), so neither the window nor a command is ever kept from starting by the other one holding it;
what keeps them apart is the tool lock, as before. ``packaging/version_info.py mutex`` reads ``APP_MUTEX`` from this file's
source for the build, so the installer and the program cannot name different mutexes. No Qt is loaded here: the command
uses it too.
"""

import ctypes
from ctypes import wintypes

# Not the lock or the pipe: those answer a second copy, this only has to exist.
APP_MUTEX = "study-transcriber-running"


def create_mutex(name: str) -> int | None:
    """Create (or open, when a copy already made it) the named mutex and return its handle, or None when Windows
    would not. Never raises: the mutex only lets the installer see that the app runs."""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        return kernel32.CreateMutexW(None, False, name) or None
    except Exception:
        return None


def close_mutex(handle: int | None) -> None:
    """Let go of a handle ``create_mutex`` gave (the mutex is gone once its last holder has). Nothing to let go of, or a
    handle Windows will not close, changes nothing. Never raises."""
    if not handle:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle(handle)
    except Exception:
        pass
