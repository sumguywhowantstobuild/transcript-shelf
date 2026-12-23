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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from transcript_shelf.commit import BackupState
from transcript_shelf.progress import is_unstoppable  # noqa: F401  (part of what this module answers)
from transcript_shelf.repo import ALLOW_PATH, BLOCKED_BY_PROTECTION, NO_HARD_LINKS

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
    "backup_now" (the backup's Try now), "dismiss" (take the notice away), "open_settings" (the settings file),
    "check_inbox" (the phone inbox's Check now), "renew_keys" (the key reminder's Renew…) or, for notes changed outside the
    app, "hand_finish", "hand_bring_back", "hand_save", "open_hand_note", "show_in_folder" and "restore_deleted_list".
    ``steps`` are shown inside the notice by its "How to fix" button, with ``step_buttons`` (label, action) under them:
    "open_windows_security" or "copy_program_location". A notice with steps, a muted note or a second button is drawn as
    a box of its own; one with a single button as a one-line row."""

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
    step_buttons: tuple[tuple[str, str], ...] = ()
    # The notes a hand-change notice's buttons act on: exactly the paths its scan showed (``gone``: the old names, for the
    # renamed ones). The window passes these on at the click; a path that changed since is refused there.
    paths: tuple[str, ...] = ()
    gone: tuple[str, ...] = ()
    hashes: tuple[str, ...] = ()  # the SHA-256 of each of ``paths`` as the scan read it ("" for one it has none for)
    accent: bool = False  # a one-button row whose button is the main action, drawn in the accent colour (Save my edits)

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
    from_phone: int | None  # None: no phone route (no inbox set, or no key stored), so no chip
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

def since_start(last: LastOpen) -> float:
    """The time the heading's counts run from: the last open, or this one for a first open."""
    return last.at if last.at is not None else last.opened_now


def count_since(last: LastOpen, line, waiting: int, failed: int, errors: int, backup: BackupState,
                from_phone: int | None = None) -> Since:
    start = since_start(last)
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
    at = since_start(last)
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
                     "the address of a private repository in Settings.", "Close Transcript Shelf and open it again.")
        else:
            text = f"{waiting}The backup address is not a GitHub repository, so nothing is sent."
            steps = ("Open Settings and enter it as https://github.com/owner/name or git@github.com:owner/name.git, "
                     "or leave it empty to turn the backup off.", "Close Transcript Shelf and open it again.")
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


_RESTART = "Close Transcript Shelf and open it again, so it finds the new program."
_YTDLP = re.compile(r"yt-dlp was not found at (.+)\.", re.DOTALL)
_FOLDER_NOT_FOUND = re.compile(r"The transcripts folder was not found at (.+)\.", re.DOTALL)
_ENGINE_STEPS = ("Close Transcript Shelf (the setup cannot run while it is open).",
                 "In a terminal, run the engine setup: python -m transcript_shelf.engine_setup",
                 "Open Transcript Shelf again.")


PROTECTION_NOTE = ("Or keep your notes somewhere it does not guard: move the folder out of Documents, Pictures, Music and "
                   "Videos (for example to your user folder) and set TRANSCRIPTS_PATH in the settings file to its new place.")


def protection_steps() -> tuple[str, ...]:
    """How to let Transcript Shelf write while Windows' ransomware protection is on (Windows Security's own path; each change
    asks for a Windows yes, and an allowed program counts only from its next start). Windows lists a program it just blocked
    under Recently blocked apps, so nobody needs the long install path; Browse all apps with the copied location is the
    fallback. The two buttons are ``PROTECTION_BUTTONS``."""
    return (f"Open {ALLOW_PATH} (Open Windows Security below starts there; Windows asks you to say yes).",
            "Choose Add an allowed app, then Recently blocked apps, and pick TranscriptShelf.exe (and tshelf.exe too "
            "if the tshelf command was blocked). Not in that list? Choose Browse all apps, then press Copy program "
            "location below and paste it into the File name box.",
            "Quit Transcript Shelf from its tray icon and open it again: Windows applies the change when it starts.")


PROTECTION_BUTTONS = (("Open Windows Security", "open_windows_security"),
                      ("Copy program location", "copy_program_location"))


def _check(level: str, key: str, title: str, text: str, steps: tuple[str, ...], note: str = ERROR_NOTE,
           other: bool = False, step_buttons: tuple[tuple[str, str], ...] = ()) -> Notice:
    return Notice(level, key, text, "Check again", "check_again", title=title, steps=steps, note=note,
                  other_label="Open settings file" if other else "", other="open_settings" if other else "",
                  step_buttons=step_buttons)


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
    if message.startswith("The transcripts folder") and message.endswith(BLOCKED_BY_PROTECTION):
        return _check("ERROR", "check:repo:protection", "Windows is blocking the transcripts folder", message,
                      protection_steps(), note=PROTECTION_NOTE, other=True, step_buttons=PROTECTION_BUTTONS)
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


# ---- notes deleted, edited, added or renamed by hand, and a deleted list that cannot be read --------------------------
# None dismissible: each stays until the next look no longer finds what it names. Each names at most five notes and its
# buttons act on those five (``paths``); when there are more, "3 more after these" says so and they come in the next notice.

HAND_NAMED = 5
_HAND_KEYS = ("hand_deleted", "hand_edited", "hand_renamed", "hand_added", "deleted_list")
_MIDDLE = " · "


def _five(names: Sequence[str], total: int) -> tuple[str, str]:
    """The names of the notes a notice shows joined as the drawings do, and " N more after these." (with its space in
    front) when the notice does not name them all."""
    more = f" {total - len(names)} more after these." if total > len(names) else ""
    return _MIDDLE.join(names), more


def hand_deleted_notice(items: Sequence[tuple[str, str]]) -> Notice:
    """Notes deleted outside the app: ``items`` are ``(path, title)``. A box with Bring them back and Finish deleting (the
    main action, second, in the accent colour)."""
    shown = items[:HAND_NAMED]
    names, more = _five([title for _, title in shown], len(items))
    if len(items) == 1:
        text = f"1 note was deleted outside the app: {names}. It's still in the library's history."
    else:
        text = f"{len(items)} notes were deleted outside the app: {names}.{more} They're still in the library's history."
    return Notice("INFO", "hand_deleted", text, "Finish deleting", "hand_finish", title="Deleted in your folder",
                  other_label="Bring it back" if len(shown) == 1 else "Bring them back", other="hand_bring_back",
                  paths=tuple(rel for rel, _ in shown))


def _hashes(paths: Sequence[str], hashes: Mapping[str, str] | None) -> tuple[str, ...]:
    """The scan's hash of each path, in the paths' order; none at all when the scan gave none."""
    return tuple(hashes.get(rel, "") for rel in paths) if hashes else ()


def hand_edited_notice(items: Sequence[tuple[str, str]], hashes: Mapping[str, str] | None = None) -> Notice:
    """Notes edited outside the app: ``items`` are ``(path, title)``; ``hashes`` the scan's SHA-256 of each path. One note:
    Open note and Save my edit; several: one button, Save my edits, drawn in the accent colour."""
    shown = items[:HAND_NAMED]
    names, more = _five([title for _, title in shown], len(items))
    paths = tuple(rel for rel, _ in shown)
    history = "Your edits aren't in the library's history yet."
    if len(items) == 1:
        return Notice("INFO", "hand_edited", f"You edited {names}. {history}", "Save my edit", "hand_save",
                      title="Changed in your folder", other_label="Open note", other="open_hand_note", paths=paths,
                      hashes=_hashes(paths, hashes))
    return Notice("INFO", "hand_edited", f"You edited {len(items)} notes: {names}.{more} {history}", "Save my edits",
                  "hand_save", title="Changed in your folder", paths=paths, hashes=_hashes(paths, hashes), accent=True)


def hand_renamed_notice(items: Sequence[tuple[str, str, str]], hashes: Mapping[str, str] | None = None) -> Notice:
    """Notes renamed outside the app: ``items`` are ``(old path, new path, title)``. A rename is kept as it is and is not a
    deletion: the one button saves the new name."""
    shown = items[:HAND_NAMED]
    names, more = _five([f"{title} to {_file_name(new)}" for _, new, title in shown], len(items))
    if len(items) == 1:
        _, new, title = items[0]
        text = f"{title} was renamed to {_file_name(new)}. It's kept as it is."
    else:
        text = f"{len(items)} notes were renamed: {names}.{more} They're kept as they are."
    return Notice("INFO", "hand_renamed", text, "Save the new name" if len(items) == 1 else "Save the new names",
                  "hand_save", title="Renamed in your folder", paths=(paths := tuple(new for _, new, _ in shown)),
                  gone=tuple(old for old, _, _ in shown), hashes=_hashes(paths, hashes))


def hand_added_notice(items: Sequence[tuple[str, str]], hashes: Mapping[str, str] | None = None) -> Notice:
    """Notes added by hand: ``items`` are ``(path, file name)``."""
    shown = items[:HAND_NAMED]
    names, more = _five([name for _, name in shown], len(items))
    if len(items) == 1:
        text = f"{names} was added by hand. It's kept as it is, and isn't part of the backup until you save it."
    else:
        text = (f"{len(items)} notes were added by hand: {names}.{more} They're kept as they are, and aren't part of the "
                "backup until you save them.")
    return Notice("INFO", "hand_added", text, "Save it" if len(items) == 1 else "Save them", "hand_save",
                  title="Added to your folder", paths=(paths := tuple(rel for rel, _ in shown)),
                  hashes=_hashes(paths, hashes))


def deleted_list_notice() -> Notice:
    """The deleted list cannot be read: a warning, with Show in folder and the main action, Bring back the last saved copy."""
    return Notice("WARN", "deleted_list", "deleted.json in your library can't be read, so deleted videos aren't being "
                  "refused. Fix or delete that file, or bring back its last saved copy.", "Bring back the last saved copy",
                  "restore_deleted_list", title="Deleted list can't be read", other_label="Show in folder",
                  other="show_in_folder")


def _file_name(rel: str) -> str:
    return rel.rpartition("/")[2]


def is_hand_key(key: str) -> bool:
    """Whether a notice key is one of these (the ones the next look may take away again)."""
    return key in _HAND_KEYS


# ---- the phone inbox and the keys' expiry ----------------------------------------------------------------------------------
# Words from the task-steps design (collecting from the inbox, and renewing the keys). The inbox name is the only text of
# the person's in a phone notice, and an issue's own words are never in one: only its number.

_PHONE = "phone"
_NO_LINK = "phone:nolink"
_OUTSIDER = "phone:outsider"
_NAMED = 3  # the numbers a combined notice names; the rest are counted
_REMINDER_DAYS = 14
_MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                "November", "December")
_PHONE_PROBLEMS = {
    "offline": "Phone inbox: can't reach GitHub. Trying again in 5 minutes.",
    "refused": "Phone inbox: the laptop key was refused. Make a new one (phone guide, renewing keys).",
    "unreachable": "Phone inbox: the key can't reach {inbox}. Check the inbox name in settings and the key's permission.",
    "busy": "Phone inbox: GitHub isn't answering. Trying again in 5 minutes.",
    "public": "Phone inbox: {inbox} is public, so nothing is collected from it. Make it private on GitHub.",
    "cant_close": "Phone inbox: shares were picked up, but GitHub wouldn't close them. Give the laptop key Issues: Read and "
                  "write.",
}


def phone_notice(problem: str, inbox: str) -> Notice:
    """The one notice for what stopped the last check (``inbox.Collected.problem``), a row with Check now. ``inbox`` is
    the ``owner/name`` the check asked for."""
    if problem not in _PHONE_PROBLEMS:
        raise ValueError("not a problem the phone inbox reports")
    return Notice("WARN", _PHONE, _PHONE_PROBLEMS[problem].format(inbox=inbox), "Check now", "check_inbox")


def no_link_notice(items: Sequence[tuple[int, int]]) -> Notice:
    """One notice for every item in the inbox with no link (made by hand there, left open): ``items`` are
    ``(issue id, issue number)``. Their numbers, ascending: one, two or three are all named, more are the first three and
    "N more", so the notice stays a line however many there are."""
    return _items_notice("INFO", _NO_LINK, items, "item #{} has no link; close it on GitHub",
                         "items {} have no link; close them on GitHub")


def outsider_notice(items: Sequence[tuple[int, int]]) -> Notice:
    """The same for issues in the inbox that were not made by its owner or team: never collected, left open there."""
    return _items_notice("WARN", _OUTSIDER, items, "item #{} wasn't made by you; it was left open. Close it on GitHub.",
                         "items {} weren't made by you; they were left open. Close them on GitHub.")


def named_numbers(items: Sequence[tuple[int, int]]) -> list[int]:
    """The issue ids of the (at most three) items a combined notice for ``items`` names, in the order it names them."""
    return [issue_id for issue_id, _ in sorted(items, key=lambda item: item[1])[:_NAMED]]


def _items_notice(level: str, key: str, items: Sequence[tuple[int, int]], one: str, several: str) -> Notice:
    if not items:
        raise ValueError("a notice for items needs at least one")
    numbers = sorted(number for _, number in items)
    if len(numbers) == 1:
        text = "Phone inbox: " + one.format(numbers[0])
    else:
        if len(numbers) <= _NAMED:
            named = ", ".join(f"#{n}" for n in numbers[:-1]) + f" and #{numbers[-1]}"
        else:
            named = ", ".join(f"#{n}" for n in numbers[:_NAMED]) + f" and {len(numbers) - _NAMED} more"
        text = "Phone inbox: " + several.format(named)
    return Notice(level, key, text, "Dismiss", "dismiss")


def is_phone_key(key: str) -> bool:
    """Whether a notice key is one of the phone inbox's (the ones a check may take away or replace)."""
    return key in (_PHONE, _NO_LINK, _OUTSIDER)


def key_reminder_notice(expires: date | None, now: float) -> Notice | None:
    """From 14 days before ``expires`` (local days, the day itself included): the keys expire, and after it, expired.
    None before that and when no date is set. Days are whole local calendar days of ``now``, so the count changes at local
    midnight."""
    if expires is None:
        return None
    days = (expires - datetime.fromtimestamp(now).date()).days
    if days > _REMINDER_DAYS:
        return None
    on = f"{expires.day} {_MONTH_NAMES[expires.month - 1]} {expires.year}"
    if days < 0:
        text = f"Your phone and laptop keys expired on {on}. Renew both."
    else:
        when = "today" if days == 0 else "in 1 day" if days == 1 else f"in {days} days"
        text = f"Your phone and laptop keys expire on {on}, {when}. Renew both."
    return Notice("WARN" if days <= 0 else "INFO", "keys", text, "Renew…", "renew_keys")
