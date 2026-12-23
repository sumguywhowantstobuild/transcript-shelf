"""The worker: one link from the line to a checked note in the transcripts repo.

``process`` takes one item through download, transcribe, check and write. Each step may raise
``StepFailed``; the worker turns that into a failed item and moves on to the next link. What a failure leaves
behind is deliberate: a download that finished is recorded on the item (``run_dir`` and ``audio``), so a retry
skips the download, and nothing reaches the repo before the note check has passed.

The repo is checked (``repo_problem``) before every download, so a folder that went missing, was swapped for
another repo, or became unwritable stops the link before any audio is fetched. An older run folder is deleted
only when it is inside ``<home>/runs`` and holds no finished download. A link's own run folder is removed once the link is
filed and its filed row, with the captions result, is written (``cleanup.remove_run``); a failed link, a duplicate and a refusal
keep their folder, and the sweep at start (``cleanup.sweep``) takes what no link refers to after 7 days.

A note that is written goes on the line's outbox in the same step (its path and the hash of its bytes), and
``worker_loop`` commits the outbox in one batch each time the line empties, and pushes the commits (``commit.py``).

A video on the deleted list (``deleted.py``) is refused once its details are known, unless the link is marked ``again``;
filing a note takes its video off the list, and the changed list goes on the outbox beside the note. At start and after
each batch the worker also looks for notes a person deleted or changed by hand and tells the window; it never stages,
commits or restores them.

An X link that leads to an X Article is filed as the article's text: an article's own address straight away, a post once
yt-dlp says its link leads to one (``_file_article``). A written X post is filed as its words, also when it links to a web
page (``_file_post``); one that links to a YouTube, TikTok, Facebook or Instagram video is filed as that video.

A video or a dropped file also keeps captions for its filing right after the note is written (``captions_store``, named by
the link row's id): the helper's short lines (``subtitles.srt``) when the store's check accepts them, which records
``short``, else the engine's own long ``captions.srt``, which records ``kept`` or ``failed``. A copy that fails never fails
the link. A written X post, an X Article and a duplicate have none.

In folder mode (``settings.keep_as``) none of the git parts exist: no outbox row is made, nothing is committed or pushed,
there is no privacy check, no hand-change scan and no deleted-list lookup, and a deleted note's link simply files again.
The worker makes no git call at all, and a note is written only through ``note_path``. The mode follows ``ctx.live`` when the
window gave the worker one (Make it a study library tells it when a conversion is done): the next link is filed as a
library's, and the loop starts the backup it did not have.
"""

import hashlib
import math
import os
import re
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path

from transcript_shelf import background, net, xarticle
from transcript_shelf.captions import CAPTIONS_NAME, Cue, EngineUnusable, parse_srt, transcribe
from transcript_shelf.captions_store import keep_captions
from transcript_shelf.checker import check_note
from transcript_shelf.cleanup import remove_run
from transcript_shelf.commit import (
    CHANGED_WHY, BackupState, HandChanges, PrivacyGate, flush_outbox, git_lock, hand_changes, is_note_path, push_backup,
)
from transcript_shelf.deleted import FILE as DELETED_LIST
from transcript_shelf.deleted import ListNotUpdated, find_deleted, read_deleted, take_off
from transcript_shelf.download import (
    ARTICLE_UNREADABLE, LinksToArticle, NoVideo, StepFailed, VideoInfo, check_length, fetch_info, post_pages,
    probe_duration, update_ytdlp,
)
from transcript_shelf.download import download as download_audio
from transcript_shelf.gate import WorkerGate
from transcript_shelf.line import ENGINE_FAILURE, FiledNote, Item, Line, folder_key
from transcript_shelf.engine_helper import FORMAT_WHITELIST
from transcript_shelf.linkline import NETWORK_REFUSED, is_network_path, tags_from_text, valid_file_path
from transcript_shelf.links import clean_page_url, platform_for_host
from transcript_shelf.note import note_rel, render_article_note, render_note, render_post_note
from transcript_shelf.notetext import MAX_BYTES
from transcript_shelf.paragraphs import group
from transcript_shelf.proc import Result, run
from transcript_shelf.repo import find_by_url, find_existing, note_path, repo_problem, write_new
from transcript_shelf.settings import LiveSettings, Settings
from transcript_shelf.startup import Tools
from transcript_shelf.xpost import XPostError, fetch_post, looks_cut, post_title, status_id, whole_text

_IDLE_SECONDS = 0.2
SUBTITLES_NAME = "subtitles.srt"  # the helper's short lines, beside ``captions.srt`` (the tool never imports the helper)


def _ignore(*args) -> None:
    pass


def _never() -> bool:
    return False


@dataclass(frozen=True)
class Context:
    settings: Settings
    tools: Tools
    line: Line  # also holds the outbox, so in the tool it is the ``LineStore``
    today: Callable[[], date]
    on_step: Callable[[str, int | None], None]  # the step now starting, and the video's seconds when known
    say: Callable[[str], None] = _ignore  # a message for the window, shown once
    backup: Callable[[BackupState], None] = _ignore  # the backup's state, each time it changes
    wants_backup: Callable[[], bool] = _never  # the window's "Try now": True once per press, taken when idle
    # The push a delete (or a bring back) asks for: like Try now, but it says nothing on the reply line. True once per request.
    wants_push: Callable[[], bool] = _never
    git: Callable[..., Result] = run  # replaced in tests
    # The words and the backup address as Settings last saved them (the window writes, the worker reads); None in tests.
    live: LiveSettings | None = None
    github: Callable[..., net.Response] = net.github  # the backup's privacy check asks it (replaced in tests)
    submit: Callable[..., object] = background.submit  # where that check runs: the one background thread
    on_bytes: Callable[[int], None] = _ignore  # bytes the download has fetched so far, each time it grows
    on_progress: Callable[[float, float], None] = _ignore  # how far through the audio the engine is, and its length
    on_info: Callable[[str, str], None] = _ignore  # (title, platform) right after the details, before the duplicate check
    on_failed: Callable[[str, str, str], None] = _ignore  # (url, step, message), right after the line records it
    get_json: Callable[[str], object] = net.get_json  # X's embed service, for a post's words; replaced in tests
    x_article: Callable[[str], object] = net.x_article  # X itself, for an X Article; replaced in tests
    # Set by the window when the app is going down (Quit now, or quitting while idle): from then on no link is taken
    # and what a link in hand ends with (its programs end with the process) is neither failed nor finished.
    quitting: threading.Event | None = None
    # Notes a person deleted or changed by hand, found at start and after each batch (Task 12).
    on_hand_changes: Callable[[HandChanges], None] = _ignore
    on_deleted_list: Callable[[str | None], None] = _ignore  # why deleted.json cannot be read, or None when it can
    # The window's hold on the worker (Task 22): while it is paused no link is taken, and it cannot be paused while a link runs.
    gate: WorkerGate | None = None
    on_device: Callable[[str], None] = _ignore  # the device ("gpu" or "cpu") the link now starting will transcribe on


@dataclass(frozen=True)
class Outcome:
    kind: str  # "filed", "duplicate" or "deleted" (refused: the video is on the deleted list)
    note: Path | None
    message: str
    title: str = ""
    platform: str = ""
    tags: tuple[str, ...] = ()  # the note's subject tags; () for a duplicate
    url: str = ""  # "deleted" only: the link and topic, for the reply's File it anyway
    topic: str = ""
    deleted_on: date | None = None  # "deleted" only: the day the list says it was deleted
    file_path: str | None = None  # "deleted" only, for a dropped file: the file File it anyway adds again
    video_id: str = ""  # "deleted" only: the video's id, for the reply's Bring back my note (found in the history by it)
    # "filed" only, for a video or a dropped file: the link row's id (its caption file is ``captions\<id>.srt``) and what
    # became of the copy: "short" (the helper's short lines), "kept" (the long captions) or "failed". A written X post, an
    # X Article and a duplicate keep the defaults: no id, "none".
    filing_id: int | None = None
    captions: str = "none"


def _current(ctx: Context) -> Context:
    """``ctx`` with the word list, the backup address, the device and the way the transcripts are kept that the window last
    gave the worker (``ctx.live``), when it has any; the rest of the settings are the ones the worker started with."""
    if ctx.live is None:
        return ctx
    words, remote = ctx.live.get()
    device = ctx.live.device()
    keep_as = ctx.live.keep_as()
    settings = ctx.settings
    if (words == settings.word_list and remote == settings.transcripts_remote and device == settings.engine_device
            and keep_as == settings.keep_as):
        return ctx
    return replace(ctx, settings=replace(settings, word_list=words, transcripts_remote=remote, engine_device=device,
                                         keep_as=keep_as))


def process(item: Item, ctx: Context) -> Outcome:
    """File one link. Raises ``StepFailed`` naming the step that failed; a bug in a step is reported the
    same way, so one bad link never stops the worker."""
    reached = {"step": "download"}
    ctx = _current(ctx)  # the words saved in Settings since the last link are used by this one
    ctx.on_device(ctx.settings.engine_device)  # and the device this one will transcribe on; a switch later does not change it
    try:
        return _file(item, ctx, reached)
    except StepFailed:
        raise
    except Exception as error:
        raise StepFailed(reached["step"], f"Something unexpected went wrong ({type(error).__name__}).") from error


def _file(item: Item, ctx: Context, reached: dict[str, str]) -> Outcome:
    settings, tools, repo = ctx.settings, ctx.tools, ctx.settings.transcripts

    def step(name: str, seconds: int | None = None) -> None:
        reached["step"] = name
        ctx.line.set_step(item.id, name)
        ctx.on_step(name, seconds)

    if item.file_path:
        return _file_from_disk(item, ctx, step)
    step("download")
    problem = repo_problem(settings)
    if problem:
        raise StepFailed("download", problem)
    if xarticle.is_entity_link(item.url):
        raise StepFailed("details", ARTICLE_LINK_UNREADABLE)
    number = xarticle.post_id(item.url)
    if number is not None:  # the article's address holds the post's number: there is nothing to ask yt-dlp
        return _file_article(item, ctx, step, number)
    try:
        info = fetch_info(tools, item.url)
    except NoVideo:
        sid = status_id(item.url)
        if sid is None:  # only an X status link can still be saved, as text
            raise
        return _file_post(item, ctx, step, sid)
    except LinksToArticle:
        sid = status_id(item.url)
        if sid is None:  # only an X post's own article is asked for
            raise
        return _file_article(item, ctx, step, sid)
    ctx.on_info(info.title, info.platform)
    ctx.line.set_info(item.id, info.title, info.platform)
    refused = _refused_as_deleted(item, ctx, info.platform, info.video_id, info.title)
    if refused is not None:
        return refused
    existing = find_existing(repo, info.platform, info.video_id)
    if existing is not None:
        _take_off_the_list(ctx, info.platform, info.video_id, info.title)  # filed already: no entry may outlive its note
        return Outcome("duplicate", existing, f"Already filed as {existing.relative_to(repo).as_posix()}",
                       info.title, info.platform)
    words = _words_of_post(info, item.url, ctx) if info.platform == "x" else None
    audio, run_dir, info = _audio(item, ctx, info)

    step("transcribe", info.duration_seconds or None)
    engine_dir = run_dir / f"engine-{item.attempts}"
    cues = transcribe(tools, settings, audio, engine_dir, on_progress=ctx.on_progress)
    paragraphs = group(cues)
    today = ctx.today()
    rel = note_rel(info, today)
    tags = tags_from_text(item.topic)
    text = render_note(info, tags, paragraphs, today, item.url, words)

    _check_and_write(ctx, step, rel, text)
    captions = _keep_captions(ctx, item, engine_dir, cues)
    _take_off_the_list(ctx, info.platform, info.video_id, info.title)
    return Outcome("filed", repo / rel, f"Filed {rel}", info.title, info.platform, tuple(tags), filing_id=item.id,
                   captions=captions)


def _same_speech(cues: list[Cue]) -> Callable[[bytes], bool]:
    """The check the caption store runs on the helper's ``subtitles.srt`` before it is filed (Task 24b, design 2026-11-26
    section 3): no more than ``MAX_BYTES``, strict UTF-8, accepted by ``parse_srt``, and holding the same speech as the long
    captions the run already read (``cues``): all the cues' texts joined, with every run of white space removed, are equal.
    So a short file missing a cue or a cue's words is refused. Anything that goes wrong is a refusal."""
    wanted = _squeezed(cues)

    def check(data: bytes) -> bool:
        try:
            if len(data) > MAX_BYTES:
                return False
            return _squeezed(parse_srt(data.decode("utf-8"))) == wanted
        except Exception:  # not UTF-8, not captions, or a cue-less file: all one answer
            return False

    return check


def _squeezed(cues: list[Cue]) -> str:
    return "".join("".join(cue.text.split()) for cue in cues)


def _keep_captions(ctx: Context, item: Item, engine_dir: Path, cues: list[Cue]) -> str:
    """Keep this filing's captions, right after its note is written (the row records the result with the note, before the
    run folder can be removed). The helper's ``subtitles.srt`` is tried first, through the store's check against ``cues``
    (the long captions this run read): kept, it is ``"short"``. When it is missing, or is refused, or cannot be kept, the
    engine's own ``captions.srt`` is kept as before: ``"kept"`` or ``"failed"``. Whatever goes wrong here never fails the
    link: the note is already written and safe."""
    home = ctx.settings.home
    try:
        if os.path.lexists(engine_dir / SUBTITLES_NAME):  # (a link is asked about too: the store refuses it itself)
            if keep_captions(home, item.id, engine_dir / SUBTITLES_NAME, check=_same_speech(cues)) == "kept":
                return "short"
    except Exception:
        pass
    try:
        return keep_captions(home, item.id, engine_dir / CAPTIONS_NAME)
    except Exception:
        return "failed"


def _in_folder_mode(ctx: Context) -> bool:
    """Whether the transcripts are kept as a plain folder now: what the window last told the worker (a finished conversion
    to a library), else what the worker started with."""
    if ctx.live is not None:
        return ctx.live.keep_as() == "folder"
    return getattr(ctx.settings, "keep_as", "library") == "folder"  # (a test may run the loop with no settings at all)


def _refused_as_deleted(item: Item, ctx: Context, platform: str, video_id: str, title: str) -> Outcome | None:
    """The link ends here, like a duplicate, when the video is on the deleted list and the link was not marked
    ``again``. The reply line carries the refusal and its File it anyway button (the design's, not a Needs-you row). A
    folder has no deleted list: a note deleted there is gone, and its link files again."""
    if item.again or _in_folder_mode(ctx):
        return None
    entry = find_deleted(ctx.settings.transcripts, platform, video_id)
    if entry is None:
        return None
    shown = entry.title or title
    return Outcome("deleted", None, f"You deleted this on {entry.deleted_on.isoformat()}: {shown}", shown, platform,
                   url=item.url, topic=item.topic, deleted_on=entry.deleted_on, file_path=item.file_path,
                   video_id=video_id)


def _take_off_the_list(ctx: Context, platform: str, video_id: str, title: str) -> None:
    """A note was filed, or the video ended as Already filed: its video comes off the deleted list, and the changed
    list goes on the outbox in the same step as the note's own row. Never fails the link: the note is already written
    and safe. A rewrite that fails is said once (the entry stays and is tried again the next time the video is filed);
    any other trouble here is left unsaid. Nothing in a folder: it has no deleted list."""
    if _in_folder_mode(ctx):
        return
    try:
        with git_lock():  # a delete the person asks for never rewrites the list while this does
            sha = take_off(ctx.settings.transcripts, platform, video_id)
            if sha is not None:
                ctx.line.outbox_add(DELETED_LIST, sha)
    except ListNotUpdated:
        ctx.say(f"deleted.json could not be updated, so {title} is still on the deleted list. It comes off the next "
                "time it is filed.")
    except Exception:
        pass


FILE_NOT_FOUND = "File not found: it was moved or deleted after it was added."
FILE_UNREADABLE = "That file can't be read as video or audio."
# The formats a dropped file may be (FFprobe's ``-format_whitelist``, and the engine's FFmpeg takes the same list): the
# self-contained media files. A playlist or list of files (HLS, concat ...) is not one: it points at other media.
FILE_FORMATS = FORMAT_WHITELIST
_FILE_FORMAT_NAMES = frozenset({"mov,mp4,m4a,3gp,3g2,mj2", "matroska,webm", "mp3", "wav", "aac", "ogg", "flac", "avi",
                                "asf"})  # what FFprobe calls those demuxers in ``format_name`` (exactly, as one text)
_PROBE_SECONDS = 30  # FFprobe reads a header in a moment; one that takes longer is stuck and is stopped
_COPY_EXTENSION = re.compile(r"\.[a-z0-9]{1,8}")


def _file_from_disk(item: Item, ctx: Context, step: Callable[..., None]) -> Outcome:
    """A video or audio file the person gave in place of a link (``item.file_path``, which holds a path already
    checked when it was added and checked again here). The file is copied into a fresh run folder (the original is
    only read: never moved, changed or deleted), checked with FFprobe, transcribed and filed.

    * With a link whose details yt-dlp can still read, the note is that link's (site, title, creator, id), and the
      duplicate check is the link route's, so the same video is filed once.
    * With a link whose details fail (private, removed, login only: the usual reason to drop a file), the note goes
      under the site the link's host names, titled from the file name, creator ``unknown``, with the item's own
      ``file-<hex>`` as its id and the cleaned link as its ``url``; the duplicate check is by that link.
    * With no link, it goes under ``other``, titled from the file name, with the item's own id, an empty ``url`` and
      the file's name as ``source_file``. The same file twice is two notes.

    The steps shown are ``details`` (only with a link), then ``transcribe`` (copy, FFprobe, the engine), ``check`` and
    ``write``; every failure before the note is checked is reported at ``transcribe``."""
    settings, tools, repo = ctx.settings, ctx.tools, ctx.settings.transcripts
    ctx.on_step("file", None)  # first word for the window: this link is a file (its chips are Transcribe, File)
    step("details" if item.url else "transcribe")
    if is_network_path(item.file_path):  # as text, before any call that would reach that machine
        raise StepFailed("transcribe", NETWORK_REFUSED)
    if not valid_file_path(item.file_path):  # decided on the text alone, before the disk is touched
        raise StepFailed("transcribe", FILE_UNREADABLE)
    problem = repo_problem(settings)
    if problem:
        raise StepFailed("write", problem)
    source = Path(item.file_path)
    copy = Path(item.audio) if item.audio and Path(item.audio).is_file() else None  # a retry reuses its copy
    if copy is None:
        try:
            kind = "file" if source.is_file() else "other" if source.exists() else "missing"
        except OSError:
            kind = "other"
        if kind != "file":
            raise StepFailed("transcribe", FILE_NOT_FOUND if kind == "missing" else FILE_UNREADABLE)

    info: VideoInfo | None = None
    if item.url:
        try:
            info = fetch_info(tools, item.url)
        except StepFailed:  # a link whose details cannot be read still files the file, under what the link names
            info = None
    file_id = item.file_id or f"file-{item.id}"
    if info is not None:
        platform, title = info.platform, info.title
    else:
        platform = platform_for_host(item.url) if item.url else "other"
        title = _file_title(source)
    cleaned = clean_page_url(item.url, platform) if item.url else ""
    ctx.on_info(title, platform)
    ctx.line.set_info(item.id, title, platform)
    if info is not None:  # a working link: the link route's deleted check, then its duplicate check
        refused = _refused_as_deleted(item, ctx, info.platform, info.video_id, title)
        if refused is not None:
            return refused
        existing = find_existing(repo, info.platform, info.video_id)
    else:
        existing = find_by_url(repo, platform, cleaned) if cleaned else None  # no link: no address, nothing to match
    if existing is not None:
        if info is not None:
            _take_off_the_list(ctx, info.platform, info.video_id, title)  # filed already: no entry may outlive its note
        return Outcome("duplicate", existing, f"Already filed as {existing.relative_to(repo).as_posix()}",
                       title, platform)

    if item.url:
        step("transcribe")
    if copy is None:
        run_dir = _new_run_dir(settings.home, item.id)
        ctx.line.set_run_dir(item.id, str(run_dir))
        if item.run_dir:
            _remove_unfinished(settings.home, item.run_dir)
        copy = _copy_file(source, run_dir)
    else:
        run_dir = Path(item.run_dir) if item.run_dir else copy.parent
    measured = _probe_file(tools, copy)  # refuses what is not a self-contained media file with sound
    ctx.line.set_audio(item.id, str(copy))  # recorded only once it has passed: a retry reuses it
    seconds = measured if measured is not None else (info.duration_seconds if info is not None else None)
    step("transcribe", seconds or None)
    engine_dir = run_dir / f"engine-{item.attempts}"
    cues = transcribe(tools, settings, copy, engine_dir, on_progress=ctx.on_progress)
    paragraphs = group(cues)

    today = ctx.today()
    tags = tags_from_text(item.topic)
    if info is not None:
        made = replace(info, duration_seconds=seconds)
    else:
        made = VideoInfo(platform, file_id, title, "unknown", seconds or 0, cleaned, False)
    rel = note_rel(made, today)
    text = render_note(made, tags, paragraphs, today, item.url, source_file=None if item.url else source.name,
                       stamp_links=info is not None)
    _check_and_write(ctx, step, rel, text)
    captions = _keep_captions(ctx, item, engine_dir, cues)
    if info is not None:
        _take_off_the_list(ctx, info.platform, info.video_id, title)
    if item.url:
        _clear_link_rows(ctx.line, item.url)
    return Outcome("filed", repo / rel, f"Filed {rel}", title, platform, tuple(tags), filing_id=item.id,
                   captions=captions)


def _file_title(source: Path) -> str:
    """A title from a file's name: its name without the extension, underscores as spaces, spaces collapsed."""
    return " ".join(source.stem.replace("_", " ").split()) or source.name


def _copy_file(source: Path, run_dir: Path) -> Path:
    """Copy ``source`` into ``run_dir`` under a fixed name (its own name is never used, only a plain extension), so the
    copy is inside the run folder whatever the file is called. A copy that fails leaves no part of itself behind."""
    suffix = source.suffix.lower()
    copy = run_dir / ("file-copy" + (suffix if _COPY_EXTENSION.fullmatch(suffix) else ""))
    try:
        shutil.copyfile(source, copy)
    except OSError as error:  # gone since it was looked at, or not readable (a cloud file not downloaded, a lock)
        try:
            copy.unlink(missing_ok=True)
        except OSError:
            pass
        gone = isinstance(error, FileNotFoundError)
        raise StepFailed("transcribe", FILE_NOT_FOUND if gone else FILE_UNREADABLE) from None
    return copy


def _probe_command(tools: Tools, copy: Path) -> list[str]:
    """FFprobe's one look at the copy: its format, whether it has an audio stream, and its length. FFprobe may only
    read a plain file (``-protocol_whitelist file``) and only as one of ``FILE_FORMATS``, so a playlist or list of
    files that points at other media is refused before anything it names is opened."""
    return [*tools.ffprobe, "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", FILE_FORMATS,
            "-select_streams", "a", "-show_entries", "stream=codec_type:format=format_name,duration",
            "-of", "default=noprint_wrappers=1", str(copy)]


def _probe_file(tools: Tools, copy: Path) -> int | None:
    """The copy's length in whole seconds (None when FFprobe cannot say), after checking that FFprobe opens it as one
    of the self-contained media formats and finds an audio stream in it. Anything else (a picture, a text file, a
    playlist, a video with no sound, a stuck or failed FFprobe) raises ``StepFailed`` at ``transcribe``."""
    try:
        result = run(_probe_command(tools, copy), timeout=_PROBE_SECONDS)
    except OSError:
        raise StepFailed("transcribe", FILE_UNREADABLE) from None
    if result.timed_out or result.code != 0:
        raise StepFailed("transcribe", FILE_UNREADABLE)
    values: dict[str, list[str]] = {}
    for line in result.out.splitlines():
        key, _, value = line.strip().partition("=")
        values.setdefault(key, []).append(value)
    names = values.get("format_name", [])
    if len(names) != 1 or names[0] not in _FILE_FORMAT_NAMES or "audio" not in values.get("codec_type", []):
        raise StepFailed("transcribe", FILE_UNREADABLE)
    try:
        seconds = float(values.get("duration", [""])[0])
    except ValueError:
        return None
    return math.floor(seconds) if math.isfinite(seconds) and seconds >= 0 else None


def _clear_link_rows(line: Line, url: str) -> None:
    """The file with this link is filed: the failed rows of the link itself (no file) leave Needs you. Whatever goes
    wrong here never undoes a note that is written."""
    try:
        for failed in line.snapshot().failed:
            if failed.file_path is None and failed.url == url:
                line.clear(failed.id)
    except Exception:
        pass


def _words_of_post(info: VideoInfo, pasted: str, ctx: Context) -> str | None:
    """The words of the X post a video came from, or None. X is asked only about an X status link: the one yt-dlp
    reports, else the pasted one, else nothing is sent (a Broadcast, a Space, or a redirect from another site, whose
    address may hold a private token). The video route never fails because of the embed service, so whatever goes
    wrong with it (a failed call, a strange answer, a bug) leaves the words out; a long post whose whole words can't be had
    keeps the preview (``_whole_words``)."""
    asked = next((url for url in (info.page_url, pasted) if status_id(url) is not None), None)
    if asked is None:
        return None
    try:
        return _whole_words(fetch_post(asked, ctx.get_json).text, asked, ctx) or None
    except Exception:
        return None


MAY_BE_CUT = ("Only X's preview of this post could be read, so its words may be cut short here. "
              "The post's own page has the whole of it.")


def _whole_words(preview: str, url: str, ctx: Context) -> str:
    """The post's whole words. The embed's (``preview``) are all of a short post; when they look cut, yt-dlp is asked for
    X's own answer, which holds the rest. When that gives nothing, the preview is kept with a last line that says so.
    Never fails the link: whatever goes wrong here leaves the preview and that line."""
    if not looks_cut(preview):
        return preview
    try:
        whole = whole_text(post_pages(ctx.tools, url), status_id(url))
    except Exception:
        whole = None
    if whole is None:
        return f"{preview}\n{MAY_BE_CUT}"
    return whole or preview  # "": the post is not a long one, its author wrote the ellipsis


POST_UNREADABLE = "This X post can't be read (deleted, protected, or X refused)."


def _file_post(item: Item, ctx: Context, step: Callable[..., None], sid: str) -> Outcome:
    """An X post with no video: its words and author are the note. The duplicate check is the video route's, on the
    post's status id; an embed that gives nothing fails at ``details``."""
    repo = ctx.settings.transcripts
    ctx.on_info("X post", "x")
    refused = _refused_as_deleted(item, ctx, "x", sid, "X post")
    if refused is not None:
        return refused
    existing = find_existing(repo, "x", sid)
    if existing is not None:
        _take_off_the_list(ctx, "x", sid, "X post")
        return Outcome("duplicate", existing, f"Already filed as {existing.relative_to(repo).as_posix()}",
                       "X post", "x")
    step("details")
    try:
        post = fetch_post(item.url, ctx.get_json)
    except XPostError:
        raise StepFailed("details", POST_UNREADABLE) from None
    post = replace(post, text=_whole_words(post.text, item.url, ctx))
    title = post_title(post)
    ctx.on_info(title, "x")
    today = ctx.today()
    tags = tags_from_text(item.topic)
    rel = note_rel(VideoInfo("x", sid, title, post.author, 0, item.url, False), today)
    text = render_post_note(post, sid, tags, today, item.url)
    _check_and_write(ctx, step, rel, text)
    _take_off_the_list(ctx, "x", sid, title)
    return Outcome("filed", repo / rel, f"Filed {rel}", title, "x", tuple(tags))


ARTICLE_LINK_UNREADABLE = ("This link leads to an X Article, but the app can't read this kind of link. Share the post "
                           "the article came with instead.")


def _file_article(item: Item, ctx: Context, step: Callable[..., None], sid: str) -> Outcome:
    """An X Article, by the number of the post it came with: ``_file_post``'s way, with the article as the note. An
    article X does not give, and a number no post can have, fail at ``details``."""
    repo = ctx.settings.transcripts
    ctx.on_info("X Article", "x")
    refused = _refused_as_deleted(item, ctx, "x", sid, "X Article")
    if refused is not None:
        return refused
    existing = find_existing(repo, "x", sid)
    if existing is not None:
        _take_off_the_list(ctx, "x", sid, "X Article")
        return Outcome("duplicate", existing, f"Already filed as {existing.relative_to(repo).as_posix()}",
                       "X Article", "x")
    step("details")
    try:
        article = xarticle.read_article(ctx.x_article(sid), sid)
    except (net.NetError, xarticle.XArticleError, ValueError):
        raise StepFailed("details", ARTICLE_UNREADABLE) from None
    title = article.title
    ctx.on_info(title, "x")
    today = ctx.today()
    tags = tags_from_text(item.topic)
    rel = note_rel(VideoInfo("x", sid, title, article.author, 0, item.url, False), today)
    text = render_article_note(article, sid, tags, today, item.url)
    _check_and_write(ctx, step, rel, text)
    _take_off_the_list(ctx, "x", sid, title)
    return Outcome("filed", repo / rel, f"Filed {rel}", title, "x", tuple(tags))


def _check_and_write(ctx: Context, step: Callable[..., None], rel: str, text: str) -> None:
    """The check and write steps, the same for every kind of note: the note is checked as it will be filed, written only
    inside the folder and never over a file, and (in a library) put on the outbox in the same step."""
    repo = ctx.settings.transcripts
    folder_mode = _in_folder_mode(ctx)
    step("check")
    problems = check_note(rel, text)
    if problems:
        raise StepFailed("check", f"{rel}: {problems[0]}")

    step("write")
    # The text check cannot see a folder that is a junction or link. In both modes the write goes through ``note_path``
    # (no link in the path, a real place inside the folder): the commit step reads the same path the same way, so a note
    # is never reported as filed that the backup could not take.
    target = note_path(repo, rel)
    if target is None:
        where = "folder" if folder_mode else "repo"
        raise StepFailed("write", f"{rel} would be written outside the transcripts {where}, so nothing was written.")
    try:
        write_new(target, text)
    except FileExistsError:
        raise StepFailed("write", f"A note named {rel} already exists, so nothing was written.") from None
    except OSError:
        raise StepFailed("write", f"The note could not be written to {rel}.") from None
    if folder_mode:
        return  # no outbox row: nothing in a folder is ever committed
    # In the same step as the write, so a note on disk has its row. (A crash between the two lines leaves one
    # note uncommitted but safe; parked in the design amendment.)
    ctx.line.outbox_add(rel, hashlib.sha256(text.encode("utf-8")).hexdigest())


def _audio(item: Item, ctx: Context, info: VideoInfo) -> tuple[Path, Path, VideoInfo]:
    """The audio file, the run folder it sits in, and the video's details with its length filled in when the site
    gave none. A finished download from an earlier attempt is reused (it passed the length check then, so it is
    not checked again); otherwise a fresh folder is made and recorded, the folder of an unfinished attempt is
    deleted, the audio is downloaded, its length is checked against the video's, and only then is it recorded as
    finished, so a download that fails the check is fetched again by a retry."""
    if item.audio and Path(item.audio).is_file():
        audio = Path(item.audio)
        if info.duration_seconds is None:
            info = replace(info, duration_seconds=probe_duration(ctx.tools, audio))
        return audio, Path(item.run_dir) if item.run_dir else audio.parent, info
    run_dir = _new_run_dir(ctx.settings.home, item.id)
    ctx.line.set_run_dir(item.id, str(run_dir))
    if item.run_dir:
        _remove_unfinished(ctx.settings.home, item.run_dir)
    audio = download_audio(ctx.tools, info.found_at or item.url, run_dir, info, on_bytes=ctx.on_bytes)
    measured = probe_duration(ctx.tools, audio)  # one measurement serves the check and a missing duration
    check_length(info.duration_seconds, measured)
    ctx.line.set_audio(item.id, str(audio))
    if info.duration_seconds is None:
        info = replace(info, duration_seconds=measured)
    return audio, run_dir, info


def _new_run_dir(home: Path, item_id: int) -> Path:
    runs = home / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    stamp = f"{item_id}-{datetime.now():%Y%m%d-%H%M%S}"
    for attempt in range(1, 100):
        path = runs / (stamp if attempt == 1 else f"{stamp}-{attempt}")
        try:
            path.mkdir()
        except FileExistsError:
            continue
        return path
    raise OSError("no free run folder name")


def _remove_unfinished(home: Path, recorded: str) -> None:
    """Delete an earlier run folder through the one guarded removal: only a real folder directly inside ``<home>/runs``, with
    no link followed and ``runs`` itself not a link."""
    remove_run(home, recorded)


def _is_quitting(ctx: Context) -> bool:
    return ctx.quitting is not None and ctx.quitting.is_set()


def work_one(ctx: Context, finished: Callable[[Outcome | None], None]) -> bool:
    """Take the next link and file it. ``finished`` hears how it ended: the outcome, or None for a failure.
    Returns False when the line was empty, or when the app is quitting (``Context.quitting``): then nothing is
    taken, a link taken in the gap goes straight back, and the end of a link in hand is not recorded at all, so a
    deliberate quit never leaves a failure behind. With ``ctx.gate`` the link is taken through the gate, which says no while
    the window holds the engine (nothing is taken, as for an empty line) and counts the link as running until it is over."""
    if _is_quitting(ctx):
        return False
    gate = ctx.gate
    item = ctx.line.next() if gate is None else gate.claim(ctx.line.next)
    if item is None:
        return False
    try:
        return _work_item(ctx, item, finished)
    finally:
        if gate is not None:
            gate.release()


def _work_item(ctx: Context, item: Item, finished: Callable[[Outcome | None], None]) -> bool:
    if _is_quitting(ctx):  # the quit came between the check above and the take: the window put nothing back
        ctx.line.put_back(item.id)
        return False
    try:
        outcome = process(item, ctx)
    except StepFailed as failure:
        if _is_quitting(ctx):
            return False
        # The row keeps what failed and on which device, in the same write as the failure (the window offers "Use the
        # processor instead" from it, and a restart does not lose it); any other failure replaces it with nothing.
        kind, device = (ENGINE_FAILURE, failure.device) if isinstance(failure, EngineUnusable) else ("", "")
        ctx.line.fail(item.id, failure.step, failure.message, kind, device)
        ctx.on_failed(item.url, failure.step, failure.message)
        finished(None)
    else:
        if _is_quitting(ctx):  # a note it wrote stays; the link runs again next time and finds it as a duplicate
            return False
        if outcome.kind == "filed" and outcome.note is not None:
            rel = outcome.note.relative_to(ctx.settings.transcripts).as_posix()
            # ``done`` hands back the run folder the row records (the ``item`` in hand was taken before the download made it)
            run_dir = ctx.line.done(item.id, FiledNote(rel, outcome.title, outcome.platform, outcome.tags, time.time(),
                                                       folder_key(ctx.settings.transcripts), outcome.filing_id,
                                                       outcome.captions))
            _remove_run_folder(ctx, run_dir or item.run_dir)  # only now: the row is written with its captions result
        else:
            # A duplicate or a refusal files no row, so no captions result is recorded for its folder: it stays (the engine's
            # captions may be all there is of a note a stop left half done) and the sweep takes it after 7 days.
            ctx.line.done(item.id)
        finished(outcome)
    return True


def _remove_run_folder(ctx: Context, run_dir: str | None) -> None:
    """Remove the run folder of a link that is filed, once its filed row with the captions result is written. Never fails the
    link: a folder that will not go is left for the sweep at the next start."""
    try:
        remove_run(ctx.settings.home, run_dir)
    except Exception:
        pass


def _unreadable_words(rels: list[str]) -> str | None:
    if not rels:
        return None
    names = ", ".join(rels)
    return f"commit: {names} could not be read just now, so it is kept and will be committed once it can be."


_PUSHED = {"pushed": "up_to_date", "nothing": "up_to_date", "off": "off", "pending": "pending",
           "needs_you": "needs_you"}
_STILL_WAITS = "The backup still waits; see the notice."


class _Backup:
    """Commits the filed notes and pushes them, and tells the window the backup's state each time it changes (the
    window shows a pause, a push that waits for the network or one that needs a person as a notice). Other problems
    are said once until they change or a later attempt works. Nothing here may stop the worker: a commit that is
    refused leaves the notes in the outbox, and a push that fails leaves the commits in the repo."""

    def __init__(self, ctx: Context) -> None:
        self._ctx = ctx
        self._told: dict[str, str | None] = {"commit": None, "push": None, "read": None}
        self._state = BackupState("unknown")
        # A private answer allows one push (the next push asks again); a public one stands for the address until it changes
        # or the tool starts again (this lives as long as the worker); an unknown one is asked again before the next push.
        # The check runs on the background thread and the worker never waits for it: it goes on taking links and sends
        # at its first settle after the answer is in (``retry_due``). The probe runs in the transcripts repo.
        self._privacy = PrivacyGate(ctx.github, ctx.git, ctx.submit, ctx.settings.transcripts)
        self._tried_for: object | None = None  # the finished check the last retry was made for
        live = ctx.live
        self._seen_changes = live.address_changes() if live is not None else 0  # the address changes this has seen

    def retry_due(self) -> bool:
        """A privacy check has finished since the last settle, so what it held back can be sent now. Once for each finished
        check: when the push cannot use the answer (``origin`` is no longer the address that was checked) the check stays
        unread, and asking again for it every idle moment would run git again and again for nothing."""
        ticket = self._privacy.finished()
        if ticket is None or ticket is self._tried_for:
            return False
        self._tried_for = ticket
        return True

    def settle(self, at_start: bool = False, asked: bool = False) -> None:
        """Commit what the outbox holds, then push after a commit that worked and once at start. ``asked`` is the
        window's Try now: it pushes like a start does and says how it went."""
        live = self._ctx.live
        changes = live.address_changes() if live is not None else 0  # read first: an address saved after is seen at the push
        ctx = _current(self._ctx)  # the backup address Settings saved last
        if changes != self._seen_changes:
            # The address was cleared, set or switched since the last settle (also when it came back to the same text): what
            # was learned about it (a private verdict, a check still out) is out of date.
            self._privacy.forget()
            self._seen_changes = changes
        committed = False
        paused = None
        looked = False  # the repo's state was read this time (an error leaves a pause standing as it was)
        try:
            if ctx.line.outbox_pending():
                result = flush_outbox(ctx.line, ctx.settings, ctx.git)
                for rel, why in result.dropped:
                    if why == CHANGED_WHY and is_note_path(rel):
                        continue  # a note changed after it was filed is the "Left for you" notice's to say
                    ctx.say(f"commit: {rel} was not committed ({why}).")
                paused = result.paused
                self._tell("commit", None if paused else result.refused)  # a pause is shown as a notice instead
                self._tell("read", _unreadable_words(result.unreadable))
                committed = bool(result.committed)
            looked = True
        except Exception as error:
            self._tell("commit", f"commit: something unexpected went wrong ({type(error).__name__}). "
                       "The notes are kept.")
        if paused is not None:
            self._report(BackupState("paused", reason=paused[0], detail=paused[1]))
            if asked:
                ctx.say(_STILL_WAITS)
            return
        if looked and self._state.state == "paused":  # the merge or branch has ended: the push's answer shows next
            self._report(BackupState("after_line"))
        if not (committed or at_start or asked):
            return
        sending = {"notes": 0}
        before = self._state

        def going_out(notes: int) -> None:
            sending["notes"] = notes
            self._report(BackupState("pushing", notes))

        try:
            pushed = push_backup(ctx.settings, ctx.git, on_sending=going_out, privacy=self._privacy,
                                 still_wanted=(None if live is None else (lambda: live.address_changes() == changes)))
        except Exception as error:
            self._report(before)  # not left saying "Backing up" after a push that never answered
            self._tell("push", f"backup: something unexpected went wrong ({type(error).__name__}). "
                       "The commits stay on this laptop.")
            if asked:
                ctx.say(_STILL_WAITS)
            return
        self._tell("push", None)  # pending and needs-you are the window's notice now, not a message
        state = _PUSHED.get(pushed.state, "pending")
        if pushed.state == "pushed" and pushed.ahead:
            state = "after_line"  # a commit made while the push ran is not on the backup yet: the next batch sends it
        self._report(BackupState(state, pushed.notes, pushed.reason))
        if asked:
            if pushed.state == "pushed":
                notes = sending["notes"]
                ctx.say(f"Backup: {notes} note{'' if notes == 1 else 's'} pushed")
            elif pushed.state == "nothing":
                ctx.say("Backup up to date.")
            elif pushed.state == "off":
                ctx.say("There is no backup address in the settings, so nothing is pushed.")
            else:
                ctx.say(_STILL_WAITS)

    def filed(self) -> None:
        """A link ended: a note it filed waits for the line to empty before it goes out."""
        if self._state.state in ("unknown", "up_to_date") and self._ctx.line.outbox_pending():
            self._report(BackupState("after_line"))

    def _report(self, state: BackupState) -> None:
        if state != self._state:
            self._state = state
            self._ctx.backup(state)

    def _tell(self, kind: str, message: str | None) -> None:
        if message != self._told[kind] and message is not None:
            self._ctx.say(message)
        self._told[kind] = message


def _scan_hand_changes(ctx: Context) -> None:
    """Tell the window which notes a person deleted, edited, added or renamed by hand and whether the deleted list can be
    read. The tool only looks: it never stages, commits or restores them (only the person's click on a notice does). A note
    the app filed is known by the line's filed rows. Nothing here may stop the worker."""
    try:
        repo = ctx.settings.transcripts
        filed = ctx.line.filed_rels(folder_key(repo)) if hasattr(ctx.line, "filed_rels") else ()
        ctx.on_hand_changes(hand_changes(repo, ctx.git, ctx.line.outbox_pending(), filed))
        ctx.on_deleted_list(read_deleted(ctx.settings.transcripts).problem)
    except Exception:
        pass


def worker_loop(ctx: Context, finished: Callable[[Outcome | None], None], sleep=time.sleep,
                stop: threading.Event | None = None) -> None:
    """Update yt-dlp once (a failed update changes nothing), commit and push what an earlier session left,
    then take links until ``stop`` is set (never, in the tool: the worker is a daemon thread that ends with the
    window). Each time the line goes from busy to empty the filed notes are committed, whatever the last link's
    outcome, and pushed when that worked. After each of those settles (and the first, at start) the notes a person
    deleted or changed by hand are looked for."""
    update_ytdlp(ctx.tools)
    # A folder has no backup at all: no commit, push, privacy check, hand-change scan or deleted-list lookup, so no git call.
    backup = None if _in_folder_mode(ctx) else _Backup(ctx)
    # While the app is going down no commit or push may start: ``work_one`` also answers False for a quit, which is
    # not an empty line, so the quit is looked at right before every settle.
    if _is_quitting(ctx):
        return
    if backup is not None:
        backup.settle(at_start=True)
        _scan_hand_changes(ctx)
    busy = False
    while stop is None or not stop.is_set():
        if _is_quitting(ctx):
            return
        if backup is None and not _in_folder_mode(ctx):
            # A folder was made a library while the worker ran (Make it a study library): from here the next links are filed as
            # a library's, so the backup starts, with its first settle and look, as it would have at the start.
            backup = _Backup(ctx)
            backup.settle(at_start=True)
            _scan_hand_changes(ctx)
        if work_one(ctx, finished):
            busy = True
            if backup is not None:
                try:
                    backup.filed()
                except Exception:  # only the chip's words: never a reason to stop taking links
                    pass
            continue
        if _is_quitting(ctx):
            return
        if busy:
            busy = False
            if backup is not None:
                backup.settle()
                _scan_hand_changes(ctx)
        elif ctx.wants_backup():  # taken either way; in a folder a request has nothing to ask for
            if backup is not None:
                backup.settle(asked=True)
                _scan_hand_changes(ctx)
        elif ctx.wants_push():  # after a delete or a bring back: the same push, with nothing said on the reply line
            if backup is not None:
                backup.settle(at_start=True)
                _scan_hand_changes(ctx)  # the delete (or bring back) the push is for: its notice must not stand a batch longer
        elif backup is not None and backup.retry_due():  # the privacy check came back while links were filed or idle
            backup.settle(at_start=True)
        sleep(_IDLE_SECONDS)
