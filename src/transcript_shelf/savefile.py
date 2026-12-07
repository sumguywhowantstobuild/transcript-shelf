"""Saves bytes to a file the person chooses in Windows' save dialog (Save as text…, Save subtitles…).

* The dialog suggests the note's own file stem unchanged (it is already a valid file name), never its title, and the
  extension is forced to the one asked for (a name that does not already end in it gets it added) before anything is
  judged, so what is checked and asked about is the name that would be written.
* Only a plain local or network-share file path is accepted (an allow-list, ``check_path``): separators are made
  backslashes first, a namespace (``\\\\?\\``, ``\\\\.\\``) is refused, then a drive letter or a ``\\\\host\\share`` start, then
  names with no character Windows gives a second meaning (a colon starts an alternate data stream), none Windows reserves
  (the platform's own check for each name, and ``CON``, ``NUL``, ``COM1``, ``CONIN$`` ... as a fallback), none ending in a
  dot or space. Anything else is refused with ``SaveError`` and nothing is written.
* The note and the kept caption file (``forbidden``) can never be the target, by any spelling, link or junction in the way,
  or a hard link to the same file; and nothing may be saved anywhere inside ``forbidden_dirs`` (the captions folder: a
  numbered file there is another filing's original, or one a later filing will keep).
* Windows' own "replace it?" question is turned off, so this tool is the only one that asks. The bytes go to a temporary
  file in the chosen folder first (named by this save, removed only if this save made it), then to the chosen name with
  ``os.rename``, which refuses an existing name. A name that is taken (before the dialog closed or since) asks
  "<name> already exists. Replace it?" and only a yes uses ``os.replace``. A failed write leaves an existing file as it was.
  Cancel, or a no, writes nothing.
"""

import os
import re
import secrets
from collections.abc import Callable
from pathlib import Path, PureWindowsPath

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QMessageBox

EXTENSIONS = (".txt", ".srt")
NAME_REFUSED = "That name can't be used for a file. Choose another."
OWN_FILE = "That would replace the note or its subtitles. Choose another name."
NOT_SAVED = "The file could not be saved. Nothing was changed."

_RESERVED = ({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
             | {f"{device}{digit}" for device in ("COM", "LPT") for digit in "123456789¹²³"})
_BAD_CHARS = frozenset('<>:"|?*') | {chr(code) for code in range(32)}
_NAMESPACE = ("\\\\?", "\\\\.")  # ``\\?\`` and ``\\.\``, after the separators are made backslashes
# A network share's start, ``\\host\share``: two names, each with no character a name cannot hold. No quantifier here
# overlaps the next, so the match is linear in the length.
_SHARE = re.compile(r'\\\\[^\\/:*?"<>|\x00-\x1f]+\\[^\\/:*?"<>|\x00-\x1f]+')
_DRIVE = re.compile(r"[A-Za-z]:")

_rename = os.rename  # fails when the name is taken
_replace = os.replace
_fsync = os.fsync  # each is a name of this module, so a test can make one fail


def _random_name() -> str:
    return secrets.token_hex(8)


class SaveError(Exception):
    """A save that was refused or failed. The message is plain words the person can be shown: it never holds the system's
    own text or a stranger's."""


def check_path(text: str) -> Path:
    """The path as a ``Path`` when it is an absolute local (``C:\\...``) or share (``\\\\host\\share\\...``) path whose every
    name is allowed; ``SaveError`` for anything else."""
    text = text.replace("/", "\\")
    if not text or any(ord(char) < 32 for char in text) or text.startswith(_NAMESPACE):
        raise SaveError(NAME_REFUSED)
    path = PureWindowsPath(os.path.normpath(text))
    if str(path).startswith(_NAMESPACE):
        raise SaveError(NAME_REFUSED)
    if not path.root or not (_DRIVE.fullmatch(path.drive) or _SHARE.fullmatch(path.drive)):
        raise SaveError(NAME_REFUSED)
    names = path.parts[1:]
    if not names or not all(_name_allowed(name) for name in names):
        raise SaveError(NAME_REFUSED)
    return Path(str(path))


def _name_allowed(name: str) -> bool:
    if not name or name.endswith((".", " ")) or any(char in _BAD_CHARS for char in name):
        return False
    platform_check = getattr(os.path, "isreserved", None)  # Python 3.13 and later, on Windows
    if platform_check is not None and platform_check(name):
        return False
    return name.split(".")[0].rstrip(" ").upper() not in _RESERVED


def _key(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _is_one_of(path: Path, forbidden: set[Path]) -> bool:
    """True when ``path`` is, or leads to, one of the files: by its real place (links and junctions followed, letter case
    folded), or as another name for the same file (a hard link)."""
    try:
        keys = {_key(other) for other in forbidden}
        if _key(path) in keys:
            return True
        return os.path.exists(path) and any(os.path.exists(other) and os.path.samefile(path, other) for other in forbidden)
    except (OSError, ValueError):
        return True  # cannot tell: not a name to write over


def _is_inside(path: Path, folders: set[Path]) -> bool:
    """True when ``path`` is a folder in ``folders`` or anywhere inside one, by real place (aliases followed)."""
    try:
        real = _key(path)
        for folder in folders:
            base = _key(folder).rstrip("\\")
            if real == base or real.startswith(base + "\\"):
                return True
        return False
    except (OSError, ValueError):
        return True


def save_as(parent, suggested_stem: str, extension: str, data: bytes, forbidden: set[Path], *, title: str = "",
            forbidden_dirs: set[Path] = frozenset(), ask: Callable[..., str] | None = None,
            confirm: Callable[..., bool] | None = None) -> Path | None:
    """Ask where to save ``data`` and save it there; the path written, or None when the person cancelled (or said no to
    replacing). ``extension`` is ``.txt`` or ``.srt``. Raises ``SaveError`` for a refused name or a failed write."""
    if extension not in EXTENSIONS:
        raise ValueError("only .txt and .srt files are saved")
    chosen = (ask or ask_for_path)(parent, title, suggested_stem + extension, extension)
    if not chosen:
        return None
    path = check_path(chosen if chosen.lower().endswith(extension) else chosen + extension)
    if _is_one_of(path, forbidden) or _is_inside(path, forbidden_dirs):
        raise SaveError(OWN_FILE)
    temp = path.parent / f".transcript-shelf-{_random_name()}.tmp"
    made = False  # the temporary file is this save's only from the moment its exclusive creation worked until it is moved
    try:
        try:
            with open(temp, "xb") as handle:
                made = True
                handle.write(data)
                handle.flush()
                _fsync(handle.fileno())
            try:
                _rename(temp, path)
                made = False
            except FileExistsError:
                if os.path.isdir(path) or _is_one_of(path, forbidden) or _is_inside(path, forbidden_dirs):
                    raise SaveError(NOT_SAVED) from None
                if not (confirm or ask_replace)(parent, path.name):
                    return None
                _replace(temp, path)
                made = False
        except OSError:
            raise SaveError(NOT_SAVED) from None
    finally:
        if made:
            try:
                os.remove(temp)
            except OSError:
                pass
    return path


def ask_for_path(parent, title: str, suggested_name: str, extension: str) -> str:
    """Windows' save dialog, without its own overwrite question (the tool asks): the path chosen, or ``""`` when it was
    cancelled. Kept apart so a test can answer for it (a real dialog is never opened in a test)."""
    kind = "Text files" if extension == ".txt" else "Subtitle files"
    path, _filter = QFileDialog.getSaveFileName(parent, title, suggested_name, f"{kind} (*{extension})",
                                                options=QFileDialog.Option.DontConfirmOverwrite)
    return path


def ask_replace(parent, name: str) -> bool:
    """"<name> already exists. Replace it?" with No as the default answer."""
    box = QMessageBox(QMessageBox.Icon.Warning, "Transcript Shelf", f"{name} already exists. Replace it?",
                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    return box.exec() == QMessageBox.StandardButton.Yes
