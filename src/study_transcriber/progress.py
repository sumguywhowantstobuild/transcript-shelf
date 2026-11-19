"""What the worker hands the window, and the pure functions that turn it into words.

The worker thread writes to a ``ProgressBox`` (the step it is on, the title and site once known, replies for the
reply line, what it has filed); the window reads the box on a timer and draws ``now_view`` and the replies. Nothing
here imports Qt, so every string the person sees is tested without a window.
"""

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from study_transcriber.line import Line
from study_transcriber.linkline import Command, Entry, Refusal, parse_line, tags_from_text
from study_transcriber.worker import Outcome


@dataclass(frozen=True)
class Progress:
    step: str
    started: float
    seconds: int | None  # the video's length in seconds, when known
    downloaded_bytes: int | None = None  # how much a download has fetched so far, once it has said
    at: float | None = None  # how far through the audio the engine says it is (seconds), once a line has come
    of: float | None = None  # the audio's length (seconds) as the engine reports it
    route: str = "video"  # "post": a written X post (the chips Get post, File); a link ending clears it with the rest


@dataclass(frozen=True)
class Reply:
    kind: str  # "plain" (muted), "ok" (text colour), "bad" (danger colour)
    text: str
    note: Path | None = None  # set: the reply line shows an "Open note" button that opens this path


@dataclass(frozen=True)
class Filed:
    title: str
    site: str
    tags: tuple[str, ...]
    note: Path
    filed_at: float  # time.time() when filed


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
CHIPS_FOR = {"video": CHIPS, "post": ("GET POST", "FILE")}
POST_DETAIL = "Text as given by X's embed; may be cut short."
IDLE = "Idle."
IDLE_BLOCKED = "Waiting for the problem above to be fixed."

_SITES = {"tiktok": "TikTok", "youtube": "YouTube", "facebook": "Facebook", "instagram": "Instagram", "x": "X"}
_OTHER_SITE = "Other site"


def site_name(platform: str) -> str:
    return _SITES.get(platform, _OTHER_SITE)


def _chip(step: str, route: str = "video") -> int:
    if route == "post":
        return 0 if step == "details" else 1  # GET POST, then FILE for everything after
    return {"download": 0, "transcribe": 1}.get(step, 2)  # check, write and anything else are the FILE chip


class ProgressBox:
    """What the worker hands to the window. Every method takes the lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._progress: Progress | None = None
        self._info: tuple[str, str] = ("", "")
        self._replies: list[Reply] = []
        self._filed: list[Filed] = []
        self._backup = 0

    def set_backup(self, commits: int) -> None:
        """How many commits GitHub does not have yet (0 clears the standing line)."""
        with self._lock:
            self._backup = commits

    def backup_notice(self) -> str:
        with self._lock:
            commits = self._backup
        if commits <= 0:
            return ""
        return f"backup pending: {commits} commit{'' if commits == 1 else 's'}"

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

    def add_filed(self, filed: Filed) -> None:
        with self._lock:
            self._filed.insert(0, filed)

    def filed(self) -> list[Filed]:
        with self._lock:
            return list(self._filed)


def step_reporter(box: ProgressBox, clock: Callable[[], float] = time.monotonic) -> Callable[[str, int | None], None]:
    """The worker's ``on_step``: the window shows the step and how long it has run. A download's byte count and a
    transcription's position arrive separately (``set_bytes``, ``set_progress``), so a new step starts without them.
    A step that keeps the same chip keeps its start time (check then write are one FILE chip). The ``details`` step
    only happens for an X post with no video, and from there the link stays on the post route until it ends."""
    def report(step: str, seconds: int | None) -> None:
        before = box.get()
        route = "post" if step == "details" or (before is not None and before.route == "post") else "video"
        same = before is not None and before.route == route and _chip(before.step, route) == _chip(step, route)
        box.set(Progress(step, before.started if same else clock(), seconds, route=route))
    return report


def finished_reporter(box: ProgressBox) -> Callable[[Outcome | None], None]:
    """The worker's ``finished``: clear the step, and say how a link that did not fail ended. A failure has
    already replied (``failed_reporter``), so it needs nothing here."""
    def finished(outcome: Outcome | None) -> None:
        box.set(None)
        if outcome is None:
            return
        site = site_name(outcome.platform)
        if outcome.kind == "filed":
            box.add_filed(Filed(outcome.title, site, tuple(outcome.tags), outcome.note, time.time()))
            box.reply(Reply("ok", f"Filed: {outcome.title} ({site})", outcome.note))
        else:
            box.reply(Reply("plain", f"Already filed: {outcome.title} ({site})", outcome.note))
    return finished


def failed_reporter(box: ProgressBox) -> Callable[[str, str, str], None]:
    def failed(url: str, step: str, message: str) -> None:
        box.reply(Reply("bad", f"Not filed ({step}): {message} Type retry to try it again."))
    return failed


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
    elapsed = f"{chips[chip].lower()} · {clock_text(now - progress.started)}"
    fraction: float | None = None
    percent = ""
    if progress.route == "post":
        detail = POST_DETAIL
    elif chip == 0:
        detail = f"{(progress.downloaded_bytes or 0) / 1_000_000:.1f} MB so far"
    elif chip == 1:
        length = progress.of or progress.seconds
        if progress.at is None:
            detail = "getting ready"
        elif length:
            detail = f"at {clock_text(progress.at)} of {clock_text(length)}"
            fraction = min(progress.at / length, 1.0)
            percent = f"{math.floor(fraction * 100)}%"
        else:
            detail = f"at {clock_text(progress.at)} · length not known"
    else:
        detail = "checking and writing the note"
    return NowView(chip, elapsed, site, title, detail, fraction, percent, chips)


def _place(line: Line, url: str) -> int:
    """The 1-based place of ``url`` among the waiting links; 1 when the worker has already taken it."""
    for place, item in enumerate(line.snapshot().waiting, start=1):
        if item.url == url:
            return place
    return 1


def add_reply(text: str, line: Line, blocked: bool, running_title: str) -> tuple[Reply | None, str | None]:
    """The add box's Enter or Add: act on the text and say what happened. Returns the reply and an action
    (``"quit"`` or None). A link is added even while a start-up problem blocks the worker: it is kept."""
    parsed = parse_line(text)
    if parsed is None:
        return Reply("plain", "Paste a link first."), None
    if isinstance(parsed, Refusal):
        if parsed.reason == "not a link":
            return Reply("bad", "That isn't a link or a video file."), None
        return Reply("bad", f"Not added: {parsed.reason}."), None
    if isinstance(parsed, Command):
        if parsed.name == "quit":
            return None, "quit"
        if parsed.name == "retry":
            return Reply("plain", f"Put {line.retry_failed()} failed link(s) back in the line"), None
        return Reply("plain", f"Cleared {len(line.clear_failed())} failed link(s)"), None
    assert isinstance(parsed, Entry)
    result = line.add(parsed.url, parsed.topic)
    if result == "added":
        number = _place(line, parsed.url)
        if blocked:
            return Reply("plain", f"Added as number {number}. It starts once the problem is fixed."), None
        tags = tags_from_text(parsed.topic)
        tag_words = f", tags: {', '.join(tags)}" if tags else ""
        return Reply("plain", f"Added as number {number}{tag_words}. Its title shows once the download starts."), None
    if result == "requeued":
        return Reply("plain", f"Put back in the line as number {_place(line, parsed.url)}."), None
    current = line.snapshot().current
    if current is not None and current.url == parsed.url:
        return Reply("plain", f"Already running now: {running_title or parsed.url}"), None
    return Reply("plain", f"Already waiting as number {_place(line, parsed.url)}: {parsed.url}"), None
