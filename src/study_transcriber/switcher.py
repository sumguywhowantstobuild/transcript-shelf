"""Changing the speech engine's device from the open window, on a thread of its own.

``DeviceSwitcher.start(device)`` runs ``engine_setup.switch_device`` (the five steps of design 2026-11-20, section 4) under the
window's reservation: the worker is paused, a link that runs refuses the switch, and a second switch is refused while one
runs. It is a thread of its own and not the background thread of short outside calls, because a switch downloads for minutes
and an inbox check must never wait behind it (the same reason the engine setup has its own thread). The thread touches no
widget: the window or the Settings screen reads the ``SwitchRun`` it is given on its own timer, in plain words.

When the switch is done the worker is told the new device through ``publish`` (still under the reservation, before it is
given back), so the first link started after the switch already uses it.
"""

import threading
from collections.abc import Callable
from pathlib import Path

from study_transcriber import engine_setup
from study_transcriber.engine_setup import SetupResult, SetupStep
from study_transcriber.gate import ALREADY_CHANGING, WindowReservation, WorkerGate

_DEVICE_NAMES = {"gpu": "the graphics card", "cpu": "the processor"}
_NO_SETTINGS = "The settings could not be read, so the speech engine cannot be changed. Fix the problem in the notice first."
_UNEXPECTED = ("The speech engine could not be changed because of an unexpected problem. Close Transcript Shelf, open it again "
               "and try again.")
_MEBIBYTE = 1024 * 1024


def step_words(step: SetupStep) -> str:
    """One setup step in plain words, for the line that shows the switch's progress."""
    if step.stage == "download":
        line = f"downloading {step.name}"
        if step.done_bytes is not None and step.total_bytes:
            line += f": {step.done_bytes / _MEBIBYTE:.1f} of {step.total_bytes / _MEBIBYTE:.1f} MB"
        return line
    return {"python": "unpacking Python", "packages": "installing the engine's packages",
            "libs": "unpacking the graphics card files", "model": "placing the speech model",
            "self-check": "checking the new engine", "swap": "changing over", "done": "done"}.get(step.stage, "working")


class SwitchRun:
    """One switch: its latest step and, once it is over, its result. Written by the switch's thread, read by the window
    thread, so every access takes the lock."""

    def __init__(self, device: str, result: SetupResult | None = None) -> None:
        self.device = device
        self._lock = threading.Lock()
        self._step: SetupStep | None = None
        self._result = result

    @property
    def done(self) -> bool:
        with self._lock:
            return self._result is not None

    @property
    def result(self) -> SetupResult | None:
        with self._lock:
            return self._result

    def report(self, step: SetupStep) -> None:
        with self._lock:
            self._step = step

    def finish(self, result: SetupResult) -> None:
        with self._lock:
            if self._result is None:
                self._result = result

    def text(self) -> str:
        """``Switching to the processor: installing the engine's packages``, or just ``Switching to the processor…`` before
        the first step."""
        with self._lock:
            step = self._step
        head = f"Switching to {_DEVICE_NAMES[self.device]}"
        return f"{head}: {step_words(step)}" if step is not None else f"{head}…"


class DeviceSwitcher:
    """Starts switches, one at a time. ``engine_of`` gives the engine folder the worker uses (None when the settings cannot be
    read), ``publish`` tells the worker the new device, ``switch`` is ``engine_setup.switch_device`` (replaced in tests)."""

    def __init__(self, home: Path, engine_of: Callable[[], Path | None], gate: WorkerGate,
                 publish: Callable[[str], None], *, switch=engine_setup.switch_device) -> None:
        self._home = home
        self._engine_of = engine_of
        self._gate = gate
        self._publish = publish
        self._switch = switch
        self._lock = threading.Lock()
        self._run: SwitchRun | None = None

    @property
    def current(self) -> SwitchRun | None:
        """The last switch started, over or not."""
        with self._lock:
            return self._run

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._run is not None and not self._run.done

    def start(self, device: str) -> SwitchRun:
        """Begin switching to ``device`` (``gpu`` or ``cpu``) and return at once. A switch that cannot begin (one is running, or
        the settings cannot be read) comes back already over, with its reason. A link that runs refuses it on the thread, the
        same way."""
        with self._lock:
            if self._run is not None and not self._run.done:
                return SwitchRun(device, SetupResult(False, ALREADY_CHANGING))
            engine = self._engine_of()
            if engine is None:
                return SwitchRun(device, SetupResult(False, _NO_SETTINGS))
            run = SwitchRun(device)
            self._run = run
        reservation = WindowReservation(self._gate)

        def job() -> None:
            try:
                result = self._switch(self._home, engine, device, reservation, run.report, publish=self._publish)
            except BaseException:  # nothing may leave a run unfinished: the screen would say "Switching" for ever
                result = SetupResult(False, _UNEXPECTED)
            run.finish(result)

        threading.Thread(target=job, name="engine-switch", daemon=True).start()
        return run
