"""The worker's gate and the window's reservation of it.

The worker takes each link through ``WorkerGate.claim`` and tells the gate when the link is over (``release``). The window
changes the speech engine only while it holds the gate paused: ``WindowReservation`` implements the engine setup's
``Reservation`` (``take`` returns None when reserved, otherwise the plain-words reason it was refused; ``give_back``
resumes the worker). It is refused while a link runs, and while another change holds the gate, and while it is held no
link is taken, so the engine folders are never changed under a running transcription. It never touches the tool lock
(the open window holds that): ``engine_setup.LockReservation`` is for the by-hand setup, run with the window closed.

The claim and the pause share one lock, so a link cannot be taken in the instant the engine is being reserved.
"""

import threading
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

LINK_RUNNING = "A link is being transcribed. Wait for it to finish, then try again."
ALREADY_CHANGING = "The speech engine is already being changed."


class WorkerGate:
    """Whether the worker may take a link, and whether it holds one. Thread-safe: the worker and the window share it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._paused = False
        self._running = False

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def claim(self, take: Callable[[], T | None]) -> T | None:
        """Take the next link with ``take`` unless the gate is paused (then None, and ``take`` is not called). A link that
        was taken counts as running until ``release``."""
        with self._lock:
            if self._paused:
                return None
            item = take()
            if item is not None:
                self._running = True
            return item

    def release(self) -> None:
        """The link taken by ``claim`` is over, whatever way it ended."""
        with self._lock:
            self._running = False

    def pause(self) -> str | None:
        """None when the gate is now paused; otherwise the plain-words reason it could not be (nothing has changed)."""
        with self._lock:
            if self._running:
                return LINK_RUNNING
            if self._paused:
                return ALREADY_CHANGING
            self._paused = True
            return None

    def resume(self) -> None:
        with self._lock:
            self._paused = False


class WindowReservation:
    """The window's own reservation, for the engine setup and the safe switch: pauses the worker's gate for as long as it is
    held. ``give_back`` resumes only what this reservation paused."""

    def __init__(self, gate: WorkerGate) -> None:
        self._gate = gate
        self._held = False

    def take(self) -> str | None:
        refusal = self._gate.pause()
        self._held = refusal is None
        return refusal

    def give_back(self) -> None:
        if self._held:
            self._held = False
            self._gate.resume()
