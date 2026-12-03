"""Setting up the speech engine: pinned downloads, a standalone Python with the engine's packages, NVIDIA's cuBLAS and
the Whisper model, made in ``engine.new`` and swapped into ``engine`` only after the engine has passed its own check.

The setup deletes only folders it made itself (they carry a marker file), never replaces an ``engine`` it did not set
up, and refuses any download whose size or SHA-256 differs from its pin. ``python -m study_transcriber.engine_setup``
runs it by hand; the first-setup screen (a later task) calls ``setup_engine`` directly.

An engine is made for one device, ``gpu`` (the graphics card, with NVIDIA's cuBLAS) or ``cpu`` (the processor, which needs no
cuBLAS), and its manifest says which. ``switch_device`` changes an engine that works into the other kind without ever
leaving the person without one: the new engine is set up and checked in ``engine.new`` while the working one stays in place,
swapped in with the old one kept as ``engine.old``, the setting written, the worker told, and only then the old one
removed (design 2026-11-20, section 4).
"""

import argparse
import hashlib
import json
import os
import shutil
import stat
import string
import sys
import tarfile
import time
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from . import lock as tool_lock
from . import net, proc, resources, settings
from .proc import contain_self

SETUP_VERSION = 2  # a version-2 manifest names its device; version 1 (no device, the cuBLAS files) is the graphics card's
LEGACY_VERSION = 1
OWNED_MARKER = ".study-transcriber-owned"  # a fixed format label, not the product's name: folders made before the rename carry it
MANIFEST = "engine.json"
SELF_CHECK_SECONDS = 300

# What must be free on the engine's drive at the setup's peak (design 2026-11-20, section 4), for one device: the downloads,
# the unpacked Python and packages, and the staging copy kept until the swap (the model, and for the graphics card the
# unpacked cuBLAS), with a margin; rounded up to whole gigabytes. The sizes are the engine design's measured ones (281 MB,
# 735 MB, 461 MiB), rounded up. This is not the progress total, which counts only the bytes fetched (``download_total``).
_UNPACKED_PYTHON_AND_PACKAGES = 300_000_000
_STAGED_LIBS = 750_000_000
_STAGED_MODEL = 484_000_000
_SPACE_MARGIN = 1_000_000_000
_GIGABYTE = 1_000_000_000

_PIP_SECONDS = 1800
_SWAP_RETRIES = 5  # after the first try, one second apart: a virus scan can hold freshly written files
_PROGRESS_SECONDS = 0.25
_CHUNK = 1024 * 1024
_GRAPHICS_EXIT_CODE = 30  # the helper's exit code for any engine or graphics-card failure
_REVISION = "536b0662742c02347bc0e980a01041f333bce120"
_MODEL_URL = f"https://huggingface.co/Systran/faster-whisper-small/resolve/{_REVISION}/"
_CUBLAS_FILES = ("bin/cublas64_12.dll", "bin/cublasLt64_12.dll", "LICENSE")  # inside the archive's top folder
_CUBLAS_LISTED = frozenset({"libs/cublas64_12.dll", "libs/cublasLt64_12.dll"})  # what a graphics card manifest must list
_REQUIRED_LISTED = frozenset({"python/python.exe", "model/model.bin"})  # what every manifest must list: the program and the model
_NAME_CHARACTERS = frozenset(string.ascii_letters + string.digits + "_-.")  # what the Python archive's names use


@dataclass(frozen=True)
class Pin:
    kind: str  # "python" | "cublas" | "model"
    name: str  # the file name it is saved as (model files: their name inside model\)
    url: str
    sha256: str  # lower-case hex
    size: int  # bytes


# Taken 2026-11-17 from the release pages and Hugging Face (python-build-standalone 20261026, cuBLAS 12.9.0.13, and the
# model's pinned revision). Python and cuBLAS are the newest at least two weeks old; the model hashes also match the
# copy Buzz holds.
PINS: tuple[Pin, ...] = (
    Pin("python", "cpython-3.14.10+20261026-x86_64-pc-windows-msvc-install_only.tar.gz",
        "https://github.com/astral-sh/python-build-standalone/releases/download/20261026/"
        "cpython-3.14.10%2B20261026-x86_64-pc-windows-msvc-install_only.tar.gz",
        "98bbe6a0d798bcbad142e96e5930a330e4dc407638e898b515c51eb73a27580d", 51031912),
    Pin("cublas", "libcublas-windows-x86_64-12.9.0.13-archive.zip",
        "https://developer.download.nvidia.com/compute/cuda/redist/libcublas/windows-x86_64/"
        "libcublas-windows-x86_64-12.9.0.13-archive.zip",
        "20d9c2cd3810c948b875820917b38053dacf200b23cb3b8b8a14ff3569aa1f31", 549211990),
    Pin("model", "model.bin", _MODEL_URL + "model.bin",
        "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671", 483546902),
    Pin("model", "config.json", _MODEL_URL + "config.json",
        "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828", 2370),
    Pin("model", "tokenizer.json", _MODEL_URL + "tokenizer.json",
        "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab", 2203239),
    Pin("model", "vocabulary.txt", _MODEL_URL + "vocabulary.txt",
        "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913", 459861),
)


def _pins_for(device: str) -> tuple[Pin, ...]:
    """The downloads one device's engine needs: the processor's has no cuBLAS."""
    return tuple(pin for pin in PINS if device == "gpu" or pin.kind != "cublas")


def download_total(device: str) -> int:
    """The bytes the setup for ``device`` fetches: the progress total."""
    return sum(pin.size for pin in _pins_for(device))


def space_needed(device: str) -> int:
    """The bytes that must be free at the setup's peak for ``device`` (see the constants above), in whole gigabytes."""
    staged = _STAGED_MODEL + (_STAGED_LIBS if device == "gpu" else 0)
    peak = download_total(device) + _UNPACKED_PYTHON_AND_PACKAGES + staged + _SPACE_MARGIN
    return -(-peak // _GIGABYTE) * _GIGABYTE


def space_words(device: str) -> str:
    """``space_needed`` for ``device`` as the words the screen and the refusal both use (``4 GB``): one value, said one way."""
    return f"{space_needed(device) // _GIGABYTE} GB"


def _free_space(path: Path) -> int:
    return shutil.disk_usage(path).free


def _require_device(device: str) -> None:
    if device not in settings.DEVICES:
        raise ValueError("the device is gpu or cpu")


@dataclass(frozen=True)
class SetupStep:
    stage: str  # "download" | "python" | "packages" | "libs" | "model" | "self-check" | "swap" | "done"
    name: str  # the file or part it is on ("" when none)
    done_bytes: int | None
    total_bytes: int | None


@dataclass(frozen=True)
class SetupResult:
    ok: bool
    message: str  # plain words; on success "The speech engine is set up."


class Reservation(Protocol):
    def take(self) -> str | None:
        """None: reserved. Otherwise the plain-words reason it was refused."""

    def give_back(self) -> None: ...


class LockReservation:
    """The by-hand entry's reservation: the tool lock, so the setup cannot run while Transcript Shelf is open, nor twice."""

    def __init__(self, home: Path) -> None:
        self._home = home
        self._lock: tool_lock.Lock | None = None

    def take(self) -> str | None:
        self._home.mkdir(parents=True, exist_ok=True)
        taken = tool_lock.acquire(self._home)
        if taken is None:
            return "Close Transcript Shelf first; the engine setup can't run while it is open."
        self._lock = taken
        return None

    def give_back(self) -> None:
        if self._lock is not None:
            self._lock.release()
            self._lock = None


# ---- messages (plain words; never an outside program's or server's text) -----------------------------------------

_GENERAL_STOP = ("The setup could not finish because a file or folder could not be used. Close other programs and "
                 "run the setup again.")
_IN_USE = ("Windows kept a file in use, so the swap could not finish. Close other programs and run the setup "
           "again.")
_PIP_STOP = ("The engine's packages could not be installed. Check the internet connection and run the setup "
             "again.")
_GRAPHICS_STOP = "The graphics card could not be used, so the new engine was not installed."
_PROCESSOR_STOP = "The processor could not be used, so the new engine was not installed."
_NOT_SET_UP = "The speech engine is not set up. Run the engine setup."
_DIFFERENT_SETUP = "The speech engine is from a different setup. Run the engine setup again."
_INCOMPLETE = "The speech engine is incomplete. Run the engine setup again."
_DEVICE_WORDS = {"gpu": "the graphics card", "cpu": "the processor"}
_NOW_ON = {"gpu": "The speech engine now runs on the graphics card.", "cpu": "The speech engine now runs on the processor."}
_BACK_ON = {"gpu": "The speech engine is back on the graphics card.", "cpu": "The speech engine is back on the processor."}
_SETTING_NOT_SAVED = "The setting could not be saved, so the speech engine was put back as it was."
_KEEP_NOT_SAVED = "The setting could not be saved, so nothing was changed."
_OLD_INCOMPLETE = "The old speech engine is incomplete, so it cannot be put back. Keep the new one."
_NO_OLD_ENGINE = "There is no earlier speech engine to go back to."
_HELD = " Waiting links stay waiting: close Transcript Shelf and open it again to repair this."


class _Stop(Exception):
    """The setup stops here with this message. ``keep_folders`` leaves ``engine.new`` and ``engine.old`` as they are
    (the swap's recoverable leftovers) instead of removing ``engine.new``."""

    def __init__(self, message: str, keep_folders: bool = False) -> None:
        super().__init__(message)
        self.keep_folders = keep_folders


def _refused(name: str, what: str) -> _Stop:
    return _Stop(f"{name} {what}, so it was refused. Nothing was changed.")


# ---- folders the setup owns --------------------------------------------------------------------------------------

def _sibling(engine: Path, suffix: str) -> Path:
    return engine.with_name(engine.name + suffix)


def _is_link(path: Path) -> bool:
    """A symbolic link or a junction: either one leads somewhere else, and nothing behind it is the tool's to look into."""
    return path.is_symlink() or path.is_junction()


def _plain_file(path: Path) -> bool:
    """The entry itself (never what it points at) is a regular file: not a symbolic link, not a junction, not any other kind of
    entry, and with no second name in the file system (a hard link would share its bytes with a file elsewhere)."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink <= 1 and not path.is_junction()


def _marker_ok(folder: Path) -> bool:
    """The folder's ownership marker is the tool's own kind of marker: a plain file made by it, never a link to something else."""
    return _plain_file(folder / OWNED_MARKER)


def _owned(folder: Path) -> bool:
    """A real folder (not a symbolic link, not a junction) that carries a plain marker file: only such a folder is ever
    removed or renamed back."""
    return folder.is_dir() and not _is_link(folder) and _marker_ok(folder)


def is_ours(engine: Path) -> bool:
    """A real folder (no link) that this tool made: it carries the plain marker file, or it is a recognised legacy install (the
    first setup's version 1 manifest, a plain local file, with every file it lists present: Ariel's own engine has no other
    proof). A version 2 manifest alone proves nothing, because any file can be copied into any folder. Only such a folder is
    ever marked, moved, removed or has its Python run."""
    if not engine.is_dir() or _is_link(engine):
        return False
    if _marker_ok(engine):
        return True
    if not _plain_file(engine / MANIFEST):
        return False
    found = _manifest(engine)
    return isinstance(found, _Manifest) and found.legacy and engine_problem(engine, found.device) is None


def _not_ours(engine: Path) -> str:
    return f"{engine} is not a speech engine this tool set up, so it was left alone."


_NAMELESS = "The speech engine folder needs a name of its own; ENGINE_PATH cannot be a drive or an empty path."


def _has_name(engine: Path) -> bool:
    """False for a path with no last part (a drive or its root, an empty path), which has no ``.new`` and ``.old`` beside it."""
    raw = Path(engine)
    return raw.name not in ("", ".", "..") and Path(os.path.abspath(engine)).name != ""


def _write_marker(folder: Path) -> None:
    """Make the marker, exclusively: an existing one is never rewritten (a rewrite could go through a link to a file elsewhere).
    An existing entry that is not a plain file is refused with an ``OSError``, so nothing goes on that depends on it."""
    marker = folder / OWNED_MARKER
    try:
        with open(marker, "x", encoding="utf-8") as out:
            out.write("Made by the study-transcriber engine setup. Safe to delete.\n")  # the marker's fixed text, not the product's name
    except FileExistsError:
        if not _marker_ok(folder):
            raise OSError("the ownership marker is not a plain file") from None


def _make_writable_and_retry(function, path, error) -> None:
    os.chmod(path, stat.S_IWRITE)  # a read-only file would otherwise keep rmtree from removing its folder
    function(path)


def _remove_owned(folder: Path, inside: Path | None = None) -> None:
    """Remove ``folder`` if it is, or (with ``inside``) lies within, a marked folder the setup made. Anything else is
    left alone. Raises OSError when Windows will not let it go."""
    marked = inside if inside is not None else folder
    if not _owned(marked):
        return
    if inside is not None and not _is_within(folder, inside):
        return
    if _is_link(folder):
        return
    if inside is not None:  # the marker is on the folder it lies in, not on this one: nothing of ours is lost
        shutil.rmtree(folder, onexc=_make_writable_and_retry)
    else:
        _remove_keeping_marker(folder)


def _remove_keeping_marker(folder: Path) -> None:
    """Empty the folder, take its marker away last and then the folder. A file Windows will not release stops this
    half-way with the marker still in place, so the next setup still sees a folder it made and may finish the job."""
    for child in list(folder.iterdir()):
        if child.name == OWNED_MARKER:
            continue
        if child.is_symlink() or child.is_junction():
            try:
                child.unlink()
            except OSError:
                child.rmdir()
        elif child.is_dir():
            shutil.rmtree(child, onexc=_make_writable_and_retry)
        else:
            _unlink_file(child)
    _unlink_file(folder / OWNED_MARKER)
    try:
        folder.rmdir()
    except OSError:
        try:
            _write_marker(folder)  # the folder is still there: it stays recognisably ours
        except OSError:
            pass
        raise


def _unlink_file(path: Path) -> None:
    try:
        path.unlink()
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)  # a read-only file
        path.unlink()


def _remove_quietly(folder: Path, inside: Path | None = None) -> None:
    """The same, for a clean-up that may fail without failing the setup: a marked leftover is removed next run."""
    try:
        _remove_owned(folder, inside)
    except OSError:
        pass


def _is_within(path: Path, folder: Path) -> bool:
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(folder)]) == os.path.abspath(folder)
    except ValueError:  # another drive
        return False


def _rename(source: Path, target: Path, sleep: Callable[[float], None]) -> None:
    """Rename with up to 5 retries, 1 s apart (a virus scan can hold new files); then the swap cannot finish."""
    for attempt in range(_SWAP_RETRIES + 1):
        try:
            os.rename(source, target)
            return
        except OSError:
            if attempt == _SWAP_RETRIES:
                raise _Stop(_IN_USE, keep_folders=True) from None
            sleep(1)


# ---- the setup ---------------------------------------------------------------------------------------------------

def setup_engine(home: Path, engine: Path, report: Callable[[SetupStep], None], reserve: Reservation,
                 fetch=net.download_to_file, run=proc.run, helper: Path | None = None,
                 sleep: Callable[[float], None] = time.sleep, device: str = "gpu") -> SetupResult:
    """Set up (or replace) the engine in ``engine`` for ``device`` (``gpu`` or ``cpu``). Stops at the first failure with a
    plain-words message, leaving a working ``engine`` as it was. ``reserve`` keeps work from starting meanwhile; a refusal
    touches nothing. The old engine goes as soon as the new one has passed its check in place; to keep it until the
    setting is written, use ``switch_device``."""
    _require_device(device)
    if not _has_name(engine):
        return SetupResult(False, _NAMELESS)  # (the settings refuse such a path at start; a by-hand call is answered the same way)
    refusal = reserve.take()
    if refusal is not None:
        return SetupResult(False, refusal)
    try:
        result = _setup(home, engine, report, fetch, run, helper or resources.path("engine_helper.py"), sleep, device,
                        keep_old=False)
        if result.ok:
            report(SetupStep("done", "", None, None))
        return result
    finally:
        reserve.give_back()


def switch_device(home: Path, engine: Path, device: str, reservation: Reservation,
                  report: Callable[[SetupStep], None], *, publish: Callable[[str], None] | None = None,
                  write_setting: Callable[[Path, str], None] | None = None, fetch=net.download_to_file, run=proc.run,
                  helper: Path | None = None, sleep: Callable[[float], None] = time.sleep) -> SetupResult:
    """Change the engine in ``engine`` to one for ``device``, safe to fail, holding ``reservation`` throughout (the window's:
    the worker is paused and no link runs). The steps of design 2026-11-20, section 4:

    1. set up and check the new engine in ``engine.new`` (the working one stays in place; a failure changes nothing);
    2. swap, keeping the old engine as ``engine.old``;
    3. write ``ENGINE_DEVICE`` (a failed write undoes the swap and leaves the setting untouched);
    4. tell the worker the new device (``publish``), then give the reservation back;
    5. remove ``engine.old``.

    A stop between steps 2 and 3 leaves the folders as they are: ``interrupted_switch`` finds it at the next start. A failure
    that leaves the engine in place not the one the worker needs (a rename Windows would not allow, after the old engine was
    moved) keeps the reservation: the worker stays paused and waiting links wait, until Transcript Shelf is opened again and the
    marked folders are recovered. ``write_setting(home, device)`` replaces the real write (tests)."""
    _require_device(device)
    if not _has_name(engine):
        return SetupResult(False, _NAMELESS)  # before anything is reserved: the siblings need a name to be beside
    engine = Path(os.path.abspath(engine))
    new, old = _sibling(engine, ".new"), _sibling(engine, ".old")
    refusal = reservation.take()
    if refusal is not None:
        return SetupResult(False, refusal)
    hold = False
    try:
        served = _serves_worker(engine)  # whether the worker has a whole engine for its device before this starts
        built = _setup(home, engine, report, fetch, run, helper or resources.path("engine_helper.py"), sleep, device,
                       keep_old=True)
        if not built.ok:
            hold = served is not None and engine_problem(engine, served) is not None
            return SetupResult(False, built.message + _HELD) if hold else built
        try:
            (write_setting or _write_device)(home, device)
        except (settings.SettingsError, settings.FileChanged, OSError):
            try:
                _undo_swap(engine, new, old, sleep)
            except (_Stop, OSError) as stop:
                hold = served is not None and engine_problem(engine, served) is not None
                text = str(stop) if isinstance(stop, _Stop) else _GENERAL_STOP
                return SetupResult(False, text + _HELD if hold else text)
            return SetupResult(False, _SETTING_NOT_SAVED)
        if publish is not None:
            publish(device)
    finally:
        if not hold:
            reservation.give_back()
    _remove_quietly(old)
    report(SetupStep("done", "", None, None))
    return SetupResult(True, _NOW_ON[device])


def _serves_worker(engine: Path) -> str | None:
    """The device of the engine in place when it is whole for it (so the worker can use it as it stands), else None."""
    device = manifest_device(engine)
    return device if device is not None and engine_problem(engine, device) is None else None


def _write_device(home: Path, device: str) -> None:
    """Write ``ENGINE_DEVICE`` alone, into the file as it is now: every other line is kept as the file holds it, so a Save made
    in Settings meanwhile is never overwritten, and the stamp is taken under the write's own lock."""
    settings.write_values(home, {"ENGINE_DEVICE": device}, None, replace_changed=True)


def interrupted_switch(engine: Path, device: str) -> str | None:
    """The device the engine in place was set up for, when a switch to it was cut short: the setting (``device``) says
    another one, and a folder ``engine.old`` that this tool made sits beside it (a switch keeps it until the setting is
    written and the worker told). None for anything else, an unreadable manifest included."""
    if not _has_name(engine):
        return None
    engine = Path(os.path.abspath(engine))
    if not _owned(_sibling(engine, ".old")):
        return None
    found = _manifest(engine)
    if isinstance(found, str) or found.device == device:
        return None
    return found.device


def keep_switched_device(home: Path, engine: Path, reservation: Reservation, *,
                         publish: Callable[[str], None] | None = None,
                         write_setting: Callable[[Path, str], None] | None = None, run=proc.run,
                         helper: Path | None = None) -> SetupResult:
    """After an interrupted switch: keep the new engine. The engine in place is first checked as a swap would have checked it
    (every listed file there, and its own self-check on the device it records: the crash may have come before that check ever
    ran), and only then is ``ENGINE_DEVICE`` written, the worker told and ``engine.old`` removed. Under ``reservation``; a
    check that fails, or a failed write, changes nothing, and the working backup stays."""
    if not _has_name(engine):
        return SetupResult(False, _NAMELESS)
    refusal = reservation.take()
    if refusal is not None:
        return SetupResult(False, refusal)
    engine = Path(os.path.abspath(engine))
    old = _sibling(engine, ".old")
    try:
        if not is_ours(engine):
            return SetupResult(False, _not_ours(engine))
        found = _manifest(engine)
        if isinstance(found, str):
            return SetupResult(False, found)
        problem = engine_problem(engine, found.device) or _self_check(
            engine, helper or resources.path("engine_helper.py"), run, home, found.device)
        if problem is not None:
            return SetupResult(False, problem)
        try:
            (write_setting or _write_device)(home, found.device)
        except (settings.SettingsError, settings.FileChanged, OSError):
            return SetupResult(False, _KEEP_NOT_SAVED)
        if publish is not None:
            publish(found.device)
    finally:
        reservation.give_back()
    _remove_quietly(old)
    return SetupResult(True, _NOW_ON[found.device])


def undo_switch(home: Path, engine: Path, reservation: Reservation, *,
                sleep: Callable[[float], None] = time.sleep) -> SetupResult:
    """After an interrupted switch: go back. The old engine in ``engine.old`` goes back in place and the new one is removed;
    the setting was never changed. Under ``reservation``. The old engine is first checked against its own recorded device,
    and is put back only when it is whole."""
    if not _has_name(engine):
        return SetupResult(False, _NAMELESS)
    refusal = reservation.take()
    if refusal is not None:
        return SetupResult(False, refusal)
    engine = Path(os.path.abspath(engine))
    new, old = _sibling(engine, ".new"), _sibling(engine, ".old")
    try:
        if not _owned(old):
            return SetupResult(False, _NO_OLD_ENGINE)
        if os.path.lexists(engine) and not is_ours(engine):
            return SetupResult(False, _not_ours(engine))
        backup = _manifest(old)
        if isinstance(backup, str) or engine_problem(old, backup.device) is not None:
            return SetupResult(False, _OLD_INCOMPLETE)
        try:
            _undo_swap(engine, new, old, sleep)
        except _Stop as stop:
            return SetupResult(False, str(stop))
        except OSError:
            return SetupResult(False, _GENERAL_STOP)
    finally:
        reservation.give_back()
    return SetupResult(True, _BACK_ON[backup.device])


def _undo_swap(engine: Path, new: Path, old: Path, sleep) -> None:
    """Put the engine that was in place before a swap back: the engine in place goes aside as ``engine.new`` (marked, so the
    setup may remove it), then ``engine.old`` comes back, and only then is the parked copy removed (a restore that Windows
    will not allow must leave the parked engine as it is). With no ``engine.old`` there was none before, and nothing comes
    back. A rename Windows will not allow leaves both folders for the next start (``_Stop``)."""
    try:
        _write_marker(engine)
    except OSError:
        pass
    _rename(engine, new, sleep)
    if os.path.lexists(old):
        _rename(old, engine, sleep)
    _remove_quietly(new)


def restore_missing_engine(home: Path, engine: Path, reservation: Reservation, *,
                           sleep: Callable[[float], None] = time.sleep) -> SetupResult | None:
    """At a start: the engine is missing and a whole ``engine.old`` that this tool made is beside it (a swap that stopped
    between its two renames, or a rollback that stayed blocked). It goes back in place, under ``reservation``, before the
    worker starts. None when there is nothing of that kind to do."""
    if not _has_name(engine):
        return None
    engine = Path(os.path.abspath(engine))
    old = _sibling(engine, ".old")
    if os.path.lexists(engine) or not _owned(old) or _own_problem(old) is not None:
        return None
    refusal = reservation.take()
    if refusal is not None:
        return SetupResult(False, refusal)
    try:
        _rename(old, engine, sleep)
    except _Stop as stop:
        return SetupResult(False, str(stop))
    except OSError:
        return SetupResult(False, _GENERAL_STOP)
    finally:
        reservation.give_back()
    return SetupResult(True, "The speech engine was put back.")


def _setup(home, engine, report, fetch, run, helper, sleep, device, keep_old) -> SetupResult:
    engine = Path(os.path.abspath(engine))
    new, old = _sibling(engine, ".new"), _sibling(engine, ".old")
    try:
        _check_space(engine, device)
        _clear_leftovers(engine, new, old, helper, run, home, report, sleep, device)
        _check_existing(engine)
    except _Stop as stop:
        return SetupResult(False, str(stop))
    except OSError:
        return SetupResult(False, _GENERAL_STOP)
    try:
        _make_staging(new)
        _download_all(new, report, fetch, device)
        _unpack_python(new, report)
        _install_packages(new, run, home, report)
        if device == "gpu":
            _unpack_cublas(new, report)
        _place_model(new, report)
        _remove_owned(new / "downloads", inside=new)
        report(SetupStep("self-check", "", None, None))
        _require(_self_check(new, helper, run, home, device))
        _write_manifest(new, device)
        report(SetupStep("swap", "", None, None))
        _swap(engine, new, old, helper, run, home, report, sleep, device, keep_old)
    except _Stop as stop:
        if not stop.keep_folders:
            _remove_quietly(new)
        return SetupResult(False, str(stop))
    except OSError:
        _remove_quietly(new)
        return SetupResult(False, _GENERAL_STOP)
    except Exception:
        _remove_quietly(new)
        raise
    return SetupResult(True, "The speech engine is set up.")


def _require(problem: str | None) -> None:
    if problem is not None:
        raise _Stop(problem)


# Step 1
def _check_space(engine: Path, device: str) -> None:
    probe = engine.parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if _free_space(probe) < space_needed(device):
        raise _Stop(f"Not enough free space: the speech engine needs about {space_words(device)} free on "
                    f"{engine.drive or engine.anchor}.")


# Step 2
def _clear_leftovers(engine: Path, new: Path, old: Path, helper, run, home, report, sleep, device) -> None:
    present = [folder for folder in (old, new) if os.path.lexists(folder)]
    for folder in present:  # first look at all of them: a folder that is not ours stops the setup untouched
        if not _owned(folder):
            raise _Stop(f"{folder} was not made by this tool, so the setup left it alone. Move or remove it, then "
                        "run the setup again.")
    if old in present:
        _recover_old(engine, new, old, helper, run, home, report, sleep, device)
    if os.path.lexists(new):  # the staging folder goes last: a backup is put back first, never after its staging is gone
        _remove_owned(new)


def _recover_old(engine: Path, new: Path, old: Path, helper, run, home, report, sleep, device) -> None:
    """A leftover ``engine.old``: the last engine known to work, but only when it is whole. Each engine is judged against
    the device its own manifest records (never the setting's, never this setup's), and a backup that is not whole (a removal
    of it stopped half-way) is never put back: it is cleared."""
    backup_whole = _own_problem(old) is None
    if not os.path.lexists(engine):
        if backup_whole:
            _rename(old, engine, sleep)  # a swap that stopped half-way: the working engine comes back
        else:
            _remove_owned(old)  # nothing whole to put back, and nothing in place for it to replace
    elif not is_ours(engine):
        return  # somebody else's folder: its Python is never run, and ``_check_existing`` says so
    elif (engine / MANIFEST).is_file():
        # Both exist: a swap stopped after the new engine went in. The old one is the last engine known to work, so it
        # goes only once the engine in place is whole and has passed its own check, each against the device its own manifest
        # records (an engine whose manifest records none cannot be judged, and is not trusted); otherwise, if the backup is
        # whole, it is put back in place of it.
        report(SetupStep("self-check", "", None, None))
        recorded = manifest_device(engine)
        engine_works = (recorded is not None and engine_problem(engine, recorded) is None
                        and _self_check(engine, helper, run, home, recorded) is None)
        if engine_works or not backup_whole:
            _remove_owned(old)
        else:
            _write_marker(engine)  # so the failed engine, parked as engine.new, is one the setup may remove
            if os.path.lexists(new):
                _remove_owned(new)  # the parking place: a half-made staging folder, with nothing in it worth keeping
            _rename(engine, new, sleep)
            _rename(old, engine, sleep)  # the backup is back before the parked engine is removed
            _remove_owned(new)


# Step 3
def _check_existing(engine: Path) -> None:
    if os.path.lexists(engine) and not is_ours(engine):
        raise _Stop(_not_ours(engine))


# Step 4
def _make_staging(new: Path) -> None:
    new.mkdir(parents=True)
    try:
        _write_marker(new)
    except OSError:
        try:
            new.rmdir()  # still empty and unmarked: take it away, so it never blocks the next run
        except OSError:
            pass
        raise


# Step 5
class _Throttle:
    """Progress for one file, at most a few reports a second."""

    def __init__(self, report: Callable[[SetupStep], None], name: str, total: int) -> None:
        self._report, self._name, self._total = report, name, total
        self._last: float | None = None

    def __call__(self, done: int) -> None:
        now = time.monotonic()
        if self._last is None or now - self._last >= _PROGRESS_SECONDS:
            self._last = now
            self._report(SetupStep("download", self._name, done, self._total))


def _download_all(new: Path, report, fetch, device: str) -> None:
    downloads = new / "downloads"
    downloads.mkdir()
    for pin in _pins_for(device):
        part = downloads / f"{pin.name}.part"
        try:
            fetch(pin.url, part, _Throttle(report, pin.name, pin.size), max_bytes=pin.size)
        except net.NetError:
            raise _Stop(f"{pin.name} could not be downloaded. Check the internet connection and run the setup "
                        "again.") from None
        report(SetupStep("download", pin.name, part.stat().st_size, pin.size))
        if part.stat().st_size != pin.size or _sha256(part) != pin.sha256:
            part.unlink(missing_ok=True)
            raise _refused(pin.name, "did not match its expected fingerprint")
        os.replace(part, downloads / pin.name)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _pin(kind: str) -> Pin:
    return next(pin for pin in PINS if pin.kind == kind)


# Step 6
def _python_member_ok(name: str) -> bool:
    """Allow-list for a name in the Python archive: a path under ``python/`` whose every part is made only of letters,
    digits, ``_``, ``-`` and ``.``, is not empty and does not end in ``.`` (so no ``.``, ``..``, drive, backslash,
    colon, control character or trailing-dot name, which Windows would read as something else)."""
    parts = name.split("/")
    if parts[0] != "python":
        return False
    return all(part and not part.endswith(".") and _NAME_CHARACTERS.issuperset(part) for part in parts)


def _unpack_python(new: Path, report) -> None:
    report(SetupStep("python", "", None, None))
    pin = _pin("python")
    report_name = pin.name
    target = new / "python"
    try:
        with tarfile.open(new / "downloads" / pin.name, "r:gz") as archive:
            members = archive.getmembers()
            for member in members:
                if not (member.isfile() or member.isdir()) or not _python_member_ok(member.name) \
                        or not _is_within(new / member.name, target):
                    raise _refused(report_name, "holds files the setup does not accept")
            archive.extractall(new, members=members, filter="data")
    except (tarfile.TarError, EOFError, zlib.error):
        raise _refused(report_name, "could not be unpacked") from None
    if not (target / "python.exe").is_file():
        raise _refused(report_name, "did not hold python\\python.exe")


# Step 7
def _log_text(result) -> str:
    return result.out + ("" if result.out.endswith("\n") or not result.out else "\n") + result.err


def _write_log(path: Path, result) -> None:
    try:
        path.write_text(_log_text(result), encoding="utf-8")
    except OSError:
        pass  # a log is for diagnosis; never a reason to stop


def _keep_log(source: Path, home: Path, name: str) -> None:
    """The staging folder is removed when the setup stops, so a failing step's log is also kept in the working
    folder, where it can be read afterwards."""
    try:
        home.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, home / name)
    except OSError:
        pass


def _install_packages(new: Path, run, home: Path, report) -> None:
    report(SetupStep("packages", "", None, None))
    command = [str(new / "python" / "python.exe"), "-I", "-m", "pip", "install", "--require-hashes",
               "--only-binary=:all:", "--no-cache-dir", "--no-input", "--disable-pip-version-check",
               "--no-warn-script-location", "-r", str(resources.path("engine/requirements-engine.txt"))]
    try:
        result = run(command, cwd=new, timeout=_PIP_SECONDS)
    except OSError:
        raise _Stop(_PIP_STOP) from None
    log = new / "setup-pip.log"
    _write_log(log, result)
    if result.timed_out or result.code != 0:
        _keep_log(log, home, "engine-setup-pip.log")
        raise _Stop(_PIP_STOP)


# Step 8
def _unpack_cublas(new: Path, report) -> None:
    report(SetupStep("libs", "", None, None))
    pin = _pin("cublas")
    root = pin.name.removesuffix(".zip")
    wanted = {f"{root}/{entry}": entry.rsplit("/", 1)[-1] for entry in _CUBLAS_FILES}
    libs = new / "libs"
    try:
        with zipfile.ZipFile(new / "downloads" / pin.name) as archive:
            infos = archive.infolist()
            counts = Counter(info.orig_filename for info in infos)  # the names as stored, compared as exact strings
            if any(counts[name] != 1 for name in wanted):
                raise _refused(pin.name, "did not hold the expected files")
            libs.mkdir()
            for info in infos:
                if info.orig_filename in wanted and not info.is_dir():
                    with archive.open(info) as source, (libs / wanted[info.orig_filename]).open("wb") as out:
                        shutil.copyfileobj(source, out, _CHUNK)
    except (zipfile.BadZipFile, EOFError, zlib.error, NotImplementedError):
        raise _refused(pin.name, "could not be unpacked") from None
    if sorted(path.name for path in libs.iterdir()) != sorted(wanted.values()):
        raise _refused(pin.name, "did not hold the expected files")


# Step 9
def _place_model(new: Path, report) -> None:
    report(SetupStep("model", "", None, None))
    model = new / "model"
    model.mkdir()
    for pin in PINS:
        if pin.kind == "model":
            os.replace(new / "downloads" / pin.name, model / pin.name)


# Steps 11 and 13
def _check_environment(folder: Path, device: str) -> dict[str, str]:
    environment = dict(os.environ)
    environment["PATH"] = str(folder / "libs") + os.pathsep + environment.get("PATH", "")
    environment["HF_HUB_OFFLINE"] = "1"
    environment["ORT_DISABLE_TELEMETRY"] = "1"
    environment["TRANSCRIPT_SHELF_DEVICE"] = device
    return environment


def _self_check(folder: Path, helper: Path, run, home: Path, device: str) -> str | None:
    """Run the helper's ``--self-check`` from ``folder``, on ``device``. None when it passed, otherwise the plain-words
    reason."""
    command = [str(folder / "python" / "python.exe"), "-I", str(helper), "--self-check"]
    try:
        result = run(command, env=_check_environment(folder, device), cwd=folder, timeout=SELF_CHECK_SECONDS)
    except OSError:
        return "The new engine could not be started, so it was not installed."
    log = folder / "self-check.log"
    _write_log(log, result)
    if not result.timed_out and result.code == 0:
        return None
    _keep_log(log, home, "engine-setup-self-check.log")
    if result.timed_out:
        return (f"The new engine did not finish its check in {SELF_CHECK_SECONDS // 60} minutes, so it was not "
                "installed.")
    if result.code == _GRAPHICS_EXIT_CODE:
        return _PROCESSOR_STOP if device == "cpu" else _GRAPHICS_STOP
    return f"The new engine did not pass its check (exit code {result.code}), so it was not installed."


# Step 12
def _write_manifest(new: Path, device: str) -> None:
    paths = [new / "python" / "python.exe"]
    paths += [p for p in (new / "python").rglob("*") if p.is_file() and p.suffix.lower() in (".dll", ".pyd")]
    if device == "gpu":  # the processor's engine has no libs folder: it needs no cuBLAS
        paths += [p for p in (new / "libs").iterdir() if p.is_file()]
    paths += [p for p in (new / "model").rglob("*") if p.is_file()]
    files = {p.relative_to(new).as_posix(): p.stat().st_size for p in paths}
    manifest = {"setup_version": SETUP_VERSION, "device": device,
                "files": [{"path": path, "size": files[path]} for path in sorted(files)]}
    (new / MANIFEST).write_text(json.dumps(manifest, indent=1), encoding="utf-8")


# Step 13
def _swap(engine: Path, new: Path, old: Path, helper: Path, run, home: Path, report, sleep, device: str,
          keep_old: bool) -> None:
    """Put ``new`` in place and check it there. The old engine goes at once (``keep_old`` False) or stays as ``engine.old``
    for the caller to remove once the setting is written."""
    if engine.exists():
        # Marked before it is moved, so a stop in the middle leaves a folder the next run may put back. (An engine
        # from an earlier setup already carries the marker; this covers one that does not.)
        _write_marker(engine)
        _rename(engine, old, sleep)
        try:
            _rename(new, engine, sleep)
        except _Stop as stop:
            _rename(old, engine, sleep)  # never leave the place empty: the old engine comes back (its own stop says if it cannot)
            raise stop
        report(SetupStep("self-check", "", None, None))
        problem = _self_check(engine, helper, run, home, device)
        if problem is None:
            if not keep_old:
                _remove_quietly(old)
            return
        _rename(engine, new, sleep)
        _rename(old, engine, sleep)  # the old engine is back before the parked failed one is removed
        _remove_quietly(new)
        raise _Stop(problem)
    _rename(new, engine, sleep)
    report(SetupStep("self-check", "", None, None))
    problem = _self_check(engine, helper, run, home, device)
    if problem is not None:
        _rename(engine, new, sleep)
        raise _Stop(problem)  # the new folder is removed by the caller


# ---- the start check -----------------------------------------------------------------------------------------------

def _relative_path_ok(path: object) -> bool:
    if not isinstance(path, str) or not path or "\\" in path or ":" in path or any(ord(c) < 32 for c in path):
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


@dataclass(frozen=True)
class _Manifest:
    device: str  # the device the engine was set up for: "gpu" or "cpu"
    files: list  # the manifest's own list of entries, not yet checked one by one
    legacy: bool = False  # the first setup's version 1 manifest (no device field)


def _manifest(engine: Path) -> "_Manifest | str":
    """The manifest of ``engine`` when it has a shape this tool writes, otherwise the plain-words problem. A version-2
    manifest must name its device (``gpu`` or ``cpu``). A version-1 manifest has no device field and lists the two cuBLAS
    files: it is the first engine's (the legacy one) and reads as ``gpu``. A graphics card manifest must list the cuBLAS
    files, a processor's need not. Any other shape is malformed, any other version a different setup."""
    manifest_path = engine / MANIFEST
    if not manifest_path.is_file():
        return _NOT_SET_UP
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return _INCOMPLETE
    if not isinstance(manifest, dict):
        return _INCOMPLETE
    version = manifest.get("setup_version")
    if type(version) is not int:
        return _INCOMPLETE
    if version not in (LEGACY_VERSION, SETUP_VERSION):
        return _DIFFERENT_SETUP
    files = manifest.get("files")
    if not isinstance(files, list):
        return _INCOMPLETE
    for entry in files:  # every entry is a path inside the folder and a size, before any device is read from the manifest
        if not isinstance(entry, dict) or not _relative_path_ok(entry.get("path")) or type(entry.get("size")) is not int:
            return _INCOMPLETE
    listed = {entry["path"] for entry in files}
    if not _REQUIRED_LISTED <= listed:  # an engine with no executable or no model is not one, whatever its device says
        return _INCOMPLETE
    if version == LEGACY_VERSION:
        if "device" in manifest or not _CUBLAS_LISTED <= listed:
            return _INCOMPLETE
        return _Manifest("gpu", files, legacy=True)
    device = manifest.get("device")
    if not isinstance(device, str) or device not in settings.DEVICES:
        return _INCOMPLETE
    if device == "gpu" and not _CUBLAS_LISTED <= listed:
        return _INCOMPLETE
    return _Manifest(device, files)


def manifest_device(engine: Path) -> str | None:
    """The device ``engine`` was set up for (``gpu`` for the legacy manifest), None when its manifest cannot be read."""
    found = _manifest(engine)
    return None if isinstance(found, str) else found.device


def _own_problem(folder: Path) -> str | None:
    """``engine_problem`` of a folder against the device its own manifest records."""
    found = _manifest(folder)
    return found if isinstance(found, str) else engine_problem(folder, found.device)


def engine_problem(engine: Path, device: str) -> str | None:
    """None when the engine is whole for ``device``: its manifest reads as expected (see ``_manifest``), names that device
    and every listed file exists with its size. No hashing. Otherwise the plain-words reason, for the start check; an engine
    for the other device is a mismatch, said in plain words."""
    found = _manifest(engine)
    if isinstance(found, str):
        return found
    if found.device != device:
        return (f"The speech engine is set up for {_DEVICE_WORDS[found.device]}, but the settings use "
                f"{_DEVICE_WORDS.get(device, 'another device')}. Switch it in Settings, or run the engine setup again.")
    for entry in found.files:
        try:
            info = (engine.joinpath(*entry["path"].split("/"))).stat()
        except (OSError, ValueError):
            return _INCOMPLETE
        if not stat.S_ISREG(info.st_mode) or info.st_size != entry["size"]:
            return _INCOMPLETE
    return None


# ---- the by-hand entry ---------------------------------------------------------------------------------------------

def format_step(step: SetupStep) -> str:
    line = f"{step.stage} {step.name}".strip()
    if step.done_bytes is not None and step.total_bytes:
        mebibytes = 1024 * 1024
        line += f": {step.done_bytes / mebibytes:.1f} of {step.total_bytes / mebibytes:.1f} MB"
    return line


def main(argv: list[str] | None = None) -> int:
    """The by-hand setup (the window closed): builds the engine for the device ``ENGINE_DEVICE`` names, or ``--device``
    when given, which changes nothing in the settings. A wrong argument ends with exit code 2 and one line of usage."""
    parser = argparse.ArgumentParser(prog="python -m study_transcriber.engine_setup", add_help=False)
    parser.add_argument("--device", choices=settings.DEVICES)
    chosen = parser.parse_args(sys.argv[1:] if argv is None else argv).device
    try:
        contain_self()  # first: pip and the helper then start inside the job and never outlive this process
    except OSError as error:
        print(f"Could not set up the clean-up of programs the setup starts ({error}).")
        return 1
    home = settings.home_dir(os.environ)
    try:
        loaded = settings.load_settings(home, os.environ)
    except settings.SettingsError as error:  # the same message the tool's start gives
        print(error)
        return 1
    engine, device = loaded.engine, chosen or loaded.engine_device
    last_download = [None]

    def report(step: SetupStep) -> None:
        if step.stage == "download" and step.done_bytes != step.total_bytes:
            now = time.monotonic()
            if last_download[0] is not None and now - last_download[0] < 1.0:
                return  # a download is shown at most once a second; the end of each file always shows
            last_download[0] = now
        print(format_step(step), flush=True)

    result = setup_engine(home, engine, report, LockReservation(home), device=device)
    print(result.message, flush=True)
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
