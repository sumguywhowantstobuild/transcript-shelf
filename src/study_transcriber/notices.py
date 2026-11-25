"""What happened since the window was last opened, and the notices that stand under the reply line with their fixes.

Nothing here imports Qt: every word the heading's counts and the notices show is made here and tested without a
window. ``window.py`` draws them; a notice's button names what it does (``fix``, ``other``), and the window does it.

The last open is kept in the line's ``meta`` table: ``last_opened_at`` (seconds since the epoch) and
``closed_cleanly`` ("1" after the window's normal close, "0" while it is open). A window that was open and is opened
again without "1" was closed unexpectedly (a crash, a power cut, Task Manager): the tool cannot know which.
"""

import math
import re
import time
from dataclasses import dataclass
from pathlib import Path

from study_transcriber.commit import BackupState
from study_transcriber.progress import is_unstoppable  # noqa: F401  (part of what this module answers)
from study_transcriber.repo import NO_HARD_LINKS

ERROR_NOTE = "Links you add or share are kept, and start once this is fixed."
_DENO_NOTE = "Links still run; a YouTube link may fail until Deno is installed."
_LAST_OPENED = "last_opened_at"
_CLOSED_CLEANLY = "closed_cleanly"
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_WEEK = 6 * 86400  # within this, a time is named by its weekday; older, by its date


@dataclass(frozen=True)
class Notice:
    """One notice. ``fix`` and ``other`` name what their buttons do: "check_again" (the start-up checks again),
    "backup_now" (the backup's Try now), "dismiss" (take the notice away) or "open_settings" (the settings file).
    ``steps`` are shown inside the notice by its "How to fix" button. A notice with steps, a muted note or a second
    button is drawn as a box of its own; one with a single button as a one-line row."""

    level: str  # "ERROR", "WARN" or "INFO"
    key: str  # one notice per key; "check:..." keys are the ones Check again looks at again
    text: str
    fix_label: str = ""
    fix: str = ""
    title: str = ""
    steps: tuple[str, ...] = ()
    note: str = ""
    other_label: str = ""
    other: str = ""

    @property
    def stacked(self) -> bool:
        return bool(self.steps or self.note or self.other_label)


@dataclass(frozen=True)
class LastOpen:
    at: float | None  # when the window was last opened; None for a first open (or a time that cannot be used)
    closed: str  # how that open ended: "cleanly", "unexpectedly", or "" for a first open
    opened_now: float  # this open


@dataclass(frozen=True)
class Since:
    opened_at: float | None
    closed: str
    from_phone: int | None  # None: no phone route, so no chip (the phone inbox arrives in Task 14)
    filed: int  # notes filed since the last open (this open, for a first one)
    need_you: int  # the links under Needs you now, and the error notices standing
    waiting: int  # the links waiting now
    backup: BackupState


@dataclass(frozen=True)
class Recheck:
    """What Check again found: the start-up notices that still stand, whether links are still held back, the transcripts
    folder once the settings can be read, and how it is kept (``keep_as``; None while the settings cannot be read)."""

    notices: list[Notice]
    blocked: bool
    repo: Path | None
    keep_as: str | None = None


# ---- the last open -------------------------------------------------------------------------------------------------

def read_last_open(line, now: float) -> LastOpen:
    """Read how the last open ended, then mark this one: opened now, not yet closed cleanly."""
    stored = line.meta_get(_LAST_OPENED)
    cleanly = line.meta_get(_CLOSED_CLEANLY) == "1"
    at: float | None
    try:
        at = float(stored) if stored else None
    except ValueError:
        at = None
    # A clock that moved back, or a damaged value (Windows cannot read a time before 1970 as local time).
    if at is not None and (not math.isfinite(at) or at > now or at <= 0):
        at = None
    line.meta_set(_LAST_OPENED, repr(now))
    line.meta_set(_CLOSED_CLEANLY, "0")
    if at is None:
        return LastOpen(None, "", now)
    return LastOpen(at, "cleanly" if cleanly else "unexpectedly", now)


def mark_closed_cleanly(line) -> None:
    line.meta_set(_CLOSED_CLEANLY, "1")


# ---- the counts and their words ------------------------------------------------------------------------------------

def count_since(last: LastOpen, line, waiting: int, failed: int, errors: int, backup: BackupState,
                from_phone: int | None = None) -> Since:
    start = last.at if last.at is not None else last.opened_now
    return Since(last.at, last.closed, from_phone, line.filed_since(start), failed + errors, waiting, backup)


def time_words(at: float, now: float) -> str:
    """"Mon 21:40" within the last six days; "3 Nov 21:40" before that."""
    local = time.localtime(at)
    clock = f"{local.tm_hour:02}:{local.tm_min:02}"
    if now - at <= _WEEK:
        return f"{_DAYS[local.tm_wday]} {clock}"
    return f"{local.tm_mday} {_MONTHS[local.tm_mon - 1]} {clock}"


def since_tip(last: LastOpen, now: float) -> str:
    if last.at is None:
        return f"Since you opened it ({time_words(last.opened_now, now)})"
    closed = " · closed unexpectedly" if last.closed == "unexpectedly" else ""
    return f"Since you last opened it ({time_words(last.at, now)}{closed})"


def count_chips(since: Since) -> list[tuple[str, str, str, bool]]:
    """The heading's chips, in order: (key, number, word, shown in the danger colour)."""
    chips = [] if since.from_phone is None else [("phone", str(since.from_phone), "from phone", False)]
    return chips + [("filed", str(since.filed), "filed", False),
                    ("needYou", str(since.need_you), "need you", since.need_you > 0),
                    ("waiting", str(since.waiting), "waiting", False)]


def _notes(count: int) -> str:
    return f"{count} note{'' if count == 1 else 's'}"


def _wait(count: int) -> str:
    return f"{_notes(count)} wait{'s' if count == 1 else ''}"


def backup_chip(state: BackupState) -> tuple[str, str, str] | None:
    """The backup chip: (mark, word, the full sentence for its tooltip); None when there is nothing to show (no
    backup address, or before the worker has looked)."""
    match state.state:
        case "up_to_date":
            return "tick", "Backed up", "Backup up to date"
        case "after_line":
            return "clock", "Backup after the line", "Backup goes out when the line empties"
        case "pushing":
            if state.notes:
                return "dot", f"Backing up: {state.notes}", f"Backup pending: {state.notes}, going out now"
            return "dot", "Backing up", "Backup going out now"
        case "pending" | "needs_you":
            if not state.notes:  # nothing counted (a new repo's first commit holds no note): no "0" shown
                return "dot", "Backup pending", "Backup pending"
            return "dot", f"Backup pending: {state.notes}", f"Backup pending: {_wait(state.notes)}"
        case "paused":
            until = "the repo is back on main" if state.reason == "branch" else f"the {state.reason} is finished"
            return "dot", "Backup paused", f"Backup paused: nothing is committed until {until}"
    return None


def narrow_words(since: Since, last: LastOpen, now: float) -> tuple[str, str, str, str]:
    """The narrow window's counts line: the lead (SINCE and the time), the need-you count, the rest, and the
    backup's full sentence ("" when there is none)."""
    at = last.at if last.at is not None else last.opened_now
    lead = f"SINCE {time_words(at, now)}" + (" · closed unexpectedly" if last.closed == "unexpectedly" else "")
    need = f"{since.need_you} need{'s' if since.need_you == 1 else ''} you"
    rest = f"· {since.waiting} waiting"
    if since.from_phone is not None:
        rest += f" · {since.from_phone} from phone"
    rest += f" · {since.filed} filed"
    chip = backup_chip(since.backup)
    return lead, need, rest, chip[2] if chip else ""


# ---- the notices ---------------------------------------------------------------------------------------------------

def backup_notice(state: BackupState, repo: Path | None) -> Notice | None:
    """The backup's notice when it needs a person or the network; None while it is going well."""
    here = f"Open a terminal in {repo}." if repo is not None else "Open a terminal in the transcripts folder."
    waiting = f"{_wait(state.notes)}. " if state.notes else ""  # no "0 notes wait" when none were counted
    if state.state == "pending":
        if state.reason == "checking":  # on its way by itself: the worker sends once the answer is in
            return Notice("INFO", "backup", f"{waiting}Checking that the backup repository is private; nothing is sent "
                          "until it has been shown to be.", title="Backup pending")
        if state.reason == "count":  # the repo's history could not be read, so what the backup lacks is not known
            return Notice("WARN", "backup", "The transcripts repo's history could not be read just now, so the backup's state "
                          "is not known; trying again after the next batch.", "Try now", "backup_now",
                          title="Backup pending")
        if state.reason == "unknown":  # the repository could not be shown to be private, so nothing is sent
            return Notice("WARN", "backup", f"{waiting}Can't tell yet whether the backup repository is private, so "
                          "nothing is sent; trying again after the next batch.", "Try now", "backup_now",
                          title="Backup pending")
        return Notice("WARN", "backup", f"{waiting}Can't reach GitHub; trying again after the next batch.",
                      "Try now", "backup_now", title="Backup pending")
    if state.state == "needs_you" and state.reason in ("public", "not_github"):
        # No Try now: the answer is kept until the tool starts again, so the person fixes it, then opens it again.
        if state.reason == "public":
            text = f"{waiting}The backup repository is public, so nothing is sent to it."
            steps = ("Make the repository private on GitHub (its Settings, Danger Zone, Change visibility), or put "
                     "the address of a private repository in Settings.", "Close Transcriber and open it again.")
        else:
            text = f"{waiting}The backup address is not a GitHub repository, so nothing is sent."
            steps = ("Open Settings and enter it as https://github.com/owner/name or git@github.com:owner/name.git, "
                     "or leave it empty to turn the backup off.", "Close Transcriber and open it again.")
        return Notice("WARN", "backup", text, title="Backup off", steps=steps)
    if state.state == "needs_you":
        if state.reason == "no_origin":
            why = "The transcripts repo has no 'origin' to send to."
            steps = (here, "Run git remote add origin followed by the TRANSCRIPTS_REMOTE address.", "Press Try now.")
        elif state.reason == "address":
            why = "The transcripts repo's push address is not the one in TRANSCRIPTS_REMOTE."
            steps = (here, "Run git remote set-url origin followed by the TRANSCRIPTS_REMOTE address, or correct "
                     "TRANSCRIPTS_REMOTE in settings.env.", "Press Try now.")
        else:
            why = ("GitHub did not accept the push (often a sign-in that ran out on this laptop); the tool tries again "
                   "after the next batch.")
            steps = (here, "Run git push origin main, and sign in to GitHub if it asks.",
                     "If git says the push was rejected, follow the fix-up steps in how-to.md in the transcripts repo.",
                     "Press Try now.")
        return Notice("WARN", "backup", f"{waiting}{why}", "Try now", "backup_now", title="Backup pending",
                      steps=steps)
    if state.state == "paused":
        if state.reason == "branch":
            where = f"on branch '{state.detail}', not 'main'," if state.detail else "not on a branch,"
            text = (f"The transcripts repo is {where} so nothing is committed until it is back on main. Notes are safe "
                    "on disk.")
            steps = (here, "Run git switch main.", "Press Check again.")
        else:
            kind = "rebase" if state.reason == "rebase" else "merge"
            text = (f"The transcripts repo is in the middle of a {kind}, so nothing is committed until it is finished. "
                    "Notes are safe on disk.")
            steps = (here, f"Finish the {kind} (git {kind} --continue) or undo it (git {kind} --abort).",
                     "Press Check again.")
        return Notice("WARN", "backup", text, "Check again", "backup_now", title="Backup paused", steps=steps)
    return None


def stuck_notice() -> Notice:
    return Notice("ERROR", "stuck", "The stuck run could not be stopped. Close this window and open it again; if links "
                  "still fail, restart the laptop.", "Dismiss", "dismiss", title="Stuck run")


_RESTART = "Close Transcriber and open it again, so it finds the new program."
_YTDLP = re.compile(r"yt-dlp was not found at (.+)\.", re.DOTALL)
_FOLDER_NOT_FOUND = re.compile(r"The transcripts folder was not found at (.+)\.", re.DOTALL)
_ENGINE_STEPS = ("Close Transcriber (the setup cannot run while it is open).",
                 "In a terminal, run the engine setup: python -m study_transcriber.engine_setup",
                 "Open Transcriber again.")


def _check(level: str, key: str, title: str, text: str, steps: tuple[str, ...], note: str = ERROR_NOTE,
           other: bool = False) -> Notice:
    return Notice(level, key, text, "Check again", "check_again", title=title, steps=steps, note=note,
                  other_label="Open settings file" if other else "", other="open_settings" if other else "")


def _blocking_notice(message: str, index: int) -> Notice:
    """A problem that holds links back, with a title, its fix steps and Check again. A message this does not know
    is shown as it is, still with Check again."""
    if message == "FFmpeg is not installed.":
        return _check("ERROR", "check:ffmpeg", "FFmpeg is not installed", "It reads the sound out of each video.",
                      ("Install FFmpeg: in a terminal, run winget install Gyan.FFmpeg", _RESTART))
    if message == "FFprobe is not installed.":
        return _check("ERROR", "check:ffprobe", "FFprobe is not installed",
                      "It comes with FFmpeg and reads how long each video is.",
                      ("Install FFmpeg, which brings FFprobe: in a terminal, run winget install Gyan.FFmpeg", _RESTART))
    found = _YTDLP.fullmatch(message)
    if found:
        where = found.group(1)
        return _check("ERROR", "check:ytdlp", "yt-dlp was not found", f"at {where}.",
                      ("Download yt-dlp.exe from github.com/yt-dlp/yt-dlp/releases.",
                       f"Put it at {where}, or set YTDLP_PATH in settings.env to where it is.", "Press Check again."),
                      other=True)
    if message.startswith("The speech engine is set up for "):  # an engine for the other device: its words say which
        return _check("ERROR", "check:engine:device", "The speech engine is for the other device", message,
                      ("Open Settings (the gear) and, under Speech engine, switch to the device you want.",
                       "Press Check again."))
    if message.startswith("The speech engine "):
        return _check("ERROR", "check:engine", "The speech engine needs setting up",
                      "It is missing, or older than this version needs.", _ENGINE_STEPS)
    found = _FOLDER_NOT_FOUND.fullmatch(message)
    if found:
        return _check("ERROR", "check:repo", "The transcripts folder was not found",
                      f"at {found.group(1)}. If you moved it, set the new place in settings.env (TRANSCRIPTS_PATH).",
                      ("Open the settings file and set TRANSCRIPTS_PATH to the folder's new place.",
                       "Save it, then press Check again."), other=True)
    if message == NO_HARD_LINKS:  # a drive (FAT32, exFAT) that cannot hold the way the tool saves a note
        return _check("ERROR", "check:repo:links", "The transcripts folder can't be used", message,
                      ("Open the settings file and set TRANSCRIPTS_PATH to a folder on your main drive.",
                       "Save it, then press Check again."), other=True)
    if message.startswith("The transcripts folder"):
        return _check("ERROR", f"check:repo:{index}", "The transcripts folder can't be used", message,
                      ("Correct what this names, or set TRANSCRIPTS_PATH in settings.env to the right folder.",
                       "Press Check again."), other=True)
    return _check("ERROR", f"check:other:{index}", "", message, ())


def _warning_notice(message: str, index: int) -> Notice:
    if message == "YouTube links may fail: Deno is not installed":
        return _check("WARN", "check:deno", "YouTube links may fail", "Deno is not installed. Other sites work as usual.",
                      ("Install Deno: in a terminal, run winget install DenoLand.Deno", _RESTART), note=_DENO_NOTE)
    return _check("WARN", f"check:warn:{index}", "", message, (), note="")


def startup_notices(settings_error: str | None, blocking: list[str], warnings: list[str],
                    infos: list[str]) -> list[Notice]:
    """The notices a start (or Check again) shows: what was recovered (INFO, dismissed by hand), then warnings, then
    the problems that hold links back, last so they are the ones still showing. A settings file that cannot be read
    holds everything back and names its line."""
    found = [Notice("INFO", f"info:{i}", text, "Dismiss", "dismiss") for i, text in enumerate(infos)]
    found += [_warning_notice(text, i) for i, text in enumerate(warnings)]
    if settings_error is not None:
        found.append(_check("ERROR", "check:settings", "The settings file has a problem", settings_error,
                            ("Open the settings file and correct or remove that line.",
                             "Save it, then press Check again."), other=True))
    found += [_blocking_notice(text, i) for i, text in enumerate(blocking)]
    return found


# ---- notes deleted or changed by hand, and a deleted list that cannot be read (Task 12) ------------------------------
# All INFO, none dismissible: each stays until the next look no longer finds what it names (a session committed it).

HAND_DELETED_HELP = ('A note is missing from the folder but still in its history. Ask Claude "finish deleting it"; '
                     "Claude saves the deletion and adds it to the deleted list.")
_HAND_CHANGED = "hand_changed:"


def hand_deleted_notice(count: int) -> Notice:
    """One row for every note deleted by hand; its button explains what to do (the fix is Claude's, not the tool's)."""
    if count == 1:
        text = ("1 transcript was deleted by hand: ask Claude to finish deleting it. This stays until a session does.")
    else:
        text = (f"{count} transcripts were deleted by hand: ask Claude to finish deleting them. This stays until a "
                "session does.")
    return Notice("INFO", "hand_deleted", text, "What this means", "hand_deleted_help", title="Deleted by hand")


def hand_changed_notice(rel: str, title: str) -> Notice:
    """One box for a note changed after it was filed. ``title`` is the note's own words, shown as plain text. The box
    is the stacked form: its one button (Open note) is the neutral one, not the accent one."""
    text = (f'"{title}" was changed after it was filed, so the tool didn\'t save it to the backup. Your change stays as '
            "you made it; ask Claude to save it. This stays until it is saved.")
    return Notice("INFO", f"{_HAND_CHANGED}{rel}", text, title="Left for you", other_label="Open note",
                  other="open_hand_note")


def deleted_list_notice() -> Notice:
    return Notice("INFO", "deleted_list", "deleted.json in the transcripts folder can't be read, so deleted videos are "
                  "not being refused. Ask Claude to fix it.")


def is_hand_key(key: str) -> bool:
    """Whether a notice key is one of these (the ones the next look may take away again)."""
    return key in ("hand_deleted", "deleted_list") or key.startswith(_HAND_CHANGED)


def hand_rel(notice: Notice) -> str:
    """The note's path a ``hand_changed`` notice names (its key after the prefix)."""
    return notice.key.removeprefix(_HAND_CHANGED)
