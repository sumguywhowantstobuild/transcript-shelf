"""The worker: one link from the line to a checked note in the transcripts repo.

``process`` takes one item through download, transcribe, check and write. Each step may raise
``StepFailed``; the worker turns that into a failed item and moves on to the next link. What a failure leaves
behind is deliberate: a download that finished is recorded on the item (``run_dir`` and ``audio``), so a retry
skips the download, and nothing reaches the repo before the hub's check has passed.

The repo is checked (``repo_problem``) before every download, so a folder that went missing, was swapped for
another repo, or became unwritable stops the link before any audio is fetched. An older run folder is deleted
only when it is inside ``<home>/runs`` and holds no finished download; sweeping expired folders is Task 11's.
"""

import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path

from study_transcriber.captions import transcribe
from study_transcriber.download import (
    StepFailed, VideoInfo, fetch_info, probe_duration, update_ytdlp,
)
from study_transcriber.download import download as download_audio
from study_transcriber.hub import check_with_hub, find_existing, repo_problem, write_new
from study_transcriber.line import Item, Line
from study_transcriber.linkline import tags_from_text
from study_transcriber.note import note_rel, render_note
from study_transcriber.paragraphs import group
from study_transcriber.settings import Settings
from study_transcriber.startup import Tools

_IDLE_SECONDS = 0.2


@dataclass(frozen=True)
class Context:
    settings: Settings
    tools: Tools
    line: Line
    today: Callable[[], date]
    on_step: Callable[[str, int | None], None]  # the step now starting, and the video's seconds when known


@dataclass(frozen=True)
class Outcome:
    kind: str  # "filed" or "duplicate"
    note: Path | None
    message: str


def process(item: Item, ctx: Context) -> Outcome:
    """File one link. Raises ``StepFailed`` naming the step that failed; a bug in a step is reported the
    same way, so one bad link never stops the worker."""
    reached = {"step": "download"}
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

    step("download")
    problem = repo_problem(settings)
    if problem:
        raise StepFailed("download", problem)
    info = fetch_info(tools, item.url)
    existing = find_existing(repo, info.platform, info.video_id)
    if existing is not None:
        return Outcome("duplicate", existing, f"Already filed as {existing.relative_to(repo).as_posix()}")
    audio, run_dir = _audio(item, ctx, info)
    if info.duration_seconds is None:
        info = replace(info, duration_seconds=probe_duration(tools, audio))

    step("transcribe", info.duration_seconds or None)
    cues = transcribe(tools, settings, audio, run_dir / f"buzz-{item.attempts}")
    paragraphs = group(cues)
    today = ctx.today()
    rel = note_rel(info, today)
    text = render_note(info, tags_from_text(item.topic), paragraphs, today, item.url)

    step("check")
    problems = check_with_hub(tools, settings.hub, repo, rel, text)
    if problems:
        raise StepFailed("check", problems[0])

    step("write")
    try:
        write_new(repo / rel, text)
    except FileExistsError:
        raise StepFailed("write", f"A note named {rel} already exists, so nothing was written.") from None
    except OSError:
        raise StepFailed("write", f"The note could not be written to {rel}.") from None
    return Outcome("filed", repo / rel, f"Filed {rel}")


def _audio(item: Item, ctx: Context, info: VideoInfo) -> tuple[Path, Path]:
    """The audio file and the run folder it sits in. A finished download from an earlier attempt is reused;
    otherwise a fresh folder is made and recorded, the folder of an unfinished attempt is deleted, and the
    audio is downloaded and recorded."""
    if item.audio and Path(item.audio).is_file():
        audio = Path(item.audio)
        return audio, Path(item.run_dir) if item.run_dir else audio.parent
    run_dir = _new_run_dir(ctx.settings.home, item.id)
    ctx.line.set_run_dir(item.id, str(run_dir))
    if item.run_dir:
        _remove_unfinished(ctx.settings.home, item.run_dir)
    audio = download_audio(ctx.tools, item.url, run_dir, info)
    ctx.line.set_audio(item.id, str(audio))
    return audio, run_dir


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
    """Delete an earlier run folder, only when it is really inside ``<home>/runs`` (links resolved)."""
    try:
        runs = (home / "runs").resolve()
        old = Path(recorded).resolve()
        if old != runs and old.is_relative_to(runs):
            shutil.rmtree(old, ignore_errors=True)
    except (OSError, ValueError, RuntimeError):
        pass


def work_one(ctx: Context, finished: Callable[[Outcome | None], None]) -> bool:
    """Take the next link and file it. ``finished`` hears how it ended: the outcome, or None for a failure.
    Returns False when the line was empty."""
    item = ctx.line.next()
    if item is None:
        return False
    try:
        outcome = process(item, ctx)
    except StepFailed as failure:
        ctx.line.fail(item.id, failure.step, failure.message)
        finished(None)
    else:
        ctx.line.done(item.id)
        finished(outcome)
    return True


def worker_loop(ctx: Context, finished: Callable[[Outcome | None], None], sleep=time.sleep,
                stop: threading.Event | None = None) -> None:
    """Update yt-dlp once (a failed update changes nothing), then take links until ``stop`` is set (never,
    in the tool: the worker is a daemon thread that ends with the window)."""
    update_ytdlp(ctx.tools)
    while stop is None or not stop.is_set():
        if not work_one(ctx, finished):
            sleep(_IDLE_SECONDS)
