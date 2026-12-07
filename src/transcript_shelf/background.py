"""The one background thread for short outside calls: GitHub, the version check, the inbox key check, the backup's "Test",
the programs check. It runs one job at a time, in the order they came, so a slow answer is only ever slow for itself:
it never freezes the window and never waits behind a transcription (the worker is another thread).

A job is a plain function that touches no widget. Its answer (or the error it raised) is kept on the ``Ticket`` it was
given, behind a lock; the window reads the tickets on its timer. The thread is a daemon: the app can end while a call is
still out, and nothing it holds needs saving.
"""

import queue
import threading
from collections.abc import Callable

_THREAD_NAME = "background-calls"


class Ticket:
    """The place a job's answer is left. Read from any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._finished = threading.Event()
        self._done = False
        self._result: object = None
        self._error: BaseException | None = None

    @property
    def done(self) -> bool:
        with self._lock:
            return self._done

    def wait(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for the job to finish (for a thread that is not the window's, such as the
        worker, which has nothing else to do until the answer is in). True when it has."""
        return self._finished.wait(timeout)

    @property
    def result(self) -> object:
        """The job's answer. RuntimeError while it is not finished, or when it raised (read ``error`` then)."""
        with self._lock:
            if not self._done or self._error is not None:
                raise RuntimeError("the job has no answer")
            return self._result

    @property
    def error(self) -> BaseException | None:
        with self._lock:
            return self._error

    def _finish(self, result: object, error: BaseException | None) -> None:
        with self._lock:
            self._result, self._error, self._done = result, error, True
        self._finished.set()


class Background:
    def __init__(self) -> None:
        self._jobs: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stopped = False

    def submit(self, job: Callable[[], object]) -> Ticket:
        """Queue ``job`` and return its ticket at once. The thread starts with the first job."""
        ticket = Ticket()
        with self._lock:
            if self._stopped:
                raise RuntimeError("the background thread has been stopped")
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name=_THREAD_NAME, daemon=True)
                self._thread.start()
            self._jobs.put((job, ticket))
        return ticket

    def alive(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def stop(self, timeout: float = 5.0) -> None:
        """End the thread after the job it is on (jobs not yet started are dropped). For tests and a clean exit."""
        with self._lock:
            self._stopped = True
            thread = self._thread
        self._jobs.put(None)
        if thread is not None:
            thread.join(timeout)

    def _run(self) -> None:
        while True:
            item = self._jobs.get()
            if item is None:
                return
            self._work(*item)
            del item  # nothing of the finished job (a closure may hold a key) stays reachable while this waits

    @staticmethod
    def _work(job: Callable[[], object], ticket: Ticket) -> None:
        # Its own frame, so that the job and everything it captured are let go the moment it returns. A failed job is its
        # ticket's business and the thread carries on; the error is kept without its traceback, whose frames hold the
        # job's variables.
        try:
            answer = job()
        except BaseException as error:
            ticket._finish(None, error.with_traceback(None))
        else:
            ticket._finish(answer, None)


_shared = Background()


def submit(job: Callable[[], object]) -> Ticket:
    """Queue ``job`` on the tool's one background thread."""
    return _shared.submit(job)
