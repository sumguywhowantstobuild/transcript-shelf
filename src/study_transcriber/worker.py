"""The worker: one link from the line to a checked note in the transcripts repo.

``process`` takes one item through download, transcribe, check and write. Each step may raise
``StepFailed``; the worker turns that into a failed item and moves on to the next link. What a failure leaves
behind is deliberate: a download that finished is recorded on the item (``run_dir`` and ``audio``), so a retry
skips the download, and nothing reaches the repo before the note check has passed.

The repo is checked (``repo_problem``) before every download, so a folder that went missing, was swapped for
another repo, or became unwritable stops the link before any audio is fetched. An older run folder is deleted
only when it is inside ``<home>/runs`` and holds no finished download; sweeping expired folders is Task 11's.

A note that is written goes on the line's outbox in the same step (its path and the hash of its bytes), and
``worker_loop`` commits the outbox in one batch each time the line empties, and pushes the commits (``commit.py``).

A video on the deleted list (``deleted.py``) is refused once its details are known, unless the link is marked ``again``;
filing a note takes its video off the list, and the changed list goes on the outbox beside the note. At start and after
each batch the worker also looks for notes a person deleted or changed by hand and tells the window; it never stages,
commits or restores them.
"""

import hashlib
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path

from study_transcriber import net
from study_transcriber.captions import transcribe
from study_transcriber.checker import check_note, inside
from study_transcriber.commit import (
    CHANGED_WHY, BackupState, HandChanges, flush_outbox, hand_changes, is_note_path, push_backup,
)
from study_transcriber.deleted import FILE as DELETED_LIST
from study_transcriber.deleted import ListNotUpdated, find_deleted, read_deleted, take_off
from study_transcriber.download import (
    NoVideo, StepFailed, VideoInfo, check_length, fetch_info, probe_duration, update_ytdlp,
)
from study_transcriber.download import download as download_audio
from study_transcriber.line import FiledNote, Item, Line
from study_transcriber.linkline import tags_from_text
from study_transcriber.note import note_rel, render_note, render_post_note
from study_transcriber.paragraphs import group
from study_transcriber.proc import Result, run
from study_transcriber.repo import find_existing, repo_problem, write_new
from study_transcriber.settings import Settings
from study_transcriber.startup import Tools
from study_transcriber.xpost import XPostError, fetch_post, post_title, status_id

_IDLE_SECONDS = 0.2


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
    git: Callable[..., Result] = run  # replaced in tests
    on_bytes: Callable[[int], None] = _ignore  # bytes the download has fetched so far, each time it grows
    on_progress: Callable[[float, float], None] = _ignore  # how far through the audio the engine is, and its length
    on_info: Callable[[str, str], None] = _ignore  # (title, platform) right after the details, before the duplicate check
    on_failed: Callable[[str, str, str], None] = _ignore  # (url, step, message), right after the line records it
    get_json: Callable[[str], object] = net.get_json  # the one outside web call (X's embed); replaced in tests
    # Set by the window when the app is going down (Quit now, or quitting while idle): from then on no link is taken
    # and what a link in hand ends with (its programs end with the process) is neither failed nor finished.
    quitting: threading.Event | None = None
    # Notes a person deleted or changed by hand, found at start and after each batch (Task 12).
    on_hand_changes: Callable[[HandChanges], None] = _ignore
    on_deleted_list: Callable[[str | None], None] = _ignore  # why deleted.json cannot be read, or None when it can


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
    try:
        info = fetch_info(tools, item.url)
    except NoVideo:
        sid = status_id(item.url)
        if sid is None:  # only an X status link can still be saved, as text
            raise
        return _file_post(item, ctx, step, sid)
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
    words =_words_of_post(info, item.url, ctx) if info.platform == "x" else None
    audio, run_dir, info = _audio(item, ctx, info)

    step("transcribe", info.duration_seconds or None)
    cues = transcribe(tools, settings, audio, run_dir / f"engine-{item.attempts}", on_progress=ctx.on_progress)
    paragraphs = group(cues)
    today = ctx.today()
    rel = note_rel(info, today)
    tags = tags_from_text(item.topic)
    text = render_note(info, tags, paragraphs, today, item.url, words)

    _check_and_write(ctx, step, rel, text)
    _take_off_the_list(ctx, info.platform, info.video_id, info.title)
    return Outcome("filed", repo / rel, f"Filed {rel}", info.title, info.platform, tuple(tags))


def _refused_as_deleted(item: Item, ctx: Context, platform: str, video_id: str, title: str) -> Outcome | None:
    """The link ends here, like a duplicate, when the video is on the deleted list and the link was not marked
    ``again``. The reply line carries the refusal and its File it anyway button (the design's, not a Needs-you row)."""
    if item.again:
        return None
    entry = find_deleted(ctx.settings.transcripts, platform, video_id)
    if entry is None:
        return None
    shown = entry.title or title
    return Outcome("deleted", None, f"You deleted this on {entry.deleted_on.isoformat()}: {shown}", shown, platform,
                   url=item.url, topic=item.topic, deleted_on=entry.deleted_on)


def _take_off_the_list(ctx: Context, platform: str, video_id: str, title: str) -> None:
    """A note was filed, or the video ended as Already filed: its video comes off the deleted list, and the changed
    list goes on the outbox in the same step as the note's own row. Never fails the link: the note is already written
    and safe. A rewrite that fails is said once (the entry stays and is tried again the next time the video is filed);
    any other trouble here is left unsaid."""
    try:
        sha = take_off(ctx.settings.transcripts, platform, video_id)
        if sha is not None:
            ctx.line.outbox_add(DELETED_LIST, sha)
    except ListNotUpdated:
        ctx.say(f"deleted.json could not be updated, so {title} is still on the deleted list. It comes off the next "
                "time it is filed.")
    except Exception:
        pass


def _words_of_post(info: VideoInfo, pasted: str, ctx: Context) -> str | None:
    """The words of the X post a video came from, or None. X is asked only about an X status link: the one yt-dlp
    reports, else the pasted one, else nothing is sent (a Broadcast, a Space, or a redirect from another site, whose
    address may hold a private token). The video route never fails because of the embed service, so whatever goes
    wrong here (a failed call, a strange answer, a bug) leaves the words out."""
    asked = next((url for url in (info.page_url, pasted) if status_id(url) is not None), None)
    if asked is None:
        return None
    try:
        return fetch_post(asked, ctx.get_json).text or None
    except Exception:
        return None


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
    title = post_title(post)
    ctx.on_info(title, "x")
    today = ctx.today()
    tags = tags_from_text(item.topic)
    rel = note_rel(VideoInfo("x", sid, title, post.author, 0, item.url, False), today)
    text = render_post_note(post, sid, tags, today, item.url)
    _check_and_write(ctx, step, rel, text)
    _take_off_the_list(ctx, "x", sid, title)
    return Outcome("filed", repo / rel, f"Filed {rel}", title, "x", tuple(tags))


def _check_and_write(ctx: Context, step: Callable[..., None], rel: str, text: str) -> None:
    """The check and write steps, the same for a video's note and a written post's: the note is checked as it will be
    filed, written only inside the repo and never over a file, and put on the outbox in the same step."""
    repo = ctx.settings.transcripts
    step("check")
    problems = check_note(rel, text)
    if problems:
        raise StepFailed("check", f"{rel}: {problems[0]}")

    step("write")
    if inside(repo, rel) is None:  # the text check cannot see a folder that is a junction or link out of the repo
        raise StepFailed("write", f"{rel} would be written outside the transcripts repo, so nothing was written.")
    try:
        write_new(repo / rel, text)
    except FileExistsError:
        raise StepFailed("write", f"A note named {rel} already exists, so nothing was written.") from None
    except OSError:
        raise StepFailed("write", f"The note could not be written to {rel}.") from None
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
    audio = download_audio(ctx.tools, item.url, run_dir, info, on_bytes=ctx.on_bytes)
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
    """Delete an earlier run folder, only when it is really inside ``<home>/runs`` (links resolved)."""
    try:
        runs = (home / "runs").resolve()
        old = Path(recorded).resolve()
        if old != runs and old.is_relative_to(runs):
            shutil.rmtree(old, ignore_errors=True)
    except (OSError, ValueError, RuntimeError):
        pass


def _is_quitting(ctx: Context) -> bool:
    return ctx.quitting is not None and ctx.quitting.is_set()


def work_one(ctx: Context, finished: Callable[[Outcome | None], None]) -> bool:
    """Take the next link and file it. ``finished`` hears how it ended: the outcome, or None for a failure.
    Returns False when the line was empty, or when the app is quitting (``Context.quitting``): then nothing is
    taken, a link taken in the gap goes straight back, and the end of a link in hand is not recorded at all, so a
    deliberate quit never leaves a failure behind."""
    if _is_quitting(ctx):
        return False
    item = ctx.line.next()
    if item is None:
        return False
    if _is_quitting(ctx):  # the quit came between the check above and the take: the window put nothing back
        ctx.line.put_back(item.id)
        return False
    try:
        outcome = process(item, ctx)
    except StepFailed as failure:
        if _is_quitting(ctx):
            return False
        ctx.line.fail(item.id, failure.step, failure.message)
        ctx.on_failed(item.url, failure.step, failure.message)
        finished(None)
    else:
        if _is_quitting(ctx):  # a note it wrote stays; the link runs again next time and finds it as a duplicate
            return False
        if outcome.kind == "filed" and outcome.note is not None:
            rel = outcome.note.relative_to(ctx.settings.transcripts).as_posix()
            ctx.line.done(item.id, FiledNote(rel, outcome.title, outcome.platform, outcome.tags, time.time()))
        else:
            ctx.line.done(item.id)
        finished(outcome)
    return True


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

    def settle(self, at_start: bool = False, asked: bool = False) -> None:
        """Commit what the outbox holds, then push after a commit that worked and once at start. ``asked`` is the
        window's Try now: it pushes like a start does and says how it went."""
        ctx = self._ctx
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
            pushed = push_backup(ctx.settings, ctx.git, on_sending=going_out)
        except Exception as error:
            self._report(before)  # not left saying "Backing up" after a push that never answered
            self._tell("push", f"backup: something unexpected went wrong ({type(error).__name__}). "
                       "The commits stay on this laptop.")
            if asked:
                ctx.say(_STILL_WAITS)
            return
        self._tell("push", None)  # pending and needs-you are the window's notice now, not a message
        self._report(BackupState(_PUSHED.get(pushed.state, "pending"), pushed.notes, pushed.reason))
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
    """Tell the window which notes a person deleted or changed by hand and whether the deleted list can be read. The
    tool only looks: it never stages, commits or restores them. Nothing here may stop the worker."""
    try:
        ctx.on_hand_changes(hand_changes(ctx.settings.transcripts, ctx.git, ctx.line.outbox_pending()))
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
    backup = _Backup(ctx)
    # While the app is going down no commit or push may start: ``work_one`` also answers False for a quit, which is
    # not an empty line, so the quit is looked at right before every settle.
    if _is_quitting(ctx):
        return
    backup.settle(at_start=True)
    _scan_hand_changes(ctx)
    busy = False
    while stop is None or not stop.is_set():
        if _is_quitting(ctx):
            return
        if work_one(ctx, finished):
            busy = True
            try:
                backup.filed()
            except Exception:  # only the chip's words: never a reason to stop taking links
                pass
            continue
        if _is_quitting(ctx):
            return
        if busy:
            busy = False
            backup.settle()
            _scan_hand_changes(ctx)
        elif ctx.wants_backup():
            backup.settle(asked=True)
            _scan_hand_changes(ctx)
        sleep(_IDLE_SECONDS)
