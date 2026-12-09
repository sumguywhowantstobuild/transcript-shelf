"""Deleting a note from a plain folder: to the Windows Recycle Bin, and only there (design D3, Rules "Deleting in a plain
folder"). Nothing in this module can delete a file for good, and it makes no git call.

**Why this call.** Microsoft's ``SHFileOperationW`` page says a delete goes to the Recycle Bin only with ``FOF_ALLOWUNDO``,
and that flag is "ignored" when the path is not fully qualified; the page for ``IFileOperation`` (the interface Microsoft
recommends over ``SHFileOperationW``) says the same of its own ``FOF_ALLOWUNDO``, and has ``FOFX_RECYCLEONDELETE`` ("send it
to the Recycle Bin rather than permanently deleting it"). Neither page says what happens when the drive's Recycle Bin is off or
too small, and ``TSF_DELETE_RECYCLE_IF_POSSIBLE`` ("Recycle on file delete, if possible") is a request, so no flag alone is
trusted. Three things refuse rather than delete for good, and a fourth tells the truth afterwards:

1. before the call, the drive's own settings (``_bin_will_take``), which stop it alone: a fixed drive with a letter; neither
   Windows' policy "Do not move deleted files to the Recycle Bin" (``NoRecycleFiles``, HKCU or HKLM) nor the drive's "Don't move
   files to the Recycle Bin" (``NukeOnDelete``); and the note no bigger than the drive's Recycle Bin (``MaxCapacity``, in MB). A
   setting that cannot be read refuses;
2. in the call, a progress sink whose ``PreDeleteItem`` returns an error unless the shell asks to recycle: Microsoft's page says
   an error there cancels "the delete operation and all subsequent operations pending";
3. in the call, ``FOF_WANTNUKEWARNING``, so a delete the shell would do for good that got past 1 and 2 shows Windows' own warning
   (which "partially overrides" ``FOF_NOCONFIRMATION``) instead of going ahead silently;
4. after the call, ``PostDeleteItem``'s ``psiNewlyCreated`` ("the deleted item, now in the Recycle Bin. If the item was fully
   deleted, this value is NULL"), ``GetAnyOperationsAborted`` and the file itself decide what the person is told: a note that
   is still there was not deleted, whatever the call said; a note that went with no item in the Recycle Bin is said to be
   "Deleted for good" (the one case no refusal above caught, for instance a "Yes" in Windows' own warning).

The real shell call is ``_shell_call``, looked up at call time (never bound as a default argument), so ``tests/conftest.py``
can replace it with one that fails any test that reaches it. It is made through ``ctypes`` with no new dependency: the table
positions of the shell's methods are the order of Microsoft's own header (``ShObjIdl_core.h``)."""

import contextlib
import ctypes
import functools
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from transcript_shelf.commit import NOT_DELETED_CHANGED, DeleteFacts, DeleteResult
from transcript_shelf.note import clean_line
from transcript_shelf.notetext import note_text
from transcript_shelf.repo import note_path

# What the operation is asked for (shellapi.h and ShObjIdl_core.h).
FOF_SILENT = 0x0004  # no progress box
FOF_NOCONFIRMATION = 0x0010  # our own question was the confirmation
FOF_ALLOWUNDO = 0x0040  # "Preserve undo information", which is what sends a delete to the Recycle Bin
FOF_NOERRORUI = 0x0400  # no error box of Windows' own; the answer says it
FOF_NO_CONNECTED_ELEMENTS = 0x2000  # only the one file
FOF_WANTNUKEWARNING = 0x4000  # a warning if the shell would destroy it instead of recycling it
FOFX_RECYCLEONDELETE = 0x00080000  # "send it to the Recycle Bin rather than permanently deleting it"
FOFX_EARLYFAILURE = 0x00100000  # stop at the first error
RECYCLE_FLAGS = (FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI | FOF_NO_CONNECTED_ELEMENTS
                 | FOF_WANTNUKEWARNING | FOFX_RECYCLEONDELETE | FOFX_EARLYFAILURE)
TSF_DELETE_RECYCLE_IF_POSSIBLE = 0x80  # what the shell passes to ``PreDeleteItem`` when it means to recycle
E_ABORT_SIGNED = 0x80004004 - (1 << 32)
E_FAIL_SIGNED = 0x80004005 - (1 << 32)
DRIVE_FIXED = 3

BIN_WORDS = ("Not deleted: the Recycle Bin on this drive is off or too small, and Transcript Shelf never deletes a note for "
             "good. Delete it yourself in File Explorer if you're sure.")
FAILED_WORDS = ("Not deleted: Windows could not move the note to the Recycle Bin, so nothing was changed. Try again in a "
                "moment.")
IN_THE_BIN = "It's in the Recycle Bin."
UNCONFIRMED_WORDS = ("Windows did not say it went to the Recycle Bin, so look there before counting on getting it back.")
FOR_GOOD_WORDS = "Deleted for good: Windows deleted {title} instead of moving it to the Recycle Bin."

POLICY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
VOLUME_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"


@dataclass(frozen=True)
class RecycleResult:
    ok: bool  # True: the note has left its folder
    message: str
    for_good: bool = False  # True: and it is not in the Recycle Bin (Windows deleted it, ``message`` says so in full)


@dataclass(frozen=True)
class ShellOutcome:
    """What the one shell call says happened: its result (negative is an error), whether anything was stopped, whether the
    sink refused, and whether the shell reported the item in the Recycle Bin."""

    hr: int
    aborted: bool
    refused: bool
    recycled: bool


# ---- the answer -------------------------------------------------------------------------------------------------------------

def to_recycle_bin(path: Path, title: str | None = None) -> RecycleResult:
    """Send the file at ``path`` to the Recycle Bin, or leave it where it is and say why. ``path`` must be fully qualified and
    a regular file (not a folder, not a link or junction); the caller has taken it through ``repo.note_path`` already.
    ``title`` (the file's name when not given) is what the words of a delete that went for good call the note."""
    target = _checked(path)
    if target is None:
        return RecycleResult(False, NOT_DELETED_CHANGED)
    if not _bin_will_take(target):
        return RecycleResult(False, BIN_WORDS)
    try:
        outcome = _shell_call(str(target), RECYCLE_FLAGS)  # (looked up now, so a test's guard is the one that answers)
    except Exception:  # the shell could not be reached, or said something unexpected: the file is looked at below
        outcome = ShellOutcome(E_FAIL_SIGNED, False, False, False)
    return _answer(target, outcome, title if title is not None else target.stem)


def _answer(target: Path, outcome: ShellOutcome, title: str) -> RecycleResult:
    if os.path.lexists(target):  # still there: nothing was deleted, whatever the call said
        return RecycleResult(False, BIN_WORDS if outcome.refused else FAILED_WORDS)
    if not outcome.recycled and outcome.hr < 0:  # gone, but the call itself errored: it may well be in the Recycle Bin
        return RecycleResult(True, UNCONFIRMED_WORDS)
    if not outcome.recycled:  # gone, and the shell gave no item in the Recycle Bin (psiNewlyCreated was NULL): said as it is
        return RecycleResult(True, FOR_GOOD_WORDS.format(title=title), True)
    if outcome.hr >= 0 and not outcome.aborted and not outcome.refused:
        return RecycleResult(True, IN_THE_BIN)
    return RecycleResult(True, UNCONFIRMED_WORDS)  # an item is in the Recycle Bin, but the call did not end cleanly


def _checked(path: Path) -> Path | None:
    """``path`` when it is fully qualified and names a regular file that is not a link or junction; else None."""
    try:
        if not path.is_absolute() or os.path.islink(path) or os.path.isjunction(path) or not path.is_file():
            return None
    except OSError:
        return None
    return path


# ---- the folder's own functions: the one way a note of a plain folder is deleted ------------------------------------------

def _note_in(repo: Path, rel: str) -> Path | None:
    """The note's final path: what ``note_path`` says (the shape, no link or junction, inside the folder), and then a regular
    file, checked now. Never built from a title."""
    path = note_path(repo, rel)
    return _checked(path) if path is not None else None


def _title(path: Path) -> str:
    """The note's title through the checker; a note the checker refuses (design D7) is known by its file name."""
    found = note_text(path)
    return (clean_line(found.title) if found is not None else "") or path.stem


def folder_facts(repo: Path, rel: str) -> DeleteFacts | str:
    """What the question before a delete says (read now), or the plain words of why the note cannot be deleted. Reads only."""
    path = _note_in(repo, rel)
    if path is None:
        return NOT_DELETED_CHANGED
    return DeleteFacts(_title(path), rel.partition("/")[0], "folder", False)


def delete_folder_note(repo: Path, rel: str) -> DeleteResult:
    """Delete one note of a plain folder on the person's say-so: to the Recycle Bin, never for good, and no git call."""
    path = _note_in(repo, rel)
    if path is None:
        return DeleteResult(False, NOT_DELETED_CHANGED)
    title = _title(path)
    sent = to_recycle_bin(path, title)
    if not sent.ok:
        return DeleteResult(False, sent.message)
    if sent.for_good:  # its words already say it was deleted, and how
        return DeleteResult(True, sent.message)
    return DeleteResult(True, f"Deleted: {title}. {sent.message}")


# ---- the drive's own settings (nothing here changes anything) ---------------------------------------------------------------

_DRIVE_LETTER = re.compile(r"([A-Za-z]):[\\/]")
_VOLUME_NAME = re.compile(r"\\\\\?\\Volume(\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\})\\")


def _bin_will_take(path: Path) -> bool:
    """Whether the Recycle Bin of the drive of ``path`` takes it, as far as Windows' own settings say. Refuses (False) for a
    drive with no letter (a share has no Recycle Bin of its own), for any drive that is not a fixed one, and whenever a
    setting cannot be read: it is never guessed."""
    found = _DRIVE_LETTER.match(str(path))
    if found is None:
        return False
    root = f"{found.group(1)}:\\"
    try:
        if _drive_type(root) != DRIVE_FIXED:
            return False
        volume = _volume_guid(root)
        if volume is None:
            return False
        for hive in ("HKCU", "HKLM"):
            if _read_dword(hive, POLICY_KEY, "NoRecycleFiles"):
                return False
        key = f"{VOLUME_KEY}\\{volume}"
        if _read_dword("HKCU", key, "NukeOnDelete"):
            return False
        capacity = _read_dword("HKCU", key, "MaxCapacity")  # in MB; absent means Windows' own default size
        if capacity is not None and path.stat().st_size > capacity * 1024 * 1024:
            return False
    except (OSError, ValueError):
        return False
    return True


def _drive_type(root: str) -> int:
    function = ctypes.WinDLL("kernel32").GetDriveTypeW
    function.argtypes = [ctypes.c_wchar_p]
    function.restype = ctypes.c_uint
    return function(root)


def _volume_guid(root: str) -> str | None:
    """The drive's volume name, ``{xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx}``, which names its settings; None when Windows has none."""
    function = ctypes.WinDLL("kernel32").GetVolumeNameForVolumeMountPointW
    function.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    function.restype = ctypes.c_int
    buffer = ctypes.create_unicode_buffer(64)
    if not function(root, buffer, len(buffer)):
        return None
    found = _VOLUME_NAME.fullmatch(buffer.value)
    return found.group(1) if found else None


def _read_dword(hive: str, subkey: str, name: str) -> int | None:
    """A registry DWORD of ``hive`` ("HKCU" or "HKLM"); None when the key or the value is absent. Anything else (no access, a
    value of another kind) is an ``OSError``, which refuses the delete."""
    import winreg

    root = {"HKCU": winreg.HKEY_CURRENT_USER, "HKLM": winreg.HKEY_LOCAL_MACHINE}[hive]
    try:
        with winreg.OpenKey(root, subkey) as key:
            value, kind = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None
    if kind != winreg.REG_DWORD:
        raise OSError(f"{name} is not a number")
    return int(value)


# ---- the shell's COM objects, through ctypes: the table positions are those of ShObjIdl_core.h ------------------------------

_CLSID_FILE_OPERATION = "3ad05575-8857-4850-9277-11b85bdb8e09"
_IID_FILE_OPERATION = "947aab5f-0a5c-4c13-b4d6-4bf7836fc9f8"
_IID_SINK = "04b0f1a7-9490-44bc-96e1-4296a31252e2"
_IID_SHELL_ITEM = "43826d1e-e718-42ee-bc55-a1e261c37bfe"
_IID_UNKNOWN = "00000000-0000-0000-c000-000000000046"
_RELEASE, _ADVISE, _UNADVISE, _SET_FLAGS, _DELETE_ITEM, _PERFORM, _ABORTED = 2, 3, 4, 5, 18, 21, 22  # IFileOperation (and Release)
_PRE_DELETE, _POST_DELETE = 11, 12  # IFileOperationProgressSink
_COINIT_APARTMENTTHREADED = 2


class _GUID(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]

    @classmethod
    def of(cls, text: str) -> "_GUID":
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


def _vcall(pointer: int, index: int, restype, argtypes: list, *args):
    """Call method ``index`` of the COM object at ``pointer``: the object's first word is the address of its table."""
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p))[0]
    function = ctypes.cast(table, ctypes.POINTER(ctypes.c_void_p))[index]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(function)(pointer, *args)


def _check(code: int, what: str) -> None:
    if code < 0:
        raise OSError(f"{what} failed: {code & 0xFFFFFFFF:#010x}")


def _asks_to_recycle(flags: int) -> bool:
    return bool(flags & TSF_DELETE_RECYCLE_IF_POSSIBLE)


@functools.cache
def _sink_table():
    """The progress sink's table of methods: each name with its prototype, in the header's order (``IUnknown`` first)."""
    wide, void, result, number = ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_long, ctypes.c_uint32
    make = ctypes.WINFUNCTYPE
    methods = [
        ("QueryInterface", make(result, void, void, ctypes.POINTER(void))),
        ("AddRef", make(ctypes.c_ulong, void)), ("Release", make(ctypes.c_ulong, void)),
        ("StartOperations", make(result, void)), ("FinishOperations", make(result, void, result)),
        ("PreRenameItem", make(result, void, number, void, wide)),
        ("PostRenameItem", make(result, void, number, void, wide, result, void)),
        ("PreMoveItem", make(result, void, number, void, void, wide)),
        ("PostMoveItem", make(result, void, number, void, void, wide, result, void)),
        ("PreCopyItem", make(result, void, number, void, void, wide)),
        ("PostCopyItem", make(result, void, number, void, void, wide, result, void)),
        ("PreDeleteItem", make(result, void, number, void)),
        ("PostDeleteItem", make(result, void, number, void, result, void)),
        ("PreNewItem", make(result, void, number, void, wide)),
        ("PostNewItem", make(result, void, number, void, wide, wide, number, result, void)),
        ("UpdateProgress", make(result, void, ctypes.c_uint, ctypes.c_uint)),
        ("ResetTimer", make(result, void)), ("PauseTimer", make(result, void)), ("ResumeTimer", make(result, void)),
    ]
    table = type("_SinkTable", (ctypes.Structure,), {"_fields_": [(name, proto) for name, proto in methods]})
    return methods, table


class _SinkObject(ctypes.Structure):
    _fields_ = [("table", ctypes.c_void_p)]


class _Sink:
    """The ``IFileOperationProgressSink`` the shell reports to. ``PreDeleteItem`` says no, which cancels the delete, unless the
    shell asks to recycle; ``PostDeleteItem`` notes whether the shell gave the item in the Recycle Bin. ``pointer`` is the
    object's address, which stays valid as long as this object does."""

    def __init__(self) -> None:
        self.refused = False
        self.recycled = False
        self._references = 1
        methods, table = _sink_table()
        callbacks = {"QueryInterface": self._query, "AddRef": self._add_ref, "Release": self._release,
                     "PreDeleteItem": self._pre_delete, "PostDeleteItem": self._post_delete}
        self._callbacks = [proto(callbacks.get(name, self._go_on)) for name, proto in methods]
        self._table = table(*self._callbacks)  # (the table holds the callbacks, and so do we)
        self._object = _SinkObject(ctypes.addressof(self._table))
        self.pointer = ctypes.addressof(self._object)

    @staticmethod
    def _go_on(this, *arguments) -> int:  # every method this operation has no say in
        return 0

    def _query(self, this, wanted, found) -> int:
        try:
            asked = uuid.UUID(bytes_le=ctypes.string_at(wanted, 16))
            if asked in (uuid.UUID(_IID_SINK), uuid.UUID(_IID_UNKNOWN)):
                found[0] = self.pointer
                self._references += 1
                return 0
        except Exception:
            pass
        found[0] = None
        return 0x80004002 - (1 << 32)  # E_NOINTERFACE

    def _add_ref(self, this) -> int:
        self._references += 1
        return self._references

    def _release(self, this) -> int:
        self._references -= 1  # (this object is owned by Python: it is never freed from here)
        return max(self._references, 0)

    def _pre_delete(self, this, flags, item) -> int:
        try:
            if _asks_to_recycle(flags):
                return 0
        except Exception:  # an exception in a callback would read as success: it must read as no
            pass
        self.refused = True
        return E_ABORT_SIGNED

    def _post_delete(self, this, flags, item, result, newly) -> int:
        self.recycled = result >= 0 and bool(newly)
        return 0


@contextlib.contextmanager
def _apartment():
    """A single-threaded apartment for this thread: the delete runs on a background thread, which has none. Microsoft: the
    ``IFileOperation`` interface "can only be applied in a single-threaded apartment" and "cannot be used for a multithreaded
    apartment", so a thread that already has COM in the other mode (``RPC_E_CHANGED_MODE``) is refused, not used."""
    function = ctypes.WinDLL("ole32").CoInitializeEx
    function.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    function.restype = ctypes.c_long
    code = function(None, _COINIT_APARTMENTTHREADED) & 0xFFFFFFFF
    if code not in (0, 1):  # S_OK, or S_FALSE (already in a single-threaded apartment)
        raise OSError(f"CoInitializeEx failed: {code:#010x}")
    try:
        yield
    finally:
        ctypes.WinDLL("ole32").CoUninitialize()


def _create(clsid: str, iid: str) -> int:
    function = ctypes.WinDLL("ole32").CoCreateInstance
    function.argtypes = [ctypes.POINTER(_GUID), ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_GUID),
                         ctypes.POINTER(ctypes.c_void_p)]
    function.restype = ctypes.c_long
    made = ctypes.c_void_p()
    _check(function(ctypes.byref(_GUID.of(clsid)), None, 1, ctypes.byref(_GUID.of(iid)), ctypes.byref(made)),  # 1: in this process
           "CoCreateInstance")
    return made.value


def _shell_item(path: str) -> int:
    function = ctypes.WinDLL("shell32").SHCreateItemFromParsingName
    function.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    function.restype = ctypes.c_long
    made = ctypes.c_void_p()
    _check(function(path, None, ctypes.byref(_GUID.of(_IID_SHELL_ITEM)), ctypes.byref(made)), "SHCreateItemFromParsingName")
    return made.value


class _Operation:
    """An ``IFileOperation`` with one delete queued and the sink attached. Nothing happens to the file until ``perform``."""

    def __init__(self, path: str, flags: int, sink: _Sink) -> None:
        self._operation: int | None = None
        self._item: int | None = None
        self._cookie: int | None = None
        self._sink = sink
        try:
            self._operation = _create(_CLSID_FILE_OPERATION, _IID_FILE_OPERATION)
            _check(_vcall(self._operation, _SET_FLAGS, ctypes.c_long, [ctypes.c_uint32], flags), "SetOperationFlags")
            cookie = ctypes.c_uint32()
            _check(_vcall(self._operation, _ADVISE, ctypes.c_long, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)],
                          sink.pointer, ctypes.byref(cookie)), "Advise")
            self._cookie = cookie.value
            self._item = _shell_item(path)
            _check(_vcall(self._operation, _DELETE_ITEM, ctypes.c_long, [ctypes.c_void_p, ctypes.c_void_p], self._item, None),
                   "DeleteItem")
        except BaseException:
            self.close()
            raise

    def perform(self) -> tuple[int, bool]:
        """Do it. The result, and whether anything was stopped (when that cannot be told, it is taken as stopped)."""
        assert self._operation is not None
        code = _vcall(self._operation, _PERFORM, ctypes.c_long, [])
        aborted = ctypes.c_int(1)
        told = _vcall(self._operation, _ABORTED, ctypes.c_long, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(aborted))
        return code, bool(aborted.value) or told < 0

    def close(self) -> None:
        if self._operation is not None and self._cookie is not None:
            _vcall(self._operation, _UNADVISE, ctypes.c_long, [ctypes.c_uint32], self._cookie)
            self._cookie = None
        for name in ("_item", "_operation"):
            pointer = getattr(self, name)
            if pointer is not None:
                _vcall(pointer, _RELEASE, ctypes.c_ulong, [])
                setattr(self, name, None)


def _queue_delete(path: str, flags: int, sink: _Sink) -> _Operation:
    return _Operation(path, flags, sink)


def _shell_call(path: str, flags: int) -> ShellOutcome:
    """THE real call: move the file at ``path`` (fully qualified) to the Recycle Bin with ``flags``, the sink watching. The
    only place a file is taken away; ``tests/conftest.py`` replaces this for every test but the one that runs on CI's runner."""
    sink = _Sink()
    with _apartment():
        operation = _queue_delete(path, flags, sink)
        try:
            code, aborted = operation.perform()
        finally:
            operation.close()
    return ShellOutcome(code, aborted, sink.refused, sink.recycled)
