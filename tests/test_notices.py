"""What happened since the window was last opened, and the notices with their fixes: pure functions, no window."""

import time
from pathlib import Path

import pytest

from study_transcriber import captions, download, notices
from study_transcriber.commit import BackupState
from study_transcriber.notices import ERROR_NOTE, LastOpen, Notice, Since

MON_2140 = time.mktime((2026, 11, 16, 21, 40, 0, 0, 0, -1))  # local time; 16 Nov 2026 is a Monday
THU_NOON = time.mktime((2026, 11, 19, 12, 0, 0, 0, 0, -1))
REPO = Path(r"C:\Users\someone\projects\transcripts")


class MetaLine:
    """The parts of the line these functions read: the meta values and the filed count."""

    def __init__(self, filed_at=()) -> None:
        self.meta: dict[str, str] = {}
        self.filed_at = list(filed_at)
        self.asked: list[float] = []

    def meta_get(self, key: str) -> str | None:
        return self.meta.get(key)

    def meta_set(self, key: str, value: str) -> None:
        self.meta[key] = value

    def filed_since(self, at: float) -> int:
        self.asked.append(at)
        return sum(1 for t in self.filed_at if t >= at)


# ---- the last open, and whether it ended cleanly -------------------------------------------------------------------

def test_a_first_open_has_no_last_time_and_marks_this_one():
    line = MetaLine()
    assert notices.read_last_open(line, THU_NOON) == LastOpen(None, "", THU_NOON)
    assert float(line.meta["last_opened_at"]) == THU_NOON and line.meta["closed_cleanly"] == "0"


def test_closed_unexpectedly_said():
    line = MetaLine()
    line.meta = {"last_opened_at": str(MON_2140), "closed_cleanly": "1"}
    assert notices.read_last_open(line, THU_NOON) == LastOpen(MON_2140, "cleanly", THU_NOON)
    # This open cleared the mark, so a crash now (no clean close) is said at the next open.
    later = notices.read_last_open(line, THU_NOON + 60)
    assert later == LastOpen(THU_NOON, "unexpectedly", THU_NOON + 60)
    assert notices.since_tip(later, THU_NOON + 60) == "Since you last opened it (Thu 12:00 · closed unexpectedly)"
    since = notices.count_since(later, MetaLine(), 0, 0, 0, BackupState("unknown"))
    assert notices.narrow_words(since, later, THU_NOON + 60)[0] == "SINCE Thu 12:00 · closed unexpectedly"


def test_a_clean_close_is_marked():
    line = MetaLine()
    notices.read_last_open(line, THU_NOON)
    notices.mark_closed_cleanly(line)
    assert line.meta["closed_cleanly"] == "1"
    assert notices.read_last_open(line, THU_NOON + 60).closed == "cleanly"


@pytest.mark.parametrize("stored", ["rubbish", "", "nan", "inf", "-5", "0", str(THU_NOON + 3600)])
def test_a_last_open_that_cannot_be_used_counts_as_a_first_open(stored):
    line = MetaLine()
    line.meta = {"last_opened_at": stored, "closed_cleanly": "1"}  # a time in the future is a clock that moved
    assert notices.read_last_open(line, THU_NOON) == LastOpen(None, "", THU_NOON)


# ---- the counts --------------------------------------------------------------------------------------------------

def test_since_counts_from_last_open():
    line = MetaLine(filed_at=[MON_2140 - 60, MON_2140 + 60, THU_NOON - 10])
    last = LastOpen(MON_2140, "cleanly", THU_NOON)
    since = notices.count_since(last, line, waiting=2, failed=1, errors=0, backup=BackupState("up_to_date"))
    assert since == Since(MON_2140, "cleanly", None, 2, 1, 2, BackupState("up_to_date"))
    assert line.asked == [MON_2140]
    first = notices.count_since(LastOpen(None, "", THU_NOON), line, 0, 0, 0, BackupState("unknown"))
    assert first.filed == 0 and line.asked[-1] == THU_NOON  # a first open counts from this open
    assert notices.count_since(last, line, 0, 1, errors=2, backup=BackupState("unknown")).need_you == 3


def test_time_words():
    assert notices.time_words(MON_2140, THU_NOON) == "Mon 21:40"
    assert notices.time_words(THU_NOON - 3600, THU_NOON) == "Thu 11:00"
    assert notices.time_words(time.mktime((2026, 11, 3, 9, 5, 0, 0, 0, -1)), THU_NOON) == "3 Nov 09:05"


def test_the_tip_says_since_when():
    assert notices.since_tip(LastOpen(MON_2140, "cleanly", THU_NOON), THU_NOON) == \
        "Since you last opened it (Mon 21:40)"
    assert notices.since_tip(LastOpen(None, "", THU_NOON), THU_NOON) == "Since you opened it (Thu 12:00)"


def test_count_chips_in_order_with_need_you_in_danger_only_above_zero():
    since = Since(MON_2140, "cleanly", None, 5, 1, 2, BackupState("up_to_date"))
    assert notices.count_chips(since) == [("filed", "5", "filed", False), ("needYou", "1", "need you", True),
                                          ("waiting", "2", "waiting", False)]
    phone = Since(MON_2140, "cleanly", 7, 0, 0, 0, BackupState("up_to_date"))
    assert notices.count_chips(phone) == [("phone", "7", "from phone", False), ("filed", "0", "filed", False),
                                          ("needYou", "0", "need you", False), ("waiting", "0", "waiting", False)]


@pytest.mark.parametrize("state, chip", [
    (BackupState("up_to_date"), ("tick", "Backed up", "Backup up to date")),
    (BackupState("after_line"), ("clock", "Backup after the line", "Backup goes out when the line empties")),
    (BackupState("pushing", notes=2), ("dot", "Backing up: 2", "Backup pending: 2, going out now")),
    (BackupState("pushing"), ("dot", "Backing up", "Backup going out now")),
    (BackupState("pending", notes=3), ("dot", "Backup pending: 3", "Backup pending: 3 notes wait")),
    (BackupState("needs_you", notes=1, reason="refused"), ("dot", "Backup pending: 1", "Backup pending: 1 note waits")),
    (BackupState("paused", reason="merge"), ("dot", "Backup paused",
                                             "Backup paused: nothing is committed until the merge is finished")),
    (BackupState("paused", reason="branch", detail="x"), ("dot", "Backup paused",
                                                          "Backup paused: nothing is committed until the repo is "
                                                          "back on main")),
])
def test_the_backup_chip_for_each_state(state, chip):
    assert notices.backup_chip(state) == chip


@pytest.mark.parametrize("state", ["unknown", "off"])
def test_no_backup_chip_when_there_is_no_backup_to_show(state):
    assert notices.backup_chip(BackupState(state)) is None


def test_the_narrow_counts_line():
    last = LastOpen(MON_2140, "cleanly", THU_NOON)
    since = Since(MON_2140, "cleanly", 7, 5, 1, 2, BackupState("up_to_date"))
    assert notices.narrow_words(since, last, THU_NOON) == (
        "SINCE Mon 21:40", "1 needs you", "· 2 waiting · 7 from phone · 5 filed", "Backup up to date")
    two = Since(MON_2140, "cleanly", None, 0, 2, 0, BackupState("unknown"))
    assert notices.narrow_words(two, last, THU_NOON) == ("SINCE Mon 21:40", "2 need you", "· 0 waiting · 0 filed", "")


# ---- the notices -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("state", ["unknown", "off", "up_to_date", "after_line", "pushing"])
def test_a_backup_that_is_going_well_has_no_notice(state):
    assert notices.backup_notice(BackupState(state, notes=2), REPO) is None


def test_backup_states_become_notices():
    offline = notices.backup_notice(BackupState("pending", notes=3), REPO)
    assert offline == Notice("WARN", "backup", "3 notes wait. Can't reach GitHub; trying again after the next batch.",
                             "Try now", "backup_now", title="Backup pending")
    assert not offline.stacked  # one button: the one-line form
    one = notices.backup_notice(BackupState("pending", notes=1), REPO)
    assert one.text.startswith("1 note waits. ")
    refused = notices.backup_notice(BackupState("needs_you", notes=3, reason="refused"), REPO)
    assert (refused.level, refused.key, refused.title) == ("WARN", "backup", "Backup pending")
    assert refused.text.startswith("3 notes wait. GitHub did not accept the push")
    assert (refused.fix_label, refused.fix) == ("Try now", "backup_now") and refused.stacked
    assert str(REPO) in refused.steps[0] and any("how-to.md" in step for step in refused.steps)
    nothing_counted = notices.backup_notice(BackupState("pending"), REPO)  # a new repo: its first commit holds no note
    assert nothing_counted.text == "Can't reach GitHub; trying again after the next batch."
    assert notices.backup_chip(BackupState("needs_you", reason="no_origin")) == ("dot", "Backup pending",
                                                                                 "Backup pending")
    no_origin = notices.backup_notice(BackupState("needs_you", notes=2, reason="no_origin"), REPO)
    assert "no 'origin'" in no_origin.text and no_origin.steps
    address = notices.backup_notice(BackupState("needs_you", notes=2, reason="address"), REPO)
    assert "TRANSCRIPTS_REMOTE" in address.text and address.steps


def test_backup_paused_during_merge():
    merge = notices.backup_notice(BackupState("paused", reason="merge"), REPO)
    assert (merge.level, merge.key, merge.title) == ("WARN", "backup", "Backup paused")
    assert merge.text == ("The transcripts repo is in the middle of a merge, so nothing is committed until it is "
                          "finished. Notes are safe on disk.")
    assert (merge.fix_label, merge.fix) == ("Check again", "backup_now") and merge.steps
    rebase = notices.backup_notice(BackupState("paused", reason="rebase"), REPO)
    assert "in the middle of a rebase" in rebase.text
    branch = notices.backup_notice(BackupState("paused", reason="branch", detail="scratch"), REPO)
    assert branch.text == ("The transcripts repo is on branch 'scratch', not 'main', so nothing is committed until "
                           "it is back on main. Notes are safe on disk.")
    detached = notices.backup_notice(BackupState("paused", reason="branch"), REPO)
    assert detached.text.startswith("The transcripts repo is not on a branch, so nothing is committed")


def test_unstoppable_run_notice():
    assert notices.stuck_notice() == Notice(
        "ERROR", "stuck", "The stuck run could not be stopped. Close this window and open it again; if links still "
        "fail, restart the laptop.", "Dismiss", "dismiss", title="Stuck run")


def test_a_run_that_could_not_be_stopped_is_recognised_by_its_own_words():
    assert notices.is_unstoppable(f"{captions.UNSTOPPABLE_MESSAGE} The audio is kept for a retry.")
    assert notices.is_unstoppable(download.UNSTOPPABLE_MESSAGE)
    assert not notices.is_unstoppable("No new data for 5 minutes, so the download was stopped.")


def test_start_up_problems_have_titles_steps_and_check_again(tmp_path):
    found = notices.startup_notices(
        None, ["FFmpeg is not installed.", "FFprobe is not installed.", r"yt-dlp was not found at C:\tools\yt-dlp.exe.",
               "The speech engine is not set up. Run the engine setup.", r"The transcripts folder was not found at C:\t.",
               r"The transcripts folder at C:\t is not a git repository.", "Something new went wrong."],
        ["YouTube links may fail: Deno is not installed"], ["Recovered one link."])
    assert [n.level for n in found] == ["INFO", "WARN"] + ["ERROR"] * 7  # the blocking ones last, as before
    by_key = {n.key: n for n in found}
    assert len(by_key) == len(found)
    ffmpeg = by_key["check:ffmpeg"]
    assert (ffmpeg.title, ffmpeg.text) == ("FFmpeg is not installed", "It reads the sound out of each video.")
    assert (ffmpeg.fix_label, ffmpeg.fix, ffmpeg.note) == ("Check again", "check_again", ERROR_NOTE)
    assert ffmpeg.steps and ffmpeg.stacked
    assert by_key["check:ffprobe"].title == "FFprobe is not installed"
    ytdlp = by_key["check:ytdlp"]
    assert (ytdlp.title, ytdlp.text) == ("yt-dlp was not found", r"at C:\tools\yt-dlp.exe.")
    assert any(r"C:\tools\yt-dlp.exe" in step for step in ytdlp.steps)
    engine = by_key["check:engine"]
    assert engine.title == "The speech engine needs setting up"
    assert any("python -m study_transcriber.engine_setup" in step for step in engine.steps)
    folder = by_key["check:repo"]
    assert (folder.title, folder.text) == ("The transcripts folder was not found",
                                           r"at C:\t. If you moved it, set the new place in settings.env "
                                           "(TRANSCRIPTS_PATH).")
    assert (folder.other_label, folder.other) == ("Open settings file", "open_settings")
    other_repo = next(n for n in found if n.text == r"The transcripts folder at C:\t is not a git repository.")
    assert other_repo.title == "The transcripts folder can't be used" and other_repo.key.startswith("check:")
    unknown = next(n for n in found if n.text == "Something new went wrong.")
    assert unknown.title == "" and unknown.fix == "check_again" and unknown.key.startswith("check:")
    deno = by_key["check:deno"]
    assert (deno.level, deno.title, deno.text) == ("WARN", "YouTube links may fail",
                                                  "Deno is not installed. Other sites work as usual.")
    assert deno.note == "Links still run; a YouTube link may fail until Deno is installed."
    assert (deno.fix_label, deno.fix) == ("Check again", "check_again")
    info = found[0]
    assert (info.key, info.text, info.fix_label, info.fix) == ("info:0", "Recovered one link.", "Dismiss", "dismiss")
    assert not info.stacked


def test_bad_settings_line_names_the_line():
    error = "settings.env line 3 has an unknown name FOO; the names are TRANSCRIPTS_PATH, ENGINE_PATH"
    (found,) = notices.startup_notices(error, [], [], [])
    assert (found.level, found.key, found.title, found.text) == (
        "ERROR", "check:settings", "The settings file has a problem", error)
    assert (found.fix_label, found.fix) == ("Check again", "check_again")
    assert (found.other_label, found.other) == ("Open settings file", "open_settings")
    assert found.note == ERROR_NOTE and found.stacked
