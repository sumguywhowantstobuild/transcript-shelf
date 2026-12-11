"""The working folder and the settings file.

The working folder is ``%LOCALAPPDATA%\\transcript-shelf`` unless the environment sets
``TRANSCRIPT_SHELF_HOME`` (the tests do). ``settings.env`` in it holds ``NAME=value``
lines; ``#`` starts a comment line, an empty value keeps the default (``WORD_LIST`` has none: empty means no words),
and an unknown name stops the tool with a message, so a typo never passes silently.

The Settings screen writes the same file back with ``write_values``: comment lines and the order of the lines stay,
a name already in the file is rewritten where it stands, a new name is added at the end, and the file is replaced in
one step (a temporary file, then ``os.replace``). ``file_stamp`` lets the screen notice a hand edit made while it was open.
"""

import hashlib
import os
import re
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

NAMES = ("TRANSCRIPTS_PATH", "TRANSCRIPTS_REMOTE", "ENGINE_PATH", "YTDLP_PATH", "WORD_LIST", "INBOX_REPO",
         "KEYS_EXPIRE_ON", "THEME", "KEEP_AS", "ENGINE_DEVICE", "CLOSE_TO")
THEMES = ("Dark", "Light", "System")
# What closing the window does: keep the app running in the tray (the default: the phone inbox is only checked while the app
# runs), or quit as before (an idle close quits, a busy one asks). Read exactly as written, in lower case.
CLOSE_TO_VALUES = ("tray", "quit")
# How the transcripts are kept (a plain folder, or a git library with its backup) and which part of the computer the speech
# engine runs on. Read exactly as written, in lower case. A line that is missing or empty means ``library`` and ``gpu``,
# because every install made before these names existed (the first one) is a library on the graphics card.
KEEP_AS_VALUES = ("folder", "library")
DEVICES = ("gpu", "cpu")
# GitHub's own shapes for an owner and a repository name (the same ones the backup address is read with).
GITHUB_OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
GITHUB_NAME = r"[A-Za-z0-9._-]{1,100}"
_INBOX = re.compile(GITHUB_OWNER + "/" + GITHUB_NAME, re.ASCII)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
# Names an earlier version read, each with why it is gone. A settings file that still holds one gets its own
# message, not the unknown-name one.
REMOVED_NAMES = {
    "BUZZ_PATH": "the tool no longer uses Buzz",
    "BUZZ_MODEL_SIZE": "the tool no longer uses Buzz",
    "HUB_PATH": "the tool checks notes itself now",
    "HUB_PYTHON": "the tool checks notes itself now",
}


class SettingsError(Exception):
    """The settings file could not be used; the message says which line and why."""


class FileChanged(Exception):
    """The settings file is not what it was when the screen read it (someone edited it by hand)."""


@dataclass(frozen=True)
class Settings:
    transcripts: Path  # the transcripts repo, where notes are written
    transcripts_remote: str  # its GitHub copy; empty means the tool never pushes
    engine: Path  # the speech engine folder the engine setup builds (python\, libs\, model\, engine.json)
    ytdlp: Path
    word_list: str
    home: Path
    theme: str = "Dark"  # "Dark", "Light" or "System"
    inbox_repo: str = ""  # the phone inbox, ``owner/name``; empty means no phone route
    keys_expire_on: date | None = None  # when the laptop key and the phone's key stop working
    keep_as: str = "library"  # "folder" (a plain folder, no git at all) or "library" (a git repository with a backup)
    engine_device: str = "gpu"  # "gpu" or "cpu": where the speech engine runs
    close_to: str = "tray"  # "tray" (closing the window keeps the app running) or "quit"


class LiveSettings:
    """The settings a running worker follows as the window changes them: the words that come out wrong (used by the next
    link it starts), the backup address (checked in the background before anything is sent to it; empty stops the backup at
    once) and the device the speech engine runs on (a switch tells the worker once the new engine is in place; a link
    already running keeps the one it started with) and how the transcripts are kept (a finished conversion of a folder into a
    library is told here: the next link is filed as a library's). Everything else the worker was started with, the
    transcripts folder included, is used from the next start. Thread-safe: the window writes, the worker reads. ``get`` keeps
    its two-value shape; the device is read with ``device`` and the mode with ``keep_as``."""

    def __init__(self, word_list: str, transcripts_remote: str, engine_device: str = "gpu",
                 keep_as: str = "library") -> None:
        _check_device(engine_device)
        _check_keep_as(keep_as)
        self._lock = threading.Lock()
        self._word_list = word_list
        self._remote = transcripts_remote
        self._device = engine_device
        self._keep_as = keep_as
        self._remote_changes = 0

    def get(self) -> tuple[str, str]:
        with self._lock:
            return self._word_list, self._remote

    def address_changes(self) -> int:
        """How many times the backup address has changed (cleared, set, switched) since this started. A worker that read the
        address earlier compares this to know that what it read is out of date, also when the address came back to the
        same text in between."""
        with self._lock:
            return self._remote_changes

    def device(self) -> str:
        with self._lock:
            return self._device

    def keep_as(self) -> str:
        with self._lock:
            return self._keep_as

    def set(self, word_list: str | None = None, transcripts_remote: str | None = None,
            engine_device: str | None = None, keep_as: str | None = None) -> None:
        if engine_device is not None:
            _check_device(engine_device)
        if keep_as is not None:
            _check_keep_as(keep_as)
        with self._lock:
            if word_list is not None:
                self._word_list = word_list  # empty means no words, as in the file
            if transcripts_remote is not None:
                if transcripts_remote != self._remote:
                    self._remote_changes += 1
                self._remote = transcripts_remote
            if engine_device is not None:
                self._device = engine_device
            if keep_as is not None:
                self._keep_as = keep_as


def _check_device(device: str) -> None:
    if device not in DEVICES:
        raise ValueError("the device is gpu or cpu")


def _check_keep_as(keep_as: str) -> None:
    if keep_as not in KEEP_AS_VALUES:
        raise ValueError("the transcripts are kept as a folder or a library")


def home_dir(env: Mapping[str, str]) -> Path:
    override = env.get("TRANSCRIPT_SHELF_HOME")
    if override:
        return Path(override)
    return Path(env.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "transcript-shelf"


def is_inbox_name(text: object) -> bool:
    """``owner/name`` in GitHub's own shapes (a name of dots only is not one)."""
    return isinstance(text, str) and _INBOX.fullmatch(text) is not None and not set(text.partition("/")[2]) <= {"."}


def parse_date(text: object) -> date | None:
    """``YYYY-MM-DD`` as a date; None for anything else (also a day that does not exist)."""
    if not isinstance(text, str) or _DATE.fullmatch(text) is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def load_settings(home: Path, env: Mapping[str, str]) -> Settings:
    values = _read(home / "settings.env")
    profile = Path(env.get("USERPROFILE") or Path.home())
    return Settings(
        transcripts=_resolved(home, values.get("TRANSCRIPTS_PATH")) or profile / "projects" / "transcripts",
        transcripts_remote=values.get("TRANSCRIPTS_REMOTE", ""),
        engine=_resolved(home, values.get("ENGINE_PATH")) or home / "engine",
        ytdlp=_resolved(home, values.get("YTDLP_PATH")) or home / "yt-dlp.exe",
        word_list=values.get("WORD_LIST", ""),  # no built-in words: each person adds the names that come out wrong
        home=home,
        theme=values.get("THEME", "Dark"),
        inbox_repo=values.get("INBOX_REPO", ""),
        keys_expire_on=parse_date(values["KEYS_EXPIRE_ON"]) if "KEYS_EXPIRE_ON" in values else None,
        keep_as=values.get("KEEP_AS", "library"),
        engine_device=values.get("ENGINE_DEVICE", "gpu"),
        close_to=values.get("CLOSE_TO", "tray"),
    )


def folder_in_force(home: Path, env: Mapping[str, str]) -> Path | None:
    """The transcripts folder the settings name now, for the line's upgrade to stamp the notes it already holds with; None
    when the settings cannot be read (the rows then stay without a folder). The window's start and the command share it."""
    try:
        return load_settings(home, env).transcripts
    except SettingsError:
        return None


def _resolved(home: Path, value: str | None) -> Path | None:
    """A path setting as a full path: one that is not full is read from the working folder, whatever the program's own
    current folder is (that depends on how it was started). None when the setting is not there."""
    return home / value if value else None


def _read(path: Path) -> dict[str, str]:
    """The non-empty values in the file; no file means all defaults. utf-8-sig reads a
    file Notepad saved with a byte-order mark the same as one without."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except (UnicodeDecodeError, OSError):  # e.g. UTF-16 from PowerShell 5.1's >, or not a file
        raise SettingsError("settings.env could not be read; save it as a UTF-8 text file") from None
    values: dict[str, str] = {}
    for number, (raw, _) in enumerate(_split_lines(text), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep:
            raise SettingsError(f"settings.env line {number} is not NAME=value")
        if name in REMOVED_NAMES:
            raise SettingsError(f"settings.env line {number} has {name}, which is no longer used: "
                                f"{REMOVED_NAMES[name]}. Remove that line.")
        if name not in NAMES:
            raise SettingsError(f"settings.env line {number} has an unknown name {name}; "
                                f"the names are {', '.join(NAMES)}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1].strip()  # Explorer's "Copy as path" adds a pair of quotes
        if value:
            values[name] = _checked(name, value, number)
    return values


def _checked(name: str, value: str, number: int) -> str:
    """The value, or a SettingsError naming the line for a value its name cannot hold (the value is not repeated)."""
    if name == "THEME":
        for theme in THEMES:
            if value.lower() == theme.lower():
                return theme
        raise SettingsError(f"settings.env line {number} has a THEME that is not {', '.join(THEMES[:-1])} or "
                            f"{THEMES[-1]}")
    if name == "KEEP_AS" and value not in KEEP_AS_VALUES:
        raise SettingsError(f"settings.env line {number} has a KEEP_AS that is not {' or '.join(KEEP_AS_VALUES)}")
    if name == "ENGINE_DEVICE" and value not in DEVICES:
        raise SettingsError(f"settings.env line {number} has an ENGINE_DEVICE that is not {' or '.join(DEVICES)}")
    if name == "CLOSE_TO" and value not in CLOSE_TO_VALUES:
        raise SettingsError(f"settings.env line {number} has a CLOSE_TO that is not {' or '.join(CLOSE_TO_VALUES)}")
    if name == "ENGINE_PATH" and Path(value).name in ("", ".", ".."):
        # The engine's ``.new`` and ``.old`` sit beside it, named from its last part: a drive, a root or a bare dot has none.
        raise SettingsError(f"settings.env line {number} has an ENGINE_PATH that is not a folder with a name of its own")
    if name == "INBOX_REPO" and not is_inbox_name(value):
        raise SettingsError(f"settings.env line {number} has an INBOX_REPO that is not owner/name")
    if name == "KEYS_EXPIRE_ON" and parse_date(value) is None:
        raise SettingsError(f"settings.env line {number} has a KEYS_EXPIRE_ON that is not a date like 2027-01-31")
    return value


# ---- writing the file back ----------------------------------------------------------------------------------------

def file_stamp(home: Path) -> str | None:
    """A fingerprint of the settings file's bytes now (None when there is no file): the same bytes, the same stamp,
    whatever happened to the file's time."""
    try:
        return hashlib.sha256((home / "settings.env").read_bytes()).hexdigest()
    except FileNotFoundError:
        return None
    except OSError:
        raise SettingsError("settings.env could not be read; save it as a UTF-8 text file") from None


_WRITE_LOCK = threading.Lock()  # one write at a time, whoever asks: a Save in Settings and the device switch's own write


def write_values(home: Path, changes: Mapping[str, str], expected: str | None, replace_changed: bool = False) -> None:
    """Write ``changes`` (name to value; an empty value keeps the default, or no words for ``WORD_LIST``) into ``settings.env``, leaving every other
    line, the comments and the order as they are. ``expected`` is the stamp the file had when it was read: a file that
    is different now raises ``FileChanged`` and is left alone unless ``replace_changed`` says to go on. ValueError for
    a name the tool does not read or a value that would add a line; SettingsError when the file cannot be read or
    written (the old file is then still there, and no temporary file is left). The whole read, stamp check, merge and
    replacement is one step under a lock shared by every caller, so two writers on different threads never both start
    from the same version of the file: the second reads what the first wrote (or, with a stale stamp, gets
    ``FileChanged``)."""
    for name, value in changes.items():
        if name not in NAMES or not isinstance(value, str) or re.search(r"[\r\n\x00]", value):
            raise ValueError("not a setting the tool writes")
    with _WRITE_LOCK:
        _write_locked(home, changes, expected, replace_changed)


def _write_locked(home: Path, changes: Mapping[str, str], expected: str | None, replace_changed: bool) -> None:
    path = home / "settings.env"
    try:
        raw = path.read_bytes()
        existed = True
    except FileNotFoundError:
        raw, existed = b"", False
    except OSError:
        raise SettingsError("settings.env could not be read; save it as a UTF-8 text file") from None
    if (hashlib.sha256(raw).hexdigest() if existed else None) != expected and not replace_changed:
        raise FileChanged()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SettingsError("settings.env could not be read; save it as a UTF-8 text file") from None
    newline = "\r\n" if "\r\n" in text else "\n"
    pending = {name: _encode(value) for name, value in changes.items()}
    written: set[str] = set()
    out: list[str] = []
    for body, ending in _split_lines(text):
        ending = ending or newline  # a last line with no ending gets one, as more may follow it
        name = _line_name(body)
        if name in pending:  # every place the name stands, so a later copy cannot undo the change
            out.append(f"{name}={pending[name]}{ending}")
            written.add(name)
        else:
            out.append(body + ending)
    out += [f"{name}={value}{newline}" for name, value in pending.items() if name not in written]
    data = ("﻿" if raw.startswith(b"\xef\xbb\xbf") else "") + "".join(out)
    _replace_file(home, path, data.encode("utf-8"))


_LINE = re.compile(r"([^\r\n]*)(\r\n|\r|\n)")


def _split_lines(text: str) -> list[tuple[str, str]]:
    """``(line, its ending)`` pairs. A line ends at a carriage return, a line feed or both and nowhere else: not at the
    other characters ``str.splitlines`` also splits on (U+2028, U+0085, form feed...), which a pasted value can hold. The
    reader and the writer both use this, so what Save writes as one line is read back as one line."""
    lines = []
    end = 0
    for found in _LINE.finditer(text):
        lines.append((found.group(1), found.group(2)))
        end = found.end()
    if end < len(text):
        lines.append((text[end:], ""))
    return lines


def _line_name(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    return stripped.partition("=")[0].strip() if "=" in stripped else None


def _encode(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return f'"{value}"'  # reading removes one pair of quotes, so the value's own pair is wrapped in another
    return value


def _replace_file(home: Path, path: Path, data: bytes) -> None:
    temporary = home / f".settings.env.{os.getpid()}.{secrets.token_hex(6)}.tmp"  # its own for every call, not for the process
    try:
        home.mkdir(parents=True, exist_ok=True)
        with open(temporary, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise SettingsError("settings.env could not be saved") from None
