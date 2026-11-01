"""The line protocol tests. The ``line`` fixture (tests/conftest.py) runs each one against
``MemoryLine`` and against ``LineStore``, so both keep the same rules."""

import threading


def test_memory_line_order_and_requeue(line):
    ln = line; ln.add("https://a", ""); ln.add("https://b", "")
    assert ln.add("https://a", "") == "already in the line"
    a = ln.next(); ln.fail(a.id, "download", "x"); assert ln.add("https://a", "") == "requeued"
    assert [ln.next().url, ln.next().url] == ["https://b", "https://a"]


def test_add_returns_added_first(line):
    assert line.add("https://a", "t") == "added"


def test_next_on_an_empty_line_is_none(line):
    assert line.next() is None


def test_next_marks_in_progress_and_counts_the_attempt(line):
    ln = line; ln.add("https://a", "python")
    item = ln.next()
    assert (item.state, item.attempts, item.topic) == ("in_progress", 1, "python")
    assert ln.snapshot().current.id == item.id and ln.snapshot().waiting == []


def test_a_link_in_progress_counts_as_already_in_the_line(line):
    ln = line; ln.add("https://a", ""); ln.next()
    assert ln.add("https://a", "") == "already in the line"


def test_done_counts_and_leaves_the_line(line):
    ln = line; ln.add("https://a", ""); item = ln.next(); ln.done(item.id)
    snap = ln.snapshot()
    assert (snap.done, snap.current, snap.waiting, snap.failed) == (1, None, [], [])
    assert ln.add("https://a", "") == "added"


def test_fail_records_step_and_message(line):
    ln = line; ln.add("https://a", ""); item = ln.next(); ln.fail(item.id, "download", "no sound")
    failed = ln.snapshot().failed
    assert [(f.state, f.step, f.message) for f in failed] == [("failed", "download", "no sound")]
    assert ln.snapshot().current is None


def test_set_step_run_dir_and_audio_show_in_the_snapshot(line):
    ln = line; ln.add("https://a", ""); item = ln.next()
    ln.set_step(item.id, "download"); ln.set_run_dir(item.id, "runs/1"); ln.set_audio(item.id, "runs/1/a.mp3")
    cur = ln.snapshot().current
    assert (cur.step, cur.run_dir, cur.audio) == ("download", "runs/1", "runs/1/a.mp3")


def test_requeue_keeps_audio_and_attempts_and_resets_interrupted(line):
    ln = line; ln.add("https://a", ""); item = ln.next()
    ln.set_audio(item.id, "a.mp3"); ln.fail(item.id, "transcribe", "x")
    assert ln.add("https://a", "") == "requeued"
    again = ln.next()
    assert (again.id, again.audio, again.attempts, again.interrupted) == (item.id, "a.mp3", 2, 0)
    assert again.message == ""


def test_retry_failed_requeues_all_and_counts(line):
    ln = line
    for u in ("https://a", "https://b", "https://c"):
        ln.add(u, "")
    for _ in range(2):
        item = ln.next(); ln.fail(item.id, "download", "x")
    assert ln.retry_failed() == 2 and ln.retry_failed() == 0
    assert [ln.next().url for _ in range(3)] == ["https://c", "https://a", "https://b"]


def test_clear_failed_returns_and_removes_them(line):
    ln = line; ln.add("https://a", ""); ln.add("https://b", "")
    item = ln.next(); ln.fail(item.id, "download", "x")
    cleared = ln.clear_failed()
    assert [c.url for c in cleared] == ["https://a"] and ln.snapshot().failed == []
    assert ln.clear_failed() == []
    assert ln.add("https://a", "") == "added"


def test_snapshot_is_not_changed_by_later_edits(line):
    ln = line; ln.add("https://a", ""); snap = ln.snapshot()
    ln.add("https://b", "")
    assert [i.url for i in snap.waiting] == ["https://a"]


def test_many_threads_adding_the_same_and_different_links(line):
    ln = line; results = []
    def work(n):
        for i in range(50):
            results.append(ln.add(f"https://x/{i}", ""))
    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert results.count("added") == 50 and results.count("already in the line") == 350
    assert len(ln.snapshot().waiting) == 50
