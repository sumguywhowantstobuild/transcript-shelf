"""The line on disk. The protocol rules are in test_memory_line.py (run against both lines);
this file covers what only the stored line does: surviving restarts, a killed writer,
a damaged file, and waiting for another writer."""

import json
import re
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

from study_transcriber.line import FiledNote
from study_transcriber.linestore import LineStore, NewerFile, _move_aside, open_line

HELPER = Path(__file__).parent / "helpers" / "line_writer.py"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "line.db"


def test_data_version_changes_for_another_connections_commit_and_not_for_its_own(db):
    """The command keeps a copy of the waiting rows while it adds a list and drops it when this says someone else wrote."""
    mine, other = LineStore(db), LineStore(db)
    try:
        before = mine.data_version()
        mine.add("https://a", "")
        assert mine.data_version() == before  # its own commit
        other.add("https://b", "")
        after = mine.data_version()
        assert after != before and mine.data_version() == after  # another connection's commit, once
    finally:
        mine.close()
        other.close()


def test_waiting_links_survive_reopen(db):
    first = LineStore(db)
    first.add("https://a", "python"); first.add("https://b", "")
    first.close()
    second = LineStore(db)
    assert [(i.url, i.topic) for i in second.snapshot().waiting] == [("https://a", "python"), ("https://b", "")]
    assert second.add("https://a", "") == "already in the line"
    second.close()


def test_file_fields_and_again_survive_reopen(db):
    first = LineStore(db)
    first.add("", "t", source="file", file_path="C:/v/a b.mp4", file_id="file-0123456789ab")
    first.add("https://a", "", again=True)
    first.close()
    second = LineStore(db)
    file_item, link = second.snapshot().waiting
    assert (file_item.source, file_item.file_path, file_item.file_id, file_item.again) == (
        "file", "C:/v/a b.mp4", "file-0123456789ab", 0)
    assert (link.source, link.file_path, link.again) == ("paste", None, 1)
    second.close()


def test_in_progress_retried_once(db):
    first = LineStore(db)
    first.add("https://a", ""); item = first.next(); first.set_step(item.id, "download")
    first.close()

    second = LineStore(db)
    messages = second.recover()
    waiting = second.snapshot().waiting
    assert [(i.url, i.state, i.interrupted) for i in waiting] == [("https://a", "waiting", 1)]
    assert messages == []  # a restart is said by the window, with the link's title (Task 9); only a second stop here
    item = second.next(); second.set_step(item.id, "transcribe")  # in progress again, then the tool stops again
    second.close()

    third = LineStore(db)
    messages = third.recover()
    snap = third.snapshot()
    assert snap.waiting == [] and snap.current is None
    assert [(i.url, i.state, i.step, i.message) for i in snap.failed] == [
        ("https://a", "failed", "transcribe", "stopped twice while working on it")]
    assert messages
    third.close()


def test_recover_with_nothing_in_progress_says_nothing(db):
    store = LineStore(db)
    store.add("https://a", "")
    assert store.recover() == []
    assert [i.interrupted for i in store.snapshot().waiting] == [0]
    store.close()


@pytest.mark.parametrize("how", ["retry_one", "retry_failed"])
def test_manual_retry_resets_interruptions(db, how):
    s = LineStore(db)
    s.add("https://a", ""); item = s.next(); s.set_audio(item.id, "a.mp3")
    s.close()

    s = LineStore(db); s.recover()  # interrupted once, back in the line
    item = s.next(); s.fail(item.id, "transcribe", "x")  # then failed normally
    failed = s.snapshot().failed[0]
    assert (failed.interrupted, failed.attempts) == (1, 2)
    if how == "retry_one":
        assert s.add("https://a", "") == "needs you"  # pasting it again no longer puts it back
        assert s.retry(failed.id) is True
    else:
        assert s.retry_failed() == 1
    again = s.next()
    assert (again.interrupted, again.attempts, again.audio) == (0, 3, "a.mp3")
    s.close()

    s = LineStore(db); s.recover()  # interrupted again: waiting, not failed
    [waiting] = s.snapshot().waiting
    assert (waiting.state, waiting.interrupted, waiting.audio) == ("waiting", 1, "a.mp3")
    assert s.snapshot().failed == []
    s.close()


def test_interrupted_item_keeps_its_place_in_the_line(db):
    s = LineStore(db)
    s.add("https://a", ""); s.add("https://b", ""); s.next()
    s.close()
    s = LineStore(db); s.recover()
    assert [i.url for i in s.snapshot().waiting] == ["https://a", "https://b"]
    s.close()


def test_killed_writer_loses_no_confirmed_link(db):
    proc = subprocess.Popen([sys.executable, str(HELPER), str(db)], stdout=subprocess.PIPE, text=True)
    watchdog = threading.Timer(60, proc.kill)  # never hang the suite
    watchdog.start()
    try:
        confirmed = [proc.stdout.readline() for _ in range(50)]
        proc.kill()
        rest = proc.stdout.read()
        proc.wait()
    finally:
        watchdog.cancel()
    assert all(c.endswith("\n") for c in confirmed), "the writer stopped before 50 confirmations"
    if rest and not rest.endswith("\n"):
        rest = rest[: rest.rfind("\n") + 1]  # a line cut by the kill was never confirmed
    urls = [u.strip() for u in confirmed + rest.splitlines(True)]
    assert len(urls) >= 50

    store = LineStore(db)
    stored = {i.url for i in store.snapshot().waiting}
    store.close()
    assert set(urls) <= stored


def test_damaged_file_renamed_aside(db):
    garbage = b"this is not a database at all " * 200
    db.write_bytes(garbage)
    store, message = open_line(db)
    assert store.snapshot().waiting == [] and store.add("https://a", "") == "added"
    store.close()
    [aside] = [p for p in db.parent.iterdir() if p.name.startswith("line.db.damaged-")]
    assert re.fullmatch(r"line\.db\.damaged-\d{8}-\d{6}", aside.name)
    assert aside.name in message and aside.read_bytes() == garbage


def test_move_aside_takes_the_wal_and_shm_with_it(db):
    db.write_bytes(b"garbage")
    Path(f"{db}-wal").write_bytes(b"old journal")
    Path(f"{db}-shm").write_bytes(b"old index")
    aside = _move_aside(db)
    assert re.fullmatch(r"line\.db\.damaged-\d{8}-\d{6}", aside.name)
    assert aside.read_bytes() == b"garbage"
    assert Path(f"{aside}-wal").read_bytes() == b"old journal"
    assert Path(f"{aside}-shm").read_bytes() == b"old index"
    assert sorted(p.name for p in db.parent.iterdir()) == sorted([aside.name, f"{aside.name}-wal", f"{aside.name}-shm"])


def test_a_stale_journal_next_to_a_damaged_file_is_not_picked_up_by_the_new_store(db):
    db.write_bytes(b"garbage" * 500)
    Path(f"{db}-wal").write_bytes(b"old journal")
    Path(f"{db}-shm").write_bytes(b"old index")
    store, message = open_line(db)
    store.add("https://a", "")
    store.close()
    reopened = LineStore(db)
    assert [i.url for i in reopened.snapshot().waiting] == ["https://a"]
    reopened.close()
    for stale in (db.parent / f"{db.name}-wal", db.parent / f"{db.name}-shm"):
        assert not stale.exists() or stale.read_bytes() not in (b"old journal", b"old index")


def test_pages_overwritten_inside_a_valid_file_count_as_damage(db):
    store = LineStore(db)
    for i in range(200):
        store.add(f"https://x/{i}", "topic " * 10)
    store.close()
    data = bytearray(db.read_bytes())
    assert len(data) > 8192
    data[4096:] = b"\xa5" * (len(data) - 4096)
    db.write_bytes(bytes(data))
    store, message = open_line(db)
    assert message and store.snapshot().waiting == []
    store.close()
    assert len(list(db.parent.glob("line.db.damaged-*"))) == 1


def test_a_healthy_but_locked_file_is_never_renamed(db):
    store = LineStore(db)
    store.add("https://a", "")
    store.close()
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")  # another writer holds the file
    try:
        with pytest.raises(sqlite3.OperationalError):
            open_line(db, timeout=0.2)
    finally:
        other.execute("ROLLBACK"); other.close()
    assert list(db.parent.glob("line.db.damaged-*")) == []
    store, message = open_line(db)
    assert message is None and [i.url for i in store.snapshot().waiting] == ["https://a"]
    store.close()


def test_a_file_locked_while_opening_is_never_renamed(db):
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("PRAGMA journal_mode=WAL")
    other.execute("BEGIN IMMEDIATE")  # the file exists but has no table yet, so opening must write
    try:
        with pytest.raises(sqlite3.OperationalError):
            open_line(db, timeout=0.2)
    finally:
        other.execute("ROLLBACK"); other.close()
    assert list(db.parent.glob("line.db.damaged-*")) == []
    assert db.exists()


def test_a_healthy_file_opens_without_a_message(db):
    LineStore(db).close()
    store, message = open_line(db)
    assert message is None
    store.close()


def test_a_write_waits_for_another_writer_instead_of_failing(db):
    store = LineStore(db)
    other = sqlite3.connect(db, isolation_level=None, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    release = threading.Timer(0.3, lambda: other.execute("COMMIT"))
    release.start()
    assert store.add("https://a", "") == "added"
    release.join()
    other.close(); store.close()


def test_each_thread_gets_a_connection_with_the_agreed_settings(db):
    store = LineStore(db)
    seen = {}

    def look(name):
        conn = store._conn()
        seen[name] = (conn, conn.execute("PRAGMA journal_mode").fetchone()[0],
                      conn.execute("PRAGMA synchronous").fetchone()[0])

    look("main")
    t = threading.Thread(target=look, args=("worker",)); t.start(); t.join()
    assert seen["main"][0] is not seen["worker"][0]
    assert {v[1:] for v in seen.values()} == {("wal", 2)}  # WAL, synchronous FULL
    store.close()


def test_done_removed_after_run(db):
    store = LineStore(db)
    store.add("https://a", ""); store.add("https://b", "")
    store.done(store.next().id)
    assert store.snapshot().done == 1  # counted since this start
    store.close()

    store, message = open_line(db)  # the next start clears finished links
    snap = store.snapshot()
    assert snap.done == 0 and [i.url for i in snap.waiting] == ["https://b"]
    store.close()
    raw = sqlite3.connect(db)
    assert raw.execute("SELECT count(*) FROM links WHERE state = 'done'").fetchone()[0] == 0
    raw.close()


def test_clear_failed_returns_items_with_run_dirs(line):
    line.add("https://a", ""); item = line.next()
    line.set_run_dir(item.id, "runs/1"); line.fail(item.id, "transcribe", "x")
    [cleared] = line.clear_failed()
    assert (cleared.url, cleared.run_dir, cleared.state) == ("https://a", "runs/1", "failed")
    assert line.snapshot().failed == []


# -- the outbox: notes written and not yet committed ---------------------------------------------


def test_outbox_keeps_rows_in_the_order_they_were_added(db):
    store = LineStore(db)
    store.outbox_add("youtube/b.md", "hash-b"); store.outbox_add("tiktok/a.md", "hash-a")
    assert store.outbox_pending() == [("youtube/b.md", "hash-b"), ("tiktok/a.md", "hash-a")]
    store.close()


def test_outbox_remove_takes_one_row_and_ignores_an_unknown_one(db):
    store = LineStore(db)
    store.outbox_add("a.md", "1"); store.outbox_add("b.md", "2")
    store.outbox_remove("a.md"); store.outbox_remove("never-there.md")
    assert store.outbox_pending() == [("b.md", "2")]
    store.close()


def test_outbox_adding_a_name_again_keeps_one_row_with_the_new_hash(db):
    store = LineStore(db)
    store.outbox_add("a.md", "old"); store.outbox_add("a.md", "new")
    assert store.outbox_pending() == [("a.md", "new")]
    store.close()


def test_outbox_survives_a_restart_and_the_start_up_clean_up(db):
    store = LineStore(db)
    store.outbox_add("a.md", "1"); store.add("https://a", ""); store.done(store.next().id)
    store.close()
    again, _ = open_line(db)  # clears finished links, recovers nothing: the outbox is not the line
    assert again.outbox_pending() == [("a.md", "1")] and again.recover() == []
    again.close()


def test_outbox_is_shared_by_the_window_thread_and_the_worker_thread(db):
    store = LineStore(db)
    t = threading.Thread(target=store.outbox_add, args=("a.md", "1")); t.start(); t.join()
    assert store.outbox_pending() == [("a.md", "1")]
    store.close()


# -- Task 7: schema version 2, the filed table, the meta table ------------------------------------------

# The file as every Transcript Shelf before Task 7 made it (copied here: the tests must not follow the code under test).
V1_LINKS = """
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
V1_OUTBOX = "CREATE TABLE outbox (rel TEXT PRIMARY KEY, sha256 TEXT NOT NULL)"
V1_ROWS = [
    # url, topic, state, step, message, run_dir, audio, attempts, interrupted, added_at
    ("https://waiting", "python, n8n", "waiting", "", "", None, None, 0, 0, 1000),
    ("https://kept-audio", "", "waiting", "", "", "runs/2-x", "runs/2-x/a.mp3", 1, 1, 1001),
    ("https://running", "t", "in_progress", "transcribe", "", "runs/3-x", "runs/3-x/a.mp3", 1, 0, 1002),
    ("https://failed", "t", "failed", "download", "Could not download that link.", "runs/4-x", None, 2, 1, 1003),
    ("https://done", "", "done", "write", "", "runs/5-x", "runs/5-x/a.mp3", 1, 0, 1004),
]
LINK_COLUMNS = "id, url, topic, state, step, message, run_dir, audio, attempts, interrupted, added_at"


def make_v1(db: Path) -> list[tuple]:
    """A file at version 0 (``user_version`` never set), in WAL mode as the tool leaves it, with links and outbox
    rows. Returns the link rows as stored."""
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute("PRAGMA journal_mode=WAL")
    raw.execute(V1_LINKS); raw.execute(V1_OUTBOX)
    for row in V1_ROWS:
        raw.execute("INSERT INTO links (url, topic, state, step, message, run_dir, audio, attempts, interrupted, "
                    "added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
    raw.execute("INSERT INTO outbox VALUES ('youtube/a.md', 'hash-a'), ('tiktok/b.md', 'hash-b')")
    stored = raw.execute(f"SELECT {LINK_COLUMNS} FROM links ORDER BY id").fetchall()
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 0
    raw.close()
    assert len(stored) == len(V1_ROWS) == 5
    return stored


def raw_read(db: Path, sql: str) -> list[tuple]:
    raw = sqlite3.connect(db)
    try:
        return raw.execute(sql).fetchall()
    finally:
        raw.close()


def test_migration_from_v1_keeps_every_link_and_outbox_row(db):
    before = make_v1(db)
    store = LineStore(db)
    store.close()
    assert raw_read(db, "PRAGMA user_version") == [(5,)]
    assert raw_read(db, f"SELECT {LINK_COLUMNS} FROM links ORDER BY id") == before  # every old value, unchanged
    assert raw_read(db, "SELECT rel, sha256 FROM outbox ORDER BY rowid") == [
        ("youtube/a.md", "hash-a"), ("tiktok/b.md", "hash-b")]
    assert raw_read(db, "SELECT source, file_path, file_id, again, title, platform FROM links") == [
        ("paste", None, None, 0, "", "")] * 5
    assert raw_read(db, "SELECT failure, attempted_device FROM links") == [("", "")] * 5  # the version 3 columns, empty
    assert [row[1] for row in raw_read(db, "PRAGMA table_info(links)")][-8:] == [
        "source", "file_path", "file_id", "again", "title", "platform", "failure", "attempted_device"]
    assert raw_read(db, "SELECT count(*) FROM filed") == [(0,)]
    assert raw_read(db, "SELECT count(*) FROM meta") == [(0,)]
    assert raw_read(db, "SELECT count(*) FROM inbox_receipts") == [(0,)]
    columns = {row[1]: row for row in raw_read(db, "PRAGMA table_info(inbox_receipts)")}
    assert list(columns) == ["id", "repo", "number", "received_at"] and columns["id"][5] == 1  # the primary key


def test_a_migrated_file_works_as_the_line(db):
    make_v1(db)
    store = LineStore(db)
    assert store.recover() == []  # the running link runs again once; the window says so (Task 9), not recover
    assert [i.url for i in store.snapshot().waiting] == ["https://waiting", "https://kept-audio", "https://running"]
    [failed] = store.snapshot().failed
    assert (failed.url, failed.step, failed.message, failed.run_dir, failed.attempts, failed.interrupted) == (
        "https://failed", "download", "Could not download that link.", "runs/4-x", 2, 1)
    assert store.snapshot().done == 1 and store.outbox_pending() == [("youtube/a.md", "hash-a"),
                                                                     ("tiktok/b.md", "hash-b")]
    assert store.retry(failed.id) is True and store.add("https://new", "") == "added"
    store.close()


def test_migrating_again_changes_nothing(db):
    make_v1(db)
    LineStore(db).close()
    again = LineStore(db)
    again.add("https://added", "")
    again.close()
    assert raw_read(db, "PRAGMA user_version") == [(5,)]
    assert raw_read(db, "SELECT count(*) FROM links") == [(6,)]


def test_a_new_file_is_made_straight_at_the_current_version(db):
    LineStore(db).close()
    assert raw_read(db, "PRAGMA user_version") == [(5,)]
    names = {row[0] for row in raw_read(db, "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"links", "outbox", "inbox_receipts", "filed", "meta"} <= names
    columns = [row[1] for row in raw_read(db, "PRAGMA table_info(links)")]
    assert columns == ["id", "url", "topic", "state", "step", "message", "run_dir", "audio", "attempts",
                       "interrupted", "added_at", "source", "file_path", "file_id", "again", "title", "platform",
                       "failure", "attempted_device"]


def test_a_migration_that_fails_changes_nothing(db):
    before = make_v1(db)
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute("CREATE INDEX filed ON links (url)")  # the name a new table needs is taken, so that step fails
    raw.close()
    with pytest.raises(sqlite3.Error):
        LineStore(db)
    assert raw_read(db, "PRAGMA user_version") == [(0,)]
    assert raw_read(db, f"SELECT {LINK_COLUMNS} FROM links ORDER BY id") == before
    assert [row[1] for row in raw_read(db, "PRAGMA table_info(links)")] == [
        "id", "url", "topic", "state", "step", "message", "run_dir", "audio", "attempts", "interrupted", "added_at"]
    assert list(db.parent.glob("line.db.damaged-*")) == []


def test_newer_schema_refused(db):
    make_v1(db)
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute("PRAGMA user_version = 6")
    raw.close()
    before = db.read_bytes()
    with pytest.raises(NewerFile):
        LineStore(db)
    with pytest.raises(NewerFile):
        open_line(db)  # the start-up path does not treat it as damage either
    assert db.read_bytes() == before  # never written
    assert list(db.parent.glob("line.db.damaged-*")) == []  # never moved aside
    assert raw_read(db, "PRAGMA user_version") == [(6,)] and raw_read(db, "SELECT count(*) FROM links") == [(5,)]


def test_a_relative_line_path_is_created_reopened_and_still_refused_when_newer(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    first = LineStore(Path("line.db"))
    first.add("https://a", "")
    first.close()
    assert (tmp_path / "line.db").is_file()
    second = LineStore(Path("line.db"))  # the read-only probe needs an absolute path to make its address
    assert [i.url for i in second.snapshot().waiting] == ["https://a"]
    second.close()
    raw = sqlite3.connect(tmp_path / "line.db", isolation_level=None)
    raw.execute("PRAGMA user_version = 6")
    raw.close()
    with pytest.raises(NewerFile):
        LineStore(Path("line.db"))


def test_a_file_one_version_above_is_still_newer(db):
    LineStore(db).close()
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute("PRAGMA user_version = 6")
    raw.close()
    with pytest.raises(NewerFile):
        LineStore(db)


def sidecars(db: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in db.parent.iterdir()}


def test_a_newer_file_in_rollback_journal_mode_keeps_its_journal_mode(db):
    raw = sqlite3.connect(db, isolation_level=None)  # the default journal: not WAL
    raw.execute("CREATE TABLE links (id INTEGER PRIMARY KEY, url TEXT)")
    raw.execute("PRAGMA user_version = 6")
    raw.close()
    before = sidecars(db)
    assert raw_read(db, "PRAGMA journal_mode") == [("delete",)] and list(before) == ["line.db"]
    with pytest.raises(NewerFile):
        LineStore(db)
    with pytest.raises(NewerFile):
        open_line(db)
    assert sidecars(db) == before  # not switched to WAL: same bytes, and no -wal or -shm made
    assert raw_read(db, "PRAGMA journal_mode") == [("delete",)]


@pytest.mark.parametrize("keep_shm", [True, False])
def test_a_newer_file_whose_version_is_only_in_an_uncheckpointed_wal_is_refused_untouched(tmp_path, keep_shm):
    """The writer stopped without a checkpoint: the database file still says version 0 and the newer version is only
    in the -wal file. Copies of the three files taken while the writer is open stand for that state."""
    live = tmp_path / "live"
    live.mkdir()
    raw = sqlite3.connect(live / "line.db", isolation_level=None)
    raw.execute("PRAGMA journal_mode=WAL")
    raw.execute("PRAGMA wal_autocheckpoint=0")
    raw.execute("CREATE TABLE links (id INTEGER PRIMARY KEY, url TEXT)")
    raw.execute("PRAGMA user_version = 6")
    stopped = tmp_path / "stopped"
    stopped.mkdir()
    for suffix in ("", "-wal") + (("-shm",) if keep_shm else ()):
        (stopped / f"line.db{suffix}").write_bytes((live / f"line.db{suffix}").read_bytes())
    raw.close()
    db = stopped / "line.db"
    assert Path(f"{db}-wal").stat().st_size > 0  # the newer version really is only in the journal
    header = db.read_bytes()[60:64]
    assert header == bytes(4)  # the database file itself still says version 0
    before = {name: data for name, data in sidecars(db).items() if not name.endswith("-shm")}
    with pytest.raises(NewerFile):
        LineStore(db)
    with pytest.raises(NewerFile):
        open_line(db)
    after = sidecars(db)
    assert {name: data for name, data in after.items() if not name.endswith("-shm")} == before  # db and -wal as they were
    assert len(before) == 2 and list(db.parent.glob("line.db.damaged-*")) == []
    if keep_shm:
        assert "line.db-shm" in after  # the index is the reader's own scratch space; it may change but is not removed


def test_a_file_that_does_not_exist_yet_is_made_not_refused(db):
    assert not db.exists()
    LineStore(db).close()
    assert raw_read(db, "PRAGMA user_version") == [(5,)]


def test_recover_says_it_in_the_words_of_the_needs_you_list(db):
    first = LineStore(db)
    first.add("https://a", ""); first.next()
    first.close()
    second = LineStore(db)
    assert second.recover() == []  # the first stop is said by the window, with the link's title (Task 9)
    second.next()
    second.close()
    third = LineStore(db)
    assert third.recover() == ["1 link(s) were stopped twice and are now under Needs you."]
    third.close()


def note(rel="youtube/2026-11-19-a-talk-abc.md", filed_at=None, tags=("python",)):
    return FiledNote(rel, "A talk", "youtube", tuple(tags), time.time() if filed_at is None else filed_at)


def test_done_and_the_filed_row_are_one_transaction(db):
    store = LineStore(db)
    store.add("https://a", ""); item = store.next()
    with pytest.raises(TypeError):
        store.done(item.id, note(tags=(object(),)))  # the filed row cannot be stored (tags are a JSON list)
    assert store.snapshot().current.id == item.id and store.snapshot().done == 0  # the link did not leave
    assert store.filed_today() == []
    store.done(item.id, note())
    assert store.snapshot().done == 1 and len(store.filed_today()) == 1
    store.close()


def test_the_filed_row_keeps_its_values_with_the_tags_as_a_json_list(db):
    store = LineStore(db)
    store.add("https://a", ""); item = store.next()
    store.done(item.id, FiledNote("youtube/x.md", "Title with \"quotes\"", "youtube", ("python", "n8n"), 1234.5))
    store.close()
    assert raw_read(db, "SELECT rel, title, platform, tags, filed_at FROM filed") == [
        ("youtube/x.md", 'Title with "quotes"', "youtube", '["python", "n8n"]', 1234.5)]
    assert json.loads(raw_read(db, "SELECT tags FROM filed")[0][0]) == ["python", "n8n"]


def test_filed_today_kept_30_days(db):
    day = 86400
    store = LineStore(db)
    for name, age in (("old", 31 * day), ("edge", 29.9 * day), ("recent", 2 * day), ("now", 0)):
        store.add(f"https://{name}", ""); item = store.next()
        store.done(item.id, note(rel=f"youtube/{name}.md", filed_at=time.time() - age))
    store.close()
    assert raw_read(db, "SELECT count(*) FROM filed") == [(4,)]  # all four are there before the next start
    reopened, _ = open_line(db)
    assert sorted(r[0] for r in raw_read(db, "SELECT rel FROM filed")) == [
        "youtube/edge.md", "youtube/now.md", "youtube/recent.md"]
    assert [f.rel for f in reopened.filed_today()] == ["youtube/now.md"]
    reopened.close()


def test_filed_rows_and_meta_survive_a_restart_and_the_start_up_clean_up(db):
    store = LineStore(db)
    store.add("https://a", ""); store.done(store.next().id, note())
    store.meta_set("last_opened_at", "55")
    store.close()
    again, _ = open_line(db)  # clears finished links; the filed list and meta are not the line
    assert again.recover() == [] and len(again.filed_today()) == 1 and again.meta_get("last_opened_at") == "55"
    again.close()


def test_remove_clear_and_retry_are_shared_by_the_window_thread_and_the_worker_thread(db):
    store = LineStore(db)
    store.add("https://a", ""); store.add("https://b", "")
    a = store.next(); store.fail(a.id, "download", "x")
    results = []
    t = threading.Thread(target=lambda: results.append((store.retry(a.id), store.remove(a.id))))
    t.start(); t.join()
    [(retried, removed)] = results
    assert retried is True and (removed.id, removed.url, removed.state) == (a.id, "https://a", "waiting")
    assert [i.url for i in store.snapshot().waiting] == ["https://b"]
    store.close()


# -- Task 22, half 1: the filing folder on filed rows (schema version 3) --------------------------------------------

# The file as Transcript Shelf made it at version 2 (copied here: the test must not follow the code under test).
V2_SCHEMA = [
    """CREATE TABLE links (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, topic TEXT NOT NULL,
       state TEXT NOT NULL, step TEXT NOT NULL DEFAULT '', message TEXT NOT NULL DEFAULT '', run_dir TEXT, audio TEXT,
       attempts INTEGER NOT NULL DEFAULT 0, interrupted INTEGER NOT NULL DEFAULT 0, added_at INTEGER NOT NULL,
       source TEXT NOT NULL DEFAULT 'paste', file_path TEXT, file_id TEXT, again INTEGER NOT NULL DEFAULT 0,
       title TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT '')""",
    "CREATE TABLE outbox (rel TEXT PRIMARY KEY, sha256 TEXT NOT NULL)",
    """CREATE TABLE inbox_receipts (id INTEGER PRIMARY KEY, repo TEXT NOT NULL, number INTEGER NOT NULL,
       received_at INTEGER NOT NULL)""",
    "CREATE TABLE filed (rel TEXT NOT NULL, title TEXT NOT NULL, platform TEXT NOT NULL, tags TEXT NOT NULL, "
    "filed_at REAL NOT NULL)",
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
]
def make_v2(db: Path) -> list[tuple]:
    """A version 2 file with three filed rows (recent, so the start-up clean-up keeps them); returns them as stored."""
    now = time.time()
    rows = [("youtube/a.md", "A", "youtube", '["python"]', now - 30), ("tiktok/b.md", "B", "tiktok", "[]", now - 20),
            ("other/c.md", "C", "other", '["x", "y"]', now - 10)]
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute("PRAGMA journal_mode=WAL")
    for statement in V2_SCHEMA:
        raw.execute(statement)
    raw.executemany("INSERT INTO filed VALUES (?, ?, ?, ?, ?)", rows)
    raw.execute("INSERT INTO outbox VALUES ('youtube/a.md', 'hash-a')")
    raw.execute("INSERT INTO meta VALUES ('last_opened_at', '55')")
    raw.execute("PRAGMA user_version = 2")
    raw.close()
    return rows


def test_old_rows_stamped_with_current_folder(db, tmp_path):
    """Rows filed before the change are stamped once, with the transcripts folder in force at the upgrade, compared after
    links are resolved and the letter case is folded (so the same folder written another way is the same folder)."""
    import os

    from study_transcriber.line import folder_key

    folder = tmp_path / "Transcripts"
    folder.mkdir()
    before = make_v2(db)
    LineStore(db, folder=Path(str(folder).upper())).close()  # the same folder, written in other letter case
    stamped = raw_read(db, "SELECT rel, folder FROM filed ORDER BY rowid")
    expected = os.path.normcase(os.path.realpath(folder))
    assert stamped == [(row[0], expected) for row in before] and folder_key(folder) == expected
    assert raw_read(db, "PRAGMA user_version") == [(5,)]
    assert [row[1] for row in raw_read(db, "PRAGMA table_info(filed)")][5:] == ["folder", "filing_id", "captions"]
    # everything else came through the upgrade unchanged
    assert raw_read(db, "SELECT rel, title, platform, tags, filed_at FROM filed ORDER BY rowid") == before
    assert raw_read(db, "SELECT rel, sha256 FROM outbox") == [("youtube/a.md", "hash-a")]
    assert raw_read(db, "SELECT key, value FROM meta") == [("last_opened_at", "55")]


def test_the_stamp_is_made_once_and_never_again(db, tmp_path):
    first, second = tmp_path / "First", tmp_path / "Second"
    first.mkdir()
    second.mkdir()
    make_v2(db)
    store = LineStore(db, folder=first)
    store.add("https://a", "")
    store.done(store.next().id, FiledNote("youtube/new.md", "New", "youtube", (), time.time(), folder=None))
    store.close()
    LineStore(db, folder=second).close()  # a later start, with another folder: nothing is stamped again
    rows = dict(raw_read(db, "SELECT rel, folder FROM filed"))
    from study_transcriber.line import folder_key

    assert rows["youtube/a.md"] == rows["other/c.md"] == rows["tiktok/b.md"] == folder_key(first)
    assert rows["youtube/new.md"] is None  # a row filed after the upgrade says its own folder, or none, never a guess


def test_an_upgrade_with_no_known_folder_stamps_nothing_and_still_works(db):
    make_v2(db)
    store = LineStore(db)  # the settings could not be read at that start
    assert raw_read(db, "PRAGMA user_version") == [(5,)]
    assert {row[1] for row in raw_read(db, "SELECT rel, folder FROM filed")} == {None}
    assert {n.folder for n in store.filed_today()} <= {None}  # read back as "no folder", nothing raised
    store.close()


def test_open_line_passes_the_folder_to_the_upgrade(db, tmp_path):
    import os

    folder = tmp_path / "Notes"
    folder.mkdir()
    make_v2(db)
    store, message = open_line(db, folder=folder)
    store.close()
    assert message is None
    assert {row[1] for row in raw_read(db, "SELECT rel, folder FROM filed")} == {os.path.normcase(os.path.realpath(folder))}


def test_a_filed_row_keeps_the_folder_it_was_filed_in(db):
    store = LineStore(db)
    store.add("https://a", ""); item = store.next()
    store.done(item.id, FiledNote("youtube/x.md", "T", "youtube", ("a",), time.time(), folder="d:\\notes"))
    store.add("https://b", ""); item = store.next()
    store.done(item.id, FiledNote("youtube/y.md", "T", "youtube", (), time.time()))
    by_rel = {n.rel: n.folder for n in store.filed_today()}
    store.close()
    assert by_rel == {"youtube/x.md": "d:\\notes", "youtube/y.md": None}


def test_a_migration_with_a_folder_that_fails_changes_nothing(db, tmp_path):
    make_v2(db)
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute("CREATE TRIGGER stop_the_stamp BEFORE UPDATE ON filed BEGIN SELECT RAISE(ABORT, 'no'); END")
    raw.close()
    with pytest.raises(sqlite3.Error):
        LineStore(db, folder=tmp_path)
    assert raw_read(db, "PRAGMA user_version") == [(2,)]
    assert [row[1] for row in raw_read(db, "PRAGMA table_info(filed)")] == ["rel", "title", "platform", "tags", "filed_at"]


# ---- fix round (finding 14): the failed row's kind and device are stored with it, in the version 3 migration --------------

def test_the_failure_kind_and_device_survive_a_restart(db):
    first = LineStore(db)
    first.add("https://a", "")
    item = first.next()
    first.fail(item.id, "transcribe", "The speech engine could not be used on the graphics card.", "engine", "gpu")
    first.close()
    second = LineStore(db)
    [failed] = second.snapshot().failed
    assert (failed.failure, failed.attempted_device) == ("engine", "gpu")
    second.retry(failed.id)
    second.close()
    third = LineStore(db)  # and what a requeue cleared stays cleared
    [waiting] = third.snapshot().waiting
    assert (waiting.failure, waiting.attempted_device) == ("", "")
    assert raw_read(db, "SELECT failure, attempted_device FROM links") == [("", "")]
    third.close()


def test_a_link_given_up_on_after_two_stops_has_no_engine_failure_recorded(db):
    first = LineStore(db)
    first.add("https://a", "")
    item = first.next()
    first.fail(item.id, "transcribe", "x", "engine", "gpu")
    first.retry(item.id)
    first.next()  # in progress when the tool stops: once
    first.close()
    second = LineStore(db)
    second.recover()
    second.next()  # started again, and the tool stops again: twice
    second.close()
    final = LineStore(db)
    final.recover()
    [failed] = final.snapshot().failed
    assert failed.message == "stopped twice while working on it"
    assert (failed.failure, failed.attempted_device) == ("", "")
    final.close()


def test_a_version_2_file_gets_the_two_columns_in_the_same_migration_to_version_3(db):
    make_v2(db)
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute("INSERT INTO links (url, topic, state, step, message, added_at) VALUES "
                "('https://old', '', 'failed', 'transcribe', 'old words', 1)")
    raw.close()
    store = LineStore(db)
    assert raw_read(db, "PRAGMA user_version") == [(5,)]
    assert {"failure", "attempted_device"} <= {row[1] for row in raw_read(db, "PRAGMA table_info(links)")}
    [failed] = store.snapshot().failed
    assert (failed.url, failed.failure, failed.attempted_device) == ("https://old", "", "")
    store.fail(failed.id, "transcribe", "new words", "engine", "cpu")
    assert [(i.failure, i.attempted_device) for i in store.snapshot().failed] == [("engine", "cpu")]
    store.close()
    assert raw_read(db, "PRAGMA user_version") == [(5,)]  # version 2 goes to 3 and to 4 in the one migration


# ---- fix round 2: the version 3 file the build before the fix left (the folder column, no failure columns) ---------------

PREFIX_V3_SCHEMA = [
    """CREATE TABLE links (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, topic TEXT NOT NULL,
       state TEXT NOT NULL, step TEXT NOT NULL DEFAULT '', message TEXT NOT NULL DEFAULT '', run_dir TEXT, audio TEXT,
       attempts INTEGER NOT NULL DEFAULT 0, interrupted INTEGER NOT NULL DEFAULT 0, added_at INTEGER NOT NULL,
       source TEXT NOT NULL DEFAULT 'paste', file_path TEXT, file_id TEXT, again INTEGER NOT NULL DEFAULT 0,
       title TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT '')""",
    "CREATE TABLE outbox (rel TEXT PRIMARY KEY, sha256 TEXT NOT NULL)",
    """CREATE TABLE inbox_receipts (id INTEGER PRIMARY KEY, repo TEXT NOT NULL, number INTEGER NOT NULL,
       received_at INTEGER NOT NULL)""",
    "CREATE TABLE filed (rel TEXT NOT NULL, title TEXT NOT NULL, platform TEXT NOT NULL, tags TEXT NOT NULL, "
    "filed_at REAL NOT NULL, folder TEXT)",
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
]
PREFIX_V3_LINKS = (
    "id, url, topic, state, step, message, run_dir, audio, attempts, interrupted, added_at, source, file_path, file_id, "
    "again, title, platform")


def make_prefix_v3(db: Path) -> dict:
    """A populated version 3 file exactly as the build before the failure columns left it, in WAL mode: links in each state, outbox
    rows, filed rows with their folder stamps, a receipt and a meta value."""
    now = time.time()
    links = [
        (1, "https://waiting", "python", "waiting", "", "", None, None, 0, 0, 10, "paste", None, None, 0, "", ""),
        (2, "https://failed", "", "failed", "transcribe", "The speech engine could not be used on the graphics card.",
         "C:/runs/2", "C:/runs/2/a.mp3", 1, 0, 20, "paste", None, None, 0, "A talk", "youtube"),
        (3, "", "x", "waiting", "", "", None, None, 0, 1, 30, "file", "C:/v/a.mp4", "file-0123456789ab", 1, "a", "other"),
    ]
    filed = [("youtube/a.md", "A", "youtube", '["python"]', now - 30, "d:\\notes"),
             ("tiktok/b.md", "B", "tiktok", "[]", now - 20, "d:\\other"), ("other/c.md", "C", "other", "[]", now - 10, None)]
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute("PRAGMA journal_mode=WAL")
    for statement in PREFIX_V3_SCHEMA:
        raw.execute(statement)
    raw.executemany(f"INSERT INTO links ({PREFIX_V3_LINKS}) VALUES ({', '.join('?' * 17)})", links)
    raw.executemany("INSERT INTO filed VALUES (?, ?, ?, ?, ?, ?)", filed)
    raw.execute("INSERT INTO outbox VALUES ('youtube/a.md', 'hash-a')")
    raw.execute("INSERT INTO outbox VALUES ('tiktok/b.md', 'hash-b')")
    raw.execute("INSERT INTO inbox_receipts VALUES (77, 'o/i', 5, 1)")
    raw.execute("INSERT INTO meta VALUES ('last_opened_at', '55')")
    raw.execute("PRAGMA user_version = 3")
    raw.close()
    return {"links": links, "filed": filed}


def test_a_populated_version_3_file_from_the_build_before_the_fix_opens_and_keeps_everything(db, tmp_path):
    before = make_prefix_v3(db)
    assert "failure" not in {row[1] for row in raw_read(db, "PRAGMA table_info(links)")}  # the file as it was left
    store = LineStore(db, folder=tmp_path)
    store.close()
    assert raw_read(db, "PRAGMA user_version") == [(5,)]
    assert {"failure", "attempted_device"} <= {row[1] for row in raw_read(db, "PRAGMA table_info(links)")}
    assert raw_read(db, f"SELECT {PREFIX_V3_LINKS} FROM links ORDER BY id") == before["links"]  # every old value, unchanged
    assert raw_read(db, "SELECT failure, attempted_device FROM links ORDER BY id") == [("", "")] * 3
    assert raw_read(db, "SELECT rel, sha256 FROM outbox ORDER BY rowid") == [("youtube/a.md", "hash-a"), ("tiktok/b.md", "hash-b")]
    assert raw_read(db, "SELECT rel, title, platform, tags, filed_at, folder FROM filed ORDER BY rowid") == before["filed"]
    assert raw_read(db, "SELECT id, repo, number FROM inbox_receipts") == [(77, "o/i", 5)]
    assert raw_read(db, "SELECT key, value FROM meta") == [("last_opened_at", "55")]
    # nothing is stamped again: the filed row with no folder stays as it was (the folder stamp belongs to 2 to 3 only)
    assert raw_read(db, "SELECT folder FROM filed WHERE rel = 'other/c.md'") == [(None,)]


def test_the_board_reads_a_migrated_version_3_file_and_the_failure_record_works(db):
    make_prefix_v3(db)
    store = LineStore(db)
    snapshot = store.snapshot()  # the first thing the window does: it selects the new columns
    assert [i.url for i in snapshot.waiting] == ["https://waiting", ""] and [i.url for i in snapshot.failed] == ["https://failed"]
    assert (snapshot.failed[0].failure, snapshot.failed[0].attempted_device) == ("", "")
    assert [(n.rel, n.folder) for n in store.filed_today()][0][1] in ("d:\\notes", "d:\\other", None)
    assert store.outbox_pending() == [("youtube/a.md", "hash-a"), ("tiktok/b.md", "hash-b")]
    store.fail(2, "transcribe", "again", "engine", "gpu")
    assert [(i.failure, i.attempted_device) for i in store.snapshot().failed] == [("engine", "gpu")]
    store.close()
    again = LineStore(db)  # a second open finds nothing to do
    assert [(i.failure, i.attempted_device) for i in again.snapshot().failed] == [("engine", "gpu")]
    again.close()


def test_the_open_line_start_path_migrates_a_version_3_file_too(db, tmp_path):
    make_prefix_v3(db)
    store, message = open_line(db, folder=tmp_path)
    assert message is None and [i.url for i in store.snapshot().failed] == ["https://failed"]
    store.close()


def test_a_version_3_to_4_step_that_fails_changes_nothing(db, monkeypatch):
    from study_transcriber import linestore

    make_prefix_v3(db)
    monkeypatch.setattr(linestore, "_V4_LINK_COLUMNS", (("failure", "TEXT NOT NULL DEFAULT ''"), ("attempted_device", "NOT A TYPE ((")))
    with pytest.raises(sqlite3.Error):
        LineStore(db)
    assert raw_read(db, "PRAGMA user_version") == [(3,)]
    assert "failure" not in {row[1] for row in raw_read(db, "PRAGMA table_info(links)")}  # the first column was rolled back


def test_a_migration_that_fails_does_not_leave_the_new_columns_behind(db, tmp_path):
    make_v2(db)
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute("CREATE TRIGGER stop_the_stamp BEFORE UPDATE ON filed BEGIN SELECT RAISE(ABORT, 'no'); END")
    raw.close()
    with pytest.raises(sqlite3.Error):
        LineStore(db, folder=tmp_path)
    assert "failure" not in {row[1] for row in raw_read(db, "PRAGMA table_info(links)")}


# ---- the phone inbox's receipts (Task 14) ----------------------------------------------------------------------------------

def test_add_from_inbox_adds_a_phone_link_and_one_receipt(db):
    store = LineStore(db)
    assert store.add_from_inbox("https://a.invalid/1", 901, "o/i", 3, now=1000.0) == "added"
    [item] = store.snapshot().waiting
    assert (item.url, item.topic, item.source) == ("https://a.invalid/1", "", "phone")
    assert raw_read(db, "SELECT id, repo, number, received_at FROM inbox_receipts") == [(901, "o/i", 3, 1000.0)]
    assert store.has_receipt(901) and not store.has_receipt(902)
    store.close()


def test_add_from_inbox_a_receipt_is_kept_once(db):
    store = LineStore(db)
    store.add_from_inbox("https://a.invalid/1", 901, "o/i", 3)
    assert store.add_from_inbox("https://b.invalid/2", 901, "o/other", 9) == "received"  # the same global id, whatever the repo
    assert [i.url for i in store.snapshot().waiting] == ["https://a.invalid/1"]
    assert raw_read(db, "SELECT count(*) FROM inbox_receipts") == [(1,)]
    store.close()


def test_add_from_inbox_follows_add_rules_and_still_records_the_receipt(db):
    store = LineStore(db)
    store.add("https://a.invalid/1", "")
    assert store.add_from_inbox("https://a.invalid/1", 901, "o/i", 1) == "already in the line"
    item = store.next()
    store.fail(item.id, "download", "no")
    assert store.add_from_inbox("https://a.invalid/1", 902, "o/i", 2) == "needs you"
    assert len(store.snapshot().failed) == 1 and store.snapshot().waiting == []
    assert {row[0] for row in raw_read(db, "SELECT id FROM inbox_receipts")} == {901, 902}
    store.close()


def test_add_from_inbox_adds_a_link_that_was_filed_again(db):
    store = LineStore(db)
    store.add_from_inbox("https://a.invalid/1", 901, "o/i", 1)
    store.done(store.next().id)
    store.remove_done()
    assert store.add_from_inbox("https://a.invalid/1", 902, "o/i", 2) == "added"  # a new share of a link filed before
    assert [i.url for i in store.snapshot().waiting] == ["https://a.invalid/1"]
    store.close()


@pytest.mark.parametrize("table, what", [("inbox_receipts", "the receipt"), ("links", "the link")])
def test_add_from_inbox_is_one_transaction(db, table, what):
    """If the receipt cannot be written the link is not added, and if the link cannot be added no receipt is kept."""
    store = LineStore(db)
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute(f"CREATE TRIGGER stop BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT, 'no'); END")
    raw.close()
    with pytest.raises(sqlite3.Error):
        store.add_from_inbox("https://a.invalid/1", 901, "o/i", 1)
    assert raw_read(db, "SELECT count(*) FROM links") == [(0,)], what
    assert raw_read(db, "SELECT count(*) FROM inbox_receipts") == [(0,)], what
    assert not store.has_receipt(901)
    store.close()


def test_receipts_survive_a_restart_and_the_start_up_clean_up(db):
    store = LineStore(db)
    store.add_from_inbox("https://a.invalid/1", 901, "o/i", 1)
    store.done(store.next().id)
    store.close()
    again, _ = open_line(db)  # clears the finished links; the receipts stay
    assert again.has_receipt(901)
    assert again.snapshot().done == 0 and again.snapshot().waiting == []
    again.recover()
    assert again.has_receipt(901)
    again.close()


def test_received_since_counts_the_receipts_from_that_time_on(db):
    store = LineStore(db)
    assert store.received_since(0.0) == 0
    store.add_from_inbox("https://a.invalid/1", 901, "o/i", 1, now=100.0)
    store.add_from_inbox("https://a.invalid/1", 902, "o/i", 2, now=200.0)  # a repeat of a link still counts as a share
    store.add_from_inbox("https://b.invalid/2", 903, "o/i", 3, now=300.0)
    assert store.received_since(0.0) == 3
    assert store.received_since(200.0) == 2  # at the start itself, included
    assert store.received_since(200.5) == 1
    assert store.received_since(301.0) == 0
    store.close()


def test_receipts_use_the_clock_when_no_time_is_given(db):
    store = LineStore(db)
    before = time.time()
    store.add_from_inbox("https://a.invalid/1", 901, "o/i", 1)
    assert store.received_since(before - 1) == 1 and store.received_since(time.time() + 60) == 0
    store.close()


def test_has_receipt_and_received_since_are_read_from_another_thread(db):
    store = LineStore(db)
    store.add_from_inbox("https://a.invalid/1", 901, "o/i", 1)
    seen = []
    thread = threading.Thread(target=lambda: seen.append((store.has_receipt(901), store.received_since(0.0))))
    thread.start()
    thread.join(10)
    assert seen == [(True, 1)]
    store.close()


# ---- Task 24, half 2: the filing id and the captions result on filed rows (schema version 5) --------------------------------

# The file as Transcript Shelf made it at version 4 (copied here: the test must not follow the code under test).
V4_SCHEMA = [
    """CREATE TABLE links (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, topic TEXT NOT NULL,
       state TEXT NOT NULL, step TEXT NOT NULL DEFAULT '', message TEXT NOT NULL DEFAULT '', run_dir TEXT, audio TEXT,
       attempts INTEGER NOT NULL DEFAULT 0, interrupted INTEGER NOT NULL DEFAULT 0, added_at INTEGER NOT NULL,
       source TEXT NOT NULL DEFAULT 'paste', file_path TEXT, file_id TEXT, again INTEGER NOT NULL DEFAULT 0,
       title TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT '', failure TEXT NOT NULL DEFAULT '',
       attempted_device TEXT NOT NULL DEFAULT '')""",
    "CREATE TABLE outbox (rel TEXT PRIMARY KEY, sha256 TEXT NOT NULL)",
    """CREATE TABLE inbox_receipts (id INTEGER PRIMARY KEY, repo TEXT NOT NULL, number INTEGER NOT NULL,
       received_at INTEGER NOT NULL)""",
    "CREATE TABLE filed (rel TEXT NOT NULL, title TEXT NOT NULL, platform TEXT NOT NULL, tags TEXT NOT NULL, "
    "filed_at REAL NOT NULL, folder TEXT)",
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
]


V4_NOON = datetime(2026, 11, 20, 12, 0, 0).timestamp()  # local noon on a fixed day: the rows and the query share it


def make_v4(db: Path) -> list[tuple]:
    """A populated version 4 file in WAL mode: two filed rows on one calendar day (``V4_NOON``, a fixed local noon, so the test
    does not depend on the time of day it runs at), a waiting link, an outbox row, a receipt and a meta value. Returns the filed
    rows as stored."""
    filed = [("youtube/a.md", "A", "youtube", '["python"]', V4_NOON - 30, "d:\\notes"),
             ("tiktok/b.md", "B", "tiktok", "[]", V4_NOON - 20, None)]
    raw = sqlite3.connect(db, isolation_level=None)
    raw.execute("PRAGMA journal_mode=WAL")
    for statement in V4_SCHEMA:
        raw.execute(statement)
    raw.executemany("INSERT INTO filed VALUES (?, ?, ?, ?, ?, ?)", filed)
    raw.execute("INSERT INTO links (url, topic, state, added_at) VALUES ('https://waiting', '', 'waiting', 1)")
    raw.execute("INSERT INTO outbox VALUES ('youtube/a.md', 'hash-a')")
    raw.execute("INSERT INTO inbox_receipts VALUES (77, 'o/i', 5, 1)")
    raw.execute("INSERT INTO meta VALUES ('last_opened_at', '55')")
    raw.execute("PRAGMA user_version = 4")
    raw.close()
    return filed


def test_the_schema_version_is_5():
    from study_transcriber import linestore

    assert linestore.SCHEMA_VERSION == 5


def test_a_new_file_has_the_two_filed_columns_and_no_default(db):
    LineStore(db).close()
    columns = {row[1]: row for row in raw_read(db, "PRAGMA table_info(filed)")}
    assert list(columns) == ["rel", "title", "platform", "tags", "filed_at", "folder", "filing_id", "captions"]
    assert columns["filing_id"][2] == "INTEGER" and columns["captions"][2] == "TEXT"
    assert columns["filing_id"][3] == 0 and columns["captions"][3] == 0  # nullable
    assert columns["filing_id"][4] is None and columns["captions"][4] is None  # no default: an older row reads None


def test_a_version_4_file_migrates_in_one_transaction_and_older_rows_read_none(db, tmp_path):
    before = make_v4(db)
    store = LineStore(db, folder=tmp_path)
    assert raw_read(db, "PRAGMA user_version") == [(5,)]
    assert [row[1] for row in raw_read(db, "PRAGMA table_info(filed)")] == [
        "rel", "title", "platform", "tags", "filed_at", "folder", "filing_id", "captions"]
    assert raw_read(db, "SELECT rel, title, platform, tags, filed_at, folder FROM filed ORDER BY rowid") == before
    assert raw_read(db, "SELECT filing_id, captions FROM filed") == [(None, None)] * 2
    assert [(n.rel, n.filing_id, n.captions) for n in store.filed_today(V4_NOON)] == [
        ("tiktok/b.md", None, None), ("youtube/a.md", None, None)]  # the window reads them: older rows say None, nothing raised
    assert raw_read(db, "SELECT rel, sha256 FROM outbox") == [("youtube/a.md", "hash-a")]
    assert raw_read(db, "SELECT id, repo, number FROM inbox_receipts") == [(77, "o/i", 5)]
    assert raw_read(db, "SELECT key, value FROM meta") == [("last_opened_at", "55")]
    assert [i.url for i in store.snapshot().waiting] == ["https://waiting"]
    assert raw_read(db, "SELECT folder FROM filed WHERE rel = 'tiktok/b.md'") == [(None,)]  # no folder is stamped again
    store.close()


def test_migrating_a_version_4_file_again_changes_nothing(db):
    make_v4(db)
    LineStore(db).close()
    again = LineStore(db)
    again.close()
    assert raw_read(db, "PRAGMA user_version") == [(5,)]
    assert [row[1] for row in raw_read(db, "PRAGMA table_info(filed)")].count("captions") == 1
    assert raw_read(db, "SELECT count(*) FROM filed") == [(2,)]


def test_a_version_4_step_that_fails_changes_nothing(db, monkeypatch):
    from study_transcriber import linestore

    make_v4(db)
    monkeypatch.setattr(linestore, "_NEW_FILED_COLUMNS", (("folder", "TEXT"), ("filing_id", "INTEGER"),
                                                          ("captions", "NOT A TYPE ((")))
    with pytest.raises(sqlite3.Error):
        LineStore(db)
    assert raw_read(db, "PRAGMA user_version") == [(4,)]
    assert [row[1] for row in raw_read(db, "PRAGMA table_info(filed)")] == [
        "rel", "title", "platform", "tags", "filed_at", "folder"]  # the first column was rolled back with the rest


def test_a_filed_row_keeps_its_filing_id_and_captions_result(db):
    store = LineStore(db)
    for url, captions in (("https://a", "kept"), ("https://b", "failed"), ("https://c", "none")):
        store.add(url, "")
        item = store.next()
        store.done(item.id, FiledNote(f"youtube/{item.id}.md", "T", "youtube", (), time.time(), None, item.id, captions))
    store.add("https://d", "")
    item = store.next()
    store.done(item.id, FiledNote("youtube/d.md", "T", "youtube", (), time.time()))  # the defaults: not recorded
    by_rel = {n.rel: (n.filing_id, n.captions) for n in store.filed_today()}
    store.close()
    assert by_rel == {"youtube/1.md": (1, "kept"), "youtube/2.md": (2, "failed"), "youtube/3.md": (3, "none"),
                      "youtube/d.md": (None, None)}
    assert raw_read(db, "SELECT filing_id, captions FROM filed ORDER BY rowid") == [
        (1, "kept"), (2, "failed"), (3, "none"), (None, None)]


def test_the_filed_note_defaults_and_order_are_the_frozen_ones():
    note = FiledNote("youtube/x.md", "T", "youtube", (), 1.0)
    assert (note.filing_id, note.captions) == (None, None)
    assert list(FiledNote.__dataclass_fields__)[-3:] == ["folder", "filing_id", "captions"]  # two fields at the end


def test_a_new_row_survives_a_restart_with_its_columns(db):
    store = LineStore(db)
    store.add("https://a", "")
    item = store.next()
    store.done(item.id, FiledNote("youtube/x.md", "T", "youtube", ("a",), time.time(), "d:\\n", item.id, "kept"))
    store.close()
    reopened, _ = open_line(db)  # the start-up clean-up clears finished links and keeps the filed rows
    [note] = reopened.filed_today()
    reopened.close()
    assert (note.rel, note.filing_id, note.captions, note.folder) == ("youtube/x.md", 1, "kept", "d:\\n")
