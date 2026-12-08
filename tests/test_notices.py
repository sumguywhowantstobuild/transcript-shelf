"""What happened since the window was last opened, and the notices with their fixes: pure functions, no window."""

import sys
import time
from datetime import date
from pathlib import Path

import pytest

from transcript_shelf import captions, download, notices
from transcript_shelf.commit import BackupState
from transcript_shelf.notices import ERROR_NOTE, LastOpen, Notice, Since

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


def test_a_public_or_not_github_backup_is_a_notice_that_says_why_and_offers_no_try_now():
    """Nothing is pushed to a public repository or an address that is not GitHub. The answer is kept until the tool
    starts again, so Try now would not change it: the steps end with opening Transcript Shelf again."""
    public = notices.backup_notice(BackupState("needs_you", notes=2, reason="public"), REPO)
    assert (public.level, public.key, public.title) == ("WARN", "backup", "Backup off")
    assert public.text == "2 notes wait. The backup repository is public, so nothing is sent to it."
    assert not public.fix and not public.fix_label and public.stacked
    assert "private" in public.steps[0] and public.steps[-1] == "Close Transcript Shelf and open it again."
    other = notices.backup_notice(BackupState("needs_you", reason="not_github"), REPO)
    assert other.text == "The backup address is not a GitHub repository, so nothing is sent."
    assert "https://github.com/owner/name" in other.steps[0] and not other.fix
    assert notices.backup_chip(BackupState("needs_you", notes=2, reason="public")) == (
        "dot", "Backup pending: 2", "Backup pending: 2 notes wait")


def test_a_backup_that_could_not_be_shown_private_is_pending_with_its_own_words():
    unknown = notices.backup_notice(BackupState("pending", notes=1, reason="unknown"), REPO)
    assert unknown == Notice("WARN", "backup", "1 note waits. Can't tell yet whether the backup repository is private, "
                             "so nothing is sent; trying again after the next batch.", "Try now", "backup_now",
                             title="Backup pending")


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


def test_an_engine_for_the_other_device_is_a_notice_that_says_which_and_how_to_switch():
    words = ("The speech engine is set up for the processor, but the settings use the graphics card. Switch it in "
             "Settings, or run the engine setup again.")
    [notice] = notices.startup_notices(None, [words], [], [])
    assert notice.key == "check:engine:device" and notice.level == "ERROR"
    assert (notice.title, notice.text) == ("The speech engine is for the other device", words)  # its own words, whole
    assert any("Settings" in step and "switch" in step for step in notice.steps)
    assert (notice.fix, notice.fix_label) == ("check_again", "Check again")
    # every other speech engine problem keeps the setup notice
    [plain] = notices.startup_notices(None, ["The speech engine is incomplete. Run the engine setup again."], [], [])
    assert plain.key == "check:engine" and plain.title == "The speech engine needs setting up"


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
    assert any("python -m transcript_shelf.engine_setup" in step for step in engine.steps)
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


# -- Task 12: notes deleted or changed by hand, and a deleted list that cannot be read ---------------------------------


A1, A2 = "youtube/2026-12-08-alpha-a1.md", "tiktok/2026-12-08-bravo-b2.md"
FIVE = [(f"youtube/2026-12-08-t{n}-id{n}.md", f"Title {n}") for n in range(8)]


def test_one_note_deleted_by_hand_is_a_box_with_bring_it_back_and_finish_deleting():
    found = notices.hand_deleted_notice(((A1, "Alpha talk"),))
    assert found == Notice(
        "INFO", "hand_deleted", "1 note was deleted outside the app: Alpha talk. It's still in the library's history.",
        "Finish deleting", "hand_finish", title="Deleted in your folder", other_label="Bring it back",
        other="hand_bring_back", paths=(A1,))
    assert found.stacked  # two buttons: a box of its own, the main action (the second button) in the accent colour


def test_several_notes_deleted_by_hand_name_each_and_say_so_in_the_plural():
    found = notices.hand_deleted_notice(((A1, "Alpha talk"), (A2, "Bravo talk")))
    assert found.text == ("2 notes were deleted outside the app: Alpha talk · Bravo talk. They're still in the library's "
                          "history.")
    assert (found.fix_label, found.other_label) == ("Finish deleting", "Bring them back") and found.paths == (A1, A2)


def test_a_notice_names_five_and_carries_exactly_those_five_paths():
    found = notices.hand_deleted_notice(tuple(FIVE))
    assert found.text == ("8 notes were deleted outside the app: Title 0 · Title 1 · Title 2 · Title 3 · Title 4. "
                          "3 more after these. They're still in the library's history.")  # the drawing's 8b
    assert found.paths == tuple(rel for rel, _ in FIVE[:5]) and len(found.paths) == 5
    seven = notices.hand_edited_notice(tuple(FIVE[:7]))
    assert seven.paths == tuple(rel for rel, _ in FIVE[:5]) and "2 more after these." in seven.text
    exactly = notices.hand_edited_notice(tuple(FIVE[:5]))
    assert "more after these" not in exactly.text and len(exactly.paths) == 5  # the check fires on both sides of five


def test_an_edited_note_has_open_note_and_save_my_edit_and_says_your_edits_are_not_in_the_history():
    found = notices.hand_edited_notice(((A1, "Alpha talk"),))
    assert found == Notice(
        "INFO", "hand_edited", "You edited Alpha talk. Your edits aren't in the library's history yet.",
        "Save my edit", "hand_save", title="Changed in your folder", other_label="Open note", other="open_hand_note",
        paths=(A1,))
    assert found.stacked


def test_several_edited_notes_have_one_button_in_the_accent_colour():
    found = notices.hand_edited_notice(((A1, "Alpha talk"), (A2, "Bravo talk")))
    assert found == Notice(
        "INFO", "hand_edited", "You edited 2 notes: Alpha talk · Bravo talk. Your edits aren't in the library's history "
        "yet.", "Save my edits", "hand_save", title="Changed in your folder", paths=(A1, A2), accent=True)
    assert not found.stacked  # a row, with its one button drawn as the main action (drawing 9b)


def test_a_renamed_note_is_kept_as_it_is_and_saves_under_its_new_name():
    found = notices.hand_renamed_notice(((A1, "youtube/market-notes.md", "Market structure basics"),))
    assert found == Notice(
        "INFO", "hand_renamed", "Market structure basics was renamed to market-notes.md. It's kept as it is.",
        "Save the new name", "hand_save", title="Renamed in your folder", paths=("youtube/market-notes.md",), gone=(A1,))
    several = notices.hand_renamed_notice(((A1, "youtube/a.md", "Alpha"), (A2, "tiktok/b.md", "Bravo")))
    assert several.text == "2 notes were renamed: Alpha to a.md · Bravo to b.md. They're kept as they are."
    assert several.fix_label == "Save the new names" and several.paths == ("youtube/a.md", "tiktok/b.md")
    assert several.gone == (A1, A2)


def test_a_note_added_by_hand_is_kept_and_not_part_of_the_backup_until_saved():
    found = notices.hand_added_notice((("youtube/my-own-notes.md", "my-own-notes.md"),))
    assert found == Notice(
        "INFO", "hand_added", "my-own-notes.md was added by hand. It's kept as it is, and isn't part of the backup until "
        "you save it.", "Save it", "hand_save", title="Added to your folder", paths=("youtube/my-own-notes.md",))
    several = notices.hand_added_notice((("youtube/a.md", "a.md"), ("x/b.md", "b.md")))
    assert several.text == ("2 notes were added by hand: a.md · b.md. They're kept as they are, and aren't part of the "
                            "backup until you save them.")
    assert several.fix_label == "Save them"


def test_the_notices_carry_a_hash_for_each_path_they_name():
    hashes = {A1: "a" * 64, A2: "b" * 64, "youtube/new.md": "c" * 64}
    assert notices.hand_edited_notice(((A1, "A"), (A2, "B")), hashes).hashes == ("a" * 64, "b" * 64)
    assert notices.hand_added_notice((("youtube/new.md", "new.md"),), hashes).hashes == ("c" * 64,)
    assert notices.hand_renamed_notice(((A1, "youtube/new.md", "A"),), hashes).hashes == ("c" * 64,)  # the new name's
    assert notices.hand_edited_notice(((A1, "A"),)).hashes == ()  # none given: none carried
    assert notices.hand_edited_notice(tuple((rel, "T") for rel, _ in FIVE), {rel: "d" * 64 for rel, _ in FIVE}).hashes == (
        ("d" * 64,) * 5)  # the five named, as their paths


def test_a_titles_own_quotes_and_markup_stay_in_the_text_as_they_are():
    found = notices.hand_edited_notice((("x/2026-11-02-a-1.md", 'He said "hi" <b>'),))
    assert found.text.startswith('You edited He said "hi" <b>. ')


def test_the_deleted_list_notice_says_what_to_do_in_plain_words():
    found = notices.deleted_list_notice()
    assert found == Notice(
        "WARN", "deleted_list", "deleted.json in your library can't be read, so deleted videos aren't being refused. Fix or "
        "delete that file, or bring back its last saved copy.", "Bring back the last saved copy", "restore_deleted_list",
        title="Deleted list can't be read", other_label="Show in folder", other="show_in_folder")
    assert found.stacked and found.level == "WARN"


def test_none_of_the_hand_notices_can_be_dismissed_and_none_says_ask_claude():
    every = (notices.hand_deleted_notice(((A1, "A"),)), notices.hand_edited_notice(((A1, "A"),)),
             notices.hand_edited_notice(((A1, "A"), (A2, "B"))), notices.hand_renamed_notice(((A1, "x/n.md", "A"),)),
             notices.hand_added_notice(((A1, "a.md"),)), notices.deleted_list_notice())
    assert len(every) == 6
    for found in every:
        assert "dismiss" not in (found.fix, found.other)
        words = " ".join((found.title, found.text, found.fix_label, found.other_label)).lower()
        assert "claude" not in words and "session" not in words


def test_the_hand_notice_keys_are_recognised_as_the_hand_ones():
    for key in ("hand_deleted", "hand_edited", "hand_renamed", "hand_added", "deleted_list"):
        assert notices.is_hand_key(key)
    assert not any(notices.is_hand_key(k) for k in ("backup", "stuck", "info:0", "check:ffmpeg", "hand_changedx",
                                                    "hand_changed:youtube/a.md"))


def test_a_drive_without_hard_links_is_a_titled_notice_with_a_fix():
    from transcript_shelf.repo import NO_HARD_LINKS

    (found,) = notices.startup_notices(None, [NO_HARD_LINKS], [], [])
    assert found.title == "The transcripts folder can't be used" and found.text == NO_HARD_LINKS
    assert (found.fix, found.other) == ("check_again", "open_settings") and found.steps
    assert any("main drive" in step for step in found.steps)


def test_a_folder_blocked_by_ransomware_protection_says_how_to_allow_the_app(monkeypatch, tmp_path):
    from transcript_shelf.repo import BLOCKED_BY_PROTECTION

    message = rf"The transcripts folder at C:\Users\x\Documents\Transcripts cannot be written to{BLOCKED_BY_PROTECTION}"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Programs" / "Transcript Shelf" / "TranscriptShelf.exe"))
    (found,) = notices.startup_notices(None, [message], [], [])
    assert found.title == "Windows is blocking the transcripts folder" and found.text == message
    assert (found.fix, found.other) == ("check_again", "open_settings")
    assert "Allow an app through Controlled folder access" in found.steps[0] and "Open Windows Security" in found.steps[0]
    # Windows lists a program it just blocked under Recently blocked apps, so nobody needs the long path in AppData
    # (Task 19 live re-run: the path could not be copied out of the steps); Browse all apps is the fallback.
    assert "Recently blocked apps" in found.steps[1] and "TranscriptShelf.exe" in found.steps[1]
    assert "(and tshelf.exe too" in found.steps[1] and "Copy program location" in found.steps[1]
    assert "AppData" not in found.steps[1]
    assert "open it again" in found.steps[2]
    assert found.step_buttons == (("Open Windows Security", "open_windows_security"),
                                  ("Copy program location", "copy_program_location"))
    assert "TRANSCRIPTS_PATH" in found.note


def test_the_program_location_is_the_installed_app_and_none_from_the_source(monkeypatch, tmp_path):
    from transcript_shelf import repo

    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert repo.app_program_path() is None
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Programs" / "Transcript Shelf" / "tshelf.exe"))
    assert repo.app_program_path() == tmp_path / "Programs" / "Transcript Shelf" / "TranscriptShelf.exe"  # the window's one


def test_windows_security_opens_at_its_ransomware_page_through_explorer(monkeypatch):
    """Windows Security takes ``windowsdefender://`` addresses (not documented by Microsoft; an unknown page opens its
    home page). Explorer is named by its full path, outside the job, and nothing else is ever opened this way."""
    from conftest import REAL_OPEN_WINDOWS_SECURITY

    from transcript_shelf import proc

    monkeypatch.setattr(proc, "open_windows_security", REAL_OPEN_WINDOWS_SECURITY)
    started = []
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setattr(proc, "start_outside", started.append)
    proc.open_windows_security()
    assert started == [[r"C:\Windows\explorer.exe", "windowsdefender://ransomwareprotection"]]


def test_a_backup_count_that_could_not_be_read_is_a_notice_in_its_own_words():
    """Task 22 fix round, finding 24: not "Can't reach GitHub", and not silence (the board must not say Backed up)."""
    found = notices.backup_notice(BackupState("pending", 0, "count"), REPO)
    assert found is not None and found.level == "WARN" and (found.fix_label, found.fix) == ("Try now", "backup_now")
    assert "GitHub" not in found.text and "read" in found.text
    assert notices.backup_chip(BackupState("pending", 0, "count")) == ("dot", "Backup pending", "Backup pending")


# ---- the phone inbox's notices and the key reminder (Task 14) -------------------------------------------------------------

@pytest.mark.parametrize("problem, text", [
    ("offline", "Phone inbox: can't reach GitHub. Trying again in 5 minutes."),
    ("refused", "Phone inbox: the laptop key was refused. Make a new one (phone guide, renewing keys)."),
    ("unreachable", "Phone inbox: the key can't reach owner/inbox. Check the inbox name in settings and the key's "
                    "permission."),
    ("busy", "Phone inbox: GitHub isn't answering. Trying again in 5 minutes."),
])
def test_each_phone_problem_has_its_words_and_a_check_now_button(problem, text):
    found = notices.phone_notice(problem, "owner/inbox")
    assert found.text == text and found.key == "phone" and found.level == "WARN"
    assert (found.fix_label, found.fix) == ("Check now", "check_inbox")
    assert not found.stacked  # a one-line row, like the other one-button notices


def test_the_inbox_name_in_a_phone_notice_is_plain_text_and_only_that_one_notice_has_it():
    found = notices.phone_notice("unreachable", "owner/in.box_1")
    assert "owner/in.box_1" in found.text
    for problem in ("offline", "refused", "busy"):
        assert "owner" not in notices.phone_notice(problem, "owner/in.box_1").text


def test_a_phone_problem_this_does_not_know_is_refused():  # (the list of them: offline refused unreachable busy public cant_close)
    with pytest.raises(ValueError):
        notices.phone_notice("whatever", "owner/inbox")


def test_a_public_inbox_and_a_key_that_cannot_close_have_their_words():
    public = notices.phone_notice("public", "owner/inbox")
    assert public.text == "Phone inbox: owner/inbox is public, so nothing is collected from it. Make it private on GitHub."
    assert (public.level, public.key, public.fix_label, public.fix) == ("WARN", "phone", "Check now", "check_inbox")
    cant = notices.phone_notice("cant_close", "owner/inbox")
    assert cant.text == ("Phone inbox: shares were picked up, but GitHub wouldn't close them. Give the laptop key Issues: "
                         "Read and write.")
    assert (cant.key, cant.fix) == ("phone", "check_inbox") and "owner" not in cant.text


@pytest.mark.parametrize("items, text", [
    ([(900, 12)], "Phone inbox: item #12 has no link; close it on GitHub"),
    ([(901, 5), (900, 3)], "Phone inbox: items #3 and #5 have no link; close them on GitHub"),  # ascending by number
    ([(900, 8), (901, 3), (902, 5)], "Phone inbox: items #3, #5 and #8 have no link; close them on GitHub"),
    ([(n, n) for n in (9, 3, 5, 8)], "Phone inbox: items #3, #5, #8 and 1 more have no link; close them on GitHub"),
    ([(n, n) for n in range(10, 15)], "Phone inbox: items #10, #11, #12 and 2 more have no link; close them on GitHub"),
    ([(n, n) for n in range(1, 201)], "Phone inbox: items #1, #2, #3 and 197 more have no link; close them on GitHub"),
])
def test_items_with_no_link_are_one_notice_with_numbers_only(items, text):
    found = notices.no_link_notice(items)
    assert found.text == text and found.key == "phone:nolink" and found.level == "INFO"
    assert (found.fix_label, found.fix) == ("Dismiss", "dismiss") and not found.stacked
    assert all(notices.is_phone_key(k) for k in ("phone", "phone:nolink"))
    assert not any(notices.is_phone_key(k) for k in ("backup", "keys", "phonex", "phone:", "phone:nolink:7", "info:0"))


def test_no_items_no_notice_words():
    with pytest.raises(ValueError):
        notices.no_link_notice([])
    with pytest.raises(ValueError):
        notices.outsider_notice([])


@pytest.mark.parametrize("items, text", [
    ([(900, 12)], "Phone inbox: item #12 wasn't made by you; it was left open. Close it on GitHub."),
    ([(901, 5), (900, 3)], "Phone inbox: items #3 and #5 weren't made by you; they were left open. Close them on GitHub."),
    ([(900, 8), (901, 3), (902, 5)],
     "Phone inbox: items #3, #5 and #8 weren't made by you; they were left open. Close them on GitHub."),
    ([(n, n) for n in (9, 3, 5, 8)],
     "Phone inbox: items #3, #5, #8 and 1 more weren't made by you; they were left open. Close them on GitHub."),
    ([(n, n) for n in range(1, 201)],
     "Phone inbox: items #1, #2, #3 and 197 more weren't made by you; they were left open. Close them on GitHub."),
])
def test_items_not_made_by_you_are_one_notice_with_numbers_only(items, text):
    found = notices.outsider_notice(items)
    assert found.text == text and found.key == "phone:outsider" and found.level == "WARN"
    assert (found.fix_label, found.fix) == ("Dismiss", "dismiss") and not found.stacked
    assert notices.is_phone_key("phone:outsider") and not notices.is_phone_key("phone:outsider:7")


def at(year, month, day, hour=12, minute=0):
    return time.mktime((year, month, day, hour, minute, 0, 0, 0, -1))


EXPIRY = date(2026, 12, 9)


@pytest.mark.parametrize("now, words, level", [
    (at(2026, 11, 24), "Your phone and laptop keys expire on 9 December 2026, in 15 days. Renew both.", None),  # too early
    (at(2026, 11, 25), "Your phone and laptop keys expire on 9 December 2026, in 14 days. Renew both.", "INFO"),
    (at(2026, 12, 7), "Your phone and laptop keys expire on 9 December 2026, in 2 days. Renew both.", "INFO"),
    (at(2026, 12, 8), "Your phone and laptop keys expire on 9 December 2026, in 1 day. Renew both.", "INFO"),
    (at(2026, 12, 9, 0, 1), "Your phone and laptop keys expire on 9 December 2026, today. Renew both.", "WARN"),
    (at(2026, 12, 9, 23, 59), "Your phone and laptop keys expire on 9 December 2026, today. Renew both.", "WARN"),
    (at(2026, 12, 10, 0, 1), "Your phone and laptop keys expired on 9 December 2026. Renew both.", "WARN"),
    (at(2027, 3, 1), "Your phone and laptop keys expired on 9 December 2026. Renew both.", "WARN"),
])
def test_reminder_from_14_days(now, words, level):
    found = notices.key_reminder_notice(EXPIRY, now)
    if level is None:
        assert found is None
        return
    assert found.text == words and found.level == level and found.key == "keys"
    assert (found.fix_label, found.fix) == ("Renew…", "renew_keys")
    assert not found.stacked


def test_the_reminders_day_count_follows_the_local_calendar_across_midnight():
    """The same twelve minutes either side of midnight: the count drops by one day when the local date changes, and not
    before (whole local days, not 24-hour spans)."""
    before = notices.key_reminder_notice(EXPIRY, at(2026, 12, 7, 23, 56))
    after = notices.key_reminder_notice(EXPIRY, at(2026, 12, 8, 0, 4))
    assert "in 2 days" in before.text and "in 1 day." in after.text
    late = notices.key_reminder_notice(EXPIRY, at(2026, 12, 8, 23, 59))
    assert "in 1 day." in late.text and "today" in notices.key_reminder_notice(EXPIRY, at(2026, 12, 9, 0, 1)).text


@pytest.mark.parametrize("day, said", [(date(2026, 1, 1), "1 January 2026"), (date(2026, 3, 9), "9 March 2026"),
                                       (date(2027, 12, 31), "31 December 2027"), (date(2026, 9, 30), "30 September 2026")])
def test_the_date_is_day_month_name_year_in_english(day, said):
    found = notices.key_reminder_notice(day, at(day.year, day.month, day.day))
    assert f"on {said}," in found.text


def test_no_reminder_when_there_is_no_date():
    assert notices.key_reminder_notice(None, at(2026, 12, 9)) is None
