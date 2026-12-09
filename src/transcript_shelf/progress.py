"""What the worker hands the window, and the pure functions that turn it into words.

The worker thread writes to a ``ProgressBox`` (the step it is on, the title and site once known, replies for the
reply line, what it has filed); the window reads the box on a timer and draws ``now_view`` and the replies. Nothing
here imports Qt, so every string the person sees is tested without a window.
"""

import json
import math
import ntpath
import os
import re
import secrets
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path, PurePath, PureWindowsPath

from transcript_shelf import captions, download
from transcript_shelf.commit import BackupState, HandChanges
from transcript_shelf.line import Line
from transcript_shelf.linkline import (
    NETWORK_REFUSED, Command, Entry, Refusal, is_network_path, parse_line, tags_from_text,
)
from transcript_shelf.links import platform_for_host
from transcript_shelf.worker import Outcome


@dataclass(frozen=True)
class Progress:
    step: str
    started: float
    seconds: int | None  # the video's length in seconds, when known
    downloaded_bytes: int | None = None  # how much a download has fetched so far, once it has said
    at: float | None = None  # how far through the audio the engine says it is (seconds), once a line has come
    of: float | None = None  # the audio's length (seconds) as the engine reports it
    route: str = "video"  # "post": a written X post (the chips Get post, File); "file": a video file from the disk
    #                       (the chips Transcribe, File); a link ending clears it with the rest
    device: str | None = None  # "gpu" or "cpu": the device the engine step runs on (set on the transcribe step only)


@dataclass(frozen=True)
class Reply:
    kind: str  # "plain" (muted), "ok" (text colour), "bad" (danger colour)
    text: str
    note: Path | None = None  # set: the reply line shows an "Open note" button that opens this path
    again: tuple[str, str] | None = None  # (url, topic): the reply line shows "File it anyway", which adds them again
    again_file: str | None = None  # with ``again``, for a refused dropped file: File it anyway adds this file again
    # With ``note``: what the row says about the subtitles kept for this filing (the ``Outcome``'s own), for the reply's Read.
    filing_id: int | None = None  # the ``links`` row id; names the kept captions file
    captions: str | None = None  # "short", "kept", "failed" or "none"; None when the outcome does not say
    copy: str | None = None  # set: the reply line shows a "Copy folder" button that puts this text on the clipboard
    # Bringing a deleted note back (a study library only): ``restore_rel`` is the note's name in the folder (the line that says it
    # was deleted: "Bring it back"); ``restore_video`` is ``(platform, video_id)`` (a link pasted again: "Bring back my note",
    # which finds the note in the history by what it says). A reply with ``restore_rel`` is kept against later plain replies.
    restore_rel: str | None = None
    restore_video: tuple[str, str] | None = None


@dataclass(frozen=True)
class NowView:
    active: int | None  # the chip lit: 0 DOWNLOAD, 1 TRANSCRIBE, 2 FILE; None is idle (no chips, no title, no bar)
    elapsed: str  # "transcribe · 0:43"; "" when idle
    site: str
    title: str
    detail: str
    fraction: float | None  # 0..1 for the block bar, only while transcribing with a known length
    percent: str  # "64%" with a fraction, else ""
    chips: tuple[str, ...] = ()  # the chip names on show for this link's route; () is idle


CHIPS = ("DOWNLOAD", "TRANSCRIBE", "FILE")
CHIPS_FOR = {"video": CHIPS, "post": ("GET POST", "FILE"), "file": ("TRANSCRIBE", "FILE")}
POST_DETAIL = "Text as given by X's embed; may be cut short."
FILE_DETAILS = "looking up the link's details"  # a file with a link: the site is asked about the link first
IDLE = "Idle."
IDLE_PHONE = "Idle. New shares from your phone start on their own."  # the window's, while a phone route exists
IDLE_BLOCKED = "Waiting for the problem above to be fixed."

_ON_DEVICE = {"gpu": "the graphics card", "cpu": "the processor"}
_SITES = {"tiktok": "TikTok", "youtube": "YouTube", "facebook": "Facebook", "instagram": "Instagram", "x": "X"}
_OTHER_SITE = "Other site"


def site_name(platform: str) -> str:
    return _SITES.get(platform, _OTHER_SITE)


def _chip(step: str, route: str = "video") -> int:
    if route == "post":
        return 0 if step == "details" else 1  # GET POST, then FILE for everything after
    if route == "file":  # the link's details and the copy, check and engine are all TRANSCRIBE; then FILE
        return 0 if step in ("details", "transcribe") else 1
    return {"download": 0, "transcribe": 1}.get(step, 2)  # check, write and anything else are the FILE chip


class ProgressBox:
    """What the worker hands to the window. Every method takes the lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._progress: Progress | None = None
        self._info: tuple[str, str] = ("", "")
        self._replies: list[Reply] = []
        self._backup = BackupState("unknown")
        self._backup_wanted = False
        self._push_wanted = False
        self._stuck = False
        self._hand_changes: HandChanges | None = None
        self._deleted_list_problem = False
        self._device: str | None = None

    def set_device(self, device: str) -> None:
        """The device the running link's engine step will use (``gpu`` or ``cpu``), said by the worker as the link starts."""
        with self._lock:
            self._device = device

    def device(self) -> str | None:
        with self._lock:
            return self._device

    def set_hand_changes(self, changes: HandChanges) -> None:
        """The notes a person deleted or changed by hand, as the worker last found them. A scan that could not ask git
        (``problem`` set) changes nothing, so the notices already shown stay."""
        if changes.problem is not None:
            return
        with self._lock:
            self._hand_changes = changes

    def hand_changes(self) -> HandChanges | None:
        """What the last good scan found; None before the worker has looked."""
        with self._lock:
            return self._hand_changes

    def set_deleted_list_problem(self, problem: str | None) -> None:
        """Whether deleted.json could be read the last time the worker looked (a problem means it is refusing nothing)."""
        with self._lock:
            self._deleted_list_problem = problem is not None

    def deleted_list_problem(self) -> bool:
        with self._lock:
            return self._deleted_list_problem

    def set_backup(self, state: BackupState) -> None:
        """The backup's state, as the worker last found it."""
        with self._lock:
            self._backup = state

    def backup(self) -> BackupState:
        with self._lock:
            return self._backup

    def request_backup(self) -> None:
        """The window's Try now. However often it is pressed before the worker looks, it is one try."""
        with self._lock:
            self._backup_wanted = True

    def take_backup_request(self) -> bool:
        with self._lock:
            wanted, self._backup_wanted = self._backup_wanted, False
            return wanted

    def request_push(self) -> None:
        """A delete or a bring back asks the worker to send the commit it made, as Try now does but without a word on the
        reply line. However often it is asked before the worker looks, it is one push."""
        with self._lock:
            self._push_wanted = True

    def take_push_request(self) -> bool:
        with self._lock:
            wanted, self._push_wanted = self._push_wanted, False
            return wanted

    def set_stuck(self) -> None:
        """A run could not be stopped: the window shows it as an error notice."""
        with self._lock:
            self._stuck = True

    def take_stuck(self) -> bool:
        with self._lock:
            stuck, self._stuck = self._stuck, False
            return stuck

    def set(self, progress: Progress | None) -> None:
        """The step on show. None (a link ended) also clears its title and site."""
        with self._lock:
            self._progress = progress
            if progress is None:
                self._info = ("", "")

    def get(self) -> Progress | None:
        with self._lock:
            return self._progress

    def set_bytes(self, count: int) -> None:
        """How many bytes the download has fetched. Kept only while a download is the step on show, so a late
        count never lands on the next step."""
        with self._lock:
            if self._progress is not None and self._progress.step == "download":
                self._progress = replace(self._progress, downloaded_bytes=count)

    def set_progress(self, at: float, of: float) -> None:
        """How far through the audio the engine says it is, and the audio's length. Kept only while a transcription
        is the step on show, for the same reason as ``set_bytes``."""
        with self._lock:
            if self._progress is not None and self._progress.step == "transcribe":
                self._progress = replace(self._progress, at=at, of=of)

    def set_info(self, title: str, platform: str) -> None:
        with self._lock:
            self._info = (title, site_name(platform))

    def info(self) -> tuple[str, str]:
        with self._lock:
            return self._info

    def say(self, message: str) -> None:
        self.reply(Reply("plain", message))

    def reply(self, reply: Reply) -> None:
        with self._lock:
            self._replies.append(reply)

    def take_replies(self) -> list[Reply]:
        with self._lock:
            taken, self._replies = self._replies, []
            return taken


def step_reporter(box: ProgressBox, clock: Callable[[], float] = time.monotonic) -> Callable[[str, int | None], None]:
    """The worker's ``on_step``: the window shows the step and how long it has run. A download's byte count and a
    transcription's position arrive separately (``set_bytes``, ``set_progress``), so a new step starts without them.
    A step that keeps the same chip keeps its start time (check then write are one FILE chip). The ``details`` step
    only happens for an X post with no video, and from there the link stays on the post route until it ends. A file
    from the disk says ``file`` before any real step: that puts the link on the file route (its ``details`` step, for
    the link it came with, is then no post), and it stays there until the link ends."""
    def report(step: str, seconds: int | None) -> None:
        before = box.get()
        if step == "file":
            step, route = "transcribe", "file"  # shown as TRANSCRIBE from the first moment
        elif before is not None and before.route == "file":
            route = "file"
        else:
            route = "post" if step == "details" or (before is not None and before.route == "post") else "video"
        same = before is not None and before.route == route and _chip(before.step, route) == _chip(step, route)
        device = box.device() if step == "transcribe" else None  # only the engine step runs on a device
        box.set(Progress(step, before.started if same else clock(), seconds, route=route, device=device))
    return report


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def deleted_on_words(day: date, today: date) -> str:
    """``3 Nov``, with the year (``3 Nov 2025``) when it is not this year."""
    words = f"{day.day} {_MONTHS[day.month - 1]}"
    return words if day.year == today.year else f"{words} {day.year}"


def finished_reporter(box: ProgressBox, today: Callable[[], date] = date.today) -> Callable[[Outcome | None], None]:
    """The worker's ``finished``: clear the step, and say how a link that did not fail ended. A failure has
    already replied (``failed_reporter``), so it needs nothing here. The Filed today row is not added here: the
    worker's ``line.done(id, filed)`` keeps it. A video refused because it is on the deleted list replies with its
    date and title and the link to add again (the window's File it anyway button)."""
    def finished(outcome: Outcome | None) -> None:
        box.set(None)
        if outcome is None:
            return
        site = site_name(outcome.platform)
        # ``filing_id`` and ``captions`` are the outcome's own names for the subtitles kept (Task 24, the caption store's half).
        kept = {"filing_id": getattr(outcome, "filing_id", None), "captions": getattr(outcome, "captions", None)}
        if outcome.kind == "filed":
            box.reply(Reply("ok", f"Filed: {outcome.title} ({site})", outcome.note, **kept))
        elif outcome.kind == "deleted" and outcome.deleted_on is not None:
            when = deleted_on_words(outcome.deleted_on, today())
            video = (outcome.platform, outcome.video_id) if outcome.video_id else None
            box.reply(Reply("plain", f"You deleted this on {when}: {outcome.title} ({site}).",
                            again=(outcome.url, outcome.topic), again_file=outcome.file_path, restore_video=video))
        else:
            box.reply(Reply("plain", f"Already filed: {outcome.title} ({site})", outcome.note, **kept))
    return finished


def failed_reporter(box: ProgressBox) -> Callable[[str, str, str], None]:
    def failed(url: str, step: str, message: str) -> None:
        box.reply(Reply("bad", f"Not filed ({step}): {message} It's under Needs you."))
        if is_unstoppable(message):
            box.set_stuck()
    return failed


def is_unstoppable(message: str) -> bool:
    """A failure whose run could not be stopped (its program may still be running), known by the tool's own words."""
    return message.startswith((captions.UNSTOPPABLE_MESSAGE, download.UNSTOPPABLE_MESSAGE))


def info_reporter(box: ProgressBox) -> Callable[[str, str], None]:
    return box.set_info


def clock_text(seconds: float) -> str:
    total = int(max(0, seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


def age_text(seconds: float) -> str:
    if seconds < 60:
        return "now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    return f"{int(seconds // 3600)}h"


def blocks(fraction: float, count: int) -> list[str]:
    """The block bar: ``fill`` blocks, one ``lead`` block, then ``track``. Anything above zero shows at least one."""
    lit = min(count, max(1, round(fraction * count))) if fraction > 0 else 0
    return ["fill" if i < lit - 1 else "lead" if i == lit - 1 else "track" for i in range(count)]


def now_view(progress: Progress | None, info: tuple[str, str], now: float, blocked: bool) -> NowView:
    """What the Now panel says for the step on show (``None`` is idle)."""
    if progress is None:
        return NowView(None, "", "", "", IDLE_BLOCKED if blocked else IDLE, None, "")
    chip = _chip(progress.step, progress.route)
    chips = CHIPS_FOR.get(progress.route, CHIPS)
    title, site = info
    name = chips[chip].lower()
    if progress.step == "transcribe" and progress.device in _ON_DEVICE:
        name += f" on {_ON_DEVICE[progress.device]}"  # the engine step names where it runs, for the whole step
    elapsed = f"{name} · {clock_text(now - progress.started)}"
    fraction: float | None = None
    percent = ""
    if progress.route == "post":
        detail = POST_DETAIL
    elif progress.route == "file":
        if chip == 1:
            detail = "checking and writing the note"
        elif progress.step == "details":
            detail = FILE_DETAILS
        else:
            detail, fraction, percent = _transcribe_view(progress)
    elif chip == 0:
        detail = f"{(progress.downloaded_bytes or 0) / 1_000_000:.1f} MB so far"
    elif chip == 1:
        detail, fraction, percent = _transcribe_view(progress)
    else:
        detail = "checking and writing the note"
    return NowView(chip, elapsed, site, title, detail, fraction, percent, chips)


def _transcribe_view(progress: Progress) -> tuple[str, float | None, str]:
    """The words, the bar's fraction and the percentage of a transcription under way."""
    length = progress.of or progress.seconds
    if progress.at is None:
        return "getting ready", None, ""
    if length:
        fraction = min(progress.at / length, 1.0)
        return f"at {clock_text(progress.at)} of {clock_text(length)}", fraction, f"{math.floor(fraction * 100)}%"
    return f"at {clock_text(progress.at)} · length not known", None, ""


def _place(line: Line, url: str, file_id: str | None = None) -> int:
    """The 1-based place among the waiting links of the link ``url`` (never a file that came with the same link), or
    of the file item whose own id is ``file_id``; 1 when the worker has already taken it."""
    for place, item in enumerate(line.snapshot().waiting, start=1):
        if (item.file_id == file_id) if file_id is not None else (item.url == url and item.file_path is None):
            return place
    return 1


CHANGED_WHILE_TYPING = "The list changed while you typed. Check the number and type it again."


def _id_at(board_: "Board", number: int) -> int | None:
    """The id of the link shown with ``number`` on ``board_`` (Waiting or Needs you), None when no row has it."""
    for shown, item in (*board_.waiting, *board_.failed):
        if shown == number:
            return item.id
    return None


def _number_reply(command: Command, line: Line, typed: "Board | None", now: "Board | None") -> Reply:
    """``remove N``, ``retry N`` or ``clear N``: N is the number shown beside a link (one running number over Waiting
    then Needs you). It is turned into the link's id against the board the person was looking at when they began to
    type (``typed``), not the line as it is now, which the worker may have moved since; then the same state-checked
    reply the button gives is used. If the board drawn now (``now``) shows a different link under N (or N on one board
    only), the list changed while the number was being chosen, so nothing is done and the person is told to type it
    again. Without a typed board, the line's board now is used."""
    current = typed if typed is not None else _board_now(line.snapshot())
    if now is not None and _id_at(current, command.number) != _id_at(now, command.number):
        return Reply("plain", CHANGED_WHILE_TYPING)
    if command.name == "remove":
        for number, item in current.waiting:
            if number == command.number:
                return remove_reply(line, item.id)
        return Reply("plain", f"Nothing waiting at number {command.number}.")
    for number, item in current.failed:
        if number == command.number:
            return (retry_reply if command.name == "retry" else clear_reply)(line, item.id)
    return Reply("plain", f"Nothing under Needs you at number {command.number}.")


def add_reply(text: str, line: Line, blocked: bool, running_title: str,
              board: "Board | None" = None, drawn: "Board | None" = None, *,
              source: str = "paste") -> tuple[Reply | None, str | None]:
    """The add box's Enter or Add: act on the text and say what happened. Returns the reply and an action
    (``"quit"`` or None). A link is added even while a start-up problem blocks the worker: it is kept. ``board`` is
    the one the person was looking at when they began to type; typed numbers are read against it. ``drawn`` is the
    board on screen now: a number that means another link there is refused (see ``_number_reply``). ``source`` is the
    new row's ``source`` (the command says ``command``; the paste bar's is ``paste``)."""
    parsed = parse_line(text)
    if parsed is None:
        return Reply("plain", EMPTY_BOX), None
    if isinstance(parsed, Refusal):
        if parsed.reason == "not a link":
            return Reply("bad", "That isn't a link or a video file."), None
        if parsed.reason == NETWORK_REFUSED:  # a whole sentence of its own, not a reason to put after "Not added:"
            return Reply("bad", NETWORK_REFUSED), None
        return Reply("bad", f"Not added: {parsed.reason}."), None
    if isinstance(parsed, Command):
        if parsed.name == "quit":
            return None, "quit"
        if parsed.number is not None:
            return _number_reply(parsed, line, board, drawn), None
        return (retry_all_reply(line) if parsed.name == "retry" else clear_all_reply(line)), None
    assert isinstance(parsed, Entry)
    if parsed.file is not None:
        return _add_file(parsed, line, blocked), None
    result = line.add(parsed.url, parsed.topic, source=source, again=parsed.again)
    if result == "added":
        number = _place(line, parsed.url)
        if blocked:
            return Reply("plain", f"Added as number {number}. It starts once the problem is fixed."), None
        # The item's own topic: "again" with no topic puts a failed link back with the topic it had.
        added = next((i for i in line.snapshot().waiting if i.url == parsed.url and i.file_path is None), None)
        tags = tags_from_text(added.topic if added is not None else parsed.topic)
        tag_words = f", tags: {', '.join(tags)}" if tags else ""
        return Reply("plain", f"Added as number {number}{tag_words}. Its title shows once the download starts."), None
    if result == "needs you":  # a failed link pasted again (without "again") is not put back; its Retry does that
        current = _board_now(line.snapshot())
        for number, item in current.failed:
            if item.url == parsed.url and item.file_path is None:
                words = f"Already under Needs you as number {number}. Press its Retry to try again."
                return Reply("plain", words), None
        return Reply("plain", "Already under Needs you. Press its Retry to try again."), None  # it moved on meanwhile
    current_item = line.snapshot().current
    if current_item is not None and current_item.url == parsed.url and current_item.file_path is None:
        return Reply("plain", f"Already running now: {running_title or parsed.url}"), None
    return Reply("plain", f"Already waiting as number {_place(line, parsed.url)}: {parsed.url}"), None


EMPTY_BOX = "Paste a link first, or drop a video file on the window."
FOLDER_REFUSED = "Drop one video or audio file, not a folder."
FILE_NOT_FOUND = "File not found: check the location and try again."
_COPY_WORDS = "The file is copied when its turn comes; yours is never moved."


def _add_file(parsed: Entry, line: Line, blocked: bool) -> Reply:
    """A file typed or dropped: a folder or a path with nothing at it is refused at once; anything else joins the line,
    which always takes a file (the same file twice is two items, as the design says). The file is not read here."""
    path = Path(parsed.file)
    if path.is_dir():
        return Reply("bad", FOLDER_REFUSED)
    if not path.is_file():
        return Reply("bad", FILE_NOT_FOUND)
    file_id = "file-" + secrets.token_hex(6)  # the item's own id for its notes: kept across its retries
    line.add(parsed.url, parsed.topic, source="file", file_path=parsed.file, file_id=file_id, again=parsed.again)
    number = _place(line, parsed.url, file_id)
    name = PureWindowsPath(parsed.file).name
    if blocked:
        return Reply("plain", f"Added as number {number}: {name}. It starts once the problem is fixed.")
    if parsed.url:
        platform = platform_for_host(parsed.url)
        link = f", with its {site_name(platform)} link" if platform != "other" else ", with its link"
    else:
        link = ". No link, so it is filed under other"
    return Reply("plain", f"Added as number {number}: {name}{link}. {_COPY_WORDS}")


# ---- the three lists: numbers, row words and the replies of their buttons ---------------------------------------

@dataclass(frozen=True)
class Board:
    """Waiting then Needs you, with one running number across both (the design's one way of pointing at a link
    everywhere): waiting rows 1..W in run order, failed rows W+1..W+F."""
    waiting: list[tuple[int, object]]
    failed: list[tuple[int, object]]


def board(snapshot) -> Board:
    waiting = list(enumerate(snapshot.waiting, start=1))
    failed = list(enumerate(snapshot.failed, start=len(waiting) + 1))
    return Board(waiting, failed)


_board_now = board  # ``add_reply`` has a parameter that hides the name ``board``


STEP_TAGS = {"download": "DOWNLOAD", "details": "DETAILS", "transcribe": "TRANSCRIBE", "check": "CHECK",
             "write": "WRITE"}

_SCHEME = re.compile(r"^https?://", re.IGNORECASE | re.ASCII)
_WWW = re.compile(r"^www\.", re.IGNORECASE | re.ASCII)


def file_name(item) -> str:
    """The name, with its extension, of the file an item was made from; ``""`` for a link."""
    path = getattr(item, "file_path", None)
    return (PureWindowsPath(path).name or path) if path else ""


def row_title(item) -> str:
    """A file's name; else the title once the details are known; else the link without ``https://`` and a leading
    ``www.``."""
    name = file_name(item)
    if name:
        return name
    if item.title:
        return item.title
    return _WWW.sub("", _SCHEME.sub("", item.url, count=1), count=1)


def site_for(item) -> str:
    """The site's name: from the platform once the details are known, else from the link's host, else
    ``Other site``."""
    if item.platform:
        return site_name(item.platform)
    return site_name(platform_for_host(item.url))


def row_sub(item) -> str:
    """The line under a waiting row's title. A link: its site, then its tags when the topic has any, with
    ``filed again on purpose`` after the site when it was added marked again, ``from your phone`` when it came from
    the phone's inbox and ``from a command`` when the command added it (a pasted link has no word of its own; a command's
    link marked again says both). A file: ``<Site> link · your file``, or
    ``no link, filed under other · your file`` with no link; the tags follow."""
    tags = tags_from_text(item.topic)
    after = f" · {', '.join(tags)}" if tags else ""
    if getattr(item, "file_path", None):
        if not item.url:
            return "no link, filed under other · your file" + after
        site = site_for(item)
        return ("Link" if site == _OTHER_SITE else f"{site} link") + " · your file" + after
    source = getattr(item, "source", "")
    if source == "phone":  # shared from the phone's inbox; a pasted link has no word of its own
        return site_for(item) + " · from your phone" + after
    again = " · filed again on purpose" if getattr(item, "again", 0) else ""
    if source == "command":  # added by ``tshelf add``
        return site_for(item) + " · from a command" + again + after
    return site_for(item) + again + after


def file_note(failed_item, board_: "Board", running) -> str:
    """What a failed link's row says while a file that came with the same link is in the line (or running): where it
    is, and that the row leaves once the file is filed. ``""`` when there is no such file; a row with no link
    (a file's own) matches nothing."""
    if not failed_item.url:
        return ""
    if running is not None and running.file_path is not None and running.url == failed_item.url:
        return "Your file is running now; this leaves once it is filed."
    for number, item in board_.waiting:
        if item.file_path is not None and item.url == failed_item.url:
            return f"Your file is in the line as number {number}; this leaves once it is filed."
    return ""


def _failed_item(line: Line, id: int):
    return next((i for i in line.snapshot().failed if i.id == id), None)


def remove_reply(line: Line, id: int) -> Reply:
    """What a Remove button (or typed ``remove N`` once N is turned into an id) says. It acts on this id only."""
    item = line.remove(id)
    if item is None:
        return Reply("plain", "That link is no longer waiting.")
    if item.file_path:  # a file with no link has no address to name: it is named by its file name
        return Reply("plain", f"Removed: {file_name(item)}. Drop it again to put it back.")
    return Reply("plain", f"Removed: {item.url}. Paste it again to put it back.")


def retry_reply(line: Line, id: int) -> Reply:
    # Read the failure first: a retried link is waiting again, with its step and message gone.
    item = _failed_item(line, id)
    if not line.retry(id):
        return Reply("plain", "That link no longer needs you.")
    if item is None:  # it failed between the read and the retry: find it again by id for its words
        item = next((i for i in line.snapshot().waiting if i.id == id), None)
    if item is None:  # it has moved on again already (the worker took it): nothing more is known about it
        return Reply("plain", "Back in the line.")
    reused = ". The kept audio is reused." if item.step == "transcribe" and item.audio else ""
    return Reply("plain", f"Back in the line: {row_title(item)}{reused}")


def clear_reply(line: Line, id: int) -> Reply:
    item = line.clear(id)
    if item is None:
        return Reply("plain", "That link no longer needs you.")
    return Reply("plain", f"Cleared: {row_title(item)}. Paste the link again to bring it back.")


def retry_all_reply(line: Line) -> Reply:
    count = line.retry_failed()
    if count == 0:
        return Reply("plain", "Nothing needs you.")
    return Reply("plain", f"Back in the line: {count} link{'' if count == 1 else 's'}.")


def clear_all_reply(line: Line) -> Reply:
    count = len(line.clear_failed())
    if count == 0:
        return Reply("plain", "Nothing needs you.")
    return Reply("plain", f"Cleared {count}. Paste a link again to bring it back.")


def obsidian_url(path: PurePath) -> str:
    """The address that opens ``path`` in Obsidian: every character that is not a plain letter or digit is
    percent-encoded (including ``/`` and ``\\``), so the path cannot add a second parameter."""
    return "obsidian://open?path=" + urllib.parse.quote(str(path), safe="")


_OBSIDIAN_LIST_LIMIT = 1_000_000  # Obsidian's own list is a few lines; a file this big is not it


def obsidian_knows(folder: PurePath) -> bool | None:
    """Whether Obsidian has ``folder`` as a vault or inside one, read (only read) from its own list,
    ``%APPDATA%\\obsidian\\obsidian.json`` (``{"vaults": {"<id>": {"path": "C:\\\\...", ...}}}``). Obsidian opens
    ``obsidian://open?path=`` only inside a vault it already has, and says "Vault not found" for any other place. True when a
    vault is that folder or holds it (the paths are compared as text by
    Windows' rules: case, slashes, a trailing separator, dot parts; no vault path is ever looked up on the file system, so a
    listed share that is gone is not touched, and a folder reached through a link is not matched); False when the list was
    read, every entry was a full Windows path and none is it; None, "don't know", for a missing, unreadable, too large or
    oddly shaped list, or when an entry that is not it could not be understood (the list cannot then be trusted to be whole):
    the button then opens as it always did. One small local file, read when the button is pressed."""
    base = os.environ.get("APPDATA")
    if not base:
        return None
    try:
        with open(Path(base) / "obsidian" / "obsidian.json", "rb") as file:
            raw = file.read(_OBSIDIAN_LIST_LIMIT + 1)
        if len(raw) > _OBSIDIAN_LIST_LIMIT:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):  # (a bad UTF-8 or JSON text is a ValueError)
        return None
    vaults = data.get("vaults") if isinstance(data, dict) else None
    if not isinstance(vaults, dict):
        return None
    understood = True
    wanted = ntpath.normcase(ntpath.normpath(str(folder)))
    for entry in vaults.values():
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str) or "\x00" in path or not ntpath.isabs(path):
            understood = False  # not a full Windows path (empty, relative, drive-relative): no answer can be read from it
            continue
        vault = ntpath.normcase(ntpath.normpath(path))
        # The folder itself, or a larger vault holding it (plan 4 design D2: Obsidian matches ``path`` against the vault
        # that holds it and opens the rest inside that vault).
        if wanted == vault or wanted.startswith(vault.rstrip("\\") + "\\"):
            return True
    return False if understood else None


def note_target(path: Path, knows: bool | None) -> str | Path:
    """What opens a note, given what ``obsidian_knows`` said about its folder: Obsidian's address when it has the folder (True);
    in every other case the note's own path, which Windows opens in its app for .md files. (A False answer never gets here with
    an address: the caller says how to add the folder instead. A None, no Obsidian or a list that can't be read, must not make an
    ``obsidian://`` address, which a computer with no Obsidian cannot open.) The row's Open note and the Read panel's Open in
    Obsidian both use this."""
    return obsidian_url(path) if knows is True else path


def obsidian_unknown_reply(folder: PurePath) -> Reply:
    """What Open in Obsidian says, instead of opening, for a folder Obsidian does not have as a vault. The folder can be
    copied from the reply line's button (the words are plain text; the person pastes the folder into Obsidian's picker)."""
    return Reply("plain", f"Obsidian doesn't know this folder yet. In Obsidian, use Open folder as vault on {folder}, then "
                 "press Open in Obsidian again.", copy=str(folder))


# What Copy folder says, on the board's reply line and in the Read panel's footer alike.
OBSIDIAN_COPIED = ("Copied the folder. In Obsidian, use Open folder as vault, paste it, then press Open in Obsidian "
                   "again.")


def file_anyway_reply(line: Line, url: str, topic: str, running_title: str = "", file_path: str | None = None) -> Reply:
    """The reply line's File it anyway: the refused link goes into the line marked ``again`` (the worker then skips the
    deleted check and takes the video off the list once it is filed), and the reply says where it stands. A link that
    is already waiting or running is only marked, and is answered in the add box's words for that. A refused dropped
    file (``file_path``) goes in again as a file item of its own, with a new id, the same way the add box adds one."""
    if file_path is not None:
        file_id = "file-" + secrets.token_hex(6)
        line.add(url, topic, source="file", file_path=file_path, file_id=file_id, again=True)
        return Reply("plain", f"Added as number {_place(line, url, file_id)}. It comes off the deleted list once it is "
                     "filed.")
    if line.add(url, topic, again=True) == "added":
        return Reply("plain", f"Added as number {_place(line, url)}. It comes off the deleted list once it is filed.")
    current_item = line.snapshot().current
    if current_item is not None and current_item.url == url:
        return Reply("plain", f"Already running now: {running_title or url}")
    return Reply("plain", f"Already waiting as number {_place(line, url)}: {url}")
