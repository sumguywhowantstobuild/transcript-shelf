"""The uninstall's clean-up: what ``TranscriptShelf.exe --cleanup`` does before the installer removes the program files. It runs
from the windowed program (``__main__.py``), started in view, so the boxes below can be seen; the ``tshelf`` command does
not reach it.

``cleanup`` deletes by name, never by exclusion. It removes the laptop key from Credential Manager and, in the working folder,
only what the tool itself makes:

* the files named in ``TOOL_FILES``, and from the ``runs`` folder only the children the start-up sweep recognises as its own
  (``cleanup.is_run_folder_name``); anything else in ``runs`` stays and is named, and ``runs`` goes once it is empty;
* an ``engine`` folder the engine setup made (``engine_setup.is_ours``: its ownership marker, or the first setup's complete
  install; a manifest alone can be copied anywhere), and the same under ``ENGINE_PATH`` when the settings name another
  place (never when the settings cannot be read: then only ``<working folder>\\engine`` is looked at);
* ``engine.new`` and ``engine.old`` (beside each engine) only when they carry the ownership marker the engine setup writes;
* from ``captions`` only the marker, the ``<digits>.srt`` files and the store's own temporary files, and only when the folder
  carries the marker; anything else inside it is kept, and the folder goes only when nothing is left in it;
* a crash's leftovers (``_LEFTOVERS``) and a damaged line moved aside (``linestore.DAMAGED_NAME``: ``line.db.damaged-<stamp>``
  and its ``-wal`` and ``-shm``), only as plain files named in the exact shape their writers make.

Everything else stays and is named in the report, so a transcripts repo kept inside the working folder survives whether or
not the settings can be read. A link or junction is never followed: it is removed (as the link, never what it leads to) only
when it is itself one of the named items, and is otherwise kept. A folder is never removed when it is, or lies around, the
working folder or the transcripts folder. The working folder itself is removed only once it is empty.

Nothing raises out of ``cleanup``: a delete that fails is listed in ``failed``. ``main`` writes the report to
``%TEMP%\\transcript-shelf-uninstall.txt`` and shows one Windows message box only when something was kept or failed; while the
window or a command runs it asks Retry or Cancel instead. No Qt is loaded.
"""

import ctypes
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from study_transcriber import credential
from study_transcriber.captions_store import CAPTIONS_DIR
from study_transcriber.cleanup import is_run_folder_name
from study_transcriber.engine_setup import OWNED_MARKER, is_ours
from study_transcriber.linestore import DAMAGED_NAME
from study_transcriber.lock import COMMAND_MARK, Lock, acquire
from study_transcriber.repo import MARKER
from study_transcriber.settings import Settings, home_dir, load_settings

SETTINGS_FILE = "settings.env"
LOCK_FILE = "tool.lock"
# The files the tool makes in the working folder, by name. ``commit-failure.log`` is written by ``commit`` (``_LOG_NAME``);
# a test reads both names from their own modules, so a rename there cannot slip past here.
TOOL_FILES = (SETTINGS_FILE, "line.db", "line.db-wal", "line.db-shm", LOCK_FILE, COMMAND_MARK, "commit-failure.log",
              "yt-dlp.exe",
              # the tool's own records: the engine setup's kept logs (``engine_setup._keep_log``) and a library conversion that
              # was started and not finished (``setup_steps.CONVERSION_RECORD``)
              "engine-setup-pip.log", "engine-setup-self-check.log", "library-conversion.json")
RUNS_DIR = "runs"
ENGINE_DIR = "engine"
STAGING_SUFFIXES = (".new", ".old")
REPORT_NAME = "transcript-shelf-uninstall.txt"
BOX_TITLE = "Transcript Shelf"
KEY_PLACE = "Windows Credential Manager"  # the folder-like label the key is listed under when it cannot be removed
SHOWN_IN_BOX = 10  # paths a message box lists; the report file lists all of them

_CAPTION_NAME = re.compile(r"[0-9]+\.srt", re.ASCII)  # what ``captions_store`` names its files: <filing id>.srt
# What a crash leaves behind, in the exact shape each writer makes (``secrets.token_hex(6)`` is 12 lower-case hex digits,
# ``token_hex(8)`` 16, ``os.getpid()`` digits): the settings file's temporary copy (``settings._replace_file``), the lock's
# command mark (``lock.mark_command``), the conversion record's (``setup_steps``) and the yt-dlp download and its sums
# (``setup_steps.fetch_ytdlp``) in the working folder, and the captions store's temporary file in ``captions``
# (``captions_store._publish``). Each must match whole, and only a plain file with such a name goes.
_HEX12, _HEX16 = r"[0-9a-f]{12}", r"[0-9a-f]{16}"
_LEFTOVERS = re.compile(
    rf"\.settings\.env\.[0-9]+\.{_HEX12}\.tmp|\.tool\.lock\.command\.{_HEX12}\.tmp|\.library-conversion\.json\.{_HEX12}\.tmp"
    rf"|yt-dlp\.exe\.new-{_HEX12}|yt-dlp\.exe\.sums-{_HEX12}", re.ASCII)
_CAPTION_LEFTOVER = re.compile(rf"[0-9]+\.srt\.tmp-{_HEX16}", re.ASCII)
_MB_OK, _MB_ICONINFORMATION, _MB_SETFOREGROUND = 0x0, 0x40, 0x10000
_MB_RETRYCANCEL, _MB_ICONWARNING, _IDRETRY = 0x5, 0x30, 4

# While the window or a command holds the tool lock, the clean-up asks Retry or Cancel. The installer goes on removing the
# program files whatever this program answers, so Cancel says how to finish later: install again, then uninstall.
_FINISH_LATER = "To remove them later, install Transcript Shelf again and uninstall it."
STILL_RUNNING = ("Transcript Shelf looks to be still running (its window, or a tshelf command), or that could not be "
                 "checked. Close it, or wait for the command to finish, then choose Retry.\n\nCancel stops the clean-up "
                 "before it changes anything: its working folder ({home}) stays as it is, and so does a laptop key in "
                 "Windows Credential Manager (transcript-shelf/inbox-key), if one was saved. " + _FINISH_LATER)
STOPPED_RUNNING = ("Transcript Shelf's clean-up stopped before changing anything: Transcript Shelf looked to be still running (its "
                   "window, or a tshelf command), or that could not be checked. Its working folder ({home}) is left "
                   "as it was, and so is a laptop key in Windows Credential Manager (transcript-shelf/inbox-key), if one "
                   "was saved. " + _FINISH_LATER)
COULD_NOT_RUN = ("Transcript Shelf could not finish cleaning up its files. Some of them may still be on this laptop (the "
                 "transcript-shelf folder in your Local AppData folder), and so may the saved laptop key (the "
                 "transcript-shelf/inbox-key entry in Windows Credential Manager).")


@dataclass(frozen=True)
class CleanupReport:
    removed: tuple[Path, ...]  # what this call deleted (a link counts as itself)
    kept: tuple[Path, ...]  # what is left in place on purpose: not made by the tool, or not safe to remove
    failed: tuple[Path, ...]  # what should have gone and did not (a file in use, a refused delete); the key as a label path
    key_removed: bool  # a laptop key was stored and is gone now
    running: bool = False  # the window or a command held the tool lock: nothing was touched


class _Work:
    """What a clean-up has done so far, in the order it happened."""

    def __init__(self) -> None:
        self.removed: list[Path] = []
        self.kept: list[Path] = []
        self.failed: list[Path] = []

    def gone(self, path: Path) -> None:
        self.removed.append(path)

    def keep(self, path: Path) -> None:
        if path not in self.kept:
            self.kept.append(path)

    def fail(self, path: Path) -> None:
        if path not in self.failed:
            self.failed.append(path)

    def accounted(self, path: Path) -> bool:
        """``path`` is named already, or something inside it is (so it is not named a second time as an unknown)."""
        return any(known == path or known.is_relative_to(path) for known in (*self.kept, *self.failed))


# ---- looking at an entry without following it ---------------------------------------------------------------------------

def _is_link(path: Path) -> bool:
    return os.path.islink(path) or os.path.isjunction(path)


def _kind(path: Path) -> str:
    """``none`` (not there), ``link`` (a symbolic link or junction, whatever it leads to), ``file``, ``folder`` or ``other``,
    judged from the entry itself."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "none"
    except OSError:
        return "other"
    if _is_link(path):
        return "link"
    if stat.S_ISREG(info.st_mode):
        return "file"
    return "folder" if stat.S_ISDIR(info.st_mode) else "other"


def _plain_file(path: Path, single_name: bool = False) -> bool:
    """The entry itself is a regular file (not a link or junction). With ``single_name`` it also has no second name in the
    file system (a hard link would share its bytes with a file elsewhere), as the engine setup judges its own marker."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not _is_link(path) and (info.st_nlink <= 1 or not single_name)


# ---- deleting ----------------------------------------------------------------------------------------------------------------

def _writable_then_retry(function, path, error) -> None:
    os.chmod(path, stat.S_IWRITE)  # a read-only file would otherwise keep its folder from going
    function(path)


def _remove_link(path: Path) -> None:
    """The link itself, never what it leads to (a junction is a folder to ``rmdir``, a link to a file goes with ``unlink``)."""
    try:
        os.unlink(path)
    except OSError:
        os.rmdir(path)


def _remove_file(path: Path) -> None:
    try:
        os.unlink(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)


def _finish(work: _Work, path: Path, action: Callable[[], None]) -> None:
    """Run the delete ``action`` for ``path``: it is removed, or it failed (the error itself is never shown)."""
    try:
        action()
    except Exception:
        pass
    if os.path.lexists(path):
        work.fail(path)
    else:
        work.gone(path)


def _delete_named(work: _Work, path: Path) -> None:
    """A file the tool makes, or a link standing where one should be. A folder or anything else with that name is not the
    tool's: it stays and is named."""
    kind = _kind(path)
    if kind == "none":
        return
    if kind == "link":
        _finish(work, path, lambda: _remove_link(path))
    elif kind == "file":
        _finish(work, path, lambda: _remove_file(path))
    else:
        work.keep(path)


def _delete_tree(work: _Work, path: Path) -> None:
    _finish(work, path, lambda: shutil.rmtree(path, onexc=_writable_then_retry))


@dataclass(frozen=True)
class _Guard:
    """The places a deleted folder must never take with it, judged from the real places: ``around`` (the working folder,
    the transcripts folder) must not be the folder or lie inside it; ``within`` (the transcripts folder) must not hold it
    either, so a setting that points an engine into the library never reaches its notes."""

    around: tuple[Path, ...]
    within: tuple[Path, ...]


def _holds(folder: Path, guard: _Guard) -> bool:
    real = Path(os.path.realpath(folder))
    return (any(real == place or place.is_relative_to(real) for place in guard.around)
            or any(real.is_relative_to(place) for place in guard.within))


def _holds_library(folder: Path) -> bool:
    """A transcripts library (its marker file) lies somewhere inside ``folder``, looked for without entering links or
    junctions. True also when the look cannot finish, so a folder that cannot be checked is kept."""
    pending = [folder]
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.name.casefold() == MARKER.casefold():  # Windows names ignore case: so does this look
                        return True
                    if entry.is_dir(follow_symlinks=False) and not entry.is_symlink() and not entry.is_junction():
                        pending.append(Path(entry.path))
    except OSError:
        return True
    return False


def _delete_folder(work: _Work, folder: Path, guard: _Guard) -> None:
    if _holds(folder, guard) or _holds_library(folder):
        work.keep(folder)
    else:
        _delete_tree(work, folder)


# ---- the parts -----------------------------------------------------------------------------------------------------------------

def _clean_runs(work: _Work, runs: Path, guard: _Guard) -> None:
    """The children of ``runs`` the start-up sweep would recognise as the tool's own (``cleanup.is_run_folder_name``: a folder,
    or a link taken as the link), each through the same guards as any folder; everything else in it stays and is named, and
    ``runs`` itself goes only once nothing is left in it (end-of-plan review: deleted by name, as the sweep does)."""
    kind = _kind(runs)
    if kind == "none":
        return
    if kind == "link":
        _finish(work, runs, lambda: _remove_link(runs))  # the link goes, its target is never entered
        return
    if kind != "folder":
        work.keep(runs)
        return
    try:
        with os.scandir(runs) as entries:
            names = sorted(entry.name for entry in entries)
    except OSError:
        work.keep(runs)  # a folder that cannot be looked through is kept whole
        return
    for name in names:
        child = runs / name
        child_kind = _kind(child)
        if is_run_folder_name(name) and child_kind == "link":
            _finish(work, child, lambda child=child: _remove_link(child))
        elif is_run_folder_name(name) and child_kind == "folder":
            _delete_folder(work, child, guard)
        else:
            work.keep(child)  # not a name the tool gives a run folder, or not a folder: not ours
    try:
        with os.scandir(runs) as entries:
            empty = next(entries, None) is None
    except OSError:
        work.fail(runs)
        return
    if empty:
        _finish(work, runs, lambda: os.rmdir(runs))


def _clean_engine(work: _Work, engine: Path, guard: _Guard) -> None:
    """``engine`` only when it is a real folder the engine setup made (the same test the setup uses before it replaces or
    removes one); ``engine.new`` and ``engine.old`` beside it only when they carry the ownership marker (a plain file with
    no other name)."""
    if _kind(engine) == "folder" and is_ours(engine):
        _delete_folder(work, engine, guard)
    elif _kind(engine) != "none":
        work.keep(engine)
    for suffix in STAGING_SUFFIXES:
        staging = engine.with_name(engine.name + suffix)
        kind = _kind(staging)
        if kind == "none":
            continue
        if kind == "folder" and _plain_file(staging / OWNED_MARKER, single_name=True):
            _delete_folder(work, staging, guard)
        else:
            work.keep(staging)


def _clean_captions(work: _Work, folder: Path) -> None:
    kind = _kind(folder)
    if kind == "none":
        return
    if kind != "folder" or not _plain_file(folder / OWNED_MARKER, single_name=True):
        work.keep(folder)  # not marked as the tool's own: whatever is in it is somebody's
        return
    with os.scandir(folder) as entries:
        names = sorted(entry.name for entry in entries)
    for name in names:
        child = folder / name
        if name == OWNED_MARKER:
            continue  # last, below
        if _CAPTION_NAME.fullmatch(name) and _kind(child) in ("file", "link"):
            _delete_named(work, child)
        elif _CAPTION_LEFTOVER.fullmatch(name) and _kind(child) == "file":
            _delete_named(work, child)
        else:
            work.keep(child)
    if any(failed.parent == folder for failed in work.failed):
        return  # a caption that would not go (in use): the marker stays, so a later clean-up still knows the folder
    _delete_named(work, folder / OWNED_MARKER)
    with os.scandir(folder) as entries:
        empty = next(entries, None) is None
    if empty:
        _finish(work, folder, lambda: os.rmdir(folder))


KEY_CHECKS = 20  # Windows' store was seen to keep an entry after a delete (tests/conftest.py): the delete is repeated
KEY_PAUSE = 0.05  # seconds between two tries


def _remove_key(work: _Work) -> bool:
    """The laptop key, confirmed gone by looking again (the delete is repeated a few times when the entry is still there).
    A key that cannot be removed, or cannot be seen to be gone, is listed under a label path, so the person is told to
    remove it by hand."""
    removed = False
    try:
        for _ in range(KEY_CHECKS):
            removed = credential.delete() or removed
            if not credential.exists():
                return removed
            time.sleep(KEY_PAUSE)
    except Exception:
        pass
    work.fail(Path(KEY_PLACE) / credential.target())
    return False


def _settings(read_settings: Callable[[], Settings | None]) -> Settings | None:
    try:
        found = read_settings()
    except Exception:
        return None
    return found if isinstance(found, Settings) else None


def _clean_home(work: _Work, home: Path, settings: Settings | None, release: Callable[[], None]) -> None:
    """``release`` lets go of the tool lock this clean-up holds, just before ``tool.lock`` itself is deleted."""
    kind = _kind(home)
    if kind == "none":
        return
    if kind != "folder":  # a link (never entered) or something that is not a folder
        work.keep(home)
        return
    around = [Path(os.path.realpath(home))]
    within = []
    if settings is not None:
        transcripts = Path(os.path.realpath(settings.transcripts))
        around.append(transcripts)
        within.append(transcripts)
    guard = _Guard(tuple(around), tuple(within))
    # settings.env goes only after the engines (it names an engine kept elsewhere, needed by a later try when that one
    # would not go); tool.lock only once the lock on it is let go.
    for name in TOOL_FILES:
        if name not in (SETTINGS_FILE, LOCK_FILE):
            _delete_named(work, home / name)
    try:
        with os.scandir(home) as entries:
            names = sorted(entry.name for entry in entries)
        for name in names:
            # a link or folder so named is not ours; the moved-aside damaged line (``linestore``'s own name) is the tool's
            if (_LEFTOVERS.fullmatch(name) or DAMAGED_NAME.fullmatch(name)) and _kind(home / name) == "file":
                _delete_named(work, home / name)
    except OSError:
        work.fail(home)
    _clean_runs(work, home / RUNS_DIR, guard)
    engines = [home / ENGINE_DIR]
    if settings is not None and os.path.normcase(os.path.abspath(settings.engine)) != os.path.normcase(os.path.abspath(engines[0])):
        engines.append(Path(settings.engine))
    for engine in engines:
        try:
            _clean_engine(work, engine, guard)
        except Exception:
            work.fail(engine)
    try:
        _clean_captions(work, home / CAPTIONS_DIR)
    except Exception:
        work.fail(home / CAPTIONS_DIR)
    if not any(failed == engine or failed.is_relative_to(engine) for engine in engines[1:] for failed in work.failed):
        _delete_named(work, home / SETTINGS_FILE)
    else:
        work.keep(home / SETTINGS_FILE)
    release()
    _delete_named(work, home / LOCK_FILE)
    try:
        with os.scandir(home) as entries:
            left = sorted(entry.name for entry in entries)
    except OSError:
        work.fail(home)
        return
    for name in left:
        if not work.accounted(home / name):
            work.keep(home / name)  # not a name of ours: it stays, and is said
    if not left:
        _finish(work, home, lambda: os.rmdir(home))


def _take_lock(home: Path) -> tuple[bool, Lock | None]:
    """(busy, lock): the tool lock taken for the clean-up, or busy when the window or a ``tshelf`` command holds it,
    or when the lock cannot be looked at (then nobody can say the tool is not running, so nothing is touched). No working
    folder is not busy: nothing runs from there; one that cannot be looked at is (it may be in use)."""
    kind = _kind(home)
    if kind == "other":
        return True, None
    if kind != "folder":
        return False, None
    try:
        lock = acquire(home)
    except OSError:
        return True, None
    return lock is None, lock


def cleanup(home: Path, read_settings: Callable[[], Settings | None]) -> CleanupReport:
    """Remove the laptop key and what the tool made in ``home`` (see the module text), and report what went, what stayed and what
    would not go. ``read_settings`` gives the settings, or None when they are missing or unreadable (then only
    ``<home>\\engine`` is looked at). While the window or a ``tshelf`` command runs (it holds the tool lock), nothing
    at all is touched and the report says so (``running``). Never raises."""
    home = Path(home)
    lock_was_there = os.path.lexists(home / LOCK_FILE)  # taking the lock makes the file; one made here is not reported
    busy, lock = _take_lock(home)
    if busy:
        return CleanupReport((), (), (), False, running=True)
    held = [lock]

    def release() -> None:
        if held[0] is not None:
            try:
                held[0].release()
            except OSError:
                pass
            held[0] = None

    work = _Work()
    try:
        key_removed = _remove_key(work)
        try:
            _clean_home(work, home, _settings(read_settings), release)
        except Exception:
            work.fail(home)
    finally:
        release()
    removed = tuple(path for path in work.removed if lock_was_there or path != home / LOCK_FILE)
    return CleanupReport(removed, tuple(work.kept), tuple(work.failed), key_removed)


# ---- the report and the box ------------------------------------------------------------------------------------------------------

def _listing(title: str, paths: tuple[Path, ...], limit: int | None = None) -> list[str]:
    if not paths:
        return []
    shown = paths if limit is None else paths[:limit]
    lines = [f"{title}"] + [f"  {path}" for path in shown]
    if len(shown) < len(paths):
        lines.append(f"  and {len(paths) - len(shown)} more")
    return lines


def _report_text(report: CleanupReport) -> str:
    key_label = Path(KEY_PLACE) / credential.target()
    if report.key_removed:
        key = "removed"
    elif key_label in report.failed:
        key = "could not be removed (remove it in Windows Credential Manager)"
    else:
        key = "none was stored"
    lines = ["Transcript Shelf clean-up report", "", f"Laptop key: {key}", ""]
    lines += _listing(f"Removed ({len(report.removed)}):", report.removed) or ["Removed: nothing"]
    lines += ["", *(_listing(f"Kept ({len(report.kept)}), not made by Transcript Shelf or not safe to remove:", report.kept)
                    or ["Kept: nothing"])]
    lines += ["", *(_listing(f"Could not remove ({len(report.failed)}):", report.failed) or ["Could not remove: nothing"])]
    return "\n".join(lines) + "\n"


def _box_text(report: CleanupReport, report_path: Path) -> str:
    lines = ["Transcript Shelf was cleaned up, but some things were left in place.", ""]
    for title, paths in (("Kept:", report.kept), ("Could not remove:", report.failed)):
        lines += [*_listing(title, paths, SHOWN_IN_BOX), ""] if paths else []
    lines.append(f"The full list is in {report_path}")
    return "\n".join(lines)


def _report_path() -> Path:
    """``%TEMP%\\transcript-shelf-uninstall.txt``, with the folder by its long name: %TEMP% often holds the account's short 8.3
    name (``C:\\Users\\TRANSC~1``), which the box would show (Ariel's walk, 2026-12-02). As given when it has none (a
    folder that is not there)."""
    folder = os.environ.get("TEMP") or tempfile.gettempdir()
    buffer = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.kernel32.GetLongPathNameW(folder, buffer, len(buffer)):
        folder = buffer.value
    return Path(folder) / REPORT_NAME


def _write_report(path: Path, text: str) -> None:
    try:
        path.write_text(text, encoding="utf-8")
    except OSError:
        pass  # the box (when there is one) still says what matters; a report that cannot be written changes nothing else


def _user32():
    dll = ctypes.WinDLL("user32", use_last_error=True)
    dll.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    dll.MessageBoxW.restype = ctypes.c_int
    return dll


def _message_box(text: str) -> None:
    """One Windows message box with an OK button (no Qt). Never raises: a box that cannot be shown changes nothing else."""
    try:
        _user32().MessageBoxW(None, text, BOX_TITLE, _MB_OK | _MB_ICONINFORMATION | _MB_SETFOREGROUND)
    except Exception:
        pass


def _retry_box(text: str) -> bool:
    """A Windows Retry/Cancel box (no Qt): True only when Retry was chosen. Never raises: a box that cannot be shown counts
    as Cancel, so the clean-up never waits on a box nobody saw."""
    try:
        flags = _MB_RETRYCANCEL | _MB_ICONWARNING | _MB_SETFOREGROUND
        return _user32().MessageBoxW(None, text, BOX_TITLE, flags) == _IDRETRY
    except Exception:
        return False


def _read_settings(home: Path) -> Settings | None:
    """The settings, or None when the file cannot be read (a problem with it, or any fault): the clean-up never stops for it."""
    try:
        return load_settings(home, os.environ)
    except Exception:
        return None


def main(argv: list[str]) -> int:
    """Clean up the working folder (``TRANSCRIPT_SHELF_HOME`` when set, else ``%LOCALAPPDATA%\\transcript-shelf``), write the
    report to ``%TEMP%\\transcript-shelf-uninstall.txt`` and show one message box only when something was kept or failed. While
    the window or a command holds the tool lock, a Retry/Cancel box asks until the lock is free or Cancel is chosen. 0 when
    the clean-up ran (kept items included), 1 when it could not run or was cancelled (a box says so)."""
    if argv:
        return 1  # nothing is asked of this program but the clean-up itself
    path = _report_path()
    try:
        home = home_dir(os.environ)
        report = cleanup(home, lambda: _read_settings(home))
        while report.running and _retry_box(STILL_RUNNING.format(home=home)):
            report = cleanup(home, lambda: _read_settings(home))
    except Exception:
        _write_report(path, COULD_NOT_RUN + "\n")
        _message_box(f"{COULD_NOT_RUN}\n\nThe full list is in {path}")
        return 1
    if report.running:  # Cancel: the box already said what stays and how to finish; the note keeps it
        _write_report(path, STOPPED_RUNNING.format(home=home) + "\n")
        return 1
    _write_report(path, _report_text(report))
    if report.kept or report.failed:
        _message_box(_box_text(report, path))
    return 0
