"""What the worker hands the window, and the pure functions that turn it into words (``progress.py``)."""

import re
import threading
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from study_transcriber import captions, download, progress
from study_transcriber.commit import BackupState
from study_transcriber.progress import (
    CHIPS, CHIPS_FOR, IDLE, IDLE_BLOCKED, STEP_TAGS, Board, NowView, Progress, ProgressBox, Reply, add_reply, age_text,
    blocks, board, clear_all_reply, clear_reply, clock_text, failed_reporter, finished_reporter, info_reporter,
    now_view, obsidian_url, remove_reply, retry_all_reply, retry_reply, row_sub, row_title, site_for, site_name,
    step_reporter,
)
from study_transcriber.worker import Outcome
from test_window import FakeLine  # the line as the frozen connection describes it (a helper, not a test)


class FakeClock:
    def __init__(self, t=0.0): self.t = t
    def __call__(self): return self.t


def new_line():
    """A fresh line kept in memory. The window half's tests use the fake that follows the frozen connection; the
    real ones are checked against the same words by ``test_board_draws_from_real_line`` after the join."""
    return FakeLine()


# -- words ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("seconds, text", [
    (0, "0:00"), (7, "0:07"), (7.9, "0:07"), (563.4, "9:23"), (3599.9, "59:59"), (3600, "1:00:00"),
    (3904, "1:05:04"), (-5, "0:00"), (-0.1, "0:00"),
])
def test_clock_text(seconds, text):
    assert clock_text(seconds) == text


@pytest.mark.parametrize("seconds, text", [
    (-3, "now"), (0, "now"), (59.9, "now"), (60, "1m"), (119, "1m"), (3599, "59m"), (3600, "1h"), (7199, "1h"),
    (86400, "24h"),
])
def test_age_text(seconds, text):
    assert age_text(seconds) == text


@pytest.mark.parametrize("platform, name", [
    ("tiktok", "TikTok"), ("youtube", "YouTube"), ("facebook", "Facebook"), ("instagram", "Instagram"),
    ("x", "X"), ("other", "Other site"), ("", "Other site"), ("myspace", "Other site"), ("TikTok", "Other site"),
])
def test_site_name(platform, name):
    assert site_name(platform) == name


def test_blocks_fill_then_one_lead_then_track():
    assert blocks(0.5, 4) == ["fill", "lead", "track", "track"]
    assert blocks(1.0, 4) == ["fill", "fill", "fill", "lead"]
    assert blocks(0.0, 4) == ["track"] * 4
    assert blocks(0.01, 4) == ["lead", "track", "track", "track"]  # anything above zero shows at least one block
    assert blocks(0.64, 48).count("fill") == 30 and blocks(0.64, 48).count("lead") == 1  # round(30.72) = 31 blocks
    assert len(blocks(0.64, 48)) == 48 and blocks(0.64, 48)[30] == "lead"


def test_blocks_never_run_past_the_count():
    assert blocks(1.7, 3) == ["fill", "fill", "lead"]
    assert blocks(0.0, 0) == []


# -- the box -------------------------------------------------------------------------------------


def test_the_box_keeps_the_position_only_while_a_transcription_is_the_step():
    box = ProgressBox()
    box.set_progress(5.0, 10.0)  # nothing in progress: nothing to attach it to
    assert box.get() is None
    box.set(Progress("download", 1.0, None))
    box.set_progress(5.0, 10.0)  # a download is not a transcription
    assert box.get() == Progress("download", 1.0, None)
    box.set(Progress("transcribe", 2.0, 84))
    box.set_progress(5.0, 10.0)
    assert box.get() == Progress("transcribe", 2.0, 84, None, 5.0, 10.0)
    box.set(Progress("check", 3.0, None))
    box.set_progress(10.0, 10.0)  # a late line from a finished transcription is not shown against the next step
    assert box.get() == Progress("check", 3.0, None)


def test_the_box_keeps_the_byte_count_only_while_a_download_is_the_step():
    box = ProgressBox()
    box.set_bytes(5)
    assert box.get() is None
    box.set(Progress("download", 7.0, 84))
    box.set_bytes(3400000)
    assert box.get() == Progress("download", 7.0, 84, 3400000)
    box.set(Progress("transcribe", 9.0, 84))
    box.set_bytes(5)
    assert box.get() == Progress("transcribe", 9.0, 84)


def test_the_box_holds_the_backup_state():
    box = ProgressBox()
    assert box.backup() == BackupState("unknown")
    box.set_backup(BackupState("pending", notes=3))
    assert box.backup() == BackupState("pending", notes=3)


def test_the_box_takes_a_backup_request_once():
    box = ProgressBox()
    assert box.take_backup_request() is False
    box.request_backup()
    box.request_backup()  # pressed twice before the worker looked: still one try
    assert box.take_backup_request() is True
    assert box.take_backup_request() is False


def test_a_run_that_could_not_be_stopped_is_flagged_once_for_the_window():
    box = ProgressBox()
    failed = failed_reporter(box)
    failed("https://x/1", "download", "The site changed how it hands out videos.")
    assert box.take_stuck() is False
    failed("https://x/2", "transcribe", f"{captions.UNSTOPPABLE_MESSAGE} The audio is kept.")
    assert box.take_stuck() is True and box.take_stuck() is False
    failed("https://x/3", "download", download.UNSTOPPABLE_MESSAGE)
    assert box.take_stuck() is True


def test_the_box_info_is_title_and_site_and_cleared_when_the_step_clears():
    box = ProgressBox()
    assert box.info() == ("", "")
    box.set_info("A talk", "youtube")
    assert box.info() == ("A talk", "YouTube")
    box.set(Progress("transcribe", 1.0, None))  # a new step does not clear it
    assert box.info() == ("A talk", "YouTube")
    box.set(None)
    assert box.info() == ("", "")


def test_replies_come_out_oldest_first_once_and_say_is_a_plain_reply():
    box = ProgressBox()
    box.say("one")
    box.reply(Reply("bad", "two"))
    note = Path("n.md")
    box.reply(Reply("ok", "three", note))
    assert box.take_replies() == [Reply("plain", "one"), Reply("bad", "two"), Reply("ok", "three", note)]
    assert box.take_replies() == []


def test_the_box_no_longer_keeps_filed_rows():
    """The filed rows live in the line now (``done(id, filed)``); the box only carries steps, info and replies."""
    box = ProgressBox()
    assert not hasattr(box, "add_filed") and not hasattr(box, "filed")
    assert not hasattr(progress, "Filed")


def test_every_box_method_is_safe_from_two_threads():
    box = ProgressBox()

    def work():
        for n in range(300):
            box.set(Progress("download", 0.0, None))
            box.set_bytes(n)
            box.say(str(n))
            box.get(), box.info(), box.take_replies()

    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert not any(t.is_alive() for t in threads)


# -- reporters -----------------------------------------------------------------------------------


def test_the_worker_step_shows_with_the_videos_length():
    box = ProgressBox()
    step_reporter(box, FakeClock(100.0))("transcribe", 84)
    assert box.get() == Progress("transcribe", 100.0, 84)


def test_a_step_that_keeps_the_chip_keeps_its_start_time():
    box = ProgressBox()
    clock = FakeClock(10.0)
    report = step_reporter(box, clock)
    report("check", None)
    clock.t = 15.0
    report("write", None)  # check and write are one FILE chip
    assert box.get() == Progress("write", 10.0, None)
    clock.t = 20.0
    report("download", None)  # a different chip starts afresh
    assert box.get() == Progress("download", 20.0, None)


def test_a_new_step_starts_without_the_last_steps_count():
    box = ProgressBox()
    clock = FakeClock(1.0)
    report = step_reporter(box, clock)
    report("download", None)
    box.set_bytes(500)
    report("transcribe", 84)
    assert box.get() == Progress("transcribe", 1.0, 84) and box.get().downloaded_bytes is None
    box.set_progress(5.0, 84.0)
    report("transcribe", 84)  # the same chip again (a retry in one run): the position is not carried over
    assert box.get().at is None


def test_a_new_link_after_a_finished_one_starts_the_clock_again():
    box = ProgressBox()
    clock = FakeClock(1.0)
    report = step_reporter(box, clock)
    report("write", None)
    finished_reporter(box)(None)
    clock.t = 50.0
    report("download", None)
    assert box.get().started == 50.0
    report("check", None)
    finished_reporter(box)(None)
    clock.t = 60.0
    report("check", None)  # same chip as the last link's last step, but the box was cleared
    assert box.get().started == 60.0


def test_a_filed_link_clears_the_step_and_replies_ok_with_open_note():
    box = ProgressBox()
    box.set(Progress("write", 0.0, None))
    box.set_info("A talk", "youtube")
    note = Path("youtube/x.md")
    finished_reporter(box)(Outcome("filed", note, "Filed youtube/x.md", "A talk", "youtube", ("python", "n8n")))
    assert box.get() is None and box.info() == ("", "")
    # no row: the line keeps it; the outcome's own caption values (none kept, no id) pass through
    assert box.take_replies() == [Reply("ok", "Filed: A talk (YouTube)", note, filing_id=None, captions="none")]


def test_already_filed_reply_has_open_note():
    box = ProgressBox()
    note = Path("tiktok/x.md")
    finished_reporter(box)(Outcome("duplicate", note, "Already filed as tiktok/x.md", "A clip", "tiktok"))
    # a duplicate keeps "none" and no filing id of its own (the frozen connection): they pass through
    assert box.take_replies() == [Reply("plain", "Already filed: A clip (TikTok)", note, filing_id=None, captions="none")]


def test_a_reply_carries_the_filing_id_and_captions_its_outcome_names():
    """Task 24: the reply line's Read needs the row id and what was kept: the outcome's own ``filing_id`` and ``captions``
    pass through unchanged, a duplicate's included."""
    from types import SimpleNamespace

    note = Path("youtube/x.md")
    for kind, reply_kind, words in (("filed", "ok", "Filed: A talk (YouTube)"),
                                    ("duplicate", "plain", "Already filed: A talk (YouTube)")):
        for filing_id, captions in ((7, "kept"), (8, "failed"), (None, "none")):
            box = ProgressBox()
            finished_reporter(box)(Outcome(kind, note, "m", "A talk", "youtube", filing_id=filing_id, captions=captions))
            replies = box.take_replies()
            assert replies == [Reply(reply_kind, words, note, filing_id=filing_id, captions=captions)], (kind, captions)
            assert (replies[0].filing_id, replies[0].captions) == (filing_id, captions)
    box = ProgressBox()  # an outcome that names neither (a stand-in): the reply says nothing either
    finished_reporter(box)(SimpleNamespace(kind="filed", note=note, message="", title="A talk", platform="youtube"))
    assert box.take_replies() == [Reply("ok", "Filed: A talk (YouTube)", note, filing_id=None, captions=None)]
    assert Reply("plain", "x").filing_id is None and Reply("plain", "x").captions is None


def test_a_failure_clears_the_step_and_adds_no_reply():
    box = ProgressBox()
    box.set(Progress("download", 0.0, None))
    finished_reporter(box)(None)
    assert box.get() is None and box.take_replies() == []


def test_failed_reporter_words_the_reply_bad_and_says_where_the_link_is():
    box = ProgressBox()
    failed_reporter(box)("https://a", "download", "Could not download that link.")
    assert box.take_replies() == [Reply("bad", "Not filed (download): Could not download that link. "
                                               "It's under Needs you.")]


def test_info_reporter_sets_the_title_and_site():
    box = ProgressBox()
    info_reporter(box)("A talk", "tiktok")
    assert box.info() == ("A talk", "TikTok")


# -- the Now view --------------------------------------------------------------------------------


def test_idle_view():
    view = now_view(None, ("", ""), 100.0, False)
    assert view == NowView(None, "", "", "", IDLE, None, "")
    assert IDLE == "Idle."
    assert now_view(None, ("", ""), 100.0, True).detail == IDLE_BLOCKED == "Waiting for the problem above to be fixed."


def test_chips_are_download_transcribe_file():
    assert CHIPS == ("DOWNLOAD", "TRANSCRIBE", "FILE")


def test_download_view_shows_megabytes_so_far():
    info = ("A talk", "YouTube")
    view = now_view(Progress("download", 10.0, None, 3_400_000), info, 17.0, False)
    assert view == NowView(0, "download · 0:07", "YouTube", "A talk", "3.4 MB so far", None, "", CHIPS)
    assert now_view(Progress("download", 10.0, None), info, 10.0, False).detail == "0.0 MB so far"


def test_transcribe_view_getting_ready_then_position_with_percent():
    info = ("A talk", "YouTube")
    ready = now_view(Progress("transcribe", 0.0, 886), info, 43.0, False)
    assert ready == NowView(1, "transcribe · 0:43", "YouTube", "A talk", "getting ready", None, "", CHIPS)
    view = now_view(Progress("transcribe", 0.0, 886, None, 563.4, 886.9), info, 43.0, False)
    assert view.detail == "at 9:23 of 14:46" and view.percent == "63%"
    assert view.fraction == pytest.approx(563.4 / 886.9)


def test_transcribe_view_length_falls_back_to_the_videos_seconds_then_to_not_known():
    info = ("t", "s")
    view = now_view(Progress("transcribe", 0.0, 100, None, 25.0, None), info, 1.0, False)
    assert view.detail == "at 0:25 of 1:40" and view.fraction == 0.25 and view.percent == "25%"
    view = now_view(Progress("transcribe", 0.0, 100, None, 25.0, 0.0), info, 1.0, False)  # an engine length of 0 is unknown
    assert view.detail == "at 0:25 of 1:40"
    view = now_view(Progress("transcribe", 0.0, None, None, 563.4, None), info, 1.0, False)
    assert view.detail == "at 9:23 · length not known" and view.fraction is None and view.percent == ""


def test_transcribe_view_fraction_stops_at_one():
    view = now_view(Progress("transcribe", 0.0, 10, None, 12.0, 10.0), ("", ""), 1.0, False)
    assert view.fraction == 1.0 and view.percent == "100%"
    view = now_view(Progress("transcribe", 0.0, 10, None, 9.99, 10.0), ("", ""), 1.0, False)
    assert view.percent == "99%"  # floor, never rounded up to a finished-looking 100%


def test_progress_line_names_the_device():
    """The step's name carries the device for the whole step (design 2026-11-20, section 4): before the first caption and
    after it; ``at … of …`` is kept. Without a device the words are the old ones."""
    info = ("A talk", "YouTube")
    on_cpu = now_view(Progress("transcribe", 0.0, 886, None, 563.4, 886.9, device="cpu"), info, 43.0, False)
    assert on_cpu == NowView(1, "transcribe on the processor · 0:43", "YouTube", "A talk", "at 9:23 of 14:46", on_cpu.fraction,
                             "63%", CHIPS)
    on_gpu = now_view(Progress("transcribe", 0.0, 886, None, 563.4, 886.9, device="gpu"), info, 43.0, False)
    assert on_gpu.elapsed == "transcribe on the graphics card · 0:43" and on_gpu.detail == "at 9:23 of 14:46"
    ready = now_view(Progress("transcribe", 0.0, 886, device="cpu"), info, 43.0, False)
    assert ready.elapsed == "transcribe on the processor · 0:43" and ready.detail == "getting ready"
    assert now_view(Progress("transcribe", 0.0, 886), info, 43.0, False).elapsed == "transcribe · 0:43"


@pytest.mark.parametrize("step", ["download", "check", "write", "details"])
def test_only_the_transcribe_step_names_a_device(step):
    view = now_view(Progress(step, 0.0, 100, device="cpu"), ("T", "X"), 5.0, False)
    assert "processor" not in view.elapsed and "graphics" not in view.elapsed


def test_file_route_names_the_device_on_its_transcribe_step_only():
    on_cpu = now_view(Progress("transcribe", 10.0, 100, None, 25.0, 100.0, route="file", device="cpu"), ("T", "X"), 13.0,
                      False)
    assert on_cpu.elapsed == "transcribe on the processor · 0:03" and on_cpu.detail == "at 0:25 of 1:40"
    details = now_view(Progress("details", 10.0, None, route="file", device="cpu"), ("", ""), 12.0, False)
    assert details.elapsed == "transcribe · 0:02"  # the link's details are not the engine


def test_the_step_reporter_puts_the_links_device_on_its_transcribe_step():
    box = ProgressBox()
    assert box.device() is None
    report = step_reporter(box, FakeClock(5.0))
    report("download", 84)
    assert box.get().device is None
    box.set_device("cpu")  # the worker says it as the link starts, before its first step
    report("download", 84)
    assert box.get().device is None  # only the engine step names it
    report("transcribe", 84)
    assert box.get() == Progress("transcribe", 5.0, 84, device="cpu")
    box.set_device("gpu")
    report("transcribe", 84)
    assert box.get().device == "gpu"
    report("check", 84)
    assert box.get().device is None


def test_a_file_links_transcribe_step_carries_the_device_too():
    box = ProgressBox()
    box.set_device("cpu")
    report = step_reporter(box, FakeClock(1.0))
    report("file", None)
    assert box.get().device == "cpu" and box.get().route == "file"  # shown as TRANSCRIBE from the first moment
    report("transcribe", 100)
    assert box.get().device == "cpu"


def test_the_box_keeps_no_memory_of_which_rows_failed_on_the_engine():
    """Finding 14: that is the row's own record now (it survives a restart); a set of ids in the box could not."""
    box = ProgressBox()
    assert not hasattr(box, "mark_engine_failure") and not hasattr(box, "engine_failures")


@pytest.mark.parametrize("step", ["check", "write", "something-else"])
def test_file_chip_view(step):
    view = now_view(Progress(step, 5.0, None), ("T", "X"), 70.0, False)
    assert view == NowView(2, "file · 1:05", "X", "T", "checking and writing the note", None, "", CHIPS)


def test_now_view_blocked_does_not_change_a_running_view():
    view = now_view(Progress("download", 0.0, None), ("T", "X"), 1.0, True)
    assert view.detail == "0.0 MB so far"


# -- the add box ---------------------------------------------------------------------------------


def test_blank_says_paste_a_link_first():
    words = "Paste a link first, or drop a video file on the window."
    assert add_reply("", new_line(), False, "") == (Reply("plain", words), None)
    assert add_reply("   ", new_line(), False, "") == (Reply("plain", words), None)


def test_add_box_refuses_non_link():
    line = new_line()
    assert add_reply("hello there", line, False, "") == (Reply("bad", "That isn't a link or a video file."), None)
    assert line.snapshot().waiting == []


def test_other_refusals_say_why():
    line = new_line()
    assert add_reply("https://a -topic", line, False, "") == (Reply("bad", "Not added: the topic starts with a dash."), None)
    assert add_reply("https://a x://y", line, False, "") == (Reply("bad", "Not added: the topic looks like a link."), None)
    assert line.snapshot().waiting == []


def test_add_box_adds_and_replies_number():
    line = new_line()
    assert add_reply("https://a Python, n8n", line, False, "") == (
        Reply("plain", "Added as number 1, tags: python, n8n. Its title shows once the download starts."), None)
    assert add_reply("https://b", line, False, "") == (
        Reply("plain", "Added as number 2. Its title shows once the download starts."), None)
    assert [i.url for i in line.snapshot().waiting] == ["https://a", "https://b"]
    assert line.snapshot().waiting[0].topic == "python, n8n"


def test_add_reply_with_a_source_says_the_same_words_and_adds_the_row_with_that_source():
    """The command adds through the window's own reply (Task 17): only the row's ``source`` differs."""
    pasted, line = new_line(), new_line()
    for text in ("https://a Python, n8n", "https://a", "https://b again", "hello there", "https://a -topic"):
        assert add_reply(text, line, False, "", source="command") == add_reply(text, pasted, False, "")
    adds = [call for call in line.calls if call[0] == "add"]
    assert adds and {call[3] for call in adds} == {"command"}
    assert {call[3] for call in pasted.calls if call[0] == "add"} == {"paste"}  # the paste bar's default is unchanged


def test_added_tags_are_the_notes_tags():
    line = new_line()
    reply, _ = add_reply("https://a C++ , AI tools", line, False, "")
    assert reply.text == "Added as number 1, tags: cplusplus, ai-tools. Its title shows once the download starts."


def test_added_while_blocked_is_kept_with_the_blocked_words():
    line = new_line()
    reply, action = add_reply("https://a Python", line, True, "")
    assert (reply, action) == (Reply("plain", "Added as number 1. It starts once the problem is fixed."), None)
    assert [i.url for i in line.snapshot().waiting] == ["https://a"]


def test_the_number_counts_from_the_place_in_waiting_not_the_id():
    line = new_line()
    line.add("https://old", "")
    line.next()  # running: not waiting
    reply, _ = add_reply("https://a", line, False, "")
    assert reply.text.startswith("Added as number 1.")
    reply, _ = add_reply("https://b", line, False, "")
    assert reply.text.startswith("Added as number 2.")


def test_already_under_needs_you_reply():
    line = new_line()
    line.add("https://a", "")
    line.fail(line.next().id, "download", "x")
    line.add("https://b", "")
    line.add("https://c", "")
    reply, action = add_reply("https://a", line, False, "")
    # one running number: the two waiting links are 1 and 2, so the failed one is 3
    assert (reply, action) == (
        Reply("plain", "Already under Needs you as number 3. Press its Retry to try again."), None)
    assert [i.url for i in line.snapshot().waiting] == ["https://b", "https://c"]  # not put back
    assert [i.url for i in line.snapshot().failed] == ["https://a"]


def test_already_running_and_already_waiting():
    line = new_line()
    line.add("https://run", "")
    line.add("https://wait1", "")
    line.add("https://wait2", "")
    line.next()
    assert add_reply("https://run", line, False, "A talk")[0] == Reply("plain", "Already running now: A talk")
    assert add_reply("https://run", line, False, "")[0] == Reply("plain", "Already running now: https://run")
    assert add_reply("https://wait2", line, False, "A talk")[0] == Reply("plain", "Already waiting as number 2: https://wait2")
    assert add_reply("https://wait1", line, False, "")[0] == Reply("plain", "Already waiting as number 1: https://wait1")


def test_a_link_the_worker_took_before_the_snapshot_is_number_one():
    class Racing(FakeLine):
        def snapshot(self):  # the worker took the only waiting link between add and snapshot
            self.next()
            return super().snapshot()

    line = Racing()
    reply, _ = add_reply("https://a", line, False, "")
    assert reply.text.startswith("Added as number 1")


def test_bare_retry_and_clear_give_the_all_replies_and_quit_is_unchanged():
    line = new_line()
    line.add("https://a", "")
    line.fail(line.next().id, "download", "x")
    assert add_reply("retry", line, False, "") == (Reply("plain", "Back in the line: 1 link."), None)
    line.fail(line.next().id, "download", "x")
    assert add_reply("clear", line, False, "") == (
        Reply("plain", "Cleared 1. Paste a link again to bring it back."), None)
    assert add_reply("retry", line, False, "") == (Reply("plain", "Nothing needs you."), None)
    assert add_reply("clear", line, False, "") == (Reply("plain", "Nothing needs you."), None)
    assert add_reply("quit", line, False, "") == (None, "quit")


def test_a_command_works_while_blocked():
    assert add_reply("quit", new_line(), True, "") == (None, "quit")


# -- the lists: numbers, rows and replies (Task 7) -----------------------------------------------


def _state():
    """Two waiting links (ids 1, 2), then two failed (ids 3, 4): numbers 1, 2 then 3, 4."""
    line = new_line()
    line.seed("https://www.tiktok.com/@a/video/1", "Python", title="First")
    line.seed("https://www.youtube.com/watch?v=two", "")
    line.seed_failed("https://example.com/three", "download", "Needs a login.", title="Three")
    line.seed_failed("https://x.com/a/status/4", "transcribe", "Stopped.", title="Four", audio="C:/runs/4/a.mp3")
    return line


def test_the_board_numbers_waiting_then_failed_with_one_running_number():
    line = _state()
    result = board(line.snapshot())
    assert isinstance(result, Board)
    assert [(n, i.id) for n, i in result.waiting] == [(1, 1), (2, 2)]
    assert [(n, i.id) for n, i in result.failed] == [(3, 3), (4, 4)]
    assert board(new_line().snapshot()) == Board([], [])


def test_numbers_follow_run_order_after_a_removal():
    line = _state()
    assert line.remove(1) is not None
    result = board(line.snapshot())
    assert [(n, i.id) for n, i in result.waiting] == [(1, 2)]
    assert [(n, i.id) for n, i in result.failed] == [(2, 3), (3, 4)]
    line.next()  # the worker takes the first waiting link: it is running, so it has no number
    result = board(line.snapshot())
    assert result.waiting == [] and [(n, i.id) for n, i in result.failed] == [(1, 3), (2, 4)]


def test_a_retried_link_goes_to_the_back_of_the_numbers():
    line = _state()
    assert line.retry(3)
    result = board(line.snapshot())
    assert [(n, i.id) for n, i in result.waiting] == [(1, 1), (2, 2), (3, 3)]
    assert [(n, i.id) for n, i in result.failed] == [(4, 4)]


@pytest.mark.parametrize("title, url, expected", [
    ("A title", "https://a.example/x", "A title"),
    ("", "https://www.tiktok.com/@a/video/1", "tiktok.com/@a/video/1"),
    ("", "http://example.com/a?b=1", "example.com/a?b=1"),
    ("", "HTTPS://WWW.Example.com/Path", "Example.com/Path"),
    ("", "https://wwwx.example.com/", "wwwx.example.com/"),  # only a leading "www." goes
    ("", "https://www.www.example.com/", "www.example.com/"),  # and only once
])
def test_row_title_is_the_title_else_the_link_without_scheme_and_www(title, url, expected):
    assert row_title(SimpleNamespace(title=title, url=url)) == expected


@pytest.mark.parametrize("url, site", [
    ("https://www.tiktok.com/@a/video/1", "TikTok"), ("https://vm.tiktok.com/abc/", "TikTok"),
    ("https://www.youtube.com/watch?v=a", "YouTube"), ("https://m.youtube.com/watch?v=a", "YouTube"),
    ("https://youtu.be/abc", "YouTube"), ("https://www.facebook.com/x/videos/1", "Facebook"),
    ("https://fb.watch/abc/", "Facebook"), ("https://www.instagram.com/reel/a/", "Instagram"),
    ("https://x.com/a/status/1", "X"), ("https://twitter.com/a/status/1", "X"),
    ("https://mobile.twitter.com/a/status/1", "X"), ("HTTPS://WWW.TIKTOK.COM/a", "TikTok"),
    ("https://example.com/video.mp4", "Other site"), ("https://nottiktok.com/a", "Other site"),
    ("https://tiktok.com.evil.example/a", "Other site"), ("https://evil.example/tiktok.com", "Other site"),
    ("https://tiktok.com@evil.example/a", "Other site"), ("https://evil.example@tiktok.com/a", "TikTok"),
    ("https://[::1/", "Other site"), ("https://", "Other site"), ("", "Other site"),
])
def test_site_for_reads_the_host_when_the_platform_is_not_known_yet(url, site):
    assert site_for(SimpleNamespace(platform="", url=url)) == site


def test_site_for_prefers_the_platform_once_the_details_are_known():
    assert site_for(SimpleNamespace(platform="youtube", url="https://example.com/a")) == "YouTube"
    assert site_for(SimpleNamespace(platform="other", url="https://www.tiktok.com/a")) == "Other site"
    assert site_for(SimpleNamespace(platform="x", url="https://example.com/a")) == "X"


def test_row_sub_is_the_site_and_the_tags():
    assert row_sub(SimpleNamespace(platform="", url="https://www.tiktok.com/a", topic="")) == "TikTok"
    assert row_sub(SimpleNamespace(platform="", url="https://www.tiktok.com/a", topic="python, n8n")) == (
        "TikTok · python, n8n")
    assert row_sub(SimpleNamespace(platform="youtube", url="https://x.example/", topic="C++ , AI tools")) == (
        "YouTube · cplusplus, ai-tools")  # the tags the note will carry
    assert row_sub(SimpleNamespace(platform="", url="https://x.example/", topic=" , ")) == "Other site"


def test_step_tags():
    assert STEP_TAGS == {"download": "DOWNLOAD", "details": "DETAILS", "transcribe": "TRANSCRIBE", "check": "CHECK",
                         "write": "WRITE"}


def test_remove_reply_words():
    line = _state()
    assert remove_reply(line, 1) == Reply("plain", "Removed: https://www.tiktok.com/@a/video/1. "
                                                   "Paste it again to put it back.")
    assert remove_reply(line, 1) == Reply("plain", "That link is no longer waiting.")  # gone already
    assert remove_reply(line, 3) == Reply("plain", "That link is no longer waiting.")  # failed, not waiting
    assert remove_reply(line, 99) == Reply("plain", "That link is no longer waiting.")
    assert [i.id for i in line.snapshot().waiting] == [2] and [i.id for i in line.snapshot().failed] == [3, 4]


def test_retry_reply_words():
    line = _state()
    assert retry_reply(line, 3) == Reply("plain", "Back in the line: Three")
    assert retry_reply(line, 4) == Reply("plain", "Back in the line: Four. The kept audio is reused.")
    assert retry_reply(line, 3) == Reply("plain", "That link no longer needs you.")  # it is waiting now
    assert retry_reply(line, 1) == Reply("plain", "That link no longer needs you.")  # waiting all along
    assert retry_reply(line, 99) == Reply("plain", "That link no longer needs you.")
    assert [i.id for i in line.snapshot().waiting] == [1, 2, 3, 4]


def test_retry_reply_names_the_link_by_its_title_or_its_link():
    line = new_line()
    line.seed_failed("https://www.instagram.com/reel/C8login", "download", "Needs a login.")
    assert retry_reply(line, 1) == Reply("plain", "Back in the line: instagram.com/reel/C8login")


def test_the_kept_audio_is_only_mentioned_for_a_transcribe_failure_that_has_audio():
    line = new_line()
    line.seed_failed("https://a.example/1", "transcribe", "Stopped.", title="NoAudio")
    line.seed_failed("https://a.example/2", "check", "Bad.", title="CheckWithAudio", audio="C:/a.mp3")
    line.seed_failed("https://a.example/3", "transcribe", "Stopped.", title="Both", audio="C:/b.mp3")
    assert retry_reply(line, 1).text == "Back in the line: NoAudio"
    assert retry_reply(line, 2).text == "Back in the line: CheckWithAudio"
    assert retry_reply(line, 3).text == "Back in the line: Both. The kept audio is reused."


def test_clear_reply_words():
    line = _state()
    assert clear_reply(line, 3) == Reply("plain", "Cleared: Three. Paste the link again to bring it back.")
    assert clear_reply(line, 3) == Reply("plain", "That link no longer needs you.")
    assert clear_reply(line, 1) == Reply("plain", "That link no longer needs you.")  # waiting: not cleared
    assert [i.id for i in line.snapshot().waiting] == [1, 2] and [i.id for i in line.snapshot().failed] == [4]
    assert clear_reply(line, 4).text == "Cleared: Four. Paste the link again to bring it back."


def test_retry_all_and_clear_all_replies():
    line = new_line()
    assert retry_all_reply(line) == Reply("plain", "Nothing needs you.")
    assert clear_all_reply(line) == Reply("plain", "Nothing needs you.")
    line.seed_failed("https://a.example/1", "download", "x")
    assert retry_all_reply(line) == Reply("plain", "Back in the line: 1 link.")
    line.seed_failed("https://a.example/2", "download", "x")
    line.seed_failed("https://a.example/3", "download", "x")
    assert retry_all_reply(line) == Reply("plain", "Back in the line: 2 links.")
    line.seed_failed("https://a.example/4", "download", "x")
    line.seed_failed("https://a.example/5", "download", "x")
    assert clear_all_reply(line) == Reply("plain", "Cleared 2. Paste a link again to bring it back.")


def test_a_button_acts_on_the_id_it_was_given_not_a_number():
    line = new_line()
    a = line.seed("https://a.example/a", title="A")
    b = line.seed("https://a.example/b", title="B")
    line.remove(a.id)  # B is number 1 now, where A was when the row was drawn
    assert remove_reply(line, a.id).text == "That link is no longer waiting."
    assert [i.id for i in line.snapshot().waiting] == [b.id]  # B untouched
    assert remove_reply(line, b.id).text.startswith("Removed: https://a.example/b")


@pytest.mark.parametrize("text, reply", [
    ("remove 1", "Removed: https://www.tiktok.com/@a/video/1. Paste it again to put it back."),
    ("remove 3", "Nothing waiting at number 3."),  # 3 is a failed link
    ("remove 9", "Nothing waiting at number 9."),
    ("retry 3", "Back in the line: Three"),
    ("retry 4", "Back in the line: Four. The kept audio is reused."),
    ("retry 2", "Nothing under Needs you at number 2."),  # 2 is waiting
    ("retry 9", "Nothing under Needs you at number 9."),
    ("clear 4", "Cleared: Four. Paste the link again to bring it back."),
    ("clear 1", "Nothing under Needs you at number 1."),
    ("CLEAR 9999", "Nothing under Needs you at number 9999."),
])
def test_typed_commands_resolve_the_number_through_the_board(text, reply):
    line = _state()
    assert add_reply(text, line, False, "") == (Reply("plain", reply), None)


def test_typed_commands_change_only_the_link_at_that_number():
    line = _state()
    add_reply("remove 2", line, False, "")
    assert [i.id for i in line.snapshot().waiting] == [1] and len(line.snapshot().failed) == 2
    add_reply("retry 2", line, False, "")  # failed Three: number 2 now
    assert [i.id for i in line.snapshot().waiting] == [1, 3] and [i.id for i in line.snapshot().failed] == [4]


def test_typed_remove_without_a_number_is_refused_in_words():
    line = _state()
    assert add_reply("remove", line, False, "") == (
        Reply("bad", "Not added: type remove and the number shown beside the link."), None)
    assert add_reply("remove 0", line, False, "")[0].kind == "bad"
    assert len(line.snapshot().waiting) == 2


def test_obsidian_url_is_the_folder_percent_encoded():
    url = obsidian_url(PureWindowsPath("C:/Users/Some One/ç&=#?/transcripts"))  # explicit, so it holds on any host
    assert url == "obsidian://open?path=C%3A%5CUsers%5CSome%20One%5C%C3%A7%26%3D%23%3F%5Ctranscripts"
    split = urlsplit(url)
    assert (split.scheme, split.netloc, split.path, split.fragment) == ("obsidian", "open", "", "")
    assert parse_qs(split.query) == {"path": [r"C:\Users\Some One\ç&=#?\transcripts"]}  # reads back as the path
    for raw in ("&", "=", "#", " ", "\\", ":", "/"):
        assert raw not in url.removeprefix("obsidian://open?path=")


def test_obsidian_url_leaves_nothing_the_opener_would_refuse():
    from study_transcriber.opener import allowed

    assert allowed(obsidian_url(PureWindowsPath("C:/Users/Some One/transcripts")))


def test_typed_numbers_resolve_against_the_board_the_window_drew():
    """The worker takes a waiting link between the redraw and Enter: every live number shifts, but the number the
    person read on screen still points at the link drawn with it."""
    line = new_line()
    a = line.seed("https://a.example/a", title="A")
    b = line.seed("https://a.example/b", title="B")
    c = line.seed("https://a.example/c", title="C")
    f1 = line.seed_failed("https://a.example/f1", "download", "Gone.", title="F1")
    f2 = line.seed_failed("https://a.example/f2", "transcribe", "Stopped.", title="F2", audio="C:/x.mp3")
    drawn = board(line.snapshot())  # A=1, B=2, C=3, F1=4, F2=5
    assert line.next().id == a.id  # the worker took A: live numbers are now B=1, C=2, F1=3, F2=4
    assert add_reply("remove 2", line, False, "", board=drawn)[0].text.startswith("Removed: https://a.example/b.")
    assert [i.id for i in line.snapshot().waiting] == [c.id]  # B went; C, which moved into place 2, did not
    reply, _ = add_reply("retry 5", line, False, "", board=drawn)
    assert reply.text == "Back in the line: F2. The kept audio is reused."  # drawn as 5; live it is number 4
    assert [i.id for i in line.snapshot().failed] == [f1.id]
    assert add_reply("clear 4", line, False, "", board=drawn)[0].text.startswith("Cleared: F1.")
    assert line.snapshot().failed == []
    assert b.id and c.id


def test_a_number_not_on_the_drawn_board_answers_nothing_there():
    line = _state()
    drawn = board(line.snapshot())  # waiting 1, 2; failed 3, 4
    line.seed("https://a.example/late", title="Late")  # added after the redraw: live number 3, not drawn
    assert add_reply("remove 3", line, False, "", board=drawn)[0].text == "Nothing waiting at number 3."
    assert add_reply("retry 9", line, False, "", board=drawn)[0].text == "Nothing under Needs you at number 9."
    assert len(line.snapshot().waiting) == 3


def test_a_drawn_number_whose_link_has_moved_on_says_so():
    line = _state()
    drawn = board(line.snapshot())
    line.remove(1)  # gone from the line since the redraw
    assert add_reply("remove 1", line, False, "", board=drawn)[0].text == "That link is no longer waiting."
    line.retry(3)
    assert add_reply("clear 3", line, False, "", board=drawn)[0].text == "That link no longer needs you."
    assert [i.id for i in line.snapshot().waiting] == [2, 3]


def test_without_a_drawn_board_the_numbers_come_from_the_line_now():
    line = _state()
    assert add_reply("remove 1", line, False, "")[0].text.startswith("Removed: ")


CHANGED_WORDS = "The list changed while you typed. Check the number and type it again."


def test_a_typed_number_that_means_another_link_on_the_board_drawn_now_is_refused():
    line = _state()  # waiting 1, 2; failed 3, 4
    typed = board(line.snapshot())
    line.next()  # the worker takes the first waiting link: now waiting 1; failed 2, 3
    drawn = board(line.snapshot())
    for text in ("remove 2", "retry 3", "clear 3", "retry 4", "clear 1"):
        assert add_reply(text, line, False, "", board=typed, drawn=drawn) == (Reply("plain", CHANGED_WORDS), None), text
    assert [i.id for i in line.snapshot().waiting] == [2] and [i.id for i in line.snapshot().failed] == [3, 4]


def test_a_typed_number_on_the_same_link_on_both_boards_acts():
    line = _state()
    typed = board(line.snapshot())
    line.seed("https://a.example/late", title="Late")  # joins the end of Waiting; the failed numbers shift
    drawn = board(line.snapshot())
    reply, _ = add_reply("remove 1", line, False, "", board=typed, drawn=drawn)
    assert reply.text.startswith("Removed: https://www.tiktok.com/@a/video/1.")
    assert add_reply("remove 9", line, False, "", board=typed, drawn=drawn)[0].text == "Nothing waiting at number 9."


def test_a_number_on_neither_board_still_says_nothing_is_there():
    line = _state()
    typed = drawn = board(line.snapshot())
    assert add_reply("retry 9", line, False, "", board=typed, drawn=drawn)[0].text == (
        "Nothing under Needs you at number 9.")


def test_hostile_text_stays_text_in_replies():
    line = new_line()
    hostile = '<b>x</b><img src="\\\\host\\share\\p.png">'
    item = line.seed_failed("https://a.example/1", "download", hostile, title=hostile)
    assert retry_reply(line, item.id).text == f"Back in the line: {hostile}"
    line.seed_failed("https://a.example/2", "download", hostile, title=hostile)
    assert clear_reply(line, 2).text == f"Cleared: {hostile}. Paste the link again to bring it back."


# -- written X posts: the chips on the post route -------------------------------------------------------------

POST_DETAIL = "Text as given by X's embed; may be cut short."


def test_chips_for_each_route():
    assert CHIPS == ("DOWNLOAD", "TRANSCRIBE", "FILE")  # unchanged
    assert CHIPS_FOR == {"video": CHIPS, "post": ("GET POST", "FILE"), "file": ("TRANSCRIBE", "FILE")}
    assert Progress("download", 0.0, None).route == "video"


def test_the_details_step_puts_the_link_on_the_post_route_and_the_steps_after_it_keep_it():
    box = ProgressBox()
    clock = FakeClock(1.0)
    report = step_reporter(box, clock)
    report("download", None)
    assert box.get().route == "video"
    clock.t = 4.0
    report("details", None)
    assert box.get() == Progress("details", 4.0, None, route="post")
    clock.t = 7.0
    report("check", None)
    assert box.get() == Progress("check", 7.0, None, route="post")
    clock.t = 9.0
    report("write", None)
    assert box.get() == Progress("write", 7.0, None, route="post")  # check then write: one FILE chip, one clock


def test_a_video_never_takes_the_post_route():
    box = ProgressBox()
    report = step_reporter(box, FakeClock(1.0))
    for step in ("download", "transcribe", "check", "write"):
        report(step, 84)
        assert box.get().route == "video", step


def test_a_link_ending_resets_the_route():
    box = ProgressBox()
    clock = FakeClock(1.0)
    report = step_reporter(box, clock)
    report("details", None)
    report("write", None)
    finished_reporter(box)(None)
    assert box.get() is None
    clock.t = 5.0
    report("download", None)
    assert box.get() == Progress("download", 5.0, None, route="video")
    report("transcribe", 84)
    assert box.get().route == "video"


def test_a_filed_post_resets_the_route_too():
    box = ProgressBox()
    report = step_reporter(box, FakeClock(1.0))
    report("details", None)
    finished_reporter(box)(Outcome("filed", Path("x/a.md"), "Filed x/a.md", "A post", "x", ()))
    assert box.get() is None
    report("download", None)
    assert box.get().route == "video"


def test_the_post_route_keeps_the_download_clock_off_the_details_step():
    box = ProgressBox()
    clock = FakeClock(10.0)
    report = step_reporter(box, clock)
    report("download", None)
    box.set_bytes(500)
    clock.t = 13.0
    report("details", None)
    assert box.get().started == 13.0 and box.get().downloaded_bytes is None  # GET POST starts its own clock


def test_post_route_view_get_post_chip():
    view = now_view(Progress("details", 10.0, None, route="post"), ("X post", "X"), 13.0, False)
    assert view == NowView(0, "get post · 0:03", "X", "X post", POST_DETAIL, None, "", ("GET POST", "FILE"))
    assert view.fraction is None and view.percent == ""


@pytest.mark.parametrize("step", ["check", "write", "something-else"])
def test_post_route_view_file_chip(step):
    view = now_view(Progress(step, 10.0, None, route="post"), ("T", "X"), 11.0, False)
    assert view == NowView(1, "file · 0:01", "X", "T", POST_DETAIL, None, "", ("GET POST", "FILE"))


def test_post_route_view_never_has_a_bar_whatever_the_progress_holds():
    view = now_view(Progress("write", 0.0, 84, 5, 40.0, 80.0, route="post"), ("T", "X"), 1.0, False)
    assert view.fraction is None and view.percent == "" and view.detail == POST_DETAIL


def test_video_route_view_names_its_chips_and_idle_names_none():
    assert now_view(Progress("download", 0.0, None), ("T", "X"), 1.0, False).chips == CHIPS
    assert now_view(Progress("transcribe", 0.0, 9), ("T", "X"), 1.0, False).chips == CHIPS
    assert now_view(None, ("", ""), 1.0, False).chips == ()
    assert now_view(None, ("", ""), 1.0, True).chips == ()


def test_the_post_route_survives_a_byte_count_or_a_position_arriving_late():
    box = ProgressBox()
    report = step_reporter(box, FakeClock(1.0))
    report("details", None)
    box.set_bytes(5)
    box.set_progress(1.0, 2.0)
    assert box.get() == Progress("details", 1.0, None, route="post")


def test_link_typed_with_again_goes_back_from_needs_you_marked_again():
    line = new_line()
    item = line.seed_failed("https://a", "deleted", "You deleted this on 3 Nov: A talk")
    reply, _ = add_reply("https://a again ai", line, False, "")
    assert reply == Reply("plain", "Added as number 1, tags: ai. Its title shows once the download starts.")
    [back] = line.snapshot().waiting
    assert (back.id, back.again, back.topic) == (item.id, 1, "ai")


def test_again_without_a_topic_names_the_tags_the_link_kept():
    line = new_line()
    line.seed_failed("https://a", "deleted", "x", topic="motion, n8n")
    reply, _ = add_reply("https://a again", line, False, "")
    assert reply == Reply("plain", "Added as number 1, tags: motion, n8n. Its title shows once the download starts.")


# -- Task 12: the deleted refusal's reply, its File it anyway button, and the hand changes in the box ---------------


def _deleted_outcome(**changes) -> Outcome:
    from datetime import date

    base = dict(kind="deleted", note=None, message="You deleted this", title="How to tie a bowline knot",
                platform="youtube", url="https://youtu.be/abc123", topic="n8n", deleted_on=date(2026, 11, 3))
    return Outcome(**{**base, **changes})


def test_a_reply_carries_no_file_it_anyway_by_default():
    assert Reply("plain", "x").again is None
    assert Reply("ok", "Filed: A (TikTok)", Path("a.md")).again is None


def test_a_deleted_video_replies_with_its_date_title_and_site_and_the_button_to_file_it_anyway():
    from datetime import date

    box = ProgressBox()
    finished_reporter(box, today=lambda: date(2026, 11, 19))(_deleted_outcome())
    assert box.take_replies() == [Reply("plain", "You deleted this on 3 Nov: How to tie a bowline knot (YouTube).",
                                        again=("https://youtu.be/abc123", "n8n"))]
    assert box.get() is None  # the step on show is cleared like any other ending


@pytest.mark.parametrize("deleted_on, words", [
    ("2026-01-05", "5 Jan"), ("2026-12-31", "31 Dec"), ("2025-11-03", "3 Nov 2025"), ("2024-02-29", "29 Feb 2024"),
])
def test_the_date_has_its_year_only_when_it_is_not_this_year(deleted_on, words):
    from datetime import date

    box = ProgressBox()
    finished_reporter(box, today=lambda: date(2026, 11, 19))(_deleted_outcome(deleted_on=date.fromisoformat(deleted_on)))
    assert box.take_replies()[0].text == f"You deleted this on {words}: How to tie a bowline knot (YouTube)."


def test_the_site_in_a_deleted_reply_is_the_sites_name_and_other_for_the_rest():
    from datetime import date

    box = ProgressBox()
    report = finished_reporter(box, today=lambda: date(2026, 11, 19))
    for platform, site in (("tiktok", "TikTok"), ("x", "X"), ("other", "Other site")):
        report(_deleted_outcome(platform=platform))
        assert box.take_replies()[0].text.endswith(f"({site}).")


def test_the_reporters_default_clock_is_todays_date():
    from datetime import date

    box = ProgressBox()
    finished_reporter(box)(_deleted_outcome(deleted_on=date.today()))
    text = box.take_replies()[0].text
    assert text.startswith(f"You deleted this on {date.today().day} ") and str(date.today().year) not in text


def test_filed_and_duplicate_replies_carry_no_button():
    box = ProgressBox()
    report = finished_reporter(box)
    report(Outcome("filed", Path("a.md"), "Filed a.md", "A talk", "youtube"))
    report(Outcome("duplicate", Path("a.md"), "Already filed", "A talk", "youtube"))
    assert [r.again for r in box.take_replies()] == [None, None]


def test_a_refused_dropped_file_carries_its_file_to_the_button():
    from dataclasses import replace
    from datetime import date

    box = ProgressBox()
    outcome = replace(_deleted_outcome(), file_path="C:/v/talk.mp4")
    finished_reporter(box, today=lambda: date(2026, 11, 19))(outcome)
    [reply] = box.take_replies()
    assert (reply.again, reply.again_file) == (("https://youtu.be/abc123", "n8n"), "C:/v/talk.mp4")


def test_file_it_anyway_for_a_dropped_file_adds_the_file_again_marked_again():
    from study_transcriber.line import MemoryLine
    from study_transcriber.progress import file_anyway_reply

    line = MemoryLine()
    line.add("https://example.com/first", "")
    line.add("https://youtu.be/abc123", "")  # the plain link waiting too: the file is its own item
    reply = file_anyway_reply(line, "https://youtu.be/abc123", "n8n", file_path="C:/v/talk.mp4")
    assert reply == Reply("plain", "Added as number 3. It comes off the deleted list once it is filed.")
    added = line.snapshot().waiting[2]
    assert (added.url, added.topic, added.source, added.file_path, added.again) == (
        "https://youtu.be/abc123", "n8n", "file", "C:/v/talk.mp4", 1)
    assert added.file_id.startswith("file-") and len(added.file_id) == len("file-") + 12


def test_file_it_anyway_adds_the_link_marked_again_and_says_where_it_stands():
    from study_transcriber.line import MemoryLine
    from study_transcriber.progress import file_anyway_reply

    line = MemoryLine()
    line.add("https://example.com/first", "")
    reply = file_anyway_reply(line, "https://youtu.be/abc123", "n8n, python")
    assert reply == Reply("plain", "Added as number 2. It comes off the deleted list once it is filed.")
    second = line.snapshot().waiting[1]
    assert (second.url, second.topic, second.again) == ("https://youtu.be/abc123", "n8n, python", 1)


def test_file_it_anyway_for_a_link_already_waiting_marks_it_and_says_so_in_the_add_boxs_words():
    from study_transcriber.line import MemoryLine
    from study_transcriber.progress import file_anyway_reply

    line = MemoryLine()
    line.add("https://example.com/first", "")
    line.add("https://youtu.be/abc123", "")
    reply = file_anyway_reply(line, "https://youtu.be/abc123", "")
    assert reply == Reply("plain", "Already waiting as number 2: https://youtu.be/abc123")
    assert line.snapshot().waiting[1].again == 1  # it will be filed anyway


def test_file_it_anyway_for_a_link_running_now_says_so():
    from study_transcriber.line import MemoryLine
    from study_transcriber.progress import file_anyway_reply

    line = MemoryLine()
    line.add("https://youtu.be/abc123", "")
    line.next()
    assert file_anyway_reply(line, "https://youtu.be/abc123", "", "A talk") == Reply("plain", "Already running now: A talk")


def test_file_it_anyway_puts_a_failed_link_back_marked_again():
    from study_transcriber.line import MemoryLine
    from study_transcriber.progress import file_anyway_reply

    line = MemoryLine()
    line.add("https://youtu.be/abc123", "n8n")
    item = line.next()
    line.fail(item.id, "download", "Could not download that link.")
    reply = file_anyway_reply(line, "https://youtu.be/abc123", "n8n")
    assert reply.text == "Added as number 1. It comes off the deleted list once it is filed."
    assert line.snapshot().failed == [] and line.snapshot().waiting[0].again == 1


def test_the_box_keeps_the_hand_changes_the_worker_last_found():
    from study_transcriber.commit import HandChanges

    box = ProgressBox()
    assert box.hand_changes() is None  # the worker has not looked yet
    found = HandChanges(("youtube/a.md",), (("tiktok/b.md", "B"),), None)
    box.set_hand_changes(found)
    assert box.hand_changes() == found
    box.set_hand_changes(HandChanges((), (), None))
    assert box.hand_changes() == HandChanges((), (), None)  # nothing found now: the notices go


def test_a_scan_that_failed_leaves_what_was_shown_as_it_was():
    from study_transcriber.commit import HandChanges

    box = ProgressBox()
    found = HandChanges(("youtube/a.md",), (), None)
    box.set_hand_changes(found)
    box.set_hand_changes(HandChanges((), (), "git status failed"))
    assert box.hand_changes() == found
    fresh = ProgressBox()
    fresh.set_hand_changes(HandChanges((), (), "git status failed"))
    assert fresh.hand_changes() is None


def test_the_box_keeps_whether_the_deleted_list_could_be_read():
    box = ProgressBox()
    assert box.deleted_list_problem() is False
    box.set_deleted_list_problem("not a list")
    assert box.deleted_list_problem() is True
    box.set_deleted_list_problem(None)
    assert box.deleted_list_problem() is False

# -- Task 10: a video file in place of a link --------------------------------------------------------------------

COPY_WORDS = "The file is copied when its turn comes; yours is never moved."
FILE_CHIPS = ("TRANSCRIBE", "FILE")


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "Course week 3.mp4"
    path.write_bytes(b"x")
    return path


def test_file_without_a_link_is_added_and_says_it_goes_under_other(video):
    line = new_line()
    reply, action = add_reply(f'"{video}"', line, False, "")
    assert (reply, action) == (Reply("plain", "Added as number 1: Course week 3.mp4. No link, so it is filed under "
                                              f"other. {COPY_WORDS}"), None)
    [(verb, url, topic, source, path, file_id, again)] = line.calls
    assert (verb, url, topic, source, path, again) == ("add", "", "", "file", str(video), False)
    assert re.fullmatch(r"file-[0-9a-f]{12}", file_id)


def test_file_with_a_link_says_which_site_and_keeps_the_tags(video):
    line = new_line()
    reply, _ = add_reply(f'"{video}" https://www.facebook.com/watch/?v=1 Error handling, AI', line, False, "")
    assert reply == Reply("plain", f"Added as number 1: Course week 3.mp4, with its Facebook link. {COPY_WORDS}")
    assert line.calls[0][1:5] == ("https://www.facebook.com/watch/?v=1", "error handling, ai", "file", str(video))


@pytest.mark.parametrize("link, words", [
    ("https://youtu.be/abc", "its YouTube link"), ("https://x.com/a/status/1", "its X link"),
    ("https://example.org/v/1", "its link"),
])
def test_a_file_reply_names_the_links_site_or_just_says_link(video, link, words):
    reply, _ = add_reply(f'"{video}" {link}', new_line(), False, "")
    assert reply.text == f"Added as number 1: Course week 3.mp4, with {words}. {COPY_WORDS}"


def test_file_added_while_a_problem_blocks_starts_once_it_is_fixed(video):
    line = new_line()
    reply, _ = add_reply(f'"{video}"', line, True, "")
    assert reply == Reply("plain", "Added as number 1: Course week 3.mp4. It starts once the problem is fixed.")
    assert len(line.snapshot().waiting) == 1  # kept, not refused


def test_a_folder_is_refused_at_once_and_nothing_is_added(tmp_path):
    folder = tmp_path / "Videos"
    folder.mkdir()
    line = new_line()
    for text in (f'"{folder}"', f'"{folder}\\"', f'"{folder}" https://youtu.be/abc ai'):
        assert add_reply(text, line, False, "") == (Reply("bad", "Drop one video or audio file, not a folder."), None)
    assert line.calls == []


def test_a_file_that_is_not_there_is_refused_with_its_own_words(tmp_path):
    line = new_line()
    reply, _ = add_reply(f'"{tmp_path / "gone.mp4"}"', line, False, "")
    assert reply == Reply("bad", "File not found: check the location and try again.")
    assert line.calls == []


@pytest.mark.parametrize("path", ["\\\\server\\share\\a.mp4", "//server/share/a.mp4", "\\\\?\\C:\\a.mp4"])
def test_a_network_path_is_refused_as_text_before_any_disk_call(path, monkeypatch):
    def touched(self, *args, **kwargs):
        raise AssertionError(f"the disk was asked about {self}")

    for name in ("is_dir", "is_file", "exists"):
        monkeypatch.setattr(Path, name, touched)
    line = new_line()
    reply, action = add_reply(f'"{path}" https://a.example/1 ai', line, False, "")
    assert (reply, action) == (Reply("bad", "That file is on a network drive. Copy it to this laptop first, then "
                                            "drop it."), None)
    assert line.calls == []


def test_a_relative_path_is_refused_with_how_to_write_it():
    line = new_line()
    reply, _ = add_reply('"Videos\\talk.mp4"', line, False, "")
    assert reply == Reply("bad", "Not added: use the file's full location, like C:\\Videos\\talk.mp4.")
    assert line.calls == []


def test_the_same_file_added_twice_is_two_items_with_their_own_ids(video):
    line = new_line()
    first, _ = add_reply(f'"{video}"', line, False, "")
    second, _ = add_reply(f'"{video}"', line, False, "")
    assert first.text.startswith("Added as number 1:") and second.text.startswith("Added as number 2:")
    ids = [item.file_id for item in line.snapshot().waiting]
    assert len(set(ids)) == 2


def test_a_files_number_is_found_by_its_own_id_not_by_the_link_it_shares(video):
    line = new_line()
    line.seed("https://a.example/1")
    first, _ = add_reply(f'"{video}" https://a.example/1', line, False, "")  # the file shares the link of waiting #1
    assert first.text.startswith("Added as number 2:")
    reply, _ = add_reply("https://a.example/9", line, False, "")
    assert reply.text.startswith("Added as number 3.")
    line2 = new_line()
    add_reply(f'"{video}" https://a.example/1', line2, False, "")  # a file first ...
    reply, _ = add_reply("https://a.example/1", line2, False, "")  # ... then the link itself: its own row
    assert reply.text.startswith("Added as number 2.") and len(line2.snapshot().waiting) == 2


def test_a_link_pasted_again_finds_the_link_row_not_a_file_row_with_the_same_link(video):
    line = new_line()
    add_reply(f'"{video}" https://a.example/1', line, False, "")
    add_reply("https://a.example/1", line, False, "")
    reply, _ = add_reply("https://a.example/1", line, False, "")
    assert reply.text == "Already waiting as number 2: https://a.example/1"


def test_row_title_of_a_file_is_its_name_with_the_extension():
    item = SimpleNamespace(title="A talk", url="https://youtu.be/abc", file_path="C:\\Users\\you\\Videos\\Course week 3.mp4")
    assert row_title(item) == "Course week 3.mp4"
    assert row_title(SimpleNamespace(title="", url="", file_path="\\\\server\\share\\a b.mkv")) == "a b.mkv"
    assert row_title(SimpleNamespace(title="", url="https://www.x.example/a", file_path=None)) == "x.example/a"


@pytest.mark.parametrize("url, topic, platform, words", [
    ("https://www.facebook.com/watch/?v=1", "", "", "Facebook link · your file"),
    ("https://www.facebook.com/watch/?v=1", "AI, n8n", "", "Facebook link · your file · ai, n8n"),
    ("", "", "", "no link, filed under other · your file"),
    ("", "python", "", "no link, filed under other · your file · python"),
    ("https://example.org/v", "", "", "Link · your file"),
    ("https://example.org/v", "", "other", "Link · your file"),
    ("https://example.org/v", "", "youtube", "YouTube link · your file"),  # the site once the details said so
])
def test_row_sub_of_a_file(url, topic, platform, words):
    item = SimpleNamespace(url=url, topic=topic, platform=platform, file_path="C:\\a.mp4", again=0)
    assert row_sub(item) == words


@pytest.mark.parametrize("platform, url, topic, words", [
    ("", "https://www.tiktok.com/a", "", "TikTok · filed again on purpose"),
    ("youtube", "https://x.example/", "AI tools", "YouTube · filed again on purpose · ai-tools"),
    ("", "https://x.example/", "", "Other site · filed again on purpose"),
])
def test_row_sub_of_a_link_marked_again(platform, url, topic, words):
    assert row_sub(SimpleNamespace(url=url, topic=topic, platform=platform, file_path=None, again=1)) == words


def test_row_sub_of_a_plain_link_is_unchanged_by_the_new_fields():
    item = SimpleNamespace(url="https://www.tiktok.com/a", topic="python", platform="", file_path=None, again=0)
    assert row_sub(item) == "TikTok · python"


@pytest.mark.parametrize("platform, url, topic, words", [
    ("", "https://www.tiktok.com/a", "", "TikTok · from your phone"),
    ("", "https://www.tiktok.com/a", "python, n8n", "TikTok · from your phone · python, n8n"),
    ("youtube", "https://x.example/", "", "YouTube · from your phone"),  # the site once the details said so
    ("", "https://x.example/", "", "Other site · from your phone"),
])
def test_row_sub_of_a_link_from_the_phone_says_so(platform, url, topic, words):
    item = SimpleNamespace(url=url, topic=topic, platform=platform, file_path=None, again=0, source="phone")
    assert row_sub(item) == words


@pytest.mark.parametrize("platform, url, topic, words", [
    ("", "https://www.tiktok.com/a", "", "TikTok · from a command"),
    ("", "https://www.tiktok.com/a", "python, n8n", "TikTok · from a command · python, n8n"),
    ("youtube", "https://x.example/", "", "YouTube · from a command"),  # the site once the details said so
    ("", "https://x.example/", "", "Other site · from a command"),
])
def test_from_a_command_label(platform, url, topic, words):
    item = SimpleNamespace(url=url, topic=topic, platform=platform, file_path=None, again=0, source="command")
    assert row_sub(item) == words


def test_from_a_command_label_keeps_the_again_words_and_never_marks_a_file():
    link = SimpleNamespace(url="https://www.tiktok.com/a", topic="python", platform="", file_path=None, again=1,
                           source="command")
    # A command can add a link marked again (``<link> again``), which the phone cannot: both facts are said.
    assert row_sub(link) == "TikTok · from a command · filed again on purpose · python"
    file = SimpleNamespace(url="https://www.tiktok.com/a", topic="", platform="", file_path="C:\\a.mp4", again=0,
                           source="command")
    assert row_sub(file) == "TikTok link · your file"


@pytest.mark.parametrize("source", ["paste", "file", ""])
def test_row_sub_of_a_pasted_or_other_link_has_no_source_word(source):
    item = SimpleNamespace(url="https://www.tiktok.com/a", topic="python", platform="", file_path=None, again=0, source=source)
    assert row_sub(item) == "TikTok · python"


def test_row_sub_of_a_file_never_says_phone():
    item = SimpleNamespace(url="https://www.tiktok.com/a", topic="", platform="", file_path="C:\\a.mp4", again=0, source="phone")
    assert row_sub(item) == "TikTok link · your file"


def test_remove_reply_for_a_file_names_the_file_not_an_empty_link():
    line = new_line()
    item = line.seed("", file_path="C:\\Users\\you\\Videos\\Course week 3.mp4", source="file")
    assert remove_reply(line, item.id) == Reply("plain", "Removed: Course week 3.mp4. Drop it again to put it back.")


def test_retry_reply_names_a_file_by_its_file_name():
    line = new_line()
    item = line.seed_failed("", "transcribe", "x", file_path="C:\\Videos\\talk.mp4", source="file")
    assert retry_reply(line, item.id) == Reply("plain", "Back in the line: talk.mp4")


def test_the_host_table_lives_in_links_and_site_for_uses_it():
    from study_transcriber import links

    assert not hasattr(progress, "_HOST_PLATFORMS")
    assert links.platform_for_host("https://fb.watch/x") == "facebook"
    assert site_for(SimpleNamespace(platform="", url="https://fb.watch/x")) == "Facebook"


def test_chips_exist_for_the_file_route():
    assert CHIPS_FOR["file"] == FILE_CHIPS and CHIPS_FOR["video"] == CHIPS and CHIPS_FOR["post"] == ("GET POST", "FILE")


def test_the_file_step_puts_the_link_on_the_file_route_and_details_keeps_it_off_the_post_route():
    box = ProgressBox()
    clock = FakeClock(1.0)
    report = step_reporter(box, clock)
    report("file", None)  # the worker's first word for a file: the route, before any real step
    assert box.get() == Progress("transcribe", 1.0, None, route="file")
    clock.t = 3.0
    report("details", None)
    assert box.get() == Progress("details", 1.0, None, route="file")  # details and transcribe are one chip, one clock
    clock.t = 4.0
    report("transcribe", None)
    report("transcribe", 84)
    assert box.get() == Progress("transcribe", 1.0, 84, route="file")
    clock.t = 9.0
    report("check", None)
    assert box.get() == Progress("check", 9.0, None, route="file")
    clock.t = 11.0
    report("write", None)
    assert box.get() == Progress("write", 9.0, None, route="file")


def test_the_file_route_ends_with_the_link_and_the_next_link_starts_on_video():
    box = ProgressBox()
    report = step_reporter(box, FakeClock(1.0))
    report("file", None)
    report("write", None)
    finished_reporter(box)(None)
    assert box.get() is None
    report("download", None)
    assert box.get().route == "video"
    finished_reporter(box)(Outcome("filed", Path("other/a.md"), "Filed other/a.md", "A", "other", ()))
    report("details", None)
    assert box.get().route == "post"  # details on a link alone is still the post route


def test_the_file_route_survives_a_late_byte_count_and_takes_the_engines_position():
    box = ProgressBox()
    report = step_reporter(box, FakeClock(1.0))
    report("file", None)
    box.set_bytes(5)
    assert box.get().downloaded_bytes is None
    report("transcribe", 100)
    box.set_progress(25.0, 100.0)
    assert box.get() == Progress("transcribe", 1.0, 100, None, 25.0, 100.0, route="file")


def test_file_route_view_transcribe_chip():
    view = now_view(Progress("transcribe", 10.0, 100, None, 25.0, 100.0, route="file"), ("Course week 3", "Other site"),
                    13.0, False)
    assert view == NowView(0, "transcribe · 0:03", "Other site", "Course week 3", "at 0:25 of 1:40", 0.25, "25%",
                           FILE_CHIPS)
    view = now_view(Progress("transcribe", 10.0, None, route="file"), ("T", "X"), 11.0, False)
    assert (view.active, view.detail, view.fraction) == (0, "getting ready", None)


def test_file_route_view_details_step_lights_the_transcribe_chip():
    view = now_view(Progress("details", 10.0, None, route="file"), ("", ""), 12.0, False)
    assert view == NowView(0, "transcribe · 0:02", "", "", "looking up the link's details", None, "", FILE_CHIPS)


@pytest.mark.parametrize("step", ["check", "write"])
def test_file_route_view_file_chip(step):
    view = now_view(Progress(step, 10.0, 84, None, 40.0, 80.0, route="file"), ("T", "X"), 11.0, False)
    assert view == NowView(1, "file · 0:01", "X", "T", "checking and writing the note", None, "", FILE_CHIPS)


def test_file_note_on_a_failed_row_whose_link_has_a_file_in_the_line():
    line = new_line()
    failed = line.seed_failed("https://a.example/1", "download", "Gone.")
    line.seed("https://other.example/x")
    line.seed("https://a.example/1", file_path="C:\\a.mp4", source="file")
    now = board(line.snapshot())
    assert progress.file_note(failed, now, None) == (
        "Your file is in the line as number 2; this leaves once it is filed.")


def test_file_note_says_running_now_while_the_file_runs():
    line = new_line()
    failed = line.seed_failed("https://a.example/1", "download", "Gone.")
    running = line.seed("https://a.example/1", file_path="C:\\a.mp4", source="file")
    line.next_specific(running.id)
    snapshot = line.snapshot()
    assert progress.file_note(failed, board(snapshot), snapshot.current) == (
        "Your file is running now; this leaves once it is filed.")


def test_file_note_is_empty_without_a_file_for_that_link():
    line = new_line()
    failed = line.seed_failed("https://a.example/1", "download", "Gone.")
    line.seed("https://a.example/1")  # a link row, not a file
    line.seed("https://a.example/2", file_path="C:\\a.mp4", source="file")  # another link's file
    line.seed("", file_path="C:\\b.mp4", source="file")  # a file with no link
    snapshot = line.snapshot()
    assert progress.file_note(failed, board(snapshot), snapshot.current) == ""
    nolink = line.seed_failed("", "download", "x")
    assert progress.file_note(nolink, board(line.snapshot()), None) == ""  # an empty link matches no file


def test_file_note_counts_only_waiting_files_by_their_place_among_all_waiting_rows():
    line = new_line()
    failed = line.seed_failed("https://a.example/1", "download", "Gone.")
    for n in range(3):
        line.seed(f"https://other.example/{n}")
    line.seed("https://a.example/1", file_path="C:\\a.mp4", source="file")
    assert progress.file_note(failed, board(line.snapshot()), None).startswith("Your file is in the line as number 4;")
