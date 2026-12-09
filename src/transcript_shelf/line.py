"""The line of links: what an entry looks like and how the window and worker share it.

``Line`` is the protocol both sides use; ``MemoryLine`` keeps it in memory and ``LineStore`` (``linestore.py``)
keeps it on disk. An ``Item`` never changes after it is made: every change makes a new one, so a ``Snapshot`` handed
to the window is safe to read while the worker keeps going.
"""

import os
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from typing import Protocol

from transcript_shelf.cleanup import remove_run

WAITING = "waiting"
IN_PROGRESS = "in_progress"
FAILED = "failed"
ENGINE_FAILURE = "engine"  # ``Item.failure`` of a link whose speech engine could not be used (the helper's exit code 30)


@dataclass(frozen=True)
class Item:
    id: int
    url: str
    topic: str
    state: str  # waiting, in_progress, done, failed
    step: str
    message: str
    run_dir: str | None
    audio: str | None  # set only after a download finished successfully
    attempts: int  # only ever grows; names the engine's folder (engine-<attempts>)
    interrupted: int  # restarts that found it in progress; reset by a requeue or retry
    source: str = "paste"  # paste, phone, command or file
    file_path: str | None = None
    file_id: str | None = None
    again: int = 0
    title: str = ""  # set once the details are known (``set_info``)
    platform: str = ""
    # What the last failure was (``ENGINE_FAILURE``: the speech engine could not be used, exit 30; "" for any other) and the
    # device ("gpu" or "cpu") that attempt ran on. Written with the failure, replaced by the next one, cleared when the row
    # goes back in the line; the window offers "Use the processor instead" from them, so it survives a restart.
    failure: str = ""
    attempted_device: str = ""


def folder_key(path: Path) -> str:
    """A folder as a string to compare: links and junctions resolved and the letter case folded, so the same folder
    written two ways is one key. A folder that is not there (a drive that is not plugged in) is read as it is written."""
    try:
        return os.path.normcase(os.path.realpath(path))
    except (OSError, ValueError):
        return os.path.normcase(str(path))


@dataclass(frozen=True)
class FiledNote:
    rel: str  # the note's path inside the transcripts folder, "/" between parts
    title: str
    platform: str
    tags: tuple[str, ...]
    filed_at: float  # time.time()
    # ``folder_key`` of the transcripts folder the note was filed in. None for a row from before the folder was recorded
    # whose upgrade had no folder to stamp it with (the settings could not be read then): read as the current folder.
    folder: str | None = None
    # Subtitles kept per filing (Task 24): the ``links`` row id the note was filed under (its caption file is
    # ``captions\<filing_id>.srt``), and what became of the copy: "short" (short subtitle lines, Task 24b), "kept" (the
    # engine's long captions), "failed" or "none" (a written X post). None for a row filed before this was recorded.
    filing_id: int | None = None
    captions: str | None = None


@dataclass(frozen=True)
class Snapshot:
    done: int
    current: Item | None
    waiting: list[Item]
    failed: list[Item]


class Line(Protocol):
    # "added", "already in the line", "needs you". A file item (``file_path`` set) is always added. A link matches
    # only a link row (never a file item); with ``again`` a failed match goes back in the line marked again (its topic
    # replaced when one is given) and a waiting or running match is marked again.
    def add(self, url: str, topic: str, *, source: str = "paste", file_path: str | None = None,
            file_id: str | None = None, again: bool = False) -> str: ...
    # Marks the first waiting row in_progress, attempts += 1. ``only`` names one row: that row is taken if it is waiting, and
    # nothing else is (the command's ``run`` files the links it was given and leaves the rest of the line alone).
    def next(self, only: int | None = None) -> Item | None: ...
    def set_step(self, id: int, step: str) -> None: ...
    def set_info(self, id: int, title: str, platform: str) -> None: ...
    # The filed row goes in with it; returns the run folder the row records (None when none), read in the same step.
    def done(self, id: int, filed: FiledNote | None = None) -> str | None: ...
    # ``failure`` and ``device`` replace what the last failure recorded (both "" for any failure that is not the engine's).
    def fail(self, id: int, step: str, message: str, failure: str = "", device: str = "") -> None: ...
    def set_run_dir(self, id: int, path: str) -> None: ...
    def set_audio(self, id: int, path: str) -> None: ...
    def remove(self, id: int) -> Item | None: ...  # a waiting row only
    def retry(self, id: int, again: bool = False) -> bool: ...  # a failed row only, to the back; ``again`` marks it
    def clear(self, id: int) -> Item | None: ...  # a failed row only; its run folder goes too
    def retry_failed(self) -> int: ...
    def clear_failed(self) -> list[Item]: ...
    # The running link back to the front of the line, step cleared, ``interrupted`` unchanged (a deliberate quit is
    # never counted as a stop); False, with nothing changed, for any other state or id.
    def put_back(self, id: int) -> bool: ...
    def snapshot(self) -> Snapshot: ...
    def filed_today(self, now: float | None = None) -> list[FiledNote]: ...  # newest first
    def filed_since(self, at: float) -> int: ...
    # The path of every note filed in this folder (``folder_key``), whatever day: what a note "the app filed" is known by.
    def filed_rels(self, folder: str | None = None) -> set[str]: ...
    # A deleted note's filed row comes off the board: the rows for ``rel`` filed in this folder (``folder_key``) go, and are
    # returned; ``filed_add`` puts one back (the note was brought back).
    def filed_remove(self, rel: str, folder: str | None = None) -> list[FiledNote]: ...
    def filed_add(self, note: FiledNote) -> None: ...
    def meta_get(self, key: str) -> str | None: ...
    def meta_set(self, key: str, value: str) -> None: ...


def day_bounds(now: float | None = None) -> tuple[float, float]:
    """The start of the local calendar day of ``now`` (default: the present) and the start of the next one."""
    day = datetime.fromtimestamp(time.time() if now is None else now).date()
    return (datetime.combine(day, clock_time.min).timestamp(),
            datetime.combine(day + timedelta(days=1), clock_time.min).timestamp())


class MemoryLine:
    """The line in memory. Every method takes the lock, so the window and the worker can share it. ``home`` is the
    working folder whose ``runs`` folder holds the run folders; None removes no folder."""

    def __init__(self, home: Path | None = None) -> None:
        self._home = home
        self._lock = threading.Lock()
        self._items: dict[int, Item] = {}  # waiting, in progress and failed; done ones are removed
        self._queue: list[int] = []  # ids of waiting items, in the order they will run
        self._filed: list[FiledNote] = []
        self._meta: dict[str, str] = {}
        self._next_id = 1
        self._done = 0

    def add(self, url: str, topic: str, *, source: str = "paste", file_path: str | None = None,
            file_id: str | None = None, again: bool = False) -> str:
        with self._lock:
            if file_path is None:
                match = next((i for i in self._items.values() if i.url == url and i.file_path is None), None)
                if match is not None:
                    if not again:
                        return "needs you" if match.state == FAILED else "already in the line"
                    if match.state != FAILED:
                        self._items[match.id] = replace(match, again=1)
                        return "already in the line"
                    self._requeue(replace(match, again=1, topic=topic or match.topic))
                    return "added"
            item = Item(self._next_id, url, topic, WAITING, "", "", None, None, 0, 0, source=source,
                        file_path=file_path, file_id=file_id, again=int(again))
            self._next_id += 1
            self._items[item.id] = item
            self._queue.append(item.id)
            return "added"

    def next(self, only: int | None = None) -> Item | None:
        with self._lock:
            if not self._queue or (only is not None and only not in self._queue):
                return None
            item = self._items[self._queue.pop(0 if only is None else self._queue.index(only))]
            item = replace(item, state=IN_PROGRESS, step="", attempts=item.attempts + 1)
            self._items[item.id] = item
            return item

    def set_step(self, id: int, step: str) -> None:
        self._update(id, step=step)

    def set_info(self, id: int, title: str, platform: str) -> None:
        with self._lock:
            if id in self._items:
                self._items[id] = replace(self._items[id], title=title, platform=platform)

    def done(self, id: int, filed: FiledNote | None = None) -> str | None:
        with self._lock:
            item = self._items.pop(id)
            self._done += 1
            if filed is not None:
                self._filed.append(filed)
            return item.run_dir

    def fail(self, id: int, step: str, message: str, failure: str = "", device: str = "") -> None:
        self._update(id, state=FAILED, step=step, message=message, failure=failure, attempted_device=device)

    def set_run_dir(self, id: int, path: str) -> None:
        self._update(id, run_dir=path)

    def set_audio(self, id: int, path: str) -> None:
        self._update(id, audio=path)

    def remove(self, id: int) -> Item | None:
        with self._lock:
            item = self._items.get(id)
            if item is None or item.state != WAITING:
                return None
            del self._items[id]
            self._queue.remove(id)
            return item

    def retry(self, id: int, again: bool = False) -> bool:
        with self._lock:
            item = self._items.get(id)
            if item is None or item.state != FAILED:
                return False
            self._requeue(replace(item, again=1) if again else item)
            return True

    def clear(self, id: int) -> Item | None:
        with self._lock:
            item = self._items.get(id)
            if item is None or item.state != FAILED:
                return None
            del self._items[id]
        self._remove_folder(item)
        return item

    def put_back(self, id: int) -> bool:
        with self._lock:
            item = self._items.get(id)
            if item is None or item.state != IN_PROGRESS:
                return False
            self._items[id] = replace(item, state=WAITING, step="")
            self._queue.insert(0, id)  # it was the first in the line when it was taken
            return True

    def retry_failed(self) -> int:
        with self._lock:
            failed = [i for i in self._items.values() if i.state == FAILED]
            for item in failed:
                self._requeue(item)
            return len(failed)

    def clear_failed(self) -> list[Item]:
        with self._lock:
            failed = [i for i in self._items.values() if i.state == FAILED]
            for item in failed:
                del self._items[item.id]
        for item in failed:
            self._remove_folder(item)
        return failed

    def snapshot(self) -> Snapshot:
        with self._lock:
            current = next((i for i in self._items.values() if i.state == IN_PROGRESS), None)
            waiting = [self._items[i] for i in self._queue]
            failed = [i for i in self._items.values() if i.state == FAILED]
            return Snapshot(self._done, current, waiting, failed)

    def filed_today(self, now: float | None = None) -> list[FiledNote]:
        start, end = day_bounds(now)
        with self._lock:
            today = [(note.filed_at, n, note) for n, note in enumerate(self._filed) if start <= note.filed_at < end]
        return [note for _, _, note in sorted(today, reverse=True)]

    def filed_since(self, at: float) -> int:
        with self._lock:
            return sum(1 for note in self._filed if note.filed_at >= at)

    def filed_rels(self, folder: str | None = None) -> set[str]:
        with self._lock:
            return {note.rel for note in self._filed if note.folder in (None, folder)}

    def filed_remove(self, rel: str, folder: str | None = None) -> list[FiledNote]:
        with self._lock:
            gone = [note for note in self._filed if note.rel == rel and note.folder in (None, folder)]
            self._filed = [note for note in self._filed if note not in gone]
            return gone

    def filed_add(self, note: FiledNote) -> None:
        with self._lock:
            self._filed.append(note)

    def meta_get(self, key: str) -> str | None:
        with self._lock:
            return self._meta.get(key)

    def meta_set(self, key: str, value: str) -> None:
        with self._lock:
            self._meta[key] = value

    def _update(self, id: int, **changes) -> None:
        with self._lock:
            self._items[id] = replace(self._items[id], **changes)

    def _requeue(self, item: Item) -> None:
        """Put a failed item at the back of the line; it keeps its audio and attempts. Lock held."""
        self._items[item.id] = replace(item, state=WAITING, step="", message="", interrupted=0, failure="",
                                       attempted_device="")
        self._queue.append(item.id)

    def _remove_folder(self, item: Item) -> None:
        if self._home is not None:
            remove_run(self._home, item.run_dir)
