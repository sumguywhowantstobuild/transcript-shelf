"""The laptop key, kept only in Windows Credential Manager.

One generic credential, target ``study-transcriber/inbox-key``, persisted on this machine only
(``CRED_PERSIST_LOCAL_MACHINE``: it never roams to another computer). The secret is written, read and removed through
``CredWriteW``, ``CredReadW``, ``CredFree`` and ``CredDeleteW`` with ``ctypes``; nothing else in the tool stores it, and
nothing but ``net`` ever sends it. It is never part of an error: every failure here is a fixed sentence.

Tests never touch the real target: every function asks ``target()`` for the name, and the test suite swaps that one
function for a per-test name (``tests/conftest.py``).
"""

import ctypes
import time
from ctypes import wintypes

PRODUCTION_TARGET = "study-transcriber/inbox-key"
SAVE_FAILED = "The laptop key could not be saved on this laptop."
READ_FAILED = "The laptop key could not be read from this laptop."
DELETE_FAILED = "The laptop key could not be removed from this laptop."

_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168
_MAX_BLOB_BYTES = 5 * 512  # CRED_MAX_CREDENTIAL_BLOB_SIZE
_ATTEMPTS = 5
_RETRY_SECONDS = 0.05  # the wait after the first failed attempt; each next one waits longer
_USER_NAME = "study-transcriber"


class CredentialError(Exception):
    """Credential Manager could not do what was asked. The message is a fixed sentence and never holds the key."""


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR), ("LastWritten", _FILETIME), ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_advapi32.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), wintypes.DWORD]
_advapi32.CredWriteW.restype = wintypes.BOOL
_advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
_advapi32.CredReadW.restype = wintypes.BOOL
_advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
_advapi32.CredDeleteW.restype = wintypes.BOOL
_advapi32.CredFree.argtypes = [ctypes.c_void_p]
_advapi32.CredFree.restype = None


def target() -> str:
    """The Credential Manager name the key lives under."""
    return PRODUCTION_TARGET


def save(secret: str) -> None:
    """Store ``secret``, replacing any key already stored. The buffer the secret was copied into for the call is
    cleared afterwards (the Python string itself cannot be)."""
    if not isinstance(secret, str) or not secret:
        raise ValueError("a key is some text and is not empty")
    data = secret.encode("utf-16-le")
    if len(data) > _MAX_BLOB_BYTES:
        raise CredentialError(SAVE_FAILED) from None
    buffer = ctypes.create_string_buffer(data, len(data))
    try:
        # Credential Manager can drop a write (or refuse one) when several programs use it at once, so a save counts
        # only when the key reads back as written; it is tried again a few times, and then it is an error, never a key
        # that was said to be saved and is not.
        for attempt in range(_ATTEMPTS):
            if _write(target(), buffer) and _stored_as(data):
                return
            if attempt + 1 < _ATTEMPTS:
                time.sleep(_RETRY_SECONDS * (attempt + 1))
    finally:
        _clear(buffer)
    raise CredentialError(SAVE_FAILED) from None


def load() -> str | None:
    """The stored key, or None when there is none."""
    try:
        blob = _read(target())
    except OSError:
        raise CredentialError(READ_FAILED) from None
    if blob is None:
        return None
    try:
        return blob.decode("utf-16-le")
    except UnicodeDecodeError:
        raise CredentialError(READ_FAILED) from None


def exists() -> bool:
    """Whether a key is stored, without bringing it into this program."""
    try:
        return _read(target(), with_secret=False) is not None
    except OSError:
        raise CredentialError(READ_FAILED) from None


def delete() -> bool:
    """Remove the stored key. True when one was removed, False when there was none."""
    try:
        return _delete(target())
    except OSError:
        raise CredentialError(DELETE_FAILED) from None


def _stored_as(data: bytes) -> bool:
    try:
        return _read(target()) == data
    except OSError:
        return False


def _write(name: str, buffer) -> bool:
    credential = _CREDENTIAL()
    credential.Type = _CRED_TYPE_GENERIC
    credential.TargetName = name
    credential.UserName = _USER_NAME
    credential.Persist = _CRED_PERSIST_LOCAL_MACHINE
    credential.CredentialBlobSize = len(buffer)
    credential.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
    return bool(_advapi32.CredWriteW(ctypes.byref(credential), 0))


def _read(name: str, with_secret: bool = True) -> bytes | None:
    """The secret's bytes (empty when ``with_secret`` is False), None when nothing is stored. OSError for any other
    failure."""
    found = ctypes.POINTER(_CREDENTIAL)()
    if not _advapi32.CredReadW(name, _CRED_TYPE_GENERIC, 0, ctypes.byref(found)):
        code = ctypes.get_last_error()
        if code == _ERROR_NOT_FOUND:
            return None
        raise ctypes.WinError(code)
    try:
        record = found.contents
        if not with_secret:
            return b""
        return ctypes.string_at(record.CredentialBlob, record.CredentialBlobSize)
    finally:
        _advapi32.CredFree(found)


def _delete(name: str) -> bool:
    if _advapi32.CredDeleteW(name, _CRED_TYPE_GENERIC, 0):
        return True
    code = ctypes.get_last_error()
    if code == _ERROR_NOT_FOUND:
        return False
    raise ctypes.WinError(code)


def _clear(buffer) -> None:
    ctypes.memset(buffer, 0, len(buffer))
