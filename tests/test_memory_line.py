"""The line protocol tests. The ``line`` fixture (tests/conftest.py) runs each one against
``MemoryLine`` and against ``LineStore``, so both keep the same rules."""

import threading
import time
from datetime import datetime, timedelta

import pytest

from study_transcriber.line import FiledNote, Item, MemoryLine
from study_transcriber.linestore import LineStore


@pytest.fixture(params=["memory", "store"])
def homed(request, tmp_path):
    """A line whose working folder is ``tmp_path/home`` (``runs`` inside it), and that folder."""
    home = tmp_path / "home"
    (home / "runs").mkdir(parents=True)
    if request.param == "memory":
        yield MemoryLine(home), home
        return
    store = LineStore(home / "line.db")
    yield store, home
    store.close()


def run_folder(home, name):
    folder = home / "runs" / name
    folder.mkdir()
    (folder / "audio.mp3").write_bytes(b"sound")
    return folder


def note(rel="youtube/2026-11-19-a-talk-abc.md", filed_at=None, title="A talk", tags=("python",)):
    return FiledNote(rel, title, "youtube", tuple(tags), time.time() if filed_at is None else filed_at)


def failed_item(ln, url, step="download", message="x"):
    ln.add(url, "")
    item = ln.next()
    ln.fail(item.id, step, message)
    return item


def test_memory_line_order_and_requeue(line):
    ln = line; ln.add("https://a", ""); ln.add("https://b", "")
    assert ln.add("https://a", "") == "already in the line"
    a = ln.next(); ln.fail(a.id, "download", "x"); assert ln.add("https://a", "") == "needs you"
    assert ln.retry(a.id) is True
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


def test_next_only_takes_the_named_waiting_row_and_leaves_the_others(line):
    """The command's ``run`` files the links it was given and nothing else that waits in the line (Task 17)."""
    ln = line; ln.add("https://a", ""); ln.add("https://b", ""); ln.add("https://c", "")
    waiting = ln.snapshot().waiting
    taken = ln.next(only=waiting[1].id)
    assert (taken.url, taken.state, taken.attempts) == ("https://b", "in_progress", 1)
    assert [i.url for i in ln.snapshot().waiting] == ["https://a", "https://c"]  # the others kept their places
    assert ln.next(only=waiting[1].id) is None  # it is no longer waiting
    assert ln.next(only=987654) is None  # no such row
    assert ln.next().url == "https://a"  # and the plain call still takes the first


def test_next_only_refuses_a_row_that_is_not_waiting(line):
    ln = line; ln.add("https://a", "")
    first = ln.next()
    ln.fail(first.id, "download", "x")
    assert ln.next(only=first.id) is None and ln.snapshot().failed[0].id == first.id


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
    assert ln.retry(item.id) is True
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


# -- Task 7: the lists and their buttons -----------------------------------------------------------------


def test_item_takes_the_old_ten_values_and_defaults_the_new_ones():
    item = Item(1, "https://a", "t", "waiting", "", "", None, None, 0, 0)
    assert (item.source, item.file_path, item.file_id, item.again, item.title, item.platform) == (
        "paste", None, None, 0, "", "")


def test_new_rows_carry_the_defaults(line):
    line.add("https://a", "t")
    [item] = line.snapshot().waiting
    assert (item.source, item.file_path, item.file_id, item.again, item.title, item.platform) == (
        "paste", None, None, 0, "", "")


def test_already_under_needs_you_reply(line):
    failed_item(line, "https://a")
    assert line.add("https://a", "other topic") == "needs you"
    snap = line.snapshot()
    assert snap.waiting == [] and [f.url for f in snap.failed] == ["https://a"]  # not put back, not added twice
    assert line.add("https://b", "") == "added"


def test_add_still_says_already_in_the_line_for_waiting_and_running(line):
    line.add("https://a", ""); line.add("https://b", ""); line.next()
    assert line.add("https://a", "") == "already in the line"
    assert line.add("https://b", "") == "already in the line"


def test_remove_waiting_only(line):
    failed = failed_item(line, "https://d")
    line.add("https://a", "python"); line.add("https://b", ""); line.add("https://c", "")
    running = line.next()
    [b, c] = line.snapshot().waiting
    removed = line.remove(b.id)
    assert (removed.id, removed.url, removed.topic, removed.state) == (b.id, "https://b", "", "waiting")
    assert [i.url for i in line.snapshot().waiting] == ["https://c"]
    assert line.add("https://b", "") == "added"  # the link is free to be pasted again
    before = line.snapshot()
    for id in (running.id, failed.id, 99999, b.id + 1000):  # running, failed, unknown
        assert line.remove(id) is None
    after = line.snapshot()
    assert (after.current, after.failed, [i.id for i in after.waiting]) == (
        before.current, before.failed, [i.id for i in before.waiting])
    assert line.remove(removed.id) is None and c.id in [i.id for i in line.snapshot().waiting]


def test_removing_a_finished_row_changes_nothing(line):
    line.add("https://a", ""); item = line.next(); line.done(item.id)
    assert line.remove(item.id) is None and line.snapshot().done == 1


def test_numbers_follow_run_order_after_removal(line):
    for name in "abcde":
        line.add(f"https://{name}", "")
    ids = {i.url[-1]: i.id for i in line.snapshot().waiting}
    line.remove(ids["b"]); line.remove(ids["d"])
    assert [i.url[-1] for i in line.snapshot().waiting] == ["a", "c", "e"]
    first = line.next(); line.fail(first.id, "download", "x")
    assert line.retry(first.id) is True  # a retried link goes to the back
    assert [i.url[-1] for i in line.snapshot().waiting] == ["c", "e", "a"]


def test_retry_one_requeues_and_reuses_audio(line):
    line.add("https://a", "python"); item = line.next()
    line.set_run_dir(item.id, "runs/1"); line.set_audio(item.id, "runs/1/a.mp3")
    line.fail(item.id, "transcribe", "x")
    assert line.retry(item.id) is True
    [again] = line.snapshot().waiting
    assert (again.id, again.state, again.step, again.message, again.audio, again.run_dir, again.attempts,
            again.interrupted) == (item.id, "waiting", "", "", "runs/1/a.mp3", "runs/1", 1, 0)
    assert line.snapshot().failed == []
    assert line.next().attempts == 2


def test_retry_takes_a_failed_row_only(line):
    line.add("https://a", ""); line.add("https://b", "")
    done = line.next(); line.done(done.id)
    [waiting] = line.snapshot().waiting
    assert [line.retry(i) for i in (waiting.id, done.id, 99999)] == [False, False, False]
    assert [i.id for i in line.snapshot().waiting] == [waiting.id]


def test_retry_of_a_running_row_changes_nothing(line):
    line.add("https://a", ""); running = line.next()
    assert line.retry(running.id) is False and line.snapshot().current.id == running.id


def test_clear_one_removes_its_run_folder_only(homed):
    line, home = homed
    mine, other = run_folder(home, "1-a"), run_folder(home, "2-b")
    first = failed_item(line, "https://a"); second = failed_item(line, "https://b")
    line.set_run_dir(first.id, str(mine)); line.set_run_dir(second.id, str(other))
    cleared = line.clear(first.id)
    assert (cleared.id, cleared.url, cleared.state, cleared.run_dir) == (first.id, "https://a", "failed", str(mine))
    assert not mine.exists() and other.is_dir() and (other / "audio.mp3").is_file()
    assert [f.id for f in line.snapshot().failed] == [second.id]
    assert line.add("https://a", "") == "added"  # pasting it again brings it back


def test_clear_never_removes_a_folder_outside_runs(homed):
    line, home = homed
    elsewhere = home / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("keep")
    item = failed_item(line, "https://a")
    line.set_run_dir(item.id, str(elsewhere))
    assert line.clear(item.id).id == item.id  # the row goes
    assert (elsewhere / "keep.txt").read_text() == "keep"  # the folder is not ours to remove


def test_clear_takes_a_failed_row_only(homed):
    line, home = homed
    line.add("https://a", ""); line.add("https://b", "")
    running = line.next()
    folder = run_folder(home, "1-a")
    line.set_run_dir(running.id, str(folder))
    [waiting] = line.snapshot().waiting
    assert [line.clear(i) for i in (running.id, waiting.id, 99999)] == [None, None, None]
    assert folder.is_dir() and line.snapshot().current.id == running.id


def test_a_line_with_no_home_clears_without_removing_anything(tmp_path):
    folder = tmp_path / "runs" / "1-a"
    folder.mkdir(parents=True)
    ln = MemoryLine()
    item = failed_item(ln, "https://a")
    ln.set_run_dir(item.id, str(folder))
    assert ln.clear(item.id).id == item.id and folder.is_dir()


def test_retry_all_and_clear_all(homed):
    line, home = homed
    folders = [run_folder(home, f"{n}-x") for n in (1, 2, 3)]
    items = [failed_item(line, f"https://{n}") for n in "abc"]
    for item, folder in zip(items, folders):
        line.set_run_dir(item.id, str(folder))
    assert line.retry_failed() == 3 and line.retry_failed() == 0
    assert [i.url for i in line.snapshot().waiting] == ["https://a", "https://b", "https://c"]
    assert all(f.is_dir() for f in folders)  # retrying keeps every run folder

    for _ in range(3):
        line.fail(line.next().id, "check", "x")
    cleared = line.clear_failed()
    assert [c.url for c in cleared] == ["https://a", "https://b", "https://c"]
    assert not any(f.exists() for f in folders)
    assert line.snapshot().failed == [] and line.clear_failed() == []


def test_all_rows_reachable_with_200_waiting(line):
    for n in range(200):
        line.add(f"https://x/{n}", "")
    waiting = line.snapshot().waiting
    assert [i.url for i in waiting] == [f"https://x/{n}" for n in range(200)]
    line.remove(waiting[0].id); line.remove(waiting[199].id)
    assert [i.url for i in line.snapshot().waiting] == [f"https://x/{n}" for n in range(1, 199)]


def test_set_info_shows_on_the_row_wherever_it_goes(line):
    line.add("https://a", ""); item = line.next()
    assert (item.title, item.platform) == ("", "")
    line.set_info(item.id, "A talk", "youtube")
    assert (line.snapshot().current.title, line.snapshot().current.platform) == ("A talk", "youtube")
    line.fail(item.id, "transcribe", "x")
    [failed] = line.snapshot().failed
    assert (failed.title, failed.platform) == ("A talk", "youtube")
    line.retry(item.id)
    [waiting] = line.snapshot().waiting
    assert (waiting.title, waiting.platform) == ("A talk", "youtube")  # kept through a retry


def test_set_info_on_a_row_that_is_gone_changes_nothing(line):
    line.set_info(99999, "A talk", "youtube")
    assert line.snapshot().waiting == [] and line.snapshot().failed == []


def test_done_with_a_filed_note_files_it_and_the_link_leaves(line):
    line.add("https://a", "python"); item = line.next()
    filed = note(tags=("python", "n8n"))
    line.done(item.id, filed)
    snap = line.snapshot()
    assert (snap.done, snap.current, snap.waiting, snap.failed) == (1, None, [], [])
    assert line.filed_today() == [filed]
    assert line.add("https://a", "") == "added"


def test_done_without_a_filed_note_adds_no_filed_row(line):
    line.add("https://a", ""); item = line.next()
    line.done(item.id)
    assert line.snapshot().done == 1 and line.filed_today() == [] and line.filed_since(0.0) == 0


def test_filed_today_is_the_local_day_of_now_newest_first(line):
    noon = datetime(2026, 11, 19, 12, 0)
    day = datetime(2026, 11, 19)
    rows = {
        "yesterday-late": day - timedelta(minutes=1),
        "start": day,
        "morning": day + timedelta(hours=8),
        "evening": day + timedelta(hours=20),
        "end": day + timedelta(days=1) - timedelta(seconds=1),
        "tomorrow": day + timedelta(days=1),
    }
    for name, when in rows.items():
        line.add(f"https://{name}", ""); item = line.next()
        line.done(item.id, note(rel=f"youtube/{name}.md", filed_at=when.timestamp()))
    got = [f.rel for f in line.filed_today(noon.timestamp())]
    assert got == ["youtube/end.md", "youtube/evening.md", "youtube/morning.md", "youtube/start.md"]


def test_filed_today_defaults_to_the_present(line):
    line.add("https://a", ""); item = line.next()
    line.done(item.id, note(filed_at=time.time()))
    assert len(line.filed_today()) == 1
    assert line.filed_today(time.time() + 3 * 86400) == []


def test_filed_since_counts_rows_from_a_moment(line):
    for n, at in enumerate((100.0, 200.0, 300.0)):
        line.add(f"https://{n}", ""); item = line.next()
        line.done(item.id, note(rel=f"youtube/{n}.md", filed_at=at))
    assert [line.filed_since(at) for at in (0.0, 200.0, 201.0, 400.0)] == [3, 2, 1, 0]


def test_meta_keeps_text_by_key(line):
    assert line.meta_get("last_opened_at") is None
    line.meta_set("last_opened_at", "123.5"); line.meta_set("closed_cleanly", "1")
    assert (line.meta_get("last_opened_at"), line.meta_get("closed_cleanly")) == ("123.5", "1")
    line.meta_set("last_opened_at", "999")
    assert line.meta_get("last_opened_at") == "999" and line.meta_get("closed_cleanly") == "1"
    assert line.meta_get("never-set") is None


# ---- round 6's shared change: adding a file item, and "again" (Tasks 10 and 12 build on these) ----------------------

def test_add_file_item_keeps_its_fields_and_is_never_a_repeat(line):
    assert line.add("", "", source="file", file_path="C:/v/a.mp4", file_id="file-0123456789ab") == "added"
    assert line.add("", "", source="file", file_path="C:/v/a.mp4", file_id="file-ba9876543210") == "added"
    first, second = line.snapshot().waiting
    assert (first.source, first.file_path, first.file_id, first.again) == ("file", "C:/v/a.mp4", "file-0123456789ab", 0)
    assert second.file_id == "file-ba9876543210"


def test_a_link_and_a_file_item_with_that_link_do_not_block_each_other(line):
    assert line.add("https://a", "") == "added"
    assert line.add("https://a", "", source="file", file_path="C:/v/a.mp4", file_id="file-0123456789ab") == "added"
    assert line.add("https://a", "") == "already in the line"  # the plain link matches the plain link only
    assert [(i.url, i.file_path) for i in line.snapshot().waiting] == [("https://a", None), ("https://a", "C:/v/a.mp4")]


def test_a_file_item_added_first_never_blocks_its_link(line):
    line.add("https://a", "", source="file", file_path="C:/v/a.mp4", file_id="file-0123456789ab")
    assert line.add("https://a", "") == "added"  # the waiting file item does not count as the link
    file_item = line.snapshot().waiting[0]
    taken = line.next(); assert taken.id == file_item.id
    line.fail(taken.id, "transcribe", "That file can't be read as video or audio.")
    assert line.add("https://a", "") == "already in the line"  # the plain link row, not "needs you" for the file
    assert line.add("https://a", "", again=True) == "already in the line"
    snap = line.snapshot()
    assert [(i.file_path, i.again) for i in snap.failed] == [("C:/v/a.mp4", 0)]  # the failed file row is untouched
    assert [(i.file_path, i.again) for i in snap.waiting] == [(None, 1)]


def test_again_over_a_failed_file_row_adds_a_new_link(line):
    line.add("https://a", "", source="file", file_path="C:/v/a.mp4", file_id="file-0123456789ab")
    taken = line.next(); line.fail(taken.id, "transcribe", "x")
    assert line.add("https://a", "t", again=True) == "added"
    snap = line.snapshot()
    assert [(i.id, i.file_path) for i in snap.failed] == [(taken.id, "C:/v/a.mp4")]
    assert [(i.url, i.file_path, i.again) for i in snap.waiting] == [("https://a", None, 1)]


def test_add_again_marks_a_running_link(line):
    line.add("https://a", ""); running = line.next()
    assert line.add("https://a", "", again=True) == "already in the line"
    assert line.snapshot().current.id == running.id and line.snapshot().current.again == 1


def test_retry_with_again_on_a_row_that_has_not_failed_changes_nothing(line):
    line.add("https://a", "")
    waiting = line.snapshot().waiting[0]
    assert line.retry(waiting.id, again=True) is False
    assert line.snapshot().waiting[0].again == 0


def test_add_again_puts_a_failed_link_back_marked_again(line):
    line.add("https://a", "old"); item = line.next(); line.fail(item.id, "deleted", "You deleted this")
    assert line.add("https://a", "") == "needs you"  # without "again" it stays under Needs you
    assert line.add("https://a", "new topic", again=True) == "added"
    snap = line.snapshot()
    assert snap.failed == []
    [back] = snap.waiting
    assert (back.id, back.again, back.step, back.message, back.topic) == (item.id, 1, "", "", "new topic")


def test_add_again_without_a_topic_keeps_the_old_one(line):
    line.add("https://a", "kept"); item = line.next(); line.fail(item.id, "deleted", "x")
    assert line.add("https://a", "", again=True) == "added"
    assert line.snapshot().waiting[0].topic == "kept"


def test_add_again_marks_a_waiting_link(line):
    line.add("https://a", "")
    assert line.add("https://a", "", again=True) == "already in the line"
    assert line.snapshot().waiting[0].again == 1


def test_add_again_new_link_is_marked(line):
    assert line.add("https://a", "x", again=True) == "added"
    assert line.snapshot().waiting[0].again == 1


def test_retry_with_again_marks_it_and_plain_retry_does_not(line):
    line.add("https://a", ""); line.add("https://b", "")
    a = line.next(); line.fail(a.id, "deleted", "x")
    b = line.next(); line.fail(b.id, "download", "y")
    assert line.retry(a.id, again=True) is True
    assert line.retry(b.id) is True
    assert [(i.url, i.again) for i in line.snapshot().waiting] == [("https://a", 1), ("https://b", 0)]


# ---- fix round (finding 14): a failed row records what failed and on which device --------------------------------------

def engine_failed(ln, url, device="gpu"):
    ln.add(url, "")
    item = ln.next()
    ln.fail(item.id, "transcribe", "The speech engine could not be used.", "engine", device)
    return item


def test_a_failure_carries_its_kind_and_the_device_it_was_tried_on(line):
    engine_failed(line, "https://a", "cpu")
    failed_item(line, "https://b")  # a failure told with only a step and a message has neither
    a, b = line.snapshot().failed
    assert (a.failure, a.attempted_device) == ("engine", "cpu")
    assert (b.failure, b.attempted_device) == ("", "")
    line.add("https://c", "")
    assert (line.snapshot().waiting[0].failure, line.snapshot().waiting[0].attempted_device) == ("", "")


def test_a_row_put_back_in_the_line_loses_them_whichever_way_it_goes_back(line):
    first = engine_failed(line, "https://a")
    engine_failed(line, "https://b")
    engine_failed(line, "https://c")
    assert line.retry(first.id) is True
    assert line.add("https://b", "", again=True) == "added"  # a failed match goes back marked again
    assert line.retry_failed() == 1  # the last one
    waiting = {i.url: i for i in line.snapshot().waiting}
    assert set(waiting) == {"https://a", "https://b", "https://c"}
    assert all((i.failure, i.attempted_device) == ("", "") for i in waiting.values())


def test_every_new_failure_replaces_the_last_one(line):
    item = engine_failed(line, "https://a", "gpu")
    line.retry(item.id)
    again = line.next()
    line.fail(again.id, "check", "some other trouble")  # the next attempt fails for another reason
    [failed] = line.snapshot().failed
    assert (failed.failure, failed.attempted_device, failed.step) == ("", "", "check")
    line.retry(again.id)
    line.next()
    line.fail(again.id, "transcribe", "x", "engine", "cpu")
    [failed] = line.snapshot().failed
    assert (failed.failure, failed.attempted_device) == ("engine", "cpu")


def test_a_cleared_row_takes_them_with_it(line):
    item = engine_failed(line, "https://a")
    assert line.clear(item.id).failure == "engine"
    assert line.snapshot().failed == []
