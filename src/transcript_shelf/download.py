"""The yt-dlp and FFprobe calls: the commands, reading what yt-dlp says, and the downloader.

yt-dlp reads pages written by strangers, so everything it prints is checked before it is
trusted: the metadata is read defensively (``parse_metadata`` raises only ``StepFailed``) and
the path of the finished download is used only when it names a file inside the run folder.
The pasted link is never put in a shell and never looks like an option: it comes after ``--``.
"""

import json
import math
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from transcript_shelf.engine_helper import FORMAT_WHITELIST
from transcript_shelf.links import platform_for_host
from transcript_shelf.names import safe_id
from transcript_shelf.proc import Result, run, run_watched
from transcript_shelf.startup import Tools

LIVE_MESSAGE = "This is a live stream; paste it again once it has ended."
FAILED_MESSAGE = "Could not download that video. It may be private, removed, or the site changed."
REMOVED_MESSAGE = "Could not download that video: it was removed or is private."
LOGIN_MESSAGE = "Could not download that video: it needs a login."
SITE_CHANGED_MESSAGE = "Could not download that video: the site changed; try again tomorrow."
NO_VIDEO_MESSAGE = "No video in this post; only X's written posts are saved as text."
# True of an article X does not give and of a post that only links to someone's article.
ARTICLE_UNREADABLE = "This link leads to an X Article the app couldn't read. Open the link to read it on X."
RETRY_WAIT_SECONDS = 5  # TikTok passes a 503 now and then; one more try after this wait is enough
DOWNLOAD_STALL_SECONDS = 300  # a download that shows no progress for this long is stopped
STALL_MESSAGE = "No new data for 5 minutes, so the download was stopped."
UNSTOPPABLE_MESSAGE = ("The stuck download could not be stopped. Close this window and open it again; "
                       "if links still fail, restart the laptop.")
LENGTH_MESSAGE = ("The sound the site sent ({sound}) doesn't match the video's length ({video}), "
                  "so it wasn't transcribed.")
LENGTH_FLOOR_SECONDS = 5  # a downloaded sound may differ from the video's length by this much, or by 15 %, if more
LENGTH_PERCENT = 15
PROGRESS_PREFIX = "[st-bytes] "  # starts each progress line yt-dlp prints, so it cannot be taken for the path
_STDERR_NAME = "ytdlp-download.err"  # yt-dlp's stderr, kept in the run folder for diagnosis
_MAX_BYTE_DIGITS = 15  # a count with more digits than this (a thousand terabytes) is rubbish, not progress
_UPDATE_SECONDS = 120  # a stuck update must not hold up the line for ever
_POST_PAGES_SECONDS = 60  # reading a post again takes a few seconds; the preview is filed when it takes longer
_PROBE_SECONDS = 30  # FFprobe reads a header in a moment; one that takes longer is stuck and must not hold up the line

# Controlled settings on every call: no outside configuration or plugins, only Deno as a
# JavaScript runtime, no components fetched from the internet, one video, never a live stream.
_GLOBAL_FLAGS = [
    "--ignore-config", "--no-plugin-dirs", "--no-js-runtimes", "--js-runtimes", "deno",
    "--no-remote-components", "--no-playlist", "--playlist-items", "1", "--impersonate", "chrome",
    "--match-filters", "!is_live",
]
# For an X post yt-dlp goes on to the page the post links to. Without its generic reader it takes a video only from the
# sites it knows (a YouTube link still gives that video), never from an ordinary page, whose video is not the post's.
# "end" makes it word that as "Unsupported URL", which ``_links_to_article`` and ``_linked_from_post`` read.
_X_POST_FLAGS = ["--use-extractors", "default,-generic,end"]
_VIDEO_SITES = ("youtube", "tiktok", "facebook", "instagram")  # an X post linking there is shared for that video
# The share addresses of a video that only the generic reader follows, so an X post's is asked about by itself.
_SHARED_VIDEO = re.compile(r"https?://(?:fb\.watch/|(?:www\.|m\.)?facebook\.com/share/[vr]/|(?:www\.)?instagram\.com/share/)",
                           re.IGNORECASE)
# yt-dlp's names that say something else than their site's: X's short address of the page linked to and a profile are
# pages, and TikTok's short address is a video.
_PAGE_READERS = ("twitter:shortener", "instagram:user")
_VIDEO_READERS = ("vm.tiktok",)
# The format asked for (-f) comes from the platform, only the exact names listed here get anything but sound-only.
# TikTok's web extraction adds the post's attached song as its one audio-only format, so ``ba`` there is the
# song, not the video's sound: TikTok asks for the best format holding video and sound first, and sound only
# when the web offers nothing else (the length check then guards against a song). Everything else prefers sound only.
_SOUND_ONLY = "ba/b"
_FORMAT_FOR = {"tiktok": "b/ba"}
# "best" keeps the sound as the site sent it: the engine's FFmpeg reads the kinds sites send (m4a, opus, ogg, mp3 ...), so
# a conversion would only take time and lose a little of the sound. yt-dlp makes an mp3 only of sound it can't keep.
# --progress is needed because --print makes yt-dlp quiet; --newline gives each report its own line on stdout.
_DOWNLOAD_FLAGS = ["-x", "--audio-format", "best", "--restrict-filenames",
                   "--progress", "--newline", "--progress-template",
                   "download:" + PROGRESS_PREFIX + "%(progress.downloaded_bytes)s"]


class StepFailed(Exception):
    """A step of a link's journey failed; ``message`` is the plain-words reason shown to the person."""

    def __init__(self, step: str, message: str) -> None:
        super().__init__(message)
        self.step = step
        self.message = message


class NoVideo(StepFailed):
    """yt-dlp found no video in the post, or an X post only links to a page with none to take (``fetch_info`` only). The
    worker may still save an X post as text; for any other link it is an ordinary download failure."""


class LinksToArticle(StepFailed):
    """yt-dlp followed a link to an X Article, which it cannot read (``fetch_info`` only). The worker reads the article
    of an X post itself; for any other link it is a failure that says so."""


@dataclass(frozen=True)
class VideoInfo:
    platform: str
    video_id: str
    title: str
    creator: str
    duration_seconds: int | None
    page_url: str
    is_live: bool
    found_at: str = ""  # the video's own address, when an X post only previews it and yt-dlp can't get to it from the post


def platform_for(extractor_key: str) -> str:
    """The platform name from yt-dlp's extractor key (case-insensitive prefix), else ``other``."""
    key = extractor_key.lower()
    for platform in ("tiktok", "facebook", "instagram", "youtube"):
        if key.startswith(platform):
            return platform
    return "x" if key.startswith("twitter") else "other"  # yt-dlp still names X's extractors Twitter*


def _flags_for(url: str, linked_from_post: bool = False) -> list[str]:
    from transcript_shelf import xpost  # its note writer reads this module, so it is imported late

    known_sites_only = linked_from_post or xpost.status_id(url) is not None
    return [*_GLOBAL_FLAGS, *_X_POST_FLAGS] if known_sites_only else _GLOBAL_FLAGS


def metadata_command(tools: Tools, url: str, linked_from_post: bool = False) -> list[str]:
    return [*tools.ytdlp, *_flags_for(url, linked_from_post), "-j", "--skip-download", "--", url]


def post_pages_command(tools: Tools, url: str) -> list[str]:
    # --no-quiet because yt-dlp prints the page dump as ordinary output; nothing is written to a file.
    return [*tools.ytdlp, *_flags_for(url), "--skip-download", "--dump-pages", "--no-quiet", "--", url]


def download_command(tools: Tools, url: str, run_dir: Path, info: VideoInfo) -> list[str]:
    # yt-dlp reads % in an output name as a template field, so a % in the folder is doubled.
    name = str(run_dir / f"{info.platform}-{safe_id(info.video_id)}").replace("%", "%%")
    return [*tools.ytdlp, *_flags_for(url), "-f", _FORMAT_FOR.get(info.platform, _SOUND_ONLY), *_DOWNLOAD_FLAGS,
            "-o", name + ".%(ext)s",
            "--print", "after_move:filepath", "--", url]


def update_command(tools: Tools) -> list[str]:
    return [*tools.ytdlp, "--ignore-config", "--no-plugin-dirs", "-U"]


def update_ytdlp(tools: Tools) -> None:
    """The once-per-session yt-dlp update. Whatever happens to it, the line carries on."""
    try:
        run(update_command(tools), cwd=tools.home, timeout=_UPDATE_SECONDS)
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
    platform = platform_for(_text(data.get("extractor_key")))
    creator = next((c for c in (_text(data.get(k)) for k in ("uploader", "channel", "creator")) if c), "")
    return VideoInfo(
        platform=platform,
        video_id=video_id,
        # (the uploader field itself, not ``creator``, which falls back to the channel: the cut is for an exact uploader only)
        title=clean_title(platform, _text(data.get("title")), data.get("description"), _text(data.get("uploader"))),
        creator=creator,
        duration_seconds=_seconds(data.get("duration")),
        page_url=_text(data.get("webpage_url")) or _text(data.get("original_url")),
        is_live=data.get("is_live") is True,
    )


# Facebook gives a post's whole caption as its title, the counts first (``144K views · 1.5K reactions | ``, either count alone
# too) and the uploader last (`` | <Page name>``); Instagram gives ``Video by <account>`` for every reel. Both put the
# caption in ``description``, whose first line is the better title. Only these two platforms are touched.
_NUMBER = r"[0-9]+(?:\.[0-9]+)?[KMB]?"
_COUNTS = re.compile(rf"(?:{_NUMBER} views(?: · {_NUMBER} reactions)?|{_NUMBER} reactions) \| ")
_HASHTAG_OR_MENTION = re.compile(r"[#@]\S*")
_A_WORD = re.compile(r"[^\W_]")  # a letter or a digit


def clean_title(platform: str, title: str, description: object, uploader: str) -> str:
    """The title a Facebook or Instagram post is filed under; any other platform's title is returned as given. The first
    non-empty line of the description when it holds a letter or digit outside hashtags and mentions; else, for Facebook, the
    title without a leading counts part and without a trailing `` | <uploader>`` that is exactly the uploader; else the title
    as it came. A cut that would leave nothing leaves the title as it came. The result is still outside text: the caller's
    checks and escapes apply to it as to any title."""
    if platform not in ("facebook", "instagram"):
        return title
    line = _first_line(description)
    if _A_WORD.search(_HASHTAG_OR_MENTION.sub("", line)):
        return line
    if platform != "facebook":
        return title
    text = title
    counts = _COUNTS.match(text)
    if counts:
        text = text[counts.end():]
    tail = " | " + uploader
    if uploader and text.endswith(tail):
        text = text[:-len(tail)]
    text = text.strip() if text != title else text
    return text if text.strip() else title


def _first_line(description: object) -> str:
    """The first line of the description that is not blank, trimmed; empty when the description is not text or has none."""
    if not isinstance(description, str):
        return ""
    return next((line.strip() for line in description.splitlines() if line.strip()), "")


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
    """The audio's length in whole seconds from FFprobe, or None when it cannot say. The file is as a site sent it, so
    FFprobe may only read a plain file, and only as one of the self-contained formats the engine takes: a playlist or list
    of files that points at other media is refused before anything it names is opened."""
    command = [*tools.ffprobe, "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", FORMAT_WHITELIST,
               "-show_entries", "format=duration",
               "-of", "default=noprint_wrappers=1:nokey=1", str(audio)]
    try:
        result = run(command, timeout=_PROBE_SECONDS)
    except OSError:
        return None
    if result.timed_out or result.code != 0:  # a stuck probe is stopped and the length is simply not known
        return None
    try:
        return _seconds(float(result.out.strip()))
    except ValueError:
        return None


def length_mismatch(video_seconds: int | None, sound_seconds: int | None) -> bool:
    """True when the downloaded sound's length differs from the video's by more than ``max(5 s, 15 %)`` of the
    video (a gap of exactly that is allowed). Unknown on either side (None, or 0 for the video: yt-dlp's gap
    filler, which the note and the transcribe estimate also read as "not known") is never a mismatch."""
    if not video_seconds or sound_seconds is None:
        return False
    return abs(sound_seconds - video_seconds) * 100 > max(LENGTH_FLOOR_SECONDS * 100, LENGTH_PERCENT * video_seconds)


def format_length(seconds: int) -> str:
    """``m:ss`` below an hour, ``h:mm:ss`` from an hour."""
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def check_length(video_seconds: int | None, sound_seconds: int | None) -> None:
    """Fails the download step when the sound is not about as long as the video (see ``length_mismatch``)."""
    if length_mismatch(video_seconds, sound_seconds):
        raise StepFailed("download", LENGTH_MESSAGE.format(sound=format_length(sound_seconds),
                                                           video=format_length(video_seconds)))


# What yt-dlp says when a download fails, matched to a reason the person can act on. The text is matched, never
# shown: it comes from a program reading strangers' pages, and the pasted link is inside it. Each phrase is
# lower case (the text is lowered first) and comes from yt-dlp 2026.10.26's own source:
#
# REMOVED (removed or private)
#   youtube/_video.py   "Private video" and "Video unavailable" (what YouTube sends, shown in the extractor's
#                       tests), "This video has been removed ...", "This video does not exist.", "This video is
#                       not available." and "no longer available ... account ... terminated"
#   tiktok.py           "You do not have permission to view this post", "Video not available, status code",
#                       "This user's account is private"
#   instagram.py        "This content is only available for registered users who follow this account"
#   facebook.py         "The video is not available, Facebook said"
#   twitter.py          "You are not authorized to view this protected tweet", "Requested tweet is unavailable",
#                       "Account suspended", "Broadcast no longer exists", "Twitter Space not found"
#   an "HTTP Error 404" or "410" on the video's own page also means it is gone
# LOGIN (needs a login)
#   extractor/common.py raise_login_required: "This video is only available for registered users" and the hint
#                       it adds, "Use --cookies-from-browser or --cookies for the authentication"
#   youtube/_video.py   "Sign in to confirm ..." (age, "not a bot"), "age-restricted"; youtube/_base.py "Login
#                       details are needed to download this content"
#   tiktok.py           "TikTok is requiring login for access to this content", "Log in for access"
#   instagram.py        "You need to log in to access this content", "... without being logged-in"
#   twitter.py          "NSFW tweet requires authentication"
# NO VIDEO (the post is real and has no video; only an X post can still be saved, as its words)
#   twitter.py line 1377  "No video could be found in this tweet" (raise_no_formats: an ERROR line, exit 1)
#   instagram.py line 530 "There is no video in this post"
#   (facebook.py ends a post with no video in "Cannot parse data", line 843: the very words of a broken extractor,
#   so Facebook cannot be told apart from a site change and stays in SITE CHANGED)
# SITE CHANGED (an extractor that no longer fits the site)
#   utils/_utils.py     bug_reports_message(): "please report this issue" (added to every error yt-dlp did not
#                       expect, so any broken extractor carries it)
#   extractor/common.py "Unable to extract <thing>"; tiktok.py "Unable to extract aweme detail info",
#                       "Unexpected response from webpage request", "Unable to solve JS challenge";
#                       facebook.py "Cannot parse data"; twitter.py "Could not retrieve guest token";
#                       YoutubeDL.py "Requested format is not available" and "No video formats found"
# NETWORK (the connection failed: the general message, never "the site changed")
#   extractor/common.py _request_webpage: "Unable to download webpage: <the network error>", and the same shape
#                       for its other notes ("Unable to download XML", "Unable to download JSON metadata", ...);
#                       tiktok.py and youtube/_base.py "Unable to download API page: ...". The colon is the sign: an
#                       answer that arrived but would not parse has no colon after the note, and is a site change
#   networking/_urllib.py  a failed connection is wrapped unchanged as "<urlopen error [Errno 11001] getaddrinfo
#                       failed>", "<urlopen error timed out>", "The read operation timed out"; a proxy refusing the
#                       tunnel is "Tunnel connection failed" (ProxyError); networking/exceptions.py gives "HTTP Error
#                       503: Service Unavailable" for an HTTP answer and the SSLError/CertificateVerifyError family
#   Python and Windows wording that comes through those wrappers: "getaddrinfo failed", "timed out", "Connection
#                       refused / reset / aborted", "actively refused it", "forcibly closed by the remote host",
#                       "did not properly respond" (WinError 10060), "unreachable", "name or service not known"
#   yt-dlp marks a network error as expected, so its text has no "please report this issue" -- except the SSL,
#   proxy and incomplete-read subclasses, which do carry it, hence this group is checked before site changed.
# Order matters: YouTube's private message says "Sign in if you've been granted access", so removed or private
# is checked before login (and both before network text, so "HTTP Error 404" stays a removed video); no video
# comes after those and before network and site changed (the words are the post's own, and a bug-report sentence
# may follow them); every extractor's break carries "please report this issue", so site changed is last.
_REASONS = [
    (re.compile(
        r"private video|account is (?:either )?private|is now private|protected tweet|permission to view"
        r"|who follow this account|video unavailable|(?:this|the) video is (?:not available|unavailable)"
        r"(?! from your location)|video not available|no longer (?:available|exists)"
        r"|has been (?:removed|deleted|terminated)|does not exist|account suspended|tweet is unavailable"
        r"|space not found|http error (?:404|410)"), REMOVED_MESSAGE),
    (re.compile(
        r"sign in|log in|log into|login|logged[ -]in|logging in|authentication|--cookies|registered users"
        r"|age-restricted|confirm your age|not authorized"), LOGIN_MESSAGE),
    (re.compile(r"no video could be found in this tweet|there is no video in this post"), NO_VIDEO_MESSAGE),
    (re.compile(
        r"unable to download [^:\n(]{1,40}:|urlopen error|getaddrinfo failed|timed out|connection (?:refused|reset|aborted)"
        r"|actively refused|forcibly closed|did not properly respond|unreachable|name or service not known"
        r"|name resolution|certificate verify failed|tunnel connection failed|proxy error"), FAILED_MESSAGE),
    (re.compile(
        r"unable to extract|please report this issue|cannot parse data|unexpected response|unsupported format"
        r"|requested format is not available|no video formats found|unable to solve|guest token"), SITE_CHANGED_MESSAGE),
]
_LINK_IN_TEXT = re.compile(r"https?://\S+", re.IGNORECASE)
_HTTP_5XX = re.compile(r"http error 5\d\d", re.IGNORECASE)
_UNSUPPORTED = re.compile(r"\s*error:\s*(?:\[[^\]\n]*\]\s*)?unsupported url:\s*(\S+)", re.IGNORECASE)
_ERROR_FROM = re.compile(r"\s*error:\s*\[([^\]\n]*)\]", re.IGNORECASE)  # the site an ``ERROR:`` line is about
_X_SHORT_ADDRESS = re.compile(r"\s*error:\s*\[twitter:shortener\]", re.IGNORECASE)
_X_NO_FORMATS = re.compile(r"\s*error:\s*\[twitter\]\s*[0-9]+:\s*no video formats found", re.IGNORECASE | re.ASCII)
# What yt-dlp puts before its message on a line: "ERROR: " or "WARNING: ", the extractor in brackets ("[youtube]",
# "[youtube:tab]") and the video id ("abc123:"). The id is part of a stranger's link, so it is never read.
_LINE_PREFIX = re.compile(r"\s*(?:(?:error|warning):\s*)?\[[^\]\n]*\]\s*(?:[^\s:]+:(?=\s|$))?", re.IGNORECASE)
_STDERR_TAIL_BYTES = 64 * 1024  # the end of yt-dlp's error file is where its reason is


def download_reason(stderr: str) -> str:
    """The plain-words reason a download failed, from yt-dlp's error text. Only its ``ERROR:`` lines are read
    (a warning's words, such as a login hint on a call that still worked out, do not count); when it prints
    none, the whole text is read. On each line the ``ERROR: [extractor] <id>:`` prefix and any link are
    blanked first, so neither a video id nor a pasted link can choose the reason. Anything not recognised,
    empty text included, gets the general message."""
    errors = _error_lines(stderr)
    lines = errors if errors else stderr.splitlines()
    text = _LINK_IN_TEXT.sub(" ", "\n".join(_without_prefix(line) for line in lines)).lower()
    for pattern, message in _REASONS:
        if pattern.search(text):
            return message
    return FAILED_MESSAGE


def _without_prefix(line: str) -> str:
    prefix = _LINE_PREFIX.match(line)
    return line[prefix.end():] if prefix else line


def _stderr_tail(path: Path) -> str:
    """The last 64 KiB of yt-dlp's error file as text (bytes that are not UTF-8 become replacement characters); an
    empty string when the file is missing or cannot be read."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - _STDERR_TAIL_BYTES))
            return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def fetch_info(tools: Tools, url: str, sleep: Callable[[float], None] = time.sleep, *,
               linked_from_post: bool = False) -> VideoInfo:
    """Ask yt-dlp about the video without downloading it. An HTTP 5xx answer (a site's passing trouble) is
    tried once more after ``RETRY_WAIT_SECONDS``; the second answer is final. A live stream is refused:
    yt-dlp's match filter skips it, so it prints nothing and exits 0. An X post that has only its words to give, whatever
    it links to, is ``NoVideo``; one that previews a video of a site in ``_VIDEO_SITES`` gives that video. The address of such
    a preview is asked about with ``linked_from_post``: an ordinary page there is ``NoVideo`` too."""
    command = metadata_command(tools, url, linked_from_post)
    result = _start_ytdlp(tools, command)
    if result.code != 0 and _HTTP_5XX.search(result.err):
        sleep(RETRY_WAIT_SECONDS)
        result = _start_ytdlp(tools, command)
    if result.code != 0 and linked_from_post and _is_about_a_page(result.err):
        raise NoVideo("download", NO_VIDEO_MESSAGE)
    if result.code != 0 and not _links_to_article(result.err):
        linked = _linked_from_post(tools, url, result.err)
        if linked is not None:
            if re.match(r"https?://", linked) and platform_for_host(linked) in _VIDEO_SITES:
                shared = _SHARED_VIDEO.match(linked) is not None
                return replace(fetch_info(tools, linked, sleep, linked_from_post=not shared), found_at=linked)
            raise NoVideo("download", NO_VIDEO_MESSAGE)
    result = _checked(result)
    if not result.out.strip():
        raise StepFailed("download", LIVE_MESSAGE)
    info = parse_metadata(result.out)
    if info.is_live:
        raise StepFailed("download", LIVE_MESSAGE)
    return info


def post_pages(tools: Tools, url: str) -> str:
    """What yt-dlp prints about an X post with its page dump on: every answer it got from X, for ``xpost.whole_text`` to
    read. The exit code says nothing here (a post with no video ends in an error after its answer was printed). Empty
    when yt-dlp could not start or took too long; never raises for either."""
    try:
        result = run(post_pages_command(tools, url), cwd=tools.home, timeout=_POST_PAGES_SECONDS)
    except OSError:
        return ""
    return "" if result.timed_out else result.out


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
        before, which is FFmpeg writing the sound file after the last byte came in. yt-dlp's own error file does not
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
        result = run_watched(download_command(tools, url, run_dir, info), None, tools.home, run_dir / _STDERR_NAME,
                             watcher.on_line, stall_seconds, alive=watcher.alive, **watch)
    except OSError:
        raise StepFailed("download", FAILED_MESSAGE) from None
    if result.unstoppable:
        raise StepFailed("download", UNSTOPPABLE_MESSAGE)
    if result.stalled:
        raise StepFailed("download", STALL_MESSAGE)
    if result.code != 0:
        raise StepFailed("download", download_reason(_stderr_tail(run_dir / _STDERR_NAME)))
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


def _start_ytdlp(tools: Tools, command: list[str]) -> Result:
    """Run a yt-dlp command and give back its answer, whatever the exit code; a program that cannot start
    is a failed download. It starts in the app's own folder (``tools.home``): every file it writes has a full path, and its
    own look for FFmpeg and Deno must not meet the folder the person's shell is in."""
    try:
        return run(command, cwd=tools.home)
    except OSError:
        raise StepFailed("download", FAILED_MESSAGE) from None


def _links_to_article(stderr: str) -> bool:
    """Whether an ``ERROR:`` line says yt-dlp was sent to the address of an X Article. Read from the lines as they are:
    ``download_reason`` blanks every link before it looks."""
    from transcript_shelf import xarticle  # its note writer reads this module, so it is imported late

    addresses = (found[1] for found in map(_UNSUPPORTED.match, stderr.splitlines()) if found)
    return any(xarticle.post_id(url) is not None or xarticle.is_entity_link(url) for url in addresses)


def _linked_from_post(tools: Tools, url: str, stderr: str) -> str | None:
    """None when yt-dlp's failure is about the X post at ``url`` itself, or about a linked video of ``_VIDEO_SITES``: that
    link is there for the video, so its failure is shown and can be tried again. Else the post has no video of its own, and
    this is the address it leads to when yt-dlp did not go there and it may be a video, or "". yt-dlp follows a link only
    when the post has no video, but a post with a large link preview ends in "No video formats found", as a video X gives
    nothing for does: X's own answer tells which."""
    from transcript_shelf import xpost  # its note writer reads this module, so it is imported late

    sid = xpost.status_id(url)
    errors = _error_lines(stderr)
    if sid is None or not errors:
        return None
    if all(map(_X_NO_FORMATS.match, errors)):
        return xpost.previewed_link(post_pages(tools, url), sid)
    if all(map(_X_SHORT_ADDRESS.match, errors)):  # the linked site refused; which site it is, only X's answer tells
        return xpost.previewed_link(post_pages(tools, url), sid) or ""
    if not _is_about_a_page(stderr):
        return None
    addresses = (found[1] for found in map(_UNSUPPORTED.match, errors) if found)
    return next((address for address in addresses if _SHARED_VIDEO.match(address)), "")


def _error_lines(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.lstrip().lower().startswith("error:")]


def _is_about_a_page(stderr: str) -> bool:
    """Whether every ``ERROR:`` line is about a page that is no video of ``_VIDEO_SITES`` and no part of X."""
    errors = _error_lines(stderr)
    return bool(errors) and all(map(_names_a_page, errors))


def _names_a_page(line: str) -> bool:
    if _UNSUPPORTED.match(line):
        return True
    site = _ERROR_FROM.match(line)
    if site is None:
        return False
    reader = site[1].lower()
    return reader in _PAGE_READERS or (reader not in _VIDEO_READERS and platform_for(reader) == "other")


def _checked(result: Result) -> Result:
    """The answer when yt-dlp exited 0; otherwise the download failed, for the reason its error text gives
    (``NoVideo`` when that reason is that the post holds no video, ``LinksToArticle`` when yt-dlp was sent to an X
    Article)."""
    if result.code != 0:
        if _links_to_article(result.err):
            raise LinksToArticle("details", ARTICLE_UNREADABLE)
        reason = download_reason(result.err)
        raise (NoVideo if reason == NO_VIDEO_MESSAGE else StepFailed)("download", reason)
    return result


def _run_ytdlp(tools: Tools, command: list[str]) -> Result:
    """Run a yt-dlp command; a program that cannot start or exits non-zero is a failed download."""
    return _checked(_start_ytdlp(tools, command))
