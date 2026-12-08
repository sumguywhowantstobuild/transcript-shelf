"""First-time setup, the logic (Task 16, half 1; designs 2026-11-17 and 2026-11-20, sections 1, 4 and 5).

Everything the setup screen does that is not drawing: which steps are done, the programs list, fetching yt-dlp and checking it
against its published sums, the speech engine setup on a thread of its own, the packaged test clip, the transcripts folder
step in both modes, the backup's test push, the shortcuts and Make it a study library. No Qt is imported here, so all of it is
tested without a window; the screen (``setup_screen.py``) takes this module as its ``steps`` argument.

Rules that hold throughout:

* Every program (git, PowerShell) is started from an argument list through ``proc.run``, with a time limit, never through a
  shell. A path is only ever an element of that list, never text built into a script.
* Nothing is replaced or removed that this step did not make: a scaffold file that exists is kept as it is, a failure removes
  only the files and the ``.git`` folder this very run created, and the notes are never touched.
* Every library step first checks whether it is already done, so running it again after a crash finishes the job.
* What outside programs and sites say never reaches the person: each failure is one of the plain-words messages below.
"""

import ctypes
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import sys
import threading
import time
import uuid
import wave
from collections.abc import Callable, Mapping
from ctypes import wintypes
from dataclasses import dataclass, replace
from pathlib import Path

from transcript_shelf import captions, checker, engine_setup, net, proc, resources, rules, switcher
from transcript_shelf.cleanup import remove_run
from transcript_shelf.commit import (
    backup_privacy, connect_origin, git_lock, is_note_path, marker_committed, parse_github_remote, push_backup,
)
from transcript_shelf.deleted import read_deleted
from transcript_shelf.engine_setup import SetupStep
from transcript_shelf.gate import WindowReservation, WorkerGate
from transcript_shelf.line import Line
from transcript_shelf import repo as _repo
from transcript_shelf.repo import (ALLOW_PATH, BLOCKED_BY_PROTECTION, MARKER, _is_link, _probe_problem, note_path,
                                    repo_problem)
from transcript_shelf.settings import FileChanged, Settings, SettingsError, file_stamp, load_settings, write_values
from transcript_shelf.startup import tools_from

# ---- names the screens and the command share ----------------------------------------------------------------------------

SETUP_DONE_KEY = "setup_done"  # line meta, "1" once setup is done
MARKS_KEY = "setup_marks"  # line meta, a comma list of the marks below
TEST_ITEM_KEY = "setup_test_item"  # line meta, the id of the link Try one link added
CONVERSION_RECORD = "library-conversion.json"  # in the working folder: a conversion that was started and not finished
# The two names inside .git below, and the pathspec file's, are fixed format labels, not the product's name: libraries made
# before the rename carry them.
CONVERSION_ID_FILE = "study-transcriber-conversion"  # inside .git: the record's id, written right after git init
SETUP_ID_FILE = "study-transcriber-setup"  # inside .git: the mark of a repo first setup made, written right after git init
REQUIRED_STEPS = ("programs", "engine", "folder")  # Try one link is recommended, never needed to finish (Task 16b)
STEPS = ("programs", "engine", "folder", "phone", "shortcut", "test")
_MARKS = ("mode", "shortcut", "test", "phone-later")
_STEP_WORDS = {"programs": "Programs", "engine": "Speech engine", "folder": "Transcripts folder"}

YTDLP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
YTDLP_SUMS_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS"
PROCESSOR_NOTE = ("Transcribing on the processor is slower: a 10-minute video takes about 1 to 4 minutes on a recent "
                  "laptop.")
OTHER_SOFTWARE = "If this folder is inside OneDrive or another git repository, that software may copy your notes too."

# ---- plain words ---------------------------------------------------------------------------------------------------------

_NOT_SAVED = "The settings file could not be written, so nothing was saved."
_FINGERPRINT = ("A file didn't match its fingerprint. It was deleted, nothing was installed. Try again; if it happens twice, "
                "report it.")
_NOT_DOWNLOADED = "yt-dlp could not be downloaded. Check the internet connection and try again."
_CLIP_FAILED = "The engine ran but the test clip did not come out right. Run the setup again."
_CHECKING = "checking the engine with a test clip"
_LINK = "That folder is a link to somewhere else. Pick the real folder."
_OWN_FILES = "That folder is inside Transcript Shelf's own files. Pick another folder."
_NOT_A_FOLDER = "That is not a folder. Pick a folder."
_NOT_MADE = "The folder could not be created. Pick another folder."
_NOT_WRITTEN = "A file could not be written in that folder. Pick another folder."
_OTHER_FILES = "That folder has other files in it. Pick an empty folder, or one Transcript Shelf made before."
_GIT_NOT_RUN = "Git could not be run. Check that it is installed, then try again."
_GIT_FAILED = "Git could not finish setting up the folder. Try again."
_NEEDS_IDENTITY = "Git needs your name and email address for the notes' history. Fill them in and try again."
_FOLDER_READY = "Folder ready."
_LIBRARY_READY = "Folder ready. No backup yet: you can add one in Settings."
_CONVERTED = "Your transcripts are now kept as a study library. No backup yet: you can add one in Settings."
_UNEXPECTED_CONVERSION = ("The folder could not be made a study library because of an unexpected problem. Your notes were "
                          "not changed.")
_ALREADY_LIBRARY = "Your transcripts are already kept as a study library."
_NO_FOLDER = "The transcripts folder was not found, so it cannot be made a study library."
_GIT_NOT_OURS = ("This folder already has git history that Transcript Shelf did not make, so it was left as it is. A study "
                 "library needs a folder without it.")
_INSIDE_REPO = ("This folder is inside another git repository, so it was left as it is. Move your notes to a folder of "
                "their own first.")
_NOTE_CHANGED = ("A note changed while the library was being made, so nothing was committed. Open Make it a study library "
                 "again to see the list as it is now.")
_DELETED_BAD ="deleted.json in this folder is not a list Transcript Shelf can read, so nothing was changed. Fix or remove it first."
_OTHER_CONVERSION = "An earlier conversion of a different folder was never finished, so nothing was changed."
_NOT_PRIVATE = {
    "public": "This repository is public, so nothing was pushed. Make it private on GitHub first.",
    "unknown": "Could not tell that the repository is private, so nothing was pushed. Check the internet connection and try "
               "again.",
    "not-github": "That is not a GitHub repository address, so nothing was pushed.",
}
_DIFFERENT_ORIGIN = ("This folder already sends its backup to a different address, so nothing was pushed. Change that first "
                     "(see how-to.md in the folder).")
_NO_TEST_COMMIT = "The test commit could not be made, so nothing was pushed."
_FOLDER_CHANGED = "The folder changed while the backup was being checked. Test the backup again."
_PUSH_FAILED = "The test push did not go through. Check the internet connection and try again."
_PUSH_WORKED = "Backup works: a test push to GitHub went through."
_SHORTCUT_FAILED = "The shortcut could not be added."


@dataclass(frozen=True)
class StepResult:
    ok: bool
    message: str
    offer_processor: bool = False  # the engine step: the graphics card failed, so the processor is offered
    needs_identity: bool = False  # the folder step: git has no name and email, so the screen asks for them
    kept: tuple[str, ...] = ()  # names left exactly as they were, for the panel to say


# ---- the steps and their marks -------------------------------------------------------------------------------------------

def marks(line: Line) -> set[str]:
    """The marks set so far (a mark this version does not know is ignored)."""
    return {mark for mark in (line.meta_get(MARKS_KEY) or "").split(",") if mark in _MARKS}


def add_mark(line: Line, mark: str) -> None:
    if mark not in _MARKS:
        raise ValueError("not a mark setup keeps")
    found = marks(line) | {mark}
    line.meta_set(MARKS_KEY, ",".join(name for name in _MARKS if name in found))


def needs_setup(line: Line, start_held: bool) -> bool:
    """Whether first setup is to be shown. Never once it is done. An install that already works (a line with a filed note, or
    every start check passing) is marked done without the screen, so a working setup is never sent through it again."""
    if line.meta_get(SETUP_DONE_KEY):
        return False
    if line.filed_since(0) > 0 or not start_held:
        line.meta_set(SETUP_DONE_KEY, "1")
        return False
    return True


def can_finish(done: Mapping[str, bool]) -> tuple[bool, list[str]]:
    """Whether every required step is done, and the names of those that are not, in the screen's words."""
    todo = [_STEP_WORDS[step] for step in REQUIRED_STEPS if not done.get(step)]
    return not todo, todo


def finish(line: Line) -> None:
    line.meta_set(SETUP_DONE_KEY, "1")


def save_values(home: Path, changes: Mapping[str, str]) -> str | None:
    """Write settings with the file's stamp read just before. None when written, else the plain words. A hand edit made in the
    instant between the read and the write is read again (a few times) rather than lost or reported."""
    for _ in range(3):
        try:
            write_values(home, changes, file_stamp(home))
            return None
        except FileChanged:
            continue
        except (SettingsError, ValueError):
            return _NOT_SAVED
    return _NOT_SAVED


# ---- Programs ------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ProgramRow:
    name: str
    found: bool
    required: bool
    why: str
    winget: str | None  # the id for `winget install --id <id> -e`; None when winget does not carry it


def program_rows(settings: Settings, keep_as: str, which: Callable[[str], str | None] = shutil.which) -> list[ProgramRow]:
    """The programs the tool needs, found the way the start checks find them. Git is required only for a study library; Deno is
    never required (YouTube links need it, the rest work without it)."""
    ytdlp = settings.ytdlp.is_file() or which(str(settings.ytdlp)) is not None
    return [
        ProgramRow("FFmpeg and FFprobe", bool(which("ffmpeg") and which("ffprobe")), True,
                   "Read the sound out of each video.", "Gyan.FFmpeg"),
        ProgramRow("yt-dlp", ytdlp, True, "Downloads the video from its site.", None),
        ProgramRow("Git", which("git") is not None, keep_as == "library",
                   "Keeps the history of your notes, and the backup.", "Git.Git"),
        ProgramRow("Deno", which("deno") is not None, False,
                   "Lets the downloader open YouTube videos. Other sites work without it.", "DenoLand.Deno"),
    ]


def programs_done(rows: list[ProgramRow]) -> bool:
    return all(row.found for row in rows if row.required)


# ---- yt-dlp, checked against its sums ------------------------------------------------------------------------------------

_YTDLP_MAX_BYTES = 150_000_000  # the program is under 30 MB
_SUMS_MAX_BYTES = 1_000_000
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


def fetch_ytdlp(home: Path, target: Path, fetch=net.download_to_file,
                on_bytes: Callable[[int], None] | None = None) -> StepResult:
    """Download yt-dlp and its published ``SHA2-256SUMS`` into staging files beside ``target``, and put the program at
    ``target`` only when its SHA-256 is the one the sums list for ``yt-dlp.exe``. Any other outcome removes the files this call
    made, and nothing else, and says so in plain words (``home`` is kept for the frozen shape: the working folder)."""
    token = secrets.token_hex(6)
    staged = target.with_name(f"{target.name}.new-{token}")
    sums = target.with_name(f"{target.name}.sums-{token}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fetch(YTDLP_URL, staged, on_bytes, max_bytes=_YTDLP_MAX_BYTES)
        fetch(YTDLP_SUMS_URL, sums, None, max_bytes=_SUMS_MAX_BYTES)
        wanted = _listed_sum(sums)
        if wanted is None or _sha256_of(staged) != wanted:
            return StepResult(False, _FINGERPRINT)
        os.replace(staged, target)
        return StepResult(True, "yt-dlp is installed.")
    except (net.NetError, OSError):
        return StepResult(False, _NOT_DOWNLOADED)
    finally:
        for path in (staged, sums):  # only the two files this call named (the program is gone from ``staged`` once placed)
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def _listed_sum(path: Path) -> str | None:
    """The SHA-256 the sums file lists for ``yt-dlp.exe``: exactly one such line, in the ``<hash>  <name>`` shape."""
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    found = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == "yt-dlp.exe" and _SHA256.fullmatch(parts[0]):
            found.append(parts[0].lower())
    return found[0] if len(found) == 1 else None


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


# ---- the speech engine ---------------------------------------------------------------------------------------------------

_SMI_SECONDS = 10
_CARD_NAME_CHARS = 100


def _system_folder() -> Path:
    """Windows' own system folder (the one with the 64-bit programs), never a place found on PATH."""
    buffer = ctypes.create_unicode_buffer(260)
    if ctypes.WinDLL("kernel32").GetSystemDirectoryW(buffer, len(buffer)):
        return Path(buffer.value)
    return Path(os.environ.get("SystemRoot") or "C:\\Windows") / "System32"


def nvidia_driver_present() -> bool:
    """NVIDIA's driver library is in the system folder: a graphics card the engine can use is likely there."""
    return (_system_folder() / "nvcuda.dll").is_file()


def suggested_device() -> str:
    return "gpu" if nvidia_driver_present() else "cpu"


def graphics_card_name(run=proc.run) -> str | None:
    """The card's name from NVIDIA's own program in the system folder (never one found on PATH), or None on any failure. The
    name is shown as plain text, so control characters are dropped and it is cut short."""
    try:
        answer = run([str(_system_folder() / "nvidia-smi.exe"), "--query-gpu=name", "--format=csv,noheader"],
                     timeout=_SMI_SECONDS)
    except OSError:
        return None
    if answer.timed_out or answer.code != 0:
        return None
    for line in answer.out.splitlines():
        name = "".join(char for char in line if char.isprintable()).strip()
        if name:
            return name[:_CARD_NAME_CHARS]
    return None


def _clip_seconds(clip: Path) -> int:
    with wave.open(str(clip), "rb") as audio:
        return round(audio.getnframes() / audio.getframerate())


def try_clip(home: Path, settings: Settings, device: str) -> StepResult:
    """The packaged test clip through the engine (``captions.transcribe``, the one helper call) in a run folder of its own,
    removed after. It passes when the caption text, lower-cased, holds ``test``."""
    used = replace(settings, engine_device=device)
    clip = resources.path("data/test-clip.wav")
    runs = home / "runs"
    run_dir = runs / f"setup-clip-{secrets.token_hex(6)}"
    try:
        seconds = _clip_seconds(clip)
        runs.mkdir(parents=True, exist_ok=True)
        run_dir.mkdir()  # exclusive: a folder that is there is never reused
    except (OSError, EOFError, wave.Error):
        return StepResult(False, _CLIP_FAILED)
    started = time.monotonic()
    try:
        cues = captions.transcribe(tools_from(used), used, clip, run_dir / "engine")
    except Exception:  # whatever the engine did, the answer is the same words; its own output stays in the run folder only
        return StepResult(False, _CLIP_FAILED)
    finally:
        remove_run(home, str(run_dir))
    if "test" not in " ".join(cue.text for cue in cues).lower():
        return StepResult(False, _CLIP_FAILED)
    return StepResult(True, f"Engine works: a {seconds}-second test clip came out as text in "
                            f"{time.monotonic() - started:.1f} s.")


class EngineRun:
    """One engine setup: its latest step and, once it is over, its result. Written by the setup's own thread, read by the
    window on its timer, so every access takes the lock."""

    def __init__(self, device: str) -> None:
        self.device = device
        self._lock = threading.Lock()
        self._step: SetupStep | None = None
        self._result: StepResult | None = None
        self._clip = False

    @property
    def done(self) -> bool:
        with self._lock:
            return self._result is not None

    @property
    def result(self) -> StepResult | None:
        with self._lock:
            return self._result

    @property
    def step(self) -> SetupStep | None:
        with self._lock:
            return self._step

    def report(self, step: SetupStep) -> None:
        with self._lock:
            self._step = step

    def _checking(self) -> None:
        with self._lock:
            self._clip = True

    def _finish(self, result: StepResult) -> None:
        with self._lock:
            if self._result is None:
                self._result = result

    def text(self) -> str:
        """What the engine is doing, in plain words (the result's message once it is over)."""
        with self._lock:
            result, step, clip = self._result, self._step, self._clip
        if result is not None:
            return result.message
        if clip:
            return _CHECKING
        return switcher.step_words(step) if step is not None else "starting"


class _InnerReservation:
    """The reservation the engine setup is handed: the hold is already taken (and is kept by the caller), so taking it and
    giving it back change nothing."""

    def take(self) -> str | None:
        return None

    def give_back(self) -> None:
        pass


def start_engine(home: Path, settings: Settings, device: str, gate: WorkerGate, *, setup=engine_setup.setup_engine,
                 clip=try_clip) -> EngineRun:
    """Set up the engine for ``device`` on a thread of its own and return at once. The setup runs under the window's own
    reservation (the worker paused; refused while a link runs or another change holds the gate, and then nothing has changed),
    then the test clip, then ``ENGINE_DEVICE`` is saved: the engine on disk is for this device whatever the clip said, so the
    setting follows it. ``offer_processor`` is set for the graphics card when its self-check failed or the clip did not come
    out right."""
    run = EngineRun(device)

    def job() -> None:
        # One hold from the first look to the saved device: ``setup_engine`` gives back the reservation it is handed when it
        # ends, which would free the worker (and a second setup) while the clip runs on the new engine. So the setup is handed
        # a reservation that does nothing, and this outer one is given back only after the clip and the device save.
        reservation = WindowReservation(gate)
        try:
            refusal = reservation.take()
            if refusal is not None:
                run._finish(StepResult(False, refusal))
                return
            outcome = setup(home, settings.engine, run.report, _InnerReservation(), device=device)
            if not outcome.ok:
                result = StepResult(False, outcome.message,
                                    offer_processor=device == "gpu" and outcome.message == engine_setup._GRAPHICS_STOP)
            else:
                run._checking()
                clipped = clip(home, settings, device)
                problem = save_values(home, {"ENGINE_DEVICE": device})
                if problem is not None:
                    result = StepResult(False, problem)
                elif clipped.ok:
                    result = clipped
                else:
                    result = replace(clipped, offer_processor=device == "gpu")
        except BaseException:  # nothing may leave a run unfinished: the screen would say WORKING for ever
            result = StepResult(False, switcher._UNEXPECTED)
        finally:
            reservation.give_back()  # (nothing if the setup already did)
        run._finish(result)

    threading.Thread(target=job, name="first-setup-engine", daemon=True).start()
    return run


# ---- the transcripts folder ----------------------------------------------------------------------------------------------

_FOLDER_IDS = {"documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7", "programs": "A77F5D77-2E2B-44C3-A6A2-ABA601054A51",
               "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "profile": "5E6C858F-0E22-4760-9AFE-EA3317B67173"}
_GIT_SECONDS = 60
_IDENTITY_SECONDS = 30
_PLATFORM_FOLDERS = frozenset(rules.PLATFORMS)


class _Guid(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]


def _known_folder(which: str) -> Path | None:
    """One of Windows' known folders (``documents``, ``programs`` for the Start menu's Programs, ``desktop``) through
    ``SHGetKnownFolderPath``; None when Windows will not say."""
    try:
        guid = _Guid.from_buffer_copy(uuid.UUID(_FOLDER_IDS[which]).bytes_le)
        shell32, ole32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
        shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(_Guid), wintypes.DWORD, wintypes.HANDLE,
                                                 ctypes.POINTER(ctypes.c_void_p)]
        shell32.SHGetKnownFolderPath.restype = ctypes.c_long
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        pointer = ctypes.c_void_p()
        status = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(pointer))
        try:
            text = ctypes.wstring_at(pointer.value) if status == 0 and pointer.value else ""
        finally:
            ole32.CoTaskMemFree(pointer)
        return Path(text) if text else None
    except (OSError, KeyError, ValueError, AttributeError):
        return None


def suggested_folder() -> Path:
    """The person's own user folder (the Profile known folder, falling back to ``%USERPROFILE%``) plus ``Transcripts``.
    Not Documents: Windows' ransomware protection (Controlled folder access), when it is on, guards Documents, Pictures,
    Music and Videos against programs it does not know, and a new Transcript Shelf is one (Task 19 live check, Defender event
    1123); the user folder itself is not among the places it guards. OneDrive does not sync it either."""
    profile = _known_folder("profile") or Path(os.environ.get("USERPROFILE") or Path.home())
    return profile / "Transcripts"


def _git(git, folder: Path, *args: str, literal: bool = False) -> proc.Result:
    """One git call in ``folder`` (an argument list; never a prompt). ``literal`` makes every path git is given a plain path
    (``GIT_LITERAL_PATHSPECS``: no pattern, no pathspec magic). A git that cannot be started is ``_GitNotRun``."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if literal:
        env["GIT_LITERAL_PATHSPECS"] = "1"
    try:
        return git(["git", "-C", str(folder), *args], env=env, timeout=_GIT_SECONDS)
    except OSError:
        raise _GitNotRun from None


class _GitNotRun(Exception):
    pass


class _Refused(Exception):
    """A step that stops with these plain words."""


def git_identity_missing(home: Path, git=proc.run) -> bool:
    """Whether git's ``user.name`` or ``user.email`` is empty, asked outside any repository (from the working folder, with
    git told not to look above it), so only the system and global values count: a repo found higher up never answers. A git
    that cannot be started raises ``OSError``."""
    try:
        home.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CEILING_DIRECTORIES": str(home.parent)}
    for key in ("user.name", "user.email"):
        answer = git(["git", "config", "--get", key], env=env, cwd=home, timeout=_IDENTITY_SECONDS)
        if answer.code != 0 or not answer.out.strip():
            return True
    return False


def prepare_folder(home: Path, settings: Settings, folder: Path, mode: str, *,
                   identity: tuple[str, str] | None = None, git=proc.run) -> StepResult:
    """The Transcripts folder step, in the design's fixed order: the folder is checked (made when missing, not a link, not
    inside the working folder's ``captions\\`` or the engine folder), the probes run, then for a **folder** the marker and
    README are made exclusively and ``repo_problem`` looks last (so an empty folder passes); for a **library** an existing
    library is accepted as it is, anything else must hold nothing but what this step makes, and git is set up in steps that
    each check whether they are done. Success saves ``TRANSCRIPTS_PATH``."""
    if mode not in ("folder", "library"):
        raise ValueError("the folder is kept as a folder or a library")
    folder = home / folder  # as ``load_settings`` reads a path setting: a relative one is the working folder's; an absolute one wins
    try:
        problem = _folder_problem(home, settings, folder)
        if problem is not None:
            return StepResult(False, problem)
        if mode == "folder":
            return _prepare_plain(home, settings, folder, git)
        return _prepare_library(home, settings, folder, identity, git)
    except _GitNotRun:
        return StepResult(False, _GIT_NOT_RUN)
    except _Refused as stop:
        return StepResult(False, str(stop))
    except OSError:
        return StepResult(False, _NOT_WRITTEN)


def _folder_problem(home: Path, settings: Settings, folder: Path) -> str | None:
    if _is_link(folder):
        return _LINK
    if folder.exists() and not folder.is_dir():
        return _NOT_A_FOLDER
    real = Path(os.path.realpath(folder))
    for own in (home / "captions", settings.engine):
        if real.is_relative_to(Path(os.path.realpath(own))):
            return _OWN_FILES
    return None


def _protection_advice() -> str:
    """What to do when Windows' ransomware protection refuses the picked folder (the design: the steps to allow Transcript Shelf
    or to move the folder), said after the refusal on the setup screen."""
    return (f" Pick a folder it does not guard, such as {suggested_folder()}, or allow Transcript Shelf in {ALLOW_PATH} "
            "(Add an allowed app, then Recently blocked apps, and pick TranscriptShelf.exe), then quit Transcript Shelf and open "
            "it again.")


def _make_folder(folder: Path) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        # Judged at the nearest folder above that is there (the one a new folder was refused in); none, as for a drive
        # that is not there, is never the protection.
        there = next((above for above in folder.parents if above.is_dir()), None)
        if there is not None and _repo.refused_in(error, there) and _repo.ransomware_protection_on():
            raise _Refused(f"The folder at {folder} could not be created{BLOCKED_BY_PROTECTION}{_protection_advice()}") from None
        raise _Refused(_NOT_MADE) from None


def _probes(folder: Path) -> None:
    problem = _probe_problem(folder, f"The folder at {folder}")
    if problem is not None:
        raise _Refused(problem + (_protection_advice() if problem.endswith(BLOCKED_BY_PROTECTION) else ""))


def _shipped(stored: str) -> bytes:
    return resources.path(f"scaffold/{stored}").read_bytes()


def _same_bytes(path: Path, data: bytes) -> bool:
    """A plain file (not a link) that holds exactly ``data``."""
    try:
        return not _is_link(path) and path.is_file() and path.read_bytes() == data
    except OSError:
        return False


def _write_exclusive(path: Path, data: bytes, made: list[Path] | None = None) -> None:
    """Create ``path`` with ``data``, never over a file that is there (``FileExistsError``, and then nothing was made). The file
    is the run's own from the moment it exists: it is added to ``made`` at once, and a write that fails (a full disk) removes
    the half-written file before the error goes on, so a retry never meets it as if it were somebody's file."""
    out = open(path, "xb")
    if made is not None:
        made.append(path)
    try:
        with out:
            out.write(data)
    except OSError:
        try:
            path.unlink(missing_ok=True)
            if made is not None:
                made.remove(path)  # gone: nothing left for a rollback to look for
        except OSError:
            pass  # still there: it stays in ``made``, so a rollback tries again
        raise


def _copy_scaffold(folder: Path, files: Mapping[str, str], made: list[Path] | None = None,
                   leave: frozenset[str] = frozenset()) -> tuple[str, ...]:
    """Create each scaffold file under its real name unless something is there already; the names of those left as they were
    (an existing file that holds other bytes than the shipped ones) come back. Files made are added to ``made``. A name in
    ``leave`` is not looked at."""
    kept: list[str] = []
    for stored, target in files.items():
        if target in leave:
            continue
        path = folder / target
        data = _shipped(stored)
        if os.path.lexists(path):
            if not _same_bytes(path, data):
                kept.append(target)
            continue
        _write_exclusive(path, data, made)
    return tuple(kept)


def _prepare_plain(home: Path, settings: Settings, folder: Path, git) -> StepResult:
    _make_folder(folder)
    _probes(folder)
    kept = _copy_scaffold(folder, resources.FOLDER_SCAFFOLD)
    problem = repo_problem(replace(settings, transcripts=folder, keep_as="folder"), git)
    if problem is not None:
        return StepResult(False, problem)
    return _saved_folder(home, folder, _FOLDER_READY, kept)


def _saved_folder(home: Path, folder: Path, message: str, kept: tuple[str, ...]) -> StepResult:
    problem = save_values(home, {"TRANSCRIPTS_PATH": str(folder)})
    return StepResult(False, problem) if problem is not None else StepResult(True, message, kept=kept)


def _prepare_library(home: Path, settings: Settings, folder: Path, identity: tuple[str, str] | None, git) -> StepResult:
    used = replace(settings, transcripts=folder, keep_as="library")
    if folder.is_dir():
        if repo_problem(used, git) is None and _marker_committed(git, folder):  # a library already: taken as it is
            return _saved_folder(home, folder, _LIBRARY_READY, ())
        _require_only_scaffold(folder, git)
    if identity is None and _identity_missing(home, git):
        return StepResult(False, _NEEDS_IDENTITY, needs_identity=True)
    _make_folder(folder)
    _probes(folder)
    unborn = (folder / ".git").is_dir()
    if not os.path.lexists(folder / ".git"):
        _require_git(_git(git, folder, "init", "-b", "main"))
        (folder / ".git" / SETUP_ID_FILE).write_text(secrets.token_hex(16), encoding="utf-8")  # this step's own repo
    elif unborn:  # an earlier run stopped before its commit: the branch is made sure of, nothing else is redone
        _require_git(_git(git, folder, "symbolic-ref", "HEAD", "refs/heads/main"))
    if identity is not None:
        _set_identity(git, folder, identity)
    kept = _copy_scaffold(folder, resources.REQUIRED_SCAFFOLD)
    _exclude_local_claude(folder)
    paths = [target for target in resources.REQUIRED_SCAFFOLD.values() if target != "CLAUDE.md" and target not in kept]
    _commit_start(git, folder, paths)
    problem = repo_problem(used, git)
    if problem is not None:
        return StepResult(False, problem)
    return _saved_folder(home, folder, _LIBRARY_READY, kept)


def _marker_committed(git, folder: Path) -> bool:
    try:
        return marker_committed(folder, git)  # the check Settings makes too (commit.marker_committed)
    except OSError:
        raise _GitNotRun from None


def _identity_missing(home: Path, git) -> bool:
    try:
        return git_identity_missing(home, git)
    except OSError:
        raise _GitNotRun from None


def _require_only_scaffold(folder: Path, git) -> None:
    """A folder that is not yet a library may hold only what this step makes (the scaffold's names, and a ``.git`` an earlier
    run of this step left before its commit). Anything else is refused, and nothing is changed."""
    allowed = set(resources.REQUIRED_SCAFFOLD.values()) | {".git"}
    try:
        names = {entry.name for entry in os.scandir(folder)}
    except OSError:
        raise _Refused(_OTHER_FILES) from None
    if not names <= allowed:
        raise _Refused(_OTHER_FILES)
    if ".git" in names:
        gitdir = folder / ".git"
        # Only a repo this step made (it writes its mark into ``.git`` right after ``git init``) is built on, and git is not
        # even run in any other: an empty repository of somebody else's keeps its branch, its config and its hooks.
        if _is_link(gitdir) or not gitdir.is_dir() or not _is_regular_file(gitdir / SETUP_ID_FILE):
            raise _Refused(_OTHER_FILES)
        if _git(git, folder, "rev-parse", "--verify", "--quiet", "HEAD").code == 0:
            raise _Refused(_OTHER_FILES)  # it has history by now: not an interrupted first setup


def _is_regular_file(path: Path) -> bool:
    return not _is_link(path) and path.is_file()


def _require_git(result: proc.Result) -> None:
    if result.timed_out or result.code != 0:
        raise _Refused(_GIT_FAILED)


def _set_identity(git, folder: Path, identity: tuple[str, str]) -> None:
    """The name and email for this repo only (``--local``): the person's own git setup is not touched."""
    for key, value in zip(("user.name", "user.email"), identity):
        _require_git(_git(git, folder, "config", "--local", key, value))


def _exclude_local_claude(folder: Path) -> None:
    """``/CLAUDE.md`` once in ``.git/info/exclude``: the local file stays out of git whatever the folder's own .gitignore says."""
    exclude = folder / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    try:
        current = exclude.read_bytes()
    except FileNotFoundError:
        current = b""
    if "/CLAUDE.md" in current.decode("utf-8", errors="replace").splitlines():
        return
    with open(exclude, "ab") as out:
        out.write((b"" if not current or current.endswith(b"\n") else b"\n") + b"/CLAUDE.md\n")


def _commit_start(git, folder: Path, paths: list[str]) -> None:
    """Add and commit exactly ``paths`` as ``transcripts: start`` unless that is done already (nothing of them is left to
    commit and there is a commit)."""
    spec = _write_pathspec_file(folder, paths)
    try:
        given = (f"--pathspec-from-file={spec}", "--pathspec-file-nul")
        _require_git(_git(git, folder, "add", *given, literal=True))
        status = _git(git, folder, "status", "--porcelain", "-z", "--untracked-files=no", "--no-renames")
        _require_git(status)
        has_commit = _git(git, folder, "rev-parse", "--verify", "--quiet", "HEAD").code == 0
        if not has_commit or _staged_among(status.out, paths):
            _require_git(_git(git, folder, "commit", "-m", "transcripts: start", "--only", *given, literal=True))
    finally:
        try:
            spec.unlink(missing_ok=True)
        except OSError:
            pass


def _write_pathspec_file(folder: Path, paths: list[str]) -> Path:
    """The paths for one git call, NUL-separated, in a file of its own inside ``.git`` (made exclusively, removed by the
    caller): a few hundred notes would not fit on Windows' command line, and git reads each entry literally."""
    path = folder / ".git" / f"study-transcriber-paths-{secrets.token_hex(6)}"  # a fixed format label, not the product's name
    with open(path, "xb") as out:
        out.write(b"".join(item.encode("utf-8") + b"\0" for item in paths))
    return path


def _staged_among(status: str, paths: list[str]) -> bool:
    """Whether ``git status --porcelain -z`` lists any of ``paths`` as changed in the index (what ``commit --only`` would take)."""
    wanted = set(paths)
    return any(entry[0] not in " ?!" and entry[3:] in wanted for entry in status.split("\0") if len(entry) > 3)


# ---- the backup ----------------------------------------------------------------------------------------------------------

def check_backup(address: str, folder: Path, github=net.github, git=proc.run) -> str:
    """``private``, ``public`` or ``unknown`` (``commit.backup_privacy``'s answers), or ``not-github`` when the address is not
    a GitHub repository in one of the two shapes the tool reads; nothing is asked of anyone for that."""
    if parse_github_remote(address) is None:
        return "not-github"
    return backup_privacy(address, github, git, folder)


def library_note_count(folder: Path, git=proc.run) -> int:
    """How many transcript notes are committed on ``main`` in ``folder`` (0 when there is no such branch, no repository or git
    cannot be run): the history a first push to an empty backup would send, for the confirm text."""
    try:
        listed = _git(git, folder, "ls-tree", "-r", "-z", "--name-only", "refs/heads/main")
    except _GitNotRun:
        return 0
    if listed.timed_out or listed.code != 0:
        return 0
    return sum(1 for path in listed.out.split("\0") if is_note_path(path) and checker._folder_of(path) is not None)


def _same_place(first: Path, second: Path) -> bool:
    return _real(first) == _real(second)


def test_push(home: Path, settings: Settings, address: str, *, folder: Path, git=proc.run,
              github=net.github) -> StepResult:
    """Prove the backup works: only for the folder and mode the person checked it for (``folder``: the settings' transcripts
    folder must still be it, kept as a library, a repository of its own with the marker committed; anything else is refused
    with nothing changed), and only when the address is shown to be private (asked here again, so a yes given earlier is not
    taken on trust). ``origin`` is made (or found to be this address already), ``TRANSCRIPTS_REMOTE`` is saved, an empty commit
    ``transcripts: backup test`` is made with ``--only`` and no path (so nothing that is staged goes with it) and
    ``push_backup`` sends it. A ``public``, ``unknown`` or ``not-github`` answer pushes nothing and saves nothing. ``github`` is
    the check's own way to GitHub (replaced in tests)."""
    try:
        if (settings.keep_as != "library" or not _same_place(settings.transcripts, folder)
                or repo_problem(settings, git) is not None or not _marker_committed(git, settings.transcripts)):
            return StepResult(False, _FOLDER_CHANGED)
    except _GitNotRun:
        return StepResult(False, _GIT_NOT_RUN)
    folder = settings.transcripts
    answer = check_backup(address, folder, github, git)
    if answer != "private":
        return StepResult(False, _NOT_PRIVATE.get(answer, _NOT_PRIVATE["unknown"]))
    with git_lock():  # these are git writes in the library, like a batch's and a delete's: one at a time with them
        try:
            try:
                connected = connect_origin(folder, address, git)  # the rule Settings applies too (commit.connect_origin)
            except OSError:
                raise _GitNotRun from None
            if connected == "different":
                return StepResult(False, _DIFFERENT_ORIGIN)
            if connected == "failed":
                return StepResult(False, _GIT_FAILED)
            problem = save_values(home, {"TRANSCRIPTS_REMOTE": address})
            if problem is not None:
                return StepResult(False, problem)
            committed = _git(git, folder, "commit", "--only", "--allow-empty", "-m", "transcripts: backup test")
            if committed.timed_out or committed.code != 0:
                return StepResult(False, _NO_TEST_COMMIT)
        except _GitNotRun:
            return StepResult(False, _GIT_NOT_RUN)
        pushed = push_backup(replace(settings, transcripts_remote=address), git, privacy=lambda remote: "private")
    if pushed.state == "pushed":
        return StepResult(True, _PUSH_WORKED)
    return StepResult(False, pushed.message or _PUSH_FAILED)


# ---- the shortcuts -------------------------------------------------------------------------------------------------------

_POWERSHELL_SECONDS = 60
# The script is this fixed text and nothing is formatted into it. PowerShell joins what follows the script on the command line
# onto the end of the script, so it ends in a comment mark: the paths after it are only a comment to PowerShell, and the
# script reads them whole from the process's own argument list (index 5 on: the program, three switches, this text).
SHORTCUT_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; $a = [Environment]::GetCommandLineArgs(); "
    "$shell = New-Object -ComObject WScript.Shell; "
    "foreach ($link in @($a[7], $a[8])) { if ($link) { $s = $shell.CreateShortcut($link); $s.TargetPath = $a[5]; "
    "$s.Arguments = '-m transcript_shelf'; $s.WorkingDirectory = $a[6]; $s.Description = 'Transcript Shelf'; $s.Save() } }; "
    "exit 0 #")


def shortcut_by_installer() -> bool:
    """The installer (a frozen build) made the shortcuts already."""
    return bool(getattr(sys, "frozen", False))


def make_shortcuts(start_menu: bool, desktop: bool, run=proc.run) -> StepResult:
    """``Transcript Shelf.lnk`` for ``pythonw.exe -m transcript_shelf`` (beside this program's Python) in the Start menu's Programs
    folder and on the desktop, made by PowerShell's ``WScript.Shell`` from the fixed script. Every path is an element of the
    argument list; one that holds a line break, or a known folder Windows will not name, stops it before PowerShell runs."""
    if not (start_menu or desktop):
        return StepResult(False, "Tick at least one place.")
    places = []
    for wanted, which in ((start_menu, "programs"), (desktop, "desktop")):
        if not wanted:
            places.append("")
            continue
        folder = _known_folder(which)
        if folder is None:
            return StepResult(False, _SHORTCUT_FAILED)
        places.append(str(folder / "Transcript Shelf.lnk"))
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    arguments = [str(pythonw), str(python.parent), *places]
    if not pythonw.is_file() or any(re.search(r"[\r\n\x00]", argument) for argument in arguments):
        return StepResult(False, _SHORTCUT_FAILED)
    try:
        powershell = _system_folder() / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        done = run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", SHORTCUT_SCRIPT, *arguments],
                   timeout=_POWERSHELL_SECONDS)
    except OSError:
        return StepResult(False, _SHORTCUT_FAILED)
    if done.timed_out or done.code != 0:
        return StepResult(False, _SHORTCUT_FAILED)
    if start_menu and desktop:
        return StepResult(True, "Added to the Start menu and to the desktop.")
    return StepResult(True, "Added to the Start menu." if start_menu else "Added to the desktop.")


# ---- Make it a study library ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class LibraryPreview:
    """What converting will do, shown before it is done. ``notes``: the transcript notes that will be committed;
    ``scaffold``: the scaffold files (the marker included, the README and the local CLAUDE.md not) that will be committed;
    ``readme``: ``"replace"`` (the folder README the tool shipped, or none, becomes the library README and is committed) or
    ``"keep"`` (a README that was changed is kept, named and left out); ``untracked``: what stays out of git, by name;
    ``resume``: this finishes a conversion of the tool's own that was started before."""

    notes: tuple[str, ...]
    scaffold: tuple[str, ...]
    readme: str
    untracked: tuple[str, ...]
    resume: bool


@dataclass(frozen=True)
class _Plan:
    resume: bool
    id: str | None  # the record's id when this resumes a conversion


def conversion_running(home: Path, git=proc.run, environ: Mapping[str, str] | None = None) -> bool:
    """A conversion was started and not finished (its record is there). Filing from the command is refused while it is.

    A record whose folder is already a finished library is not a conversion that is running: the process ended between
    writing ``KEEP_AS`` and removing the record (Task 16 finding 12). The first reader finds that out and removes the
    record. It is finished only when all of these hold: the record names the folder the settings name now, ``KEEP_AS`` is
    ``library`` for it, it is the top of its own git repository holding the marker, and ``main`` has a commit that holds the
    marker. A record that cannot be read, or anything that cannot be shown (git cannot be run, the settings cannot be read),
    still answers True: the record is then the resume's."""
    if not os.path.lexists(Path(home) / CONVERSION_RECORD):
        return False
    if _finished_library(Path(home), git, os.environ if environ is None else environ):
        try:
            (Path(home) / CONVERSION_RECORD).unlink(missing_ok=True)
        except OSError:
            pass  # it is finished all the same: the next reader tries the removal again
        return False
    return True


def _finished_library(home: Path, git, environ: Mapping[str, str]) -> bool:
    record = _read_record(home)
    if record is None:
        return False
    try:
        settings = load_settings(home, environ)
    except SettingsError:
        return False
    folder = settings.transcripts
    if settings.keep_as != "library" or os.path.normcase(record["folder"]) != _real(folder):
        return False
    try:
        return (repo_problem(settings, git) is None and _git(git, folder, "cat-file", "-e", f"main:{MARKER}").code == 0)
    except (_GitNotRun, OSError):
        return False


def _real(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _read_record(home: Path) -> dict | None:
    """The record ``{"folder", "id"}``, or None when there is none or it cannot be used."""
    try:
        data = json.loads((Path(home) / CONVERSION_RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if isinstance(data, dict) and isinstance(data.get("folder"), str) and isinstance(data.get("id"), str) and data["id"]:
        return data
    return None


def _write_record(home: Path, folder: Path, token: str) -> None:
    path = Path(home) / CONVERSION_RECORD
    temporary = path.with_name(f".{CONVERSION_RECORD}.{secrets.token_hex(6)}.tmp")
    try:
        home.mkdir(parents=True, exist_ok=True)
        with open(temporary, "xb") as out:
            out.write(json.dumps({"folder": _real(folder), "id": token}).encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _git_id(folder: Path) -> str | None:
    try:
        return (folder / ".git" / CONVERSION_ID_FILE).read_text(encoding="utf-8").strip() or None
    except (OSError, UnicodeDecodeError):
        return None


def _preflight(home: Path, settings: Settings, git) -> _Plan | str:
    """The design's preflight (section 5): a refusal in plain words, or the plan. Nothing is changed (the probes make and
    remove files of their own). A folder that is not a link, holds the marker and passes the folder checks, with no ``.git``
    (the tool's own unfinished conversion apart) and not inside another git work tree, and a ``deleted.json`` that can be
    read."""
    folder = settings.transcripts
    if settings.keep_as == "library":
        return _ALREADY_LIBRARY
    if _is_link(folder):
        return _LINK
    if not folder.is_dir():
        return _NO_FOLDER
    problem = repo_problem(replace(settings, keep_as="folder"), git)
    if problem is not None:
        return problem
    record = _read_record(home)
    if record is not None and os.path.normcase(record["folder"]) != _real(folder):
        return _OTHER_CONVERSION
    mine = record["id"] if record is not None else None
    if os.path.lexists(folder / ".git"):
        gitdir = folder / ".git"
        if mine is None or _is_link(gitdir) or not gitdir.is_dir() or _git_id(folder) != mine:
            return _GIT_NOT_OURS
    else:
        try:
            inside = _git(git, folder, "rev-parse", "--is-inside-work-tree")
        except _GitNotRun:
            return _GIT_NOT_RUN
        if inside.code == 0 and inside.out.strip() == "true":
            return _INSIDE_REPO
    if read_deleted(folder).problem is not None:
        return _DELETED_BAD
    return _Plan(resume=record is not None, id=mine)


def _transcript_notes(folder: Path) -> tuple[list[str], dict[str, list[str]]]:
    """The notes that will be committed, and the other entries of each platform folder, both as paths relative to ``folder``.
    A note is ``<platform>/<name>.md`` that passes ``note_path`` and the transcript checker; a platform folder that is a link
    is not looked into."""
    notes: list[str] = []
    others: dict[str, list[str]] = {}
    for platform in rules.PLATFORMS:
        platform_folder = folder / platform
        if _is_link(platform_folder) or not platform_folder.is_dir():
            continue
        try:
            entries = sorted(entry.name for entry in os.scandir(platform_folder))
        except OSError:
            continue
        for name in entries:
            rel = f"{platform}/{name}"
            path = note_path(folder, rel)
            if path is not None and not _is_link(path) and path.is_file() and not checker.check_file(folder, rel):
                notes.append(rel)
            else:
                others.setdefault(platform, []).append(rel)
    return notes, others


# The SHA-256 of each folder README an earlier version wrote into people's folders, kept beside the one this version ships so
# a folder made by that version is still recognised as the app's own (and replaced by "Make it a study library") and a README
# the person changed is still kept. Newest last; 0.2.0's is the first.
EARLIER_FOLDER_READMES = ("e26ad69bedfabfa51b457e677052f91b29973ce88759be78868bee8d07cdad70",)


def _is_folder_readme(path: Path) -> bool:
    """A plain file (not a link) that is byte for byte the folder README this version ships or one an earlier version shipped."""
    if _same_bytes(path, _shipped("folder-readme.md")):
        return True
    try:
        if _is_link(path) or not path.is_file():
            return False
        return hashlib.sha256(path.read_bytes()).hexdigest() in EARLIER_FOLDER_READMES
    except OSError:
        return False


def _readme_state(folder: Path) -> str:
    """``replace`` when README.md is not there or is byte for byte a README the tool shipped (the folder's, this version's or
    an earlier one's, or the library's when an earlier run already replaced it); ``keep`` for any other."""
    path = folder / "README.md"
    if not os.path.lexists(path):
        return "replace"
    return "replace" if _is_folder_readme(path) or _same_bytes(path, _shipped("README.md")) else "keep"


def library_preview(home: Path, settings: Settings, git=proc.run) -> LibraryPreview | str:
    """What converting the folder into a study library would do, or why it will not (a string, in plain words; nothing has
    been changed)."""
    plan = _preflight(home, settings, git)
    if isinstance(plan, str):
        return plan
    folder = settings.transcripts
    notes, others = _transcript_notes(folder)
    scaffold: list[str] = []
    untracked: list[str] = [rel for rels in others.values() for rel in rels]
    for stored, target in resources.REQUIRED_SCAFFOLD.items():
        if target == "README.md":
            continue
        path = folder / target
        ours = not os.path.lexists(path) or _same_bytes(path, _shipped(stored))
        if target == MARKER and _is_regular_file(path):
            ours = True  # the folder's own marker (folder setup keeps one with other bytes) is committed as it is
        if target == "CLAUDE.md":  # the local file: never committed, only named when the person's own is there
            if not ours:
                untracked.append(target)
        elif ours:
            scaffold.append(target)
        else:
            untracked.append(target)
    readme = _readme_state(folder)
    if readme == "keep":
        untracked.append("README.md")
    committed_top = {".git", "README.md", *resources.REQUIRED_SCAFFOLD.values()}
    try:
        top = sorted(entry.name for entry in os.scandir(folder))
    except OSError:
        top = []
    for name in top:
        if name in committed_top:
            continue
        if name in _PLATFORM_FOLDERS and not _is_link(folder / name) and (folder / name).is_dir():
            continue  # its own entries are listed above, one by one
        untracked.append(name)
    return LibraryPreview(tuple(sorted(notes)), tuple(sorted(scaffold)), readme, tuple(sorted(set(untracked))),
                          plan.resume)


class _Made:
    """What one conversion run made, so a failure before the commit removes exactly that."""

    def __init__(self) -> None:
        self.git = False
        self.record = False
        self.files: list[Path] = []
        self.readme: bytes | None = None  # the README's own bytes before this run replaced it
        self.committed = False


def make_library(home: Path, settings: Settings, preview: LibraryPreview, gate: WorkerGate, *,
                 identity: tuple[str, str] | None = None, publish: Callable[[str], None] | None = None,
                 git=proc.run) -> StepResult:
    """Make the folder a study library, under the window's own reservation (the worker is paused and a link that runs refuses
    it; the record in the working folder makes command filing refuse too). The steps repeat safely: each first looks whether it
    is done. Exactly the listed paths are committed; the branch and the committed marker are checked again before ``KEEP_AS``
    is written. A failure before the commit removes only the ``.git`` and scaffold files this run made (and puts a README it
    replaced back); after the commit the record stays, so the next try resumes. Notes are never touched."""
    reservation = WindowReservation(gate)
    refusal = reservation.take()
    if refusal is not None:
        return StepResult(False, refusal)
    try:
        return _convert(home, settings, preview, identity, git, publish)
    finally:
        reservation.give_back()


def _convert(home: Path, settings: Settings, preview: LibraryPreview, identity: tuple[str, str] | None, git,
             publish: Callable[[str], None] | None = None) -> StepResult:
    try:
        plan = _preflight(home, settings, git)
        if isinstance(plan, str):
            return StepResult(False, plan)
        if identity is None and _identity_missing(home, git):
            return StepResult(False, _NEEDS_IDENTITY, needs_identity=True)
    except _GitNotRun:
        return StepResult(False, _GIT_NOT_RUN)
    made = _Made()
    try:
        return _run_conversion(home, settings, preview, plan, identity, git, made, publish)
    except Exception as failure:  # (a crash that is not an Exception leaves things as they are, for a resume)
        if not made.committed:
            _undo(home, settings.transcripts, made)
        if isinstance(failure, _GitNotRun):
            return StepResult(False, _GIT_NOT_RUN)
        return StepResult(False, str(failure) if isinstance(failure, _Refused) else _UNEXPECTED_CONVERSION)


def _run_conversion(home: Path, settings: Settings, preview: LibraryPreview, plan: _Plan, identity, git,
                    made: _Made, publish: Callable[[str], None] | None = None) -> StepResult:
    folder = settings.transcripts
    used = replace(settings, keep_as="library")
    _checked_notes(folder, preview)  # before anything is changed: a note that is no longer what was shown stops it here
    if plan.id is None:
        token = secrets.token_hex(16)
        _write_record(home, folder, token)
        made.record = True
    else:
        token = plan.id
    if not os.path.lexists(folder / ".git"):
        _require_git(_git(git, folder, "init", "-b", "main"))
        made.git = True
        (folder / ".git" / CONVERSION_ID_FILE).write_text(token, encoding="utf-8")
    elif _git(git, folder, "rev-parse", "--verify", "--quiet", "HEAD").code != 0:
        _require_git(_git(git, folder, "symbolic-ref", "HEAD", "refs/heads/main"))
    if identity is not None:
        _set_identity(git, folder, identity)
    kept: list[str] = []
    commit_readme = _place_readme(folder, preview, made, kept)
    scaffold = [name for name in preview.scaffold]
    leave = frozenset({"README.md"})
    # An existing marker is the folder's own and is committed as it is (the preview listed it), so it is never "kept".
    kept.extend(name for name in _copy_scaffold(folder, resources.REQUIRED_SCAFFOLD, made.files, leave) if name != MARKER)
    scaffold = [name for name in scaffold if name not in kept]
    _exclude_local_claude(folder)
    notes = _checked_notes(folder, preview)  # and again right before the staging: what is committed passed the checker just now
    paths = [*notes, *scaffold, *(["README.md"] if commit_readme else [])]
    _commit_start(git, folder, paths)
    made.committed = True
    branch = _git(git, folder, "symbolic-ref", "--short", "-q", "HEAD")
    problem = repo_problem(used, git)
    if branch.code != 0 or branch.out.strip() != "main" or not _marker_committed(git, folder) or problem is not None:
        return StepResult(False, problem or _GIT_FAILED, kept=tuple(kept))
    # The mode and the backup address change in one write: an address left from folder mode is not the new library's (the
    # person sets one for it, and it is checked then), so it must not be used from the first batch on.
    saved = save_values(home, {"KEEP_AS": "library", "TRANSCRIPTS_REMOTE": ""})
    if saved is not None:
        return StepResult(False, saved, kept=tuple(kept))
    if publish is not None:
        try:
            publish("library")  # still under the hold: the worker's next link already sees the library
        except Exception:  # the conversion is done and saved whatever the window does with the news
            pass
    try:
        (Path(home) / CONVERSION_RECORD).unlink(missing_ok=True)
    except OSError:
        pass
    return StepResult(True, _CONVERTED, kept=tuple(kept))


def _still_a_note(folder: Path, rel: str) -> bool:
    """A listed note is committed only if it is still there as a plain file at a path ``note_path`` accepts."""
    path = note_path(folder, rel)
    return path is not None and not _is_link(path) and path.is_file()


def _checked_notes(folder: Path, preview: LibraryPreview) -> list[str]:
    """The listed notes that are still there, each checked with the transcript checker just now. A note that is there and no
    longer passes was changed after the preview (an editor, a sync client): the conversion stops with nothing committed rather
    than put something else under that name into permanent history. A note that is gone is simply left out."""
    found: list[str] = []
    for rel in preview.notes:
        if not _still_a_note(folder, rel):
            continue
        if checker.check_file(folder, rel):
            raise _Refused(_NOTE_CHANGED)
        found.append(rel)
    return found


def _place_readme(folder: Path, preview: LibraryPreview, made: _Made, kept: list[str]) -> bool:
    """The library README in place of the folder README the tool shipped (or where there is none). True when README.md is the
    library's and is to be committed. A README that was changed (or changed since the preview) is kept and named."""
    path = folder / "README.md"
    library = _shipped("README.md")
    if preview.readme == "keep":
        kept.append("README.md")
        return False
    if _same_bytes(path, library):
        return True
    if not os.path.lexists(path):
        _write_exclusive(path, library, made.files)  # the run's own from the moment it exists, so a failed write is cleaned up
        return True
    if not _is_folder_readme(path):  # changed since the preview: not ours to replace
        kept.append("README.md")
        return False
    try:
        made.readme = path.read_bytes()  # the bytes that were there (this version's or an earlier one's), for a rollback
    except OSError:
        kept.append("README.md")
        return False
    _replace_file(path, library)
    return True


def _replace_file(path: Path, data: bytes) -> None:
    """``path`` replaced in one step with ``data`` (a temporary file of its own, then ``os.replace``)."""
    temporary = path.with_name(f"{path.name}.tmp-{secrets.token_hex(6)}")
    try:
        with open(temporary, "xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _undo(home: Path, folder: Path, made: _Made) -> None:
    """After a failure before the commit: remove what this run made and nothing else. Every step is tried; none may raise."""
    for path in reversed(made.files):
        try:
            if not _is_link(path):
                path.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        if made.readme is not None:
            _replace_file(folder / "README.md", made.readme)
    except OSError:
        pass
    if made.git:
        gitdir = folder / ".git"
        if gitdir.is_dir() and not _is_link(gitdir):
            shutil.rmtree(gitdir, onexc=_make_writable_and_retry)
    if made.record:
        try:
            (Path(home) / CONVERSION_RECORD).unlink(missing_ok=True)
        except OSError:
            pass


def _make_writable_and_retry(function, path, error) -> None:
    """git keeps its object files read-only: make one writable and try the removal again (a second failure is ignored)."""
    try:
        os.chmod(path, stat.S_IWRITE)
        function(path)
    except OSError:
        pass
