"""The line on disk: the same rules as ``MemoryLine``, kept in SQLite so it survives a restart.

Two threads share the file (the window and the worker). Each gets its own connection
(``threading.local``); every change runs in ``BEGIN IMMEDIATE ... COMMIT`` with
``journal_mode=WAL`` and ``synchronous=FULL``, so a link that was confirmed is on disk.
A busy timeout makes a write wait for the other thread instead of failing.

Finished links stay in the table as ``done`` so the window can show "Done: n since this
start"; ``open_line`` clears them at the next start (``remove_done``). ``added_at`` is
the place in the queue: a nanosecond clock made strictly increasing, and a link put
back in the line (retry, re-paste) gets a new one, which sends it to the back.

A file SQLite cannot read (not a database, or corrupt pages) is moved aside by
``open_line`` and a new empty one is started. Only those two SQLite errors count as
damage; a locked or busy file is never moved.
"""

import contextlib
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from study_transcriber.line import FAILED, IN_PROGRESS, WAITING, Item, Snapshot

DONE = "done"
_TIMEOUT_SECONDS = 10.0
_COLUMNS = "id, url, topic, state, step, message, run_dir, audio, attempts, interrupted"
_DAMAGE_CODES = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    url         TEXT    NOT NULL,
    topic       TEXT    NOT NULL,
    state       TEXT    NOT NULL,
    step        TEXT    NOT NULL DEFAULT '',
    message     TEXT    NOT NULL DEFAULT '',
    run_dir     TEXT,
    audio       TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,
    interrupted INTEGER NOT NULL DEFAULT 0,
    added_at    INTEGER NOT NULL
)
"""

# Notes written and not yet committed: the path inside the transcripts repo and the SHA-256 of the bytes written.
# Not part of the line: ``recover`` and ``remove_done`` never touch it, so rows survive a restart.
_OUTBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    rel    TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL
)
"""


class DamagedFile(Exception):
    """The file is not a readable SQLite database."""


def _is_damage(exc: sqlite3.DatabaseError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) in _DAMAGE_CODES


class LineStore:
    def __init__(self, path: Path, timeout: float = _TIMEOUT_SECONDS) -> None:
        self._path = Path(path)
        self._timeout = timeout
        self._local = threading.local()
        self._lock = threading.Lock()
        self._conns: list[sqlite3.Connection] = []
        try:
            conn = self._conn()
            conn.execute(_SCHEMA)
            conn.execute(_OUTBOX_SCHEMA)
            if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise DamagedFile("the integrity check failed")
        except sqlite3.DatabaseError as exc:
            self.close()
            if _is_damage(exc):
                raise DamagedFile(str(exc)) from exc
            raise
        except BaseException:
            self.close()
            raise

    # -- connections -------------------------------------------------------------

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._path, timeout=self._timeout, isolation_level=None,
                                   check_same_thread=False)  # close() may run on another thread
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=FULL")
            except BaseException:
                conn.close()
                raise
            with self._lock:
                self._conns.append(conn)
            self._local.conn = conn
        return conn

    def close(self) -> None:
        with self._lock:
            conns, self._conns = self._conns, []
            self._local = threading.local()
        for conn in conns:
            conn.close()

    @contextlib.contextmanager
    def _write(self):
        conn = self._conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    # -- the Line protocol -------------------------------------------------------

    def add(self, url: str, topic: str) -> str:
        with self._write() as c:
            row = c.execute("SELECT id, state FROM links WHERE url = ? AND state != ? ORDER BY id LIMIT 1",
                            (url, DONE)).fetchone()
            if row is not None:
                if row[1] != FAILED:
                    return "already in the line"
                self._requeue(c, [row[0]])
                return "requeued"
            c.execute("INSERT INTO links (url, topic, state, added_at) VALUES (?, ?, ?, ?)",
                      (url, topic, WAITING, self._stamp(c)))
            return "added"

    def next(self) -> Item | None:
        if self._conn().execute("SELECT 1 FROM links WHERE state = ? LIMIT 1", (WAITING,)).fetchone() is None:
            return None  # the idle worker asks often; do not take the write lock for nothing
        with self._write() as c:
            row = c.execute(f"SELECT {_COLUMNS} FROM links WHERE state = ? ORDER BY added_at, id LIMIT 1",
                            (WAITING,)).fetchone()
            if row is None:
                return None
            item = replace(Item(*row), state=IN_PROGRESS, step="", attempts=row[8] + 1)
            c.execute("UPDATE links SET state = ?, step = '', attempts = ? WHERE id = ?",
                      (IN_PROGRESS, item.attempts, item.id))
            return item

    def set_step(self, id: int, step: str) -> None:
        with self._write() as c:
            c.execute("UPDATE links SET step = ? WHERE id = ?", (step, id))

    def done(self, id: int) -> None:
        with self._write() as c:
            c.execute("UPDATE links SET state = ? WHERE id = ?", (DONE, id))

    def fail(self, id: int, step: str, message: str) -> None:
        with self._write() as c:
            c.execute("UPDATE links SET state = ?, step = ?, message = ? WHERE id = ?", (FAILED, step, message, id))

    def set_run_dir(self, id: int, path: str) -> None:
        with self._write() as c:
            c.execute("UPDATE links SET run_dir = ? WHERE id = ?", (path, id))

    def set_audio(self, id: int, path: str) -> None:
        with self._write() as c:
            c.execute("UPDATE links SET audio = ? WHERE id = ?", (path, id))

    def retry_failed(self) -> int:
        with self._write() as c:
            ids = [r[0] for r in c.execute("SELECT id FROM links WHERE state = ? ORDER BY id", (FAILED,))]
            self._requeue(c, ids)
            return len(ids)

    def clear_failed(self) -> list[Item]:
        with self._write() as c:
            items = [Item(*r) for r in c.execute(f"SELECT {_COLUMNS} FROM links WHERE state = ? ORDER BY id",
                                                 (FAILED,))]
            c.execute("DELETE FROM links WHERE state = ?", (FAILED,))
            return items

    def snapshot(self) -> Snapshot:
        c = self._conn()
        c.execute("BEGIN")  # one read transaction, so the four parts agree with each other
        try:
            done = c.execute("SELECT count(*) FROM links WHERE state = ?", (DONE,)).fetchone()[0]
            row = c.execute(f"SELECT {_COLUMNS} FROM links WHERE state = ? ORDER BY id LIMIT 1",
                            (IN_PROGRESS,)).fetchone()
            waiting = [Item(*r) for r in c.execute(
                f"SELECT {_COLUMNS} FROM links WHERE state = ? ORDER BY added_at, id", (WAITING,))]
            failed = [Item(*r) for r in c.execute(
                f"SELECT {_COLUMNS} FROM links WHERE state = ? ORDER BY id", (FAILED,))]
        finally:
            c.execute("COMMIT")
        return Snapshot(done, Item(*row) if row else None, waiting, failed)

    # -- the outbox --------------------------------------------------------------

    def outbox_add(self, rel: str, sha256: str) -> None:
        """Record a note written and not yet committed. A name already there gets the new hash."""
        with self._write() as c:
            c.execute("DELETE FROM outbox WHERE rel = ?", (rel,))  # delete first: a re-added name goes to the back
            c.execute("INSERT INTO outbox (rel, sha256) VALUES (?, ?)", (rel, sha256))

    def outbox_pending(self) -> list[tuple[str, str]]:
        """``(rel, sha256)`` of every note waiting for a commit, oldest first."""
        c = self._conn()
        return [(rel, sha) for rel, sha in c.execute("SELECT rel, sha256 FROM outbox ORDER BY rowid")]

    def outbox_remove(self, rel: str) -> None:
        with self._write() as c:
            c.execute("DELETE FROM outbox WHERE rel = ?", (rel,))

    # -- start-up ----------------------------------------------------------------

    def recover(self) -> list[str]:
        """Links left in progress by a stopped tool: back in the line once, then failed.
        Returns the start-up messages for the window."""
        again = gave_up = 0
        with self._write() as c:
            for id, interrupted in c.execute("SELECT id, interrupted FROM links WHERE state = ? ORDER BY id",
                                             (IN_PROGRESS,)).fetchall():
                if interrupted >= 1:
                    c.execute("UPDATE links SET state = ?, message = ? WHERE id = ?",
                              (FAILED, "stopped twice while working on it", id))
                    gave_up += 1
                else:
                    c.execute("UPDATE links SET state = ?, step = '', interrupted = interrupted + 1 WHERE id = ?",
                              (WAITING, id))
                    again += 1
        messages = []
        if again:
            messages.append(f"{again} link(s) were stopped by the last shutdown and will run again.")
        if gave_up:
            messages.append(f"{gave_up} link(s) were stopped twice and are now failed; type retry to try again.")
        return messages

    def remove_done(self) -> None:
        with self._write() as c:
            c.execute("DELETE FROM links WHERE state = ?", (DONE,))

    # -- helpers (write transaction open) ----------------------------------------

    @staticmethod
    def _stamp(c: sqlite3.Connection) -> int:
        newest = c.execute("SELECT COALESCE(MAX(added_at), 0) FROM links").fetchone()[0]
        return max(time.time_ns(), newest + 1)

    def _requeue(self, c: sqlite3.Connection, ids: list[int]) -> None:
        """Put failed links at the back of the line, in order; they keep their audio and attempts."""
        for id in ids:
            c.execute("UPDATE links SET state = ?, step = '', message = '', interrupted = 0, added_at = ? "
                      "WHERE id = ?", (WAITING, self._stamp(c), id))


def open_line(path: Path, timeout: float = _TIMEOUT_SECONDS) -> tuple[LineStore, str | None]:
    """Open the stored line for a new start. A damaged file is moved aside (with its -wal and
    -shm files) and a new empty line is started; the message says so. Finished links from the
    last run are cleared, so ``Snapshot.done`` counts from this start."""
    path = Path(path)
    message = None
    try:
        store = LineStore(path, timeout)
    except DamagedFile:
        aside = _move_aside(path)
        store = LineStore(path, timeout)
        message = (f"The saved line could not be read, so it was moved to {aside.name} "
                   "and a new empty line was started.")
    store.remove_done()
    return store, message


def _move_aside(path: Path) -> Path:
    """Rename line.db to line.db.damaged-<YYYYMMDD-HHMMSS>; -wal and -shm follow under the same name,
    so the old trio stays a database SQLite can still open. Nothing is overwritten."""
    aside = path.with_name(f"{path.name}.damaged-{datetime.now():%Y%m%d-%H%M%S}")
    path.rename(aside)
    for suffix in ("-wal", "-shm"):
        side = Path(f"{path}{suffix}")
        if side.exists():
            side.rename(Path(f"{aside}{suffix}"))
    return aside
