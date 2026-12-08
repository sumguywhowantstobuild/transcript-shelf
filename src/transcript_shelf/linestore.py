"""The line on disk: the same rules as ``MemoryLine``, kept in SQLite so it survives a restart.

Two threads share the file (the window and the worker). Each gets its own connection
(``threading.local``); every change runs in ``BEGIN IMMEDIATE ... COMMIT`` with
``journal_mode=WAL`` and ``synchronous=FULL``, so a link that was confirmed is on disk.
A busy timeout makes a write wait for the other thread instead of failing.

Finished links stay in the table as ``done`` so the window can show "Done: n since this
start"; ``open_line`` clears them at the next start (``remove_done``). ``added_at`` is
the place in the queue: a nanosecond clock made strictly increasing, and a link put
back in the line (retry) gets a new one, which sends it to the back.

The file's version is ``PRAGMA user_version`` (``SCHEMA_VERSION``). A file made before the version existed (0) is
migrated in one ``BEGIN IMMEDIATE`` transaction, so a step that fails changes nothing; a file from a newer tool
raises ``NewerFile`` before anything is written and is never moved. The tables beside the line are not part of it:
``outbox`` (notes written and not yet committed), ``filed`` (notes filed, kept 30 days for the Filed today list, each with
the transcripts folder it was filed in: version 3, stamped once at the upgrade; a failed link also keeps what failed and on which
device: version 4, a step of its own so a file already at version 3 gets the columns; and each filed row the
id of the link row it was filed under and the result of keeping its subtitles: version 5, both left empty for older rows),
``inbox_receipts`` (Task 14) and ``meta`` (text values by key). ``recover`` and ``remove_done`` never touch them.

A file SQLite cannot read (not a database, or corrupt pages) is moved aside by
``open_line`` and a new empty one is started. Only those two SQLite errors count as
damage; a locked or busy file is never moved.
"""

import contextlib
import json
import re
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from transcript_shelf.cleanup import remove_run
from transcript_shelf.line import FAILED, IN_PROGRESS, WAITING, FiledNote, Item, Snapshot, day_bounds, folder_key

DONE = "done"
SCHEMA_VERSION = 5
FILED_KEPT_SECONDS = 30 * 24 * 60 * 60
_TIMEOUT_SECONDS = 10.0
_COLUMNS = ("id, url, topic, state, step, message, run_dir, audio, attempts, interrupted, "
            "source, file_path, file_id, again, title, platform, failure, attempted_device")
_DAMAGE_CODES = (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)

# The line as it was at version 1 (every file before Task 7) and the columns version 2 adds, in the order a migrated
# file gets them; a new file is made with the same columns in the same order.
_LINKS_SCHEMA = """
CREATE TABLE links (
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
_NEW_LINK_COLUMNS = (
    ("source", "TEXT NOT NULL DEFAULT 'paste'"),  # paste, phone, command, file
    ("file_path", "TEXT"),
    ("file_id", "TEXT"),
    ("again", "INTEGER NOT NULL DEFAULT 0"),
    ("title", "TEXT NOT NULL DEFAULT ''"),
    ("platform", "TEXT NOT NULL DEFAULT ''"),
)
# Version 4: what the last failure was, and the device it ran on. A separate step, because files at version 3 already exist
# (the build before these columns left them), and ``_prepare`` returns early at a version it knows.
_V4_LINK_COLUMNS = (
    ("failure", "TEXT NOT NULL DEFAULT ''"),
    ("attempted_device", "TEXT NOT NULL DEFAULT ''"),
)

# Notes written and not yet committed: the path inside the transcripts repo and the SHA-256 of the bytes written.
# Not part of the line: ``recover`` and ``remove_done`` never touch it, so rows survive a restart.
_OUTBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox (
    rel    TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL
)
"""
# GitHub's global issue id is the key, so an inbox item is recorded once however often it is seen (``add_from_inbox`` fills it,
# in the same transaction as the link). ``received_at`` is ``time.time()``, in seconds like ``filed.filed_at``.
_RECEIPTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS inbox_receipts (
    id          INTEGER PRIMARY KEY,
    repo        TEXT    NOT NULL,
    number      INTEGER NOT NULL,
    received_at INTEGER NOT NULL
)
"""
_FILED_SCHEMA = """
CREATE TABLE IF NOT EXISTS filed (
    rel      TEXT NOT NULL,
    title    TEXT NOT NULL,
    platform TEXT NOT NULL,
    tags     TEXT NOT NULL,
    filed_at REAL NOT NULL,
    folder   TEXT,
    filing_id INTEGER,
    captions TEXT
)
"""
# Version 3 adds the folder a note was filed in (``line.folder_key``). A file at version 2 gets the column, and its rows are
# stamped once, in the same transaction, with the transcripts folder in force at that start. Version 5 adds the id of the link
# row the note was filed under and the result of keeping its subtitles ("short", "kept", "failed" or "none"; "short" from
# Task 24b, free text, so no version change); both nullable with no
# default, so a row filed before them reads None (each is added only if it is not there yet, in the one migration).
_NEW_FILED_COLUMNS = (("folder", "TEXT"), ("filing_id", "INTEGER"), ("captions", "TEXT"))
_META_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
"""


class DamagedFile(Exception):
    """The file is not a readable SQLite database."""


class NewerFile(Exception):
    """The file was saved by a newer Transcript Shelf than this one. It is left exactly as it is."""


def _is_damage(exc: sqlite3.DatabaseError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) in _DAMAGE_CODES


class LineStore:
    def __init__(self, path: Path, timeout: float = _TIMEOUT_SECONDS, folder: Path | None = None) -> None:
        """``folder`` is the transcripts folder now in force: the upgrade from a file older than version 3 stamps the notes it
        already holds with it (None when the settings could not be read: those rows then stay without a folder)."""
        self._path = Path(path)
        self._timeout = timeout
        self._folder = folder
        self._local = threading.local()
        self._lock = threading.Lock()
        self._conns: list[sqlite3.Connection] = []
        try:
            self._refuse_newer()
            conn = self._conn()
            self._prepare(conn)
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

    @staticmethod
    def _version(conn: sqlite3.Connection) -> int:
        return conn.execute("PRAGMA user_version").fetchone()[0]

    def _refuse_newer(self) -> None:
        """Raise ``NewerFile`` for a file from a newer tool before any writable connection exists. A writable open
        switches a rollback-journal file to WAL, and a writable close can checkpoint a WAL an unclean shutdown left,
        so the version is read through a read-only connection, which also sees a version that is only in the
        uncheckpointed WAL and changes neither the database nor the -wal file."""
        if not self._path.exists():
            return
        conn = sqlite3.connect(f"{self._path.absolute().as_uri()}?mode=ro", uri=True, timeout=self._timeout)
        try:
            version = self._version(conn)
        finally:
            conn.close()
        if version > SCHEMA_VERSION:
            raise NewerFile(f"the line is at version {version}")

    def _prepare(self, conn: sqlite3.Connection) -> None:
        """Bring the file to ``SCHEMA_VERSION``. A newer file is refused before anything is written. Making a new
        file and migrating an old one are the same steps in one transaction, so a step that fails changes nothing."""
        version = self._version(conn)
        if version > SCHEMA_VERSION:
            raise NewerFile(f"the line is at version {version}")
        if version == SCHEMA_VERSION:
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            version = self._version(conn)  # another start may have finished while this one waited for the lock
            if version > SCHEMA_VERSION:
                raise NewerFile(f"the line is at version {version}")
            if version < SCHEMA_VERSION:
                has_links = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'links'")
                if has_links.fetchone() is None:
                    conn.execute(_LINKS_SCHEMA)
                have = {row[1] for row in conn.execute("PRAGMA table_info(links)")}
                for name, definition in (*_NEW_LINK_COLUMNS, *_V4_LINK_COLUMNS):  # (each only if it is not there yet)
                    if name not in have:
                        conn.execute(f"ALTER TABLE links ADD COLUMN {name} {definition}")
                for schema in (_OUTBOX_SCHEMA, _RECEIPTS_SCHEMA, _FILED_SCHEMA, _META_SCHEMA):
                    conn.execute(schema)
                have = {row[1] for row in conn.execute("PRAGMA table_info(filed)")}
                for name, definition in _NEW_FILED_COLUMNS:
                    if name not in have:
                        conn.execute(f"ALTER TABLE filed ADD COLUMN {name} {definition}")
                if version < 3 and self._folder is not None:  # once: the version is raised in this same transaction
                    conn.execute("UPDATE filed SET folder = ? WHERE folder IS NULL", (folder_key(self._folder),))
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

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

    def add(self, url: str, topic: str, *, source: str = "paste", file_path: str | None = None,
            file_id: str | None = None, again: bool = False) -> str:
        with self._write() as c:
            return self._add(c, url, topic, source, file_path, file_id, again)

    def _add(self, c: sqlite3.Connection, url: str, topic: str, source: str, file_path: str | None,
             file_id: str | None, again: bool) -> str:
        """``add``'s rules, inside the write transaction the caller holds."""
        if file_path is None:  # a file item is always added; a link matches only a link row
            row = c.execute("SELECT id, state FROM links WHERE url = ? AND state != ? AND file_path IS NULL "
                            "ORDER BY id LIMIT 1", (url, DONE)).fetchone()
            if row is not None:
                if not again:
                    return "needs you" if row[1] == FAILED else "already in the line"
                c.execute("UPDATE links SET again = 1 WHERE id = ?", (row[0],))
                if row[1] != FAILED:
                    return "already in the line"
                if topic:
                    c.execute("UPDATE links SET topic = ? WHERE id = ?", (topic, row[0]))
                self._requeue(c, [row[0]])
                return "added"
        c.execute("INSERT INTO links (url, topic, state, added_at, source, file_path, file_id, again) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (url, topic, WAITING, self._stamp(c), source, file_path, file_id, int(again)))
        return "added"

    def add_from_inbox(self, url: str, issue_id: int, repo: str, number: int, *, now: float | None = None) -> str:
        """A link shared from the phone: ``add``'s rules (source ``phone``, no topic) and the inbox receipt for GitHub's
        global issue ``issue_id``, in one transaction, so a stop in between neither loses the share nor records it twice.
        "added", "already in the line" or "needs you" (the share is recorded in each: the link is in the line); "received"
        when the receipt was already there, with nothing changed."""
        with self._write() as c:
            if c.execute("SELECT 1 FROM inbox_receipts WHERE id = ?", (issue_id,)).fetchone() is not None:
                return "received"
            result = self._add(c, url, "", "phone", None, None, False)
            c.execute("INSERT INTO inbox_receipts (id, repo, number, received_at) VALUES (?, ?, ?, ?)",
                      (issue_id, repo, number, time.time() if now is None else now))
            return result

    def has_receipt(self, issue_id: int) -> bool:
        return self._conn().execute("SELECT 1 FROM inbox_receipts WHERE id = ?", (issue_id,)).fetchone() is not None

    def data_version(self) -> int:
        """SQLite's ``data_version`` for this connection: it changes when another connection has committed since it was last
        read, and never for this connection's own commits, so a reader that keeps a copy of the rows knows when it is stale."""
        return self._conn().execute("PRAGMA data_version").fetchone()[0]

    def received_since(self, at: float) -> int:
        """How many phone shares were recorded at ``at`` or later (the heading's "from phone" count)."""
        return self._conn().execute("SELECT count(*) FROM inbox_receipts WHERE received_at >= ?", (at,)).fetchone()[0]

    def next(self, only: int | None = None) -> Item | None:
        if self._conn().execute("SELECT 1 FROM links WHERE state = ? LIMIT 1", (WAITING,)).fetchone() is None:
            return None  # the idle worker asks often; do not take the write lock for nothing
        with self._write() as c:
            if only is None:
                row = c.execute(f"SELECT {_COLUMNS} FROM links WHERE state = ? ORDER BY added_at, id LIMIT 1",
                                (WAITING,)).fetchone()
            else:
                row = c.execute(f"SELECT {_COLUMNS} FROM links WHERE state = ? AND id = ?", (WAITING, only)).fetchone()
            if row is None:
                return None
            item = replace(Item(*row), state=IN_PROGRESS, step="", attempts=row[8] + 1)
            c.execute("UPDATE links SET state = ?, step = '', attempts = ? WHERE id = ?",
                      (IN_PROGRESS, item.attempts, item.id))
            return item

    def set_step(self, id: int, step: str) -> None:
        with self._write() as c:
            c.execute("UPDATE links SET step = ? WHERE id = ?", (step, id))

    def set_info(self, id: int, title: str, platform: str) -> None:
        with self._write() as c:
            c.execute("UPDATE links SET title = ?, platform = ? WHERE id = ?", (title, platform, id))

    def done(self, id: int, filed: FiledNote | None = None) -> str | None:
        """The link is finished; the filed row goes in with it, in the same transaction. Returns the run folder the row records
        (None when it records none), read in that transaction, so the caller removes the folder of this very row."""
        with self._write() as c:
            row = c.execute("SELECT run_dir FROM links WHERE id = ?", (id,)).fetchone()
            c.execute("UPDATE links SET state = ? WHERE id = ?", (DONE, id))
            if filed is not None:
                c.execute("INSERT INTO filed (rel, title, platform, tags, filed_at, folder, filing_id, captions) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                          (filed.rel, filed.title, filed.platform, json.dumps(list(filed.tags)), filed.filed_at,
                           filed.folder, filed.filing_id, filed.captions))
            return row[0] if row else None

    def fail(self, id: int, step: str, message: str, failure: str = "", device: str = "") -> None:
        """The failure is stored with its kind and the device it ran on, in the same statement; each new one replaces them."""
        with self._write() as c:
            c.execute("UPDATE links SET state = ?, step = ?, message = ?, failure = ?, attempted_device = ? WHERE id = ?",
                      (FAILED, step, message, failure, device, id))

    def set_run_dir(self, id: int, path: str) -> None:
        with self._write() as c:
            c.execute("UPDATE links SET run_dir = ? WHERE id = ?", (path, id))

    def set_audio(self, id: int, path: str) -> None:
        with self._write() as c:
            c.execute("UPDATE links SET audio = ? WHERE id = ?", (path, id))

    def remove(self, id: int) -> Item | None:
        """Delete a waiting row and return it; None, with nothing changed, for any other state or id."""
        with self._write() as c:
            row = c.execute(f"SELECT {_COLUMNS} FROM links WHERE id = ? AND state = ?", (id, WAITING)).fetchone()
            if row is None:
                return None
            c.execute("DELETE FROM links WHERE id = ?", (id,))
            return Item(*row)

    def retry(self, id: int, again: bool = False) -> bool:
        """Put a failed row at the back of the line (``again`` marks it); False, with nothing changed, for any other
        state or id."""
        with self._write() as c:
            if c.execute("SELECT 1 FROM links WHERE id = ? AND state = ?", (id, FAILED)).fetchone() is None:
                return False
            if again:
                c.execute("UPDATE links SET again = 1 WHERE id = ?", (id,))
            self._requeue(c, [id])
            return True

    def put_back(self, id: int) -> bool:
        """The running link back in the line at its old place (``added_at`` is not touched, and it was the first
        waiting row when it was taken), step cleared, ``interrupted`` unchanged; False, with nothing changed, for
        any other state or id."""
        with self._write() as c:
            changed = c.execute("UPDATE links SET state = ?, step = '' WHERE id = ? AND state = ?",
                                (WAITING, id, IN_PROGRESS)).rowcount
            return changed == 1

    def clear(self, id: int) -> Item | None:
        """Delete a failed row, then its run folder; None, with nothing changed, for any other state or id."""
        with self._write() as c:
            row = c.execute(f"SELECT {_COLUMNS} FROM links WHERE id = ? AND state = ?", (id, FAILED)).fetchone()
            if row is None:
                return None
            c.execute("DELETE FROM links WHERE id = ?", (id,))
        item = Item(*row)
        remove_run(self._path.parent, item.run_dir)  # after the commit: a folder is never removed for a row that stayed
        return item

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
        for item in items:
            remove_run(self._path.parent, item.run_dir)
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

    def run_dirs_to_keep(self) -> set[Path]:
        """The run folders the sweep at start must leave alone, read in one statement (so one snapshot): those of every link
        waiting, in progress or failed (an interrupted link of any age included: it carries on or waits for the person), and
        of a done link whose filed row has no captions result yet (``captions`` NULL: the folder is still the only copy of
        what the result will be made from). A row with no recorded folder adds nothing."""
        rows = self._conn().execute(
            "SELECT run_dir, audio FROM links WHERE state IN (?, ?, ?) "
            "UNION SELECT links.run_dir, NULL FROM links JOIN filed ON filed.filing_id = links.id "
            "WHERE links.state = ? AND filed.captions IS NULL",
            (WAITING, IN_PROGRESS, FAILED, DONE)).fetchall()
        keep = {Path(run_dir) for run_dir, _ in rows if run_dir}
        # A link with a saved download or file copy but no recorded folder is run again from the audio's own folder (the
        # worker's fallback, ``audio.parent``), so that folder is the one in use.
        keep.update(Path(audio).parent for _, audio in rows if audio)
        return keep

    # -- the filed list and the meta values --------------------------------------

    def filed_today(self, now: float | None = None) -> list[FiledNote]:
        """The notes filed on the local calendar day of ``now`` (default: the present), newest first."""
        start, end = day_bounds(now)
        rows = self._conn().execute("SELECT rel, title, platform, tags, filed_at, folder, filing_id, captions FROM filed "
                                    "WHERE filed_at >= ? AND filed_at < ? ORDER BY filed_at DESC, rowid DESC",
                                    (start, end)).fetchall()
        return [FiledNote(rel, title, platform, tuple(json.loads(tags)), filed_at, folder, filing_id, captions)
                for rel, title, platform, tags, filed_at, folder, filing_id, captions in rows]

    def filed_since(self, at: float) -> int:
        return self._conn().execute("SELECT count(*) FROM filed WHERE filed_at >= ?", (at,)).fetchone()[0]

    def filed_rels(self, folder: str | None = None) -> set[str]:
        """The path of every note the app filed in this transcripts folder (``folder`` is its ``line.folder_key``; a row from
        before the folder was recorded counts as this one), whatever day it was filed. The hand-change scan knows a note the
        app filed by this, even after its outbox row is gone."""
        rows = self._conn().execute("SELECT rel FROM filed WHERE folder = ? OR folder IS NULL", (folder,)).fetchall()
        return {rel for (rel,) in rows}

    def filed_remove(self, rel: str, folder: str | None = None) -> list[FiledNote]:
        """Take the filed row of a note that was deleted off the board: the rows for ``rel`` filed in this transcripts folder
        (``folder`` is its ``line.folder_key``; a row from before the folder was recorded counts as this one). Rows for the
        same name in another folder stay. The rows that went, so a note brought back can have its row again (``filed_add``)."""
        where = "rel = ? AND (folder = ? OR folder IS NULL)"
        with self._write() as c:
            rows = c.execute("SELECT rel, title, platform, tags, filed_at, folder, filing_id, captions FROM filed "
                             f"WHERE {where} ORDER BY rowid", (rel, folder)).fetchall()
            c.execute(f"DELETE FROM filed WHERE {where}", (rel, folder))
        return [FiledNote(r, title, platform, tuple(json.loads(tags)), filed_at, fold, filing_id, captions)
                for r, title, platform, tags, filed_at, fold, filing_id, captions in rows]

    def filed_add(self, note: FiledNote) -> None:
        """Put a filed row back (a deleted note that was brought back), as it was: its own time, tags, folder and captions."""
        with self._write() as c:
            c.execute("INSERT INTO filed (rel, title, platform, tags, filed_at, folder, filing_id, captions) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                      (note.rel, note.title, note.platform, json.dumps(list(note.tags)), note.filed_at, note.folder,
                       note.filing_id, note.captions))

    def prune_filed(self, now: float | None = None) -> None:
        """Forget filed notes older than 30 days (the notes themselves are untouched)."""
        cutoff = (time.time() if now is None else now) - FILED_KEPT_SECONDS
        with self._write() as c:
            c.execute("DELETE FROM filed WHERE filed_at < ?", (cutoff,))

    def meta_get(self, key: str) -> str | None:
        row = self._conn().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else row[0]

    def meta_set(self, key: str, value: str) -> None:
        with self._write() as c:
            c.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                      "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))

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
        """Links left in progress by a stopped tool: back in the line once, then failed. Returns the start-up
        messages for the window: only a link given up on has one here; the one that starts again is said by the
        window, with its title (``tray.carrying_words``)."""
        gave_up = 0
        with self._write() as c:
            for id, interrupted in c.execute("SELECT id, interrupted FROM links WHERE state = ? ORDER BY id",
                                             (IN_PROGRESS,)).fetchall():
                if interrupted >= 1:
                    c.execute("UPDATE links SET state = ?, message = ?, failure = '', attempted_device = '' "
                              "WHERE id = ?", (FAILED, "stopped twice while working on it", id))
                    gave_up += 1
                else:
                    c.execute("UPDATE links SET state = ?, step = '', interrupted = interrupted + 1 WHERE id = ?",
                              (WAITING, id))
        messages = []
        if gave_up:
            messages.append(f"{gave_up} link(s) were stopped twice and are now under Needs you.")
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
            c.execute("UPDATE links SET state = ?, step = '', message = '', interrupted = 0, failure = '', "
                      "attempted_device = '', added_at = ? WHERE id = ?", (WAITING, self._stamp(c), id))


def open_line(path: Path, timeout: float = _TIMEOUT_SECONDS,
              folder: Path | None = None) -> tuple[LineStore, str | None]:
    """Open the stored line for a new start. A damaged file is moved aside (with its -wal and
    -shm files) and a new empty line is started; the message says so. Finished links from the
    last run are cleared, so ``Snapshot.done`` counts from this start. ``folder`` is the transcripts folder in force,
    for the upgrade of an older file (see ``LineStore``)."""
    path = Path(path)
    message = None
    try:
        store = LineStore(path, timeout, folder)
    except DamagedFile:
        aside = _move_aside(path)
        store = LineStore(path, timeout, folder)
        message = (f"The saved line could not be read, so it was moved to {aside.name} "
                   "and a new empty line was started.")
    store.remove_done()
    store.prune_filed()
    return store, message


DAMAGED_STAMP = "%Y%m%d-%H%M%S"
# The names ``_move_aside`` makes, whole (the uninstall deletes these by name and nothing that merely looks like them):
# ``line.db.damaged-<stamp>`` and its ``-wal`` and ``-shm``.
DAMAGED_NAME = re.compile(r"line\.db\.damaged-[0-9]{8}-[0-9]{6}(?:-wal|-shm)?", re.ASCII)


def _move_aside(path: Path) -> Path:
    """Rename line.db to line.db.damaged-<YYYYMMDD-HHMMSS>; -wal and -shm follow under the same name,
    so the old trio stays a database SQLite can still open. Nothing is overwritten."""
    aside = path.with_name(f"{path.name}.damaged-{datetime.now():{DAMAGED_STAMP}}")
    path.rename(aside)
    for suffix in ("-wal", "-shm"):
        side = Path(f"{path}{suffix}")
        if side.exists():
            side.rename(Path(f"{aside}{suffix}"))
    return aside
