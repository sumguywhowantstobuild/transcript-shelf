"""Setting up the speech engine: pinned downloads, a standalone Python with the engine's packages, NVIDIA's cuBLAS and
the Whisper model, made in ``engine.new`` and swapped into ``engine`` only after the engine has passed its own check.

The setup deletes only folders it made itself (they carry a marker file), never replaces an ``engine`` it did not set
up, and refuses any download whose size or SHA-256 differs from its pin. ``python -m study_transcriber.engine_setup``
runs it by hand; the first-setup screen (a later task) calls ``setup_engine`` directly.
"""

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

SETUP_VERSION = 1
OWNED_MARKER = ".study-transcriber-owned"
MANIFEST = "engine.json"
SELF_CHECK_SECONDS = 300
FREE_SPACE_NEEDED = 4_000_000_000  # bytes free on the engine's drive before starting (downloads + install + swap)

_PIP_SECONDS = 1800
_SWAP_RETRIES = 5  # after the first try, one second apart: a virus scan can hold freshly written files
_PROGRESS_SECONDS = 0.25
_CHUNK = 1024 * 1024
_GRAPHICS_EXIT_CODE = 30  # the helper's exit code for any engine or graphics-card failure
_REVISION = "536b0662742c02347bc0e980a01041f333bce120"
_MODEL_URL = f"https://huggingface.co/Systran/faster-whisper-small/resolve/{_REVISION}/"
_CUBLAS_FILES = ("bin/cublas64_12.dll", "bin/cublasLt64_12.dll", "LICENSE")  # inside the archive's top folder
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
    """The by-hand entry's reservation: the tool lock, so the setup cannot run while Transcriber is open, nor twice."""

    def __init__(self, home: Path) -> None:
        self._home = home
        self._lock: tool_lock.Lock | None = None

    def take(self) -> str | None:
        self._home.mkdir(parents=True, exist_ok=True)
        taken = tool_lock.acquire(self._home)
        if taken is None:
            return "Close Transcriber first; the engine setup can't run while it is open."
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
_NOT_SET_UP = "The speech engine is not set up. Run the engine setup."
_DIFFERENT_SETUP = "The speech engine is from a different setup. Run the engine setup again."
_INCOMPLETE = "The speech engine is incomplete. Run the engine setup again."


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


def _owned(folder: Path) -> bool:
    """A real folder (not a link) that carries the marker: only such a folder is ever removed or renamed back."""
    return folder.is_dir() and not folder.is_symlink() and (folder / OWNED_MARKER).is_file()


def _write_marker(folder: Path) -> None:
    (folder / OWNED_MARKER).write_text("Made by the study-transcriber engine setup. Safe to delete.\n",
                                       encoding="utf-8")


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
    if folder.is_symlink():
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
                 sleep: Callable[[float], None] = time.sleep) -> SetupResult:
    """Set up (or replace) the engine in ``engine``. Stops at the first failure with a plain-words message, leaving a
    working ``engine`` as it was. ``reserve`` keeps work from starting meanwhile; a refusal touches nothing."""
    refusal = reserve.take()
    if refusal is not None:
        return SetupResult(False, refusal)
    try:
        return _setup(home, engine, report, fetch, run, helper or resources.path("engine_helper.py"), sleep)
    finally:
        reserve.give_back()


def _setup(home, engine, report, fetch, run, helper, sleep) -> SetupResult:
    engine = Path(os.path.abspath(engine))
    new, old = _sibling(engine, ".new"), _sibling(engine, ".old")
    try:
        _check_space(engine)
        _clear_leftovers(engine, new, old, helper, run, home, report, sleep)
        _check_existing(engine)
    except _Stop as stop:
        return SetupResult(False, str(stop))
    except OSError:
        return SetupResult(False, _GENERAL_STOP)
    try:
        _make_staging(new)
        _download_all(new, report, fetch)
        _unpack_python(new, report)
        _install_packages(new, run, home, report)
        _unpack_cublas(new, report)
        _place_model(new, report)
        _remove_owned(new / "downloads", inside=new)
        report(SetupStep("self-check", "", None, None))
        _require(_self_check(new, helper, run, home))
        _write_manifest(new)
        report(SetupStep("swap", "", None, None))
        _swap(engine, new, old, helper, run, home, report, sleep)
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
    report(SetupStep("done", "", None, None))
    return SetupResult(True, "The speech engine is set up.")


def _require(problem: str | None) -> None:
    if problem is not None:
        raise _Stop(problem)


# Step 1
def _check_space(engine: Path) -> None:
    probe = engine.parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if shutil.disk_usage(probe).free < FREE_SPACE_NEEDED:
        raise _Stop(f"Not enough free space: the speech engine needs about 4 GB free on "
                    f"{engine.drive or engine.anchor}.")


# Step 2
def _clear_leftovers(engine: Path, new: Path, old: Path, helper, run, home, report, sleep) -> None:
    present = [folder for folder in (old, new) if os.path.lexists(folder)]
    for folder in present:  # first look at all of them: a folder that is not ours stops the setup untouched
        if not _owned(folder):
            raise _Stop(f"{folder} was not made by this tool, so the setup left it alone. Move or remove it, then "
                        "run the setup again.")
    if new in present:
        _remove_owned(new)
    if old not in present:
        return
    if not os.path.lexists(engine):
        _rename(old, engine, sleep)  # a swap that stopped half-way: the working engine comes back
    elif engine.is_dir() and (engine / MANIFEST).is_file():
        # Both exist: a swap stopped after the new engine went in. The old one is the last engine known to work, so it
        # goes only once the engine in place has passed its own check; otherwise it is put back in place of it.
        report(SetupStep("self-check", "", None, None))
        if _self_check(engine, helper, run, home) is None:
            _remove_owned(old)
        else:
            _write_marker(engine)  # so the failed engine, parked as engine.new, is one the setup may remove
            _rename(engine, new, sleep)
            _remove_owned(new)
            _rename(old, engine, sleep)


# Step 3
def _check_existing(engine: Path) -> None:
    if os.path.lexists(engine) and not (engine.is_dir() and (engine / MANIFEST).is_file()):
        raise _Stop(f"{engine} is not a speech engine this tool set up, so it was left alone.")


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


def _download_all(new: Path, report, fetch) -> None:
    downloads = new / "downloads"
    downloads.mkdir()
    for pin in PINS:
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
def _check_environment(folder: Path) -> dict[str, str]:
    environment = dict(os.environ)
    environment["PATH"] = str(folder / "libs") + os.pathsep + environment.get("PATH", "")
    environment["HF_HUB_OFFLINE"] = "1"
    environment["ORT_DISABLE_TELEMETRY"] = "1"
    return environment


def _self_check(folder: Path, helper: Path, run, home: Path) -> str | None:
    """Run the helper's ``--self-check`` from ``folder``. None when it passed, otherwise the plain-words reason."""
    command = [str(folder / "python" / "python.exe"), "-I", str(helper), "--self-check"]
    try:
        result = run(command, env=_check_environment(folder), cwd=folder, timeout=SELF_CHECK_SECONDS)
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
        return _GRAPHICS_STOP
    return f"The new engine did not pass its check (exit code {result.code}), so it was not installed."


# Step 12
def _write_manifest(new: Path) -> None:
    paths = [new / "python" / "python.exe"]
    paths += [p for p in (new / "python").rglob("*") if p.is_file() and p.suffix.lower() in (".dll", ".pyd")]
    paths += [p for p in (new / "libs").iterdir() if p.is_file()]
    paths += [p for p in (new / "model").rglob("*") if p.is_file()]
    files = {p.relative_to(new).as_posix(): p.stat().st_size for p in paths}
    manifest = {"setup_version": SETUP_VERSION, "files": [{"path": path, "size": files[path]} for path in sorted(files)]}
    (new / MANIFEST).write_text(json.dumps(manifest, indent=1), encoding="utf-8")


# Step 13
def _swap(engine: Path, new: Path, old: Path, helper: Path, run, home: Path, report, sleep) -> None:
    if engine.exists():
        # Marked before it is moved, so a stop in the middle leaves a folder the next run may put back. (An engine
        # from an earlier setup already carries the marker; this covers one that does not.)
        _write_marker(engine)
        _rename(engine, old, sleep)
        _rename(new, engine, sleep)
        report(SetupStep("self-check", "", None, None))
        problem = _self_check(engine, helper, run, home)
        if problem is None:
            _remove_quietly(old)
            return
        _rename(engine, new, sleep)
        _remove_quietly(new)
        _rename(old, engine, sleep)
        raise _Stop(problem)
    _rename(new, engine, sleep)
    report(SetupStep("self-check", "", None, None))
    problem = _self_check(engine, helper, run, home)
    if problem is not None:
        _rename(engine, new, sleep)
        raise _Stop(problem)  # the new folder is removed by the caller


# ---- the start check -----------------------------------------------------------------------------------------------

def _relative_path_ok(path: object) -> bool:
    if not isinstance(path, str) or not path or "\\" in path or ":" in path:
        return False
    return all(part not in ("", ".", "..") for part in path.split("/"))


def engine_problem(engine: Path) -> str | None:
    """None when the engine is whole: its manifest reads as expected, is from this setup version and every listed file
    exists with its size. No hashing. Otherwise the plain-words reason, for the start check."""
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
    if version != SETUP_VERSION:
        return _DIFFERENT_SETUP
    files = manifest.get("files")
    if not isinstance(files, list):
        return _INCOMPLETE
    for entry in files:
        if not isinstance(entry, dict) or not _relative_path_ok(entry.get("path")) \
                or type(entry.get("size")) is not int:
            return _INCOMPLETE
        try:
            info = (engine.joinpath(*entry["path"].split("/"))).stat()
        except OSError:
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


def main() -> int:
    try:
        contain_self()  # first: pip and the helper then start inside the job and never outlive this process
    except OSError as error:
        print(f"Could not set up the clean-up of programs the setup starts ({error}).")
        return 1
    home = settings.home_dir(os.environ)
    try:
        engine = settings.load_settings(home, os.environ).engine
    except settings.SettingsError as error:  # the same message the tool's start gives
        print(error)
        return 1
    last_download = [None]

    def report(step: SetupStep) -> None:
        if step.stage == "download" and step.done_bytes != step.total_bytes:
            now = time.monotonic()
            if last_download[0] is not None and now - last_download[0] < 1.0:
                return  # a download is shown at most once a second; the end of each file always shows
            last_download[0] = now
        print(format_step(step), flush=True)

    result = setup_engine(home, engine, report, LockReservation(home))
    print(result.message, flush=True)
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
