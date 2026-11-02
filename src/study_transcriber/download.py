"""The yt-dlp and FFprobe calls: the commands, reading what yt-dlp says, and the downloader.

yt-dlp reads pages written by strangers, so everything it prints is checked before it is
trusted: the metadata is read defensively (``parse_metadata`` raises only ``StepFailed``) and
the path of the finished download is used only when it names a file inside the run folder.
The pasted link is never put in a shell and never looks like an option: it comes after ``--``.
"""

import json
import math
from dataclasses import dataclass
from pathlib import Path

from study_transcriber.names import safe_id
from study_transcriber.proc import Result, run
from study_transcriber.startup import Tools

LIVE_MESSAGE = "This is a live stream; paste it again once it has ended."
FAILED_MESSAGE = ("Could not download that video. It may be private, removed, or the site changed. "
                  "Save the video and open it in Buzz instead.")
_UPDATE_SECONDS = 120  # a stuck update must not hold up the line for ever

# Controlled settings on every call: no outside configuration or plugins, only Deno as a
# JavaScript runtime, no components fetched from the internet, one video, never a live stream.
_GLOBAL_FLAGS = [
    "--ignore-config", "--no-plugin-dirs", "--no-js-runtimes", "--js-runtimes", "deno",
    "--no-remote-components", "--no-playlist", "--playlist-items", "1", "--impersonate", "chrome",
    "--match-filters", "!is_live",
]
_DOWNLOAD_FLAGS = ["-f", "ba/b", "-x", "--audio-format", "mp3", "--restrict-filenames", "--no-progress"]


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


def download(tools: Tools, url: str, run_dir: Path, info: VideoInfo) -> Path:
    """Download the audio into ``run_dir``. The path yt-dlp prints is used only after it is checked."""
    result = _run_ytdlp(download_command(tools, url, run_dir, info))
    printed = next((line for line in reversed(result.out.splitlines()) if line.strip()), "")
    path = inside_run_dir(run_dir, printed)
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
