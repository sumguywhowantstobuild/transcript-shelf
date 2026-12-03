"""The two ways a test gets a laptop-key store.

Most tests get ``MemoryStore``: the three low-level calls of ``credential`` (``_write``, ``_read``, ``_delete``) are replaced
by a dictionary, so ``save`` (its read-back and retries), ``load``, ``exists`` and ``delete`` all still run, only Windows is
left out. Windows' own store was seen to roll an entry back or lose it a moment after a write that had read back correctly
when several test processes used it at once, which made the parallel run fail about one time in ten.

The few tests marked ``real_store`` use Windows' own store (under their per-test name) and hold ``RealStoreLock`` for the
whole test, so no two test processes are in the real store at the same moment.
"""

import ctypes
import threading
from ctypes import wintypes

# Not renamed with the app: every checkout of the project on this account (an older one included) must take this same lock,
# because they all use the one Windows Credential Manager, which loses or rolls back entries under overlapping use.
LOCK_NAME = "Local\\study-transcriber-tests-real-credential-store"
_WAIT_OBJECT_0 = 0
_WAIT_ABANDONED = 0x80  # the process that held it ended: the lock is ours all the same
_WAIT_TIMEOUT = 0x102

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.WaitForSingleObject.restype = wintypes.DWORD
_kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
_kernel32.ReleaseMutex.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


class RealBackendRefused(Exception):
    """A call reached Windows' own store for a name that is not the active ``real_store`` test's. Carries no key."""


class BackendGuard:
    """Fail-closed cover over the real ``_write``, ``_read`` and ``_delete`` of ``credential``, put on once when the test
    process starts and never taken off. Windows' store is reached only for ``allowed`` (the exact per-test name of the test
    running now, and only when it is marked ``real_store``); the production names and every other name are refused, and
    each refusal is recorded in ``refused``. So nothing that outlives its test (a held-up key check, a late callback) can
    read, overwrite or delete the laptop key or another test's entry, whatever monkeypatches are in place at that moment."""

    def __init__(self, module) -> None:
        self.allowed: str | None = None
        self.refused: list[tuple[str, str]] = []
        self.real = (module._write, module._read, module._delete)
        self.guarded = tuple(self._cover(kind, call) for kind, call in zip(("write", "read", "delete"), self.real))
        module._write, module._read, module._delete = self.guarded

    def _cover(self, kind: str, call):
        def guarded(name, *args, **kwargs):
            if name != self.allowed or name in NEVER_ALLOWED:
                self.refused.append((kind, name))
                raise RealBackendRefused(f"a {kind} of {name!r} was refused: the real store is only for the active real_store test")
            return call(name, *args, **kwargs)

        return guarded


PRODUCTION_TARGET = "transcript-shelf/inbox-key"  # the name credential.PRODUCTION_TARGET holds; never allowed here
# The target of the builds before the rename: a laptop key saved by one sits there until it is moved by hand, so no test may
# reach it either.
OLD_PRODUCTION_TARGET = "study-transcriber/inbox-key"
NEVER_ALLOWED = (PRODUCTION_TARGET, OLD_PRODUCTION_TARGET)
GUARD: BackendGuard | None = None


def install_guard() -> BackendGuard:
    """Put the guard over the real backend of ``credential`` (once per process; the same guard on a second call)."""
    global GUARD
    if GUARD is None:
        from study_transcriber import credential

        assert credential.PRODUCTION_TARGET == PRODUCTION_TARGET
        GUARD = BackendGuard(credential)
    return GUARD


class MemoryStore:
    """A stand-in for the Windows calls, with their signatures: ``write(name, buffer)`` is True when kept, ``read`` is the
    bytes (empty when ``with_secret`` is False) or None, ``delete`` is True when something was removed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._blobs: dict[str, bytes] = {}

    def write(self, name: str, buffer) -> bool:
        with self._lock:
            self._blobs[name] = bytes(buffer)  # copied now: the caller clears its buffer afterwards
        return True

    def read(self, name: str, with_secret: bool = True) -> bytes | None:
        with self._lock:
            blob = self._blobs.get(name)
        if blob is None:
            return None
        return blob if with_secret else b""

    def delete(self, name: str) -> bool:
        with self._lock:
            return self._blobs.pop(name, None) is not None


class RealStoreLock:
    """A named mutex shared by every test process. Taken in the thread that runs the test and given back there."""

    def __init__(self) -> None:
        self._handle = _kernel32.CreateMutexW(None, False, LOCK_NAME)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def acquire(self, seconds: float = 120.0) -> None:
        got = _kernel32.WaitForSingleObject(self._handle, int(seconds * 1000))
        if got not in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
            raise TimeoutError("another test process held the real Credential Manager lock for too long")

    def release(self) -> None:
        _kernel32.ReleaseMutex(self._handle)
        _kernel32.CloseHandle(self._handle)
        self._handle = None


def lock_is_held_by_another_thread() -> bool:
    """True when, seen from a thread that is not this one, the lock cannot be taken right now (this thread holds it)."""
    answer: list[bool] = []

    def look() -> None:
        handle = _kernel32.CreateMutexW(None, False, LOCK_NAME)
        got = _kernel32.WaitForSingleObject(handle, 0)
        if got in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
            _kernel32.ReleaseMutex(handle)
        answer.append(got == _WAIT_TIMEOUT)
        _kernel32.CloseHandle(handle)

    thread = threading.Thread(target=look)
    thread.start()
    thread.join(10)
    assert len(answer) == 1, "the look did not finish"
    return answer[0]
