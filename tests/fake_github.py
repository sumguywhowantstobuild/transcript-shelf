"""A stand-in for ``net.github``: the whole call is replaced (never pointed at another address), records what it was
asked, and answers from a table. Its answers are shaped like api.github.com's own, taken from live calls on 2026-11-20:
a repository is ``{"private": false, ...}`` and a missing one ``{"message": "Not Found", "status": "404"}``."""

import threading
import weakref

from study_transcriber import net


def response(status: int, body=None, headers=None) -> net.Response:
    return net.Response(status, body, {k.lower(): v for k, v in (headers or {}).items()})


NOT_FOUND = {"message": "Not Found", "documentation_url": "https://docs.github.com/rest", "status": "404"}


_all: "weakref.WeakSet[FakeGitHub]" = weakref.WeakSet()


def drain(backgrounds, timeout: float = 10.0) -> list[str]:
    """Let go of every held-up fake call, then stop the given background threads and wait for each to end. Called at the
    end of every test before its Credential Manager entry is removed, so a job a failed test left blocked cannot finish
    later and write a key under another test's name (or the real one). Returns what could not be stopped."""
    for fake in list(_all):
        if fake.block is not None:
            fake.block.set()
    stuck = []
    for each in backgrounds:
        each.stop(timeout)
        if each.alive():
            stuck.append("a background thread did not end")
    return stuck


class FakeGitHub:
    """``routes`` maps ``(method, path)`` to a Response, an exception to raise, or a function of
    ``(method, path, key, body)``. ``default`` answers anything else (404 unless given). While ``block`` is set the call
    waits for it (at most 20 seconds), after saying so through ``entered``."""

    def __init__(self, routes=None, default=None):
        self.routes = dict(routes or {})
        self.default = default if default is not None else response(404, NOT_FOUND)
        self.calls: list[tuple[str, str, str | None, object]] = []
        self.thread_ids: list[int] = []  # the thread each call was made on
        self.block: threading.Event | None = None
        self.entered = threading.Event()
        self._lock = threading.Lock()
        _all.add(self)

    def __call__(self, method, path, key=None, body=None):
        with self._lock:
            self.calls.append((method, path, key, body))
            self.thread_ids.append(threading.get_ident())
        if self.block is not None:
            self.entered.set()
            self.block.wait(20)
        answer = self.routes.get((method, path), self.default)
        if callable(answer):
            answer = answer(method, path, key, body)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def paths(self) -> list[str]:
        return [path for _, path, _, _ in self.calls]
