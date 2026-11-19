"""What the worker hands the window, and the pure functions that turn it into words (``progress.py``)."""

import threading
from pathlib import Path

import pytest

from study_transcriber import progress
from study_transcriber.line import MemoryLine
from study_transcriber.progress import (
    CHIPS, CHIPS_FOR, IDLE, IDLE_BLOCKED, Filed, NowView, Progress, ProgressBox, Reply, add_reply, age_text, blocks,
    clock_text, failed_reporter, finished_reporter, info_reporter, now_view, site_name, step_reporter,
)
from study_transcriber.worker import Outcome


class FakeClock:
    def __init__(self, t=0.0): self.t = t
    def __call__(self): return self.t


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


def test_the_box_holds_the_backup_count_and_words_it():
    box = ProgressBox()
    assert box.backup_notice() == ""
    box.set_backup(3)
    assert box.backup_notice() == "backup pending: 3 commits"
    box.set_backup(1)
    assert box.backup_notice() == "backup pending: 1 commit"
    box.set_backup(0)
    assert box.backup_notice() == ""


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


def test_filed_list_is_newest_first():
    box = ProgressBox()
    first = Filed("a", "YouTube", ("x",), Path("a.md"), 1.0)
    second = Filed("b", "TikTok", (), Path("b.md"), 2.0)
    box.add_filed(first)
    box.add_filed(second)
    assert box.filed() == [second, first]
    box.filed().clear()  # a copy: the box's own list is not reachable
    assert box.filed() == [second, first]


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


def test_a_filed_link_clears_the_step_adds_to_filed_and_replies_ok_with_open_note(monkeypatch):
    box = ProgressBox()
    box.set(Progress("write", 0.0, None))
    box.set_info("A talk", "youtube")
    monkeypatch.setattr(progress.time, "time", lambda: 1234.5)
    note = Path("youtube/x.md")
    finished_reporter(box)(Outcome("filed", note, "Filed youtube/x.md", "A talk", "youtube", ("python", "n8n")))
    assert box.get() is None and box.info() == ("", "")
    assert box.filed() == [Filed("A talk", "YouTube", ("python", "n8n"), note, 1234.5)]
    assert box.take_replies() == [Reply("ok", "Filed: A talk (YouTube)", note)]


def test_already_filed_reply_has_open_note():
    box = ProgressBox()
    note = Path("tiktok/x.md")
    finished_reporter(box)(Outcome("duplicate", note, "Already filed as tiktok/x.md", "A clip", "tiktok"))
    assert box.filed() == []
    assert box.take_replies() == [Reply("plain", "Already filed: A clip (TikTok)", note)]


def test_a_failure_clears_the_step_and_adds_no_reply():
    box = ProgressBox()
    box.set(Progress("download", 0.0, None))
    finished_reporter(box)(None)
    assert box.get() is None and box.take_replies() == [] and box.filed() == []


def test_failed_reporter_words_the_reply_bad_with_the_retry_hint():
    box = ProgressBox()
    failed_reporter(box)("https://a", "download", "Could not download that link.")
    assert box.take_replies() == [Reply("bad", "Not filed (download): Could not download that link. "
                                               "Type retry to try it again.")]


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


@pytest.mark.parametrize("step", ["check", "write", "something-else"])
def test_file_chip_view(step):
    view = now_view(Progress(step, 5.0, None), ("T", "X"), 70.0, False)
    assert view == NowView(2, "file · 1:05", "X", "T", "checking and writing the note", None, "", CHIPS)


def test_now_view_blocked_does_not_change_a_running_view():
    view = now_view(Progress("download", 0.0, None), ("T", "X"), 1.0, True)
    assert view.detail == "0.0 MB so far"


# -- the add box ---------------------------------------------------------------------------------


def test_blank_says_paste_a_link_first():
    assert add_reply("", MemoryLine(), False, "") == (Reply("plain", "Paste a link first."), None)
    assert add_reply("   ", MemoryLine(), False, "") == (Reply("plain", "Paste a link first."), None)


def test_add_box_refuses_non_link():
    line = MemoryLine()
    assert add_reply("hello there", line, False, "") == (Reply("bad", "That isn't a link or a video file."), None)
    assert line.snapshot().waiting == []


def test_other_refusals_say_why():
    line = MemoryLine()
    assert add_reply("https://a -topic", line, False, "") == (Reply("bad", "Not added: the topic starts with a dash."), None)
    assert add_reply("https://a x://y", line, False, "") == (Reply("bad", "Not added: the topic looks like a link."), None)
    assert line.snapshot().waiting == []


def test_add_box_adds_and_replies_number():
    line = MemoryLine()
    assert add_reply("https://a Python, n8n", line, False, "") == (
        Reply("plain", "Added as number 1, tags: python, n8n. Its title shows once the download starts."), None)
    assert add_reply("https://b", line, False, "") == (
        Reply("plain", "Added as number 2. Its title shows once the download starts."), None)
    assert [i.url for i in line.snapshot().waiting] == ["https://a", "https://b"]
    assert line.snapshot().waiting[0].topic == "python, n8n"


def test_added_tags_are_the_notes_tags():
    line = MemoryLine()
    reply, _ = add_reply("https://a C++ , AI tools", line, False, "")
    assert reply.text == "Added as number 1, tags: cplusplus, ai-tools. Its title shows once the download starts."


def test_added_while_blocked_is_kept_with_the_blocked_words():
    line = MemoryLine()
    reply, action = add_reply("https://a Python", line, True, "")
    assert (reply, action) == (Reply("plain", "Added as number 1. It starts once the problem is fixed."), None)
    assert [i.url for i in line.snapshot().waiting] == ["https://a"]


def test_the_number_counts_from_the_place_in_waiting_not_the_id():
    line = MemoryLine()
    line.add("https://old", "")
    line.next()  # running: not waiting
    reply, _ = add_reply("https://a", line, False, "")
    assert reply.text.startswith("Added as number 1.")
    reply, _ = add_reply("https://b", line, False, "")
    assert reply.text.startswith("Added as number 2.")


def test_requeued_a_failed_link_pasted_again():
    line = MemoryLine()
    line.add("https://a", "")
    line.fail(line.next().id, "download", "x")
    line.add("https://b", "")
    reply, _ = add_reply("https://a", line, False, "")
    assert reply == Reply("plain", "Put back in the line as number 2.")
    assert [i.url for i in line.snapshot().waiting] == ["https://b", "https://a"]


def test_already_running_and_already_waiting():
    line = MemoryLine()
    line.add("https://run", "")
    line.add("https://wait1", "")
    line.add("https://wait2", "")
    line.next()
    assert add_reply("https://run", line, False, "A talk")[0] == Reply("plain", "Already running now: A talk")
    assert add_reply("https://run", line, False, "")[0] == Reply("plain", "Already running now: https://run")
    assert add_reply("https://wait2", line, False, "A talk")[0] == Reply("plain", "Already waiting as number 2: https://wait2")
    assert add_reply("https://wait1", line, False, "")[0] == Reply("plain", "Already waiting as number 1: https://wait1")


def test_a_link_the_worker_took_before_the_snapshot_is_number_one():
    class Racing(MemoryLine):
        def snapshot(self):  # the worker took the only waiting link between add and snapshot
            self.next()
            return super().snapshot()

    line = Racing()
    reply, _ = add_reply("https://a", line, False, "")
    assert reply.text.startswith("Added as number 1")


def test_commands_still_work_until_the_buttons_replace_them():
    line = MemoryLine()
    line.add("https://a", "")
    line.fail(line.next().id, "download", "x")
    assert add_reply("retry", line, False, "") == (Reply("plain", "Put 1 failed link(s) back in the line"), None)
    line.fail(line.next().id, "download", "x")
    assert add_reply("clear", line, False, "") == (Reply("plain", "Cleared 1 failed link(s)"), None)
    assert add_reply("quit", line, False, "") == (None, "quit")


def test_a_command_works_while_blocked():
    assert add_reply("quit", MemoryLine(), True, "") == (None, "quit")


# -- written X posts: the chips on the post route -------------------------------------------------------------

POST_DETAIL = "Text as given by X's embed; may be cut short."


def test_chips_for_each_route():
    assert CHIPS == ("DOWNLOAD", "TRANSCRIBE", "FILE")  # unchanged
    assert CHIPS_FOR == {"video": CHIPS, "post": ("GET POST", "FILE")}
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
