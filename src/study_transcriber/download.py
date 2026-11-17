"""The yt-dlp and FFprobe calls: the commands, reading what yt-dlp says, and the downloader.

yt-dlp reads pages written by strangers, so everything it prints is checked before it is
trusted: the metadata is read defensively (``parse_metadata`` raises only ``StepFailed``) and
the path of the finished download is used only when it names a file inside the run folder.
The pasted link is never put in a shell and never looks like an option: it comes after ``--``.
"""

import json
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from study_transcriber.names import safe_id
from study_transcriber.proc import Result, run, run_watched
from study_transcriber.startup import Tools

LIVE_MESSAGE = "This is a live stream; paste it again once it has ended."
FAILED_MESSAGE = ("Could not download that video. It may be private, removed, or the site changed. "
                  "Save the video and open it in Buzz instead.")
DOWNLOAD_STALL_SECONDS = 300  # a download that shows no progress for this long is stopped
STALL_MESSAGE = "No new data for 5 minutes, so the download was stopped."
UNSTOPPABLE_MESSAGE = ("The stuck download could not be stopped. Close this window and open it again; "
                       "if links still fail, restart the laptop.")
PROGRESS_PREFIX = "[st-bytes] "  # starts each progress line yt-dlp prints, so it cannot be taken for the path
_STDERR_NAME = "ytdlp-download.err"  # yt-dlp's stderr, kept in the run folder for diagnosis
_MAX_BYTE_DIGITS = 15  # a count with more digits than this (a thousand terabytes) is rubbish, not progress
_UPDATE_SECONDS = 120  # a stuck update must not hold up the line for ever

# Controlled settings on every call: no outside configuration or plugins, only Deno as a
# JavaScript runtime, no components fetched from the internet, one video, never a live stream.
_GLOBAL_FLAGS = [
    "--ignore-config", "--no-plugin-dirs", "--no-js-runtimes", "--js-runtimes", "deno",
    "--no-remote-components", "--no-playlist", "--playlist-items", "1", "--impersonate", "chrome",
    "--match-filters", "!is_live",
]
# --progress is needed because --print makes yt-dlp quiet; --newline gives each report its own line on stdout.
_DOWNLOAD_FLAGS = ["-f", "ba/b", "-x", "--audio-format", "mp3", "--restrict-filenames",
                   "--progress", "--newline", "--progress-template",
                   "download:" + PROGRESS_PREFIX + "%(progress.downloaded_bytes)s"]


class StepFailed(Exception):
    """A step of a link's journey failed; ``message`` is the plain-words reason shown to the person."""

    def __init__(self, step: str, message: str) -> None:
        super().__init__(message)
        self.step = step
        self.message = message


@dataclass(frozen=True)
class VideoInfo:
    platform: str
    video_id: str
    title: str
    creator: str
    duration_seconds: int | None
    page_url: str
    is_live: bool


def platform_for(extractor_key: str) -> str:
    """The platform name from yt-dlp's extractor key (case-insensitive prefix), else ``other``."""
    key = extractor_key.lower()
    for platform in ("tiktok", "facebook", "instagram", "youtube"):
        if key.startswith(platform):
            return platform
    return "other"


def metadata_command(tools: Tools, url: str) -> list[str]:
    return [*tools.ytdlp, *_GLOBAL_FLAGS, "-j", "--skip-download", "--", url]


def download_command(tools: Tools, url: str, run_dir: Path, info: VideoInfo) -> list[str]:
    # yt-dlp reads % in an output name as a template field, so a % in the folder is doubled.
    name = str(run_dir / f"{info.platform}-{safe_id(info.video_id)}").replace("%", "%%")
    return [*tools.ytdlp, *_GLOBAL_FLAGS, *_DOWNLOAD_FLAGS, "-o", name + ".%(ext)s",
            "--print", "after_move:filepath", "--", url]


def update_command(tools: Tools) -> list[str]:
    return [*tools.ytdlp, "--ignore-config", "--no-plugin-dirs", "-U"]


def update_ytdlp(tools: Tools) -> None:
    """The once-per-session yt-dlp update. Whatever happens to it, the line carries on."""
    try:
        run(update_command(tools), timeout=_UPDATE_SECONDS)
    except OSError:
        pass


def parse_metadata(out: str) -> VideoInfo:
    """Read yt-dlp's ``-j`` line. Missing or wrong-typed fields get fallbacks; without a usable id
    (the note and the file need one) or without a JSON object it raises ``StepFailed``."""
    first = next((line for line in out.splitlines() if line.strip()), "")
    try:
        data = json.loads(first)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise StepFailed("download", FAILED_MESSAGE)
    video_id = data.get("id")
    if isinstance(video_id, int) and not isinstance(video_id, bool):
        video_id = str(video_id)
    if not isinstance(video_id, str) or not video_id.strip():
        raise StepFailed("download", FAILED_MESSAGE)
    return VideoInfo(
        platform=platform_for(_text(data.get("extractor_key"))),
        video_id=video_id,
        title=_text(data.get("title")),
        creator=next((c for c in (_text(data.get(k)) for k in ("uploader", "channel", "creator")) if c), ""),
        duration_seconds=_seconds(data.get("duration")),
        page_url=_text(data.get("webpage_url")) or _text(data.get("original_url")),
        is_live=data.get("is_live") is True,
    )


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _seconds(value: object) -> int | None:
    """Whole seconds from a number, rounded down; None for anything else, negative or not finite."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return math.floor(value) if value >= 0 else None


def probe_duration(tools: Tools, audio: Path) -> int | None:
    """The audio's length in whole seconds from FFprobe, or None when it cannot say."""
    command = [*tools.ffprobe, "-v", "error", "-show_entries", "format=duration",
               "-of", "default=noprint_wrappers=1:nokey=1", str(audio)]
    try:
        result = run(command)
    except OSError:
        return None
    if result.code != 0:
        return None
    try:
        return _seconds(float(result.out.strip()))
    except ValueError:
        return None


def fetch_info(tools: Tools, url: str) -> VideoInfo:
    """Ask yt-dlp about the video without downloading it. A live stream is refused: yt-dlp's match
    filter skips it, so it prints nothing and exits 0."""
    result = _run_ytdlp(metadata_command(tools, url))
    if not result.out.strip():
        raise StepFailed("download", LIVE_MESSAGE)
    info = parse_metadata(result.out)
    if info.is_live:
        raise StepFailed("download", LIVE_MESSAGE)
    return info


def _ignore_bytes(count: int) -> None:
    pass


class _DownloadWatch:
    """What the watched runner asks while yt-dlp runs: which of its lines are progress, and whether the run
    folder is still growing. It also keeps the last line that is not a progress line: the printed path."""

    def __init__(self, run_dir: Path, on_bytes: Callable[[int], None]) -> None:
        self._run_dir = run_dir
        self._on_bytes = on_bytes
        self._bytes = -1  # the last accepted count; -1 so that a first count of 0 is still new
        self._largest = -1  # the biggest folder total seen, so that the first look counts as growth
        self.printed = ""

    def on_line(self, line: str) -> bool:
        if not line.startswith(PROGRESS_PREFIX):
            if line.strip():
                self.printed = line
            return False
        count = line[len(PROGRESS_PREFIX):]
        # Plain digits only: str.isdigit() also accepts other scripts' digits and superscripts.
        if not (count.isascii() and count.isdigit() and len(count) <= _MAX_BYTE_DIGITS):
            return False
        if int(count) <= self._bytes:  # a repeat, or a smaller number
            return False
        self._bytes = int(count)
        self._on_bytes(self._bytes)
        return True

    def alive(self) -> bool:
        """Once yt-dlp has reported bytes: True when the files in the run folder are bigger in total than ever
        before, which is FFmpeg writing the mp3 after the last byte came in. yt-dlp's own error file does not
        count: warnings it prints while it retries are not data."""
        if self._bytes < 0:
            return False
        try:
            # os.stat(path), not DirEntry.stat(): on Windows the directory listing keeps the size a file had when
            # it was opened until it is closed, so a file FFmpeg is still writing would look as if it never grew.
            with os.scandir(self._run_dir) as entries:
                total = sum(os.stat(entry.path).st_size for entry in entries
                            if entry.name != _STDERR_NAME and entry.is_file())
        except OSError:
            return False
        if total > self._largest:
            self._largest = total
            return True
        return False


def download(tools: Tools, url: str, run_dir: Path, info: VideoInfo,
             on_bytes: Callable[[int], None] = _ignore_bytes,
             stall_seconds: float = DOWNLOAD_STALL_SECONDS, **watch) -> Path:
    """Download the audio into ``run_dir``. A download that shows no new data for ``stall_seconds`` is stopped,
    children included (``watch`` passes ``clock``, ``tick`` and ``kill_wait`` on to the runner; tests use it).
    ``on_bytes`` hears each growing byte count. The path yt-dlp prints is used only after it is checked."""
    watcher = _DownloadWatch(run_dir, on_bytes)
    try:
        run_dir.mkdir(parents=True, exist_ok=True)  # yt-dlp makes it for itself, but the error file goes in first
        result = run_watched(download_command(tools, url, run_dir, info), None, None, run_dir / _STDERR_NAME,
                             watcher.on_line, stall_seconds, alive=watcher.alive, **watch)
    except OSError:
        raise StepFailed("download", FAILED_MESSAGE) from None
    if result.unstoppable:
        raise StepFailed("download", UNSTOPPABLE_MESSAGE)
    if result.stalled:
        raise StepFailed("download", STALL_MESSAGE)
    if result.code != 0:
        raise StepFailed("download", FAILED_MESSAGE)
    path = inside_run_dir(run_dir, watcher.printed)
    if path is None:
        raise StepFailed("download", FAILED_MESSAGE)
    return path


def inside_run_dir(run_dir: Path, printed: str) -> Path | None:
    """The file ``printed`` names, resolved, when it exists and lies inside ``run_dir`` (also resolved);
    None for anything else: a missing file, the folder itself, a path that leads out, or text that
    is not a path."""
    text = printed.strip()
    if not text:
        return None
    try:
        path = Path(text).resolve(strict=True)
        root = run_dir.resolve()
        if path.is_file() and path.is_relative_to(root) and path != root:
            return path
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _run_ytdlp(command: list[str]) -> Result:
    """Run a yt-dlp command; a program that cannot start or exits non-zero is a failed download."""
    try:
        result = run(command)
    except OSError:
        raise StepFailed("download", FAILED_MESSAGE) from None
    if result.code != 0:
        raise StepFailed("download", FAILED_MESSAGE)
    return result
