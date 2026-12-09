"""The deleted list: ``deleted.json`` at the top of the transcripts repo.

A note is deleted from the app (the Read panel's Delete, or Finish deleting on the notice for a note deleted by hand, which
add its video here with ``add_entry``) or by a session on request; the tool then refuses to file that video again unless
it is told ``again``, and takes the video off the list when it is filed anyway (or when the note is brought back). The file
is outside input written by someone else, so it is read defensively: only a regular file that really is in the repo (never a link
or junction, and never through one), at most ``MAX_BYTES`` long, and only the one shape below. Anything else is a
*problem*: no entries, and the tool says so instead of refusing videos from a list it cannot trust.

The shape (an allow-list, nothing else is read): a JSON list of objects, each with a string ``platform``, a string
``video_id``, a string ``title`` and a ``deleted_on`` of the form ``YYYY-MM-DD`` that is a real date. Other fields in
an entry are allowed and kept when the tool rewrites the file.
"""

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from transcript_shelf.checker import inside
from transcript_shelf.note import clean_line

FILE = "deleted.json"
MAX_BYTES = 1_000_000  # hundreds of entries are a few tens of kilobytes; more than this is not a list a person wrote
_TITLE_MAX = 200
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
_NO_ID = ("", "(unknown)")  # a video with no id of its own: matching it would refuse every such video


@dataclass(frozen=True)
class Deleted:
    platform: str
    video_id: str
    title: str
    deleted_on: date


@dataclass(frozen=True)
class DeletedList:
    entries: tuple[Deleted, ...]
    problem: str | None  # why the list could not be used, in the tool's own words (never the file's); None when fine


class ListNotUpdated(OSError):
    """The video is on the list but the file could not be rewritten (a lock, a permission); the file is as it was."""


class ListUnreadable(Exception):
    """The list cannot be read (``problem`` says why in the tool's words), so nothing is added to it: it is never rewritten
    from what could not be understood."""

    def __init__(self, problem: str) -> None:
        super().__init__(problem)
        self.problem = problem


def read_deleted(repo: Path) -> DeletedList:
    """The list, or no entries and a problem. A missing file is an empty list with no problem."""
    entries, problem = _load(repo)
    if problem is not None:
        return DeletedList((), problem)
    return DeletedList(tuple(entry for entry, _ in entries), None)


def find_deleted(repo: Path, platform: str, video_id: str) -> Deleted | None:
    """The entry for this video, or None (also when the list cannot be read: it refuses nothing)."""
    wanted = clean_line(video_id)
    if wanted in _NO_ID:
        return None
    for entry in read_deleted(repo).entries:
        if entry.platform == platform and clean_line(entry.video_id) == wanted:
            return entry
    return None


def take_off(repo: Path, platform: str, video_id: str) -> str | None:
    """Write the list without this video (the whole file replaced in one step; the other entries, their fields and
    their order kept; LF line ends and a final newline) and return the SHA-256 of the bytes written. None when the
    video was not on the list or the list has a problem. A rewrite that fails raises ``ListNotUpdated`` (the file is
    then as it was and no temporary file is left), so "not on the list" and "could not be written" are told apart."""
    wanted = clean_line(video_id)
    if wanted in _NO_ID:
        return None
    entries, problem = _load(repo)
    if problem is not None:
        return None
    kept = [raw for entry, raw in entries if not (entry.platform == platform and clean_line(entry.video_id) == wanted)]
    if len(kept) == len(entries):
        return None
    return _write(repo, kept)


def add_entry(repo: Path, entry: dict) -> None:
    """Add a video to the list (the whole file replaced in one step; the other entries, their fields and their order kept; an
    entry for the same video is replaced, so a video is on the list once). ``entry`` holds the four text fields in the agreed
    shape (a ``ValueError`` when it does not). A list that cannot be read raises ``ListUnreadable`` and is not touched; a
    rewrite that fails raises ``ListNotUpdated`` (the file is then as it was and no temporary file is left). The caller holds
    the git lock (``commit.git_lock``) while it commits the list."""
    new = _entry(entry)
    if new is None or clean_line(new.video_id) in _NO_ID:
        raise ValueError("the entry is not in the shape of the deleted list")
    entries, problem = _load(repo)
    if problem is not None:
        raise ListUnreadable(problem)
    wanted = clean_line(new.video_id)
    kept = [raw for each, raw in entries if not (each.platform == new.platform and clean_line(each.video_id) == wanted)]
    _write(repo, [*kept, dict(entry)])


def _write(repo: Path, entries: list[dict]) -> str:
    """The list written with these entries (LF line ends, a final newline), in one step; the SHA-256 of the bytes."""
    data = (json.dumps(entries, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    path = repo / FILE
    temp: str | None = None
    try:
        # A unique file made exclusively: never a name that someone else's file may already hold.
        handle, temp = tempfile.mkstemp(dir=repo, prefix=".deleted-", suffix=".tmp")
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except OSError as error:
        if temp is not None:
            try:
                os.unlink(temp)  # only the file this call made
            except OSError:
                pass
        raise ListNotUpdated from error
    return hashlib.sha256(data).hexdigest()


def _load(repo: Path) -> tuple[list[tuple[Deleted, dict]], str | None]:
    """Each entry with the object it came from, or ``([], problem)``. A missing file is ``([], None)``."""
    path = repo / FILE
    if os.path.islink(path) or os.path.isjunction(path):
        return [], "the list is a link"
    if not os.path.lexists(path):
        return [], None
    if inside(repo, FILE) is None:
        return [], "the list is outside the transcripts repo"
    try:
        if not path.is_file():
            return [], "the list is not a file"
        with path.open("rb") as handle:
            data = handle.read(MAX_BYTES + 1)
    except OSError:
        return [], "the list could not be read"
    if len(data) > MAX_BYTES:
        return [], "the list is too big"
    try:
        loaded = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return [], "the list is not valid JSON"
    if not isinstance(loaded, list):
        return [], "the list is not a list"
    found: list[tuple[Deleted, dict]] = []
    for raw in loaded:
        entry = _entry(raw)
        if entry is None:
            return [], "an entry in the list is not in the agreed shape"
        found.append((entry, raw))
    return found, None


def _entry(raw: object) -> Deleted | None:
    if not isinstance(raw, dict):
        return None
    platform, video_id, title, when = (raw.get(name) for name in ("platform", "video_id", "title", "deleted_on"))
    if not all(isinstance(value, str) for value in (platform, video_id, title, when)):
        return None
    if _DATE.fullmatch(when) is None:
        return None
    try:
        day = date.fromisoformat(when)
    except ValueError:
        return None
    return Deleted(platform, video_id, clean_line(title)[:_TITLE_MAX], day)
