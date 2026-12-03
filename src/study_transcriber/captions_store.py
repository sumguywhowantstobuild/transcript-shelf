"""The captions store: the engine's own ``captions.srt`` kept per filing (Task 24, design 2026-11-20 section 3).

The paragraphs of a note can last up to 90 seconds, too long for subtitles, so the person's ``.srt`` comes from the file the
engine wrote. Each filing keeps its own copy in ``<working folder>\\captions\\<filing id>.srt``, where the filing id is the
line row's own id: a row is never reused, so two notes whose ids share a safe id, or the same video filed again after its
note was deleted, never touch each other's captions.

* ``keep_captions`` writes a temporary file in the folder and then moves it to its final name with a move that refuses an
  existing name (``os.rename`` on Windows), so a file that is already there keeps its bytes. No part of the source, the
  temporary file or the destination may be a link or junction, judged from the entries themselves. The folder is made with
  the same ownership marker the engine setup uses (uninstall deletes from it only when it carries the marker). Whatever goes
  wrong is ``"failed"``: it never raises, so a failed copy never fails a link.
* With a ``check`` (Task 24b: the helper's short lines, ``subtitles.srt``) the temporary file is made for reading and writing,
  at most ``MAX_BYTES`` plus one byte are copied into it (an oversized source is refused at the first byte over), it is
  synced, rewound and read back through the same handle, and ``check`` must answer exactly ``True`` for those bytes before the
  file is closed and moved; any failure closes and removes the temporary file (each step on its own, best effort).
* ``caption_file`` is the one way back to a kept file: the folder carries the marker, neither the folder nor the file is a
  link or junction, and the file exists as a plain file.
"""

import os
import secrets
import shutil
import stat
from collections.abc import Callable
from pathlib import Path

from study_transcriber.engine_setup import OWNED_MARKER
from study_transcriber.notetext import MAX_BYTES

CAPTIONS_DIR = "captions"  # under the working folder
_TRIES = 8  # free temporary names to look for
_CHUNK = 1024 * 1024  # bytes copied at a time under a check


def _is_link(path: Path) -> bool:
    """A symbolic link or junction, judged from the entry itself (nothing it points to is looked at)."""
    return os.path.islink(path) or os.path.isjunction(path)


def _is_plain_file(path: Path) -> bool:
    """The entry itself is a regular file: not a link, not a junction, not any other kind of entry."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode) and not _is_link(path)
    except OSError:
        return False


def _marker_ok(folder: Path) -> bool:
    """The folder's marker is a plain file with no second name in the file system (a hard link would share its bytes)."""
    marker = folder / OWNED_MARKER
    try:
        return _is_plain_file(marker) and os.lstat(marker).st_nlink <= 1
    except OSError:
        return False


def _is_filing_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _no_link_in(path: Path, below: Path | None) -> bool:
    """Neither ``path`` nor any folder above it is a link or junction. With ``below`` (the tool's own working folder, which
    ``path`` lies inside) the walk stops under it, and ``below`` itself and what is above it are the person's to place
    (the working folder may legitimately be moved by a link); without, it goes up to the top of the drive."""
    current = path
    while True:
        if _is_link(current):
            return False
        parent = current.parent
        if parent == current or (below is not None and parent == below):
            return True
        current = parent


def _source_ok(source: Path, home: Path) -> bool:
    inside = source.is_relative_to(home)
    return _is_plain_file(source) and _no_link_in(source.parent, home if inside else None)


def _make_folder(folder: Path) -> bool:
    """The captions folder as a real folder carrying the marker. The marker is written only by the call that made the folder,
    created exclusively (an existing marker is never rewritten: a rewrite could go through a link). A folder that is already
    there must be a real one with a plain marker; one without it, empty or not, may be the person's own and is never claimed
    (the marker makes a folder eligible for uninstall's clean-up)."""
    try:
        folder.mkdir()
    except FileExistsError:
        return not _is_link(folder) and folder.is_dir() and _marker_ok(folder)
    try:
        with open(folder / OWNED_MARKER, "x", encoding="utf-8") as out:
            out.write("Made by the study-transcriber captions store. Safe to delete.\n")  # the marker's fixed text, not the product's name
    except OSError:
        try:
            folder.rmdir()  # this call made it and it holds nothing yet: leave no unmarked folder to block the next try
        except OSError:
            pass
        return False
    return _marker_ok(folder)


def _copy_bounded(reading, out, limit: int) -> int:
    """Copy at most ``limit`` bytes from ``reading`` to ``out``; the number copied (``limit`` when the source has more)."""
    copied = 0
    while copied < limit:
        chunk = reading.read(min(_CHUNK, limit - copied))
        if not chunk:
            break
        out.write(chunk)
        copied += len(chunk)
    return copied


def _copied_and_checked(out, source: Path, check: Callable[[bytes], bool]) -> bool:
    """The checked copy into ``out`` (opened new for reading and writing): at most ``MAX_BYTES`` plus one byte are copied, so a
    larger source takes bounded space and is refused at the first byte over; the copy is flushed and synced, rewound and
    read back through this same handle (never by name), and ``check`` is given exactly those bytes. Only an answer of exactly
    ``True`` passes; anything else, and an exception, is a failure."""
    limit = MAX_BYTES + 1
    with open(source, "rb") as reading:
        copied = _copy_bounded(reading, out, limit)
    out.flush()
    os.fsync(out.fileno())
    if copied > MAX_BYTES:
        return False
    out.seek(0)
    data = out.read(limit)
    return len(data) == copied and check(data) is True


def _publish(source: Path, folder: Path, filing_id: int, check: Callable[[bytes], bool] | None = None) -> str:
    """Copy ``source`` to a temporary file made exclusively under a fresh random name in ``folder``, then move it to
    ``<filing id>.srt``, which fails if the name is taken. The temporary file this call made is always removed. With
    ``check`` the file is made for reading and writing too, and the move happens only after the copy has been read back
    through the same handle and passed the check; a failure closes and removes the temporary file (each step guarded on
    its own, best effort) and never gives the final name."""
    final = folder / f"{filing_id}.srt"
    temp: Path | None = None
    out = None
    try:
        for _ in range(_TRIES):
            candidate = folder / f"{filing_id}.srt.tmp-{secrets.token_hex(8)}"  # (never a ``<digits>.srt`` name)
            try:
                out = open(candidate, "xb" if check is None else "x+b")
            except FileExistsError:
                continue
            temp = candidate
            break
        else:
            return "failed"
        if check is None:
            with out, open(source, "rb") as reading:
                shutil.copyfileobj(reading, out)
                out.flush()
                os.fsync(out.fileno())
        else:
            if not _copied_and_checked(out, source, check):
                return "failed"
            out.close()
        if not _no_link_in(temp, folder.parent) or _is_link(final):
            return "failed"
        os.rename(temp, final)  # on Windows an existing name, file or not, raises FileExistsError
        temp = None
        return "kept"
    finally:
        if out is not None:  # (a file closed already is closed again harmlessly; Windows will not remove an open one)
            try:
                out.close()
            except Exception:
                pass
        if temp is not None:
            try:
                temp.unlink()
            except OSError:
                pass


def keep_captions(home: Path, filing_id: int, srt: Path, check: Callable[[bytes], bool] | None = None) -> str:
    """Keep the engine's ``srt`` as ``<home>\\captions\\<filing_id>.srt``: ``"kept"``, or ``"failed"`` for any problem (a
    filing id that is not a positive whole number, a source that is not a plain file or lies behind a link or junction, a
    folder that is a link or is somebody else's, a name that is taken, a disk error). Never raises. With ``check`` (Task
    24b) the source protections run first as always, then the copy is bounded, read back through the handle that wrote it
    and given to ``check``, and a check that does not answer ``True`` is a failure before the move."""
    try:
        if not _is_filing_id(filing_id):
            return "failed"
        home, srt = Path(home), Path(srt)
        folder = home / CAPTIONS_DIR
        if not home.is_dir() or _is_link(folder) or not _source_ok(srt, home):
            return "failed"
        if not _make_folder(folder) or not _no_link_in(folder, home):
            return "failed"
        return _publish(srt, folder, filing_id, check)
    except Exception:
        return "failed"


def caption_file(home: Path, filing_id: int) -> Path | None:
    """The kept file for ``filing_id``, or None: the folder carries the marker, neither the folder nor the file is a link or
    junction, and the file exists as a plain file. Never raises."""
    try:
        if not _is_filing_id(filing_id):
            return None
        folder = Path(home) / CAPTIONS_DIR
        if _is_link(folder) or not folder.is_dir() or not _marker_ok(folder):
            return None
        path = folder / f"{filing_id}.srt"
        return path if _is_plain_file(path) else None
    except Exception:
        return None
