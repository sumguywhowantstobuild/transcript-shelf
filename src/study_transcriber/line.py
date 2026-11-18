"""The line of links: what an entry looks like and how the window and worker share it.

``Line`` is the protocol both sides use; ``MemoryLine`` keeps it in memory (Task 3 adds
a version that keeps it on disk). An ``Item`` never changes after it is made: every
change makes a new one, so a ``Snapshot`` handed to the window is safe to read while
the worker keeps going.
"""

import threading
from dataclasses import dataclass, replace
from typing import Protocol

WAITING = "waiting"
IN_PROGRESS = "in_progress"
FAILED = "failed"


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
    interrupted: int  # restarts that found it in progress; reset by a requeue or retry_failed


@dataclass(frozen=True)
class Snapshot:
    done: int
    current: Item | None
    waiting: list[Item]
    failed: list[Item]


class Line(Protocol):
    def add(self, url: str, topic: str) -> str: ...  # "added", "already in the line", "requeued"
    def next(self) -> Item | None: ...  # marks it in_progress, attempts += 1
    def set_step(self, id: int, step: str) -> None: ...
    def done(self, id: int) -> None: ...
    def fail(self, id: int, step: str, message: str) -> None: ...
    def set_run_dir(self, id: int, path: str) -> None: ...
    def set_audio(self, id: int, path: str) -> None: ...
    def retry_failed(self) -> int: ...
    def clear_failed(self) -> list[Item]: ...
    def snapshot(self) -> Snapshot: ...


class MemoryLine:
    """The line in memory. Every method takes the lock, so the window and the worker can share it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[int, Item] = {}  # waiting, in progress and failed; done ones are removed
        self._queue: list[int] = []  # ids of waiting items, in the order they will run
        self._next_id = 1
        self._done = 0

    def add(self, url: str, topic: str) -> str:
        with self._lock:
            for item in self._items.values():
                if item.url != url:
                    continue
                if item.state != FAILED:
                    return "already in the line"
                self._requeue(item)
                return "requeued"
            item = Item(self._next_id, url, topic, WAITING, "", "", None, None, 0, 0)
            self._next_id += 1
            self._items[item.id] = item
            self._queue.append(item.id)
            return "added"

    def next(self) -> Item | None:
        with self._lock:
            if not self._queue:
                return None
            item = self._items[self._queue.pop(0)]
            item = replace(item, state=IN_PROGRESS, step="", attempts=item.attempts + 1)
            self._items[item.id] = item
            return item

    def set_step(self, id: int, step: str) -> None:
        self._update(id, step=step)

    def done(self, id: int) -> None:
        with self._lock:
            del self._items[id]
            self._done += 1

    def fail(self, id: int, step: str, message: str) -> None:
        self._update(id, state=FAILED, step=step, message=message)

    def set_run_dir(self, id: int, path: str) -> None:
        self._update(id, run_dir=path)

    def set_audio(self, id: int, path: str) -> None:
        self._update(id, audio=path)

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
            return failed

    def snapshot(self) -> Snapshot:
        with self._lock:
            current = next((i for i in self._items.values() if i.state == IN_PROGRESS), None)
            waiting = [self._items[i] for i in self._queue]
            failed = [i for i in self._items.values() if i.state == FAILED]
            return Snapshot(self._done, current, waiting, failed)

    def _update(self, id: int, **changes) -> None:
        with self._lock:
            self._items[id] = replace(self._items[id], **changes)

    def _requeue(self, item: Item) -> None:
        """Put a failed item at the back of the line; it keeps its audio and attempts. Lock held."""
        self._items[item.id] = replace(item, state=WAITING, step="", message="", interrupted=0)
        self._queue.append(item.id)
