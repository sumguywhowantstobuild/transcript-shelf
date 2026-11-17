"""The line on disk. The protocol rules are in test_memory_line.py (run against both lines);
this file covers what only the stored line does: surviving restarts, a killed writer,
a damaged file, and waiting for another writer."""

import re
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from study_transcriber.linestore import LineStore, _move_aside, open_line

HELPER = Path(__file__).parent / "helpers" / "line_writer.py"


@pytest.fixture
def db(tmp_path):
    return tmp_path / "line.db"


def test_waiting_links_survive_reopen(db):
    first = LineStore(db)
    first.add("https://a", "python"); first.add("https://b", "")
    first.close()
    second = LineStore(db)
    assert [(i.url, i.topic) for i in second.snapshot().waiting] == [("https://a", "python"), ("https://b", "")]
    assert second.add("https://a", "") == "already in the line"
    second.close()


def test_in_progress_retried_once(db):
    first = LineStore(db)
    first.add("https://a", ""); item = first.next(); first.set_step(item.id, "download")
    first.close()

    second = LineStore(db)
    messages = second.recover()
    waiting = second.snapshot().waiting
    assert [(i.url, i.state, i.interrupted) for i in waiting] == [("https://a", "waiting", 1)]
    assert messages and all(isinstance(m, str) for m in messages)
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


@pytest.mark.parametrize("how", ["repaste", "retry_failed"])
def test_manual_retry_resets_interruptions(db, how):
    s = LineStore(db)
    s.add("https://a", ""); item = s.next(); s.set_audio(item.id, "a.mp3")
    s.close()

    s = LineStore(db); s.recover()  # interrupted once, back in the line
    item = s.next(); s.fail(item.id, "transcribe", "x")  # then failed normally
    failed = s.snapshot().failed[0]
    assert (failed.interrupted, failed.attempts) == (1, 2)
    if how == "repaste":
        assert s.add("https://a", "") == "requeued"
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
