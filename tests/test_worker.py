"""The worker: one link from the line to a checked note in the transcripts repo, with fake yt-dlp, engine helper
and FFprobe, and the real note check. The failure tests also prove what a failure leaves behind: the audio kept,
the repo untouched."""

import base64
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
import yaml

from transcript_shelf import commit, net, rules, worker
from transcript_shelf import download as download_module
from transcript_shelf.checker import check_note
from transcript_shelf.download import NO_VIDEO_MESSAGE, SITE_CHANGED_MESSAGE, StepFailed
from transcript_shelf.line import FAILED, FiledNote
from transcript_shelf.linestore import LineStore
from transcript_shelf.net import NetError
from transcript_shelf.note import note_rel
from transcript_shelf.proc import Result, run
from transcript_shelf.repo import MARKER
from transcript_shelf.settings import Settings
from transcript_shelf.startup import Tools
from transcript_shelf.worker import Context, Outcome, process, work_one, worker_loop
from transcript_shelf.xpost import oembed_url

FAKES = Path(__file__).parent / "fakes"
TODAY = date(2026, 11, 2)
LINK = "https://www.youtube.com/watch?v=abc123"
NOTE = "youtube/2026-11-02-a-talk-abc123.md"
LIVE = "This is a live stream; paste it again once it has ended."


def git(repo, *args, check=True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check)


@pytest.fixture(autouse=True)
def backup_is_private(monkeypatch):
    """The pushing tests push to a local bare folder, which is not a GitHub address; the privacy check in front of every
    push (``test_backup_privacy.py`` tests it, and the gate's own wiring) is told "private" here, so no test in this file
    reaches GitHub."""
    monkeypatch.setattr(commit, "backup_privacy", lambda remote, github=None, git=None, cwd=None: "private")


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    return path


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "transcripts"
    path.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True, capture_output=True)
    # The repo's own identity (CI has none), no signing, and no hooks (a laptop's machine-wide hooks path may
    # refuse commits by an author it does not know).
    for name, value in (("user.name", "Test"), ("user.email", "test@example.invalid"),
                        ("commit.gpgsign", "false"), ("core.autocrlf", "false"),
                        ("core.hooksPath", str(path.parent / "no-hooks"))):
        git(path, "config", name, value)
    (path / MARKER).write_bytes(b"")  # the real repo has its marker and its scaffolding commit
    git(path, "add", "--", MARKER)
    git(path, "commit", "-q", "-m", "first")
    return path


@pytest.fixture
def settings(tmp_path, home, repo):
    return Settings(transcripts=repo, transcripts_remote="", engine=tmp_path / "engine",
                    ytdlp=tmp_path / "yt-dlp.exe", word_list="Claude Code.", home=home)


@pytest.fixture
def tools(tmp_path):
    return Tools(ytdlp=[sys.executable, str(FAKES / "fake_ytdlp.py")],
                 engine=[sys.executable, str(FAKES / "fake_engine.py")], engine_dir=tmp_path,
                 ffprobe=[sys.executable, str(FAKES / "fake_ffprobe.py")])


@pytest.fixture
def line(home):
    store = LineStore(home / "line.db")
    yield store
    store.close()


@pytest.fixture
def steps():
    return []


@pytest.fixture
def said():
    return []


@pytest.fixture
def backup_counts():
    return []


@pytest.fixture
def ctx(settings, tools, line, steps, said, backup_counts):
    return Context(settings, tools, line, lambda: TODAY, lambda step, seconds: steps.append((step, seconds)),
                   say=said.append, backup=backup_counts.append)


@pytest.fixture
def ytdlp_calls(tmp_path, monkeypatch):
    log = tmp_path / "ytdlp.log"
    monkeypatch.setenv("FAKE_YTDLP_LOG", str(log))
    return lambda: [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.fixture
def engine_calls(tmp_path, monkeypatch):
    """What the fake engine was run with: ``argv`` is the audio, the out folder and the word list."""
    log = tmp_path / "engine.log"
    monkeypatch.setenv("FAKE_ENGINE_RECORD", str(log))
    return lambda: [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def downloads(calls) -> list:
    return [c for c in calls if "-x" in c]


def metadata_calls(calls) -> list:
    return [c for c in calls if "-j" in c]


def start(line, url=LINK, topic=""):
    """Add a link and take it, as the worker does."""
    line.add(url, topic)
    return line.next()


def current(line):
    return line.snapshot().current


def failure(call, *args) -> tuple[str, str]:
    with pytest.raises(StepFailed) as raised:
        call(*args)
    return raised.value.step, raised.value.message


def repo_files(repo: Path) -> list[str]:
    """Everything in the repo outside .git (and the marker every transcripts repo has), as relative paths."""
    return sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*") if ".git" not in p.relative_to(repo).parts
                  and p.is_file() and p.name != MARKER)


def front_matter(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")[4:].partition("\n---\n")[0])


# -- one link, start to finish -------------------------------------------------------------------


def test_success_writes_one_note(ctx, line, repo, home):
    item = start(line, topic="Python, n8n")
    outcome = process(item, ctx)
    assert outcome == Outcome("filed", repo / NOTE, f"Filed {NOTE}", "A talk", "youtube", ("python", "n8n"),
                              filing_id=item.id, captions="kept")
    assert repo_files(repo) == [NOTE]
    meta = front_matter(repo / NOTE)
    assert rules.check(meta) == []
    assert meta["video_id"] == "abc123" and meta["tags"] == ["python", "n8n"] and meta["duration_seconds"] == 84
    text = (repo / NOTE).read_text(encoding="utf-8")
    assert "Hello and welcome." in text and "to build a small tool." in text
    saved = current(line)
    run_dir = Path(saved.run_dir)
    assert run_dir.parent == home / "runs" and saved.audio and Path(saved.audio).parent == run_dir
    assert Path(saved.audio).is_file()


def test_the_note_is_checked_as_it_will_be_filed(ctx, line, repo, monkeypatch):
    calls = []
    real = worker.check_note
    monkeypatch.setattr(worker, "check_note", lambda rel, text: calls.append((rel, text)) or real(rel, text))
    process(start(line), ctx)
    assert calls == [(NOTE, (repo / NOTE).read_text(encoding="utf-8"))]


def test_duplicate_skips_download(ctx, line, repo, ytdlp_calls, engine_calls):
    process(start(line), ctx)
    before = (repo / NOTE).read_bytes()
    line.done(current(line).id)
    ytdlp_calls_before = len(ytdlp_calls())
    outcome = process(start(line, "https://youtu.be/abc123?si=x"), ctx)
    assert outcome == Outcome("duplicate", repo / NOTE, f"Already filed as {NOTE}", "A talk", "youtube", ())
    new_calls = ytdlp_calls()[ytdlp_calls_before:]
    assert len(new_calls) == 1 and "-j" in new_calls[0]  # only the metadata call
    assert len(engine_calls()) == 1 and (repo / NOTE).read_bytes() == before and repo_files(repo) == [NOTE]


def test_download_failure_leaves_the_repo_untouched(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    step, message = failure(process, start(line), ctx)
    assert step == "download" and "Could not download" in message
    assert repo_files(repo) == []


def test_engine_failure_keeps_audio(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit7")
    step, message = failure(process, start(line), ctx)
    saved = current(line)
    assert step == "transcribe" and saved.audio in message
    assert message.startswith("The transcriber did not finish (exit code 7).")
    assert Path(saved.audio).is_file() and repo_files(repo) == []


@pytest.mark.parametrize("mode, message", [
    ("exit30", "The speech engine could not be used on the graphics card."),
    ("exit31", "That audio could not be read.")])
def test_the_helpers_own_failures_keep_audio_and_say_so(ctx, line, repo, monkeypatch, mode, message):
    monkeypatch.setenv("FAKE_ENGINE_MODE", mode)
    step, text = failure(process, start(line), ctx)
    assert (step, text) == ("transcribe", f"{message} The audio is kept at: {current(line).audio}")
    assert Path(current(line).audio).is_file() and repo_files(repo) == []


def test_the_worker_hands_the_engines_progress_to_the_window(ctx, line, repo):
    heard: list = []
    process(start(line), replace(ctx, on_progress=lambda at, of: heard.append((at, of))))
    assert heard == [(4.0, 9.5), (9.5, 9.5)] and repo_files(repo) == [NOTE]


def test_progress_is_ignored_when_nobody_listens(ctx, line, repo):
    assert ctx.on_progress(1.0, 2.0) is None  # the default does nothing
    process(start(line), ctx)
    assert repo_files(repo) == [NOTE]


def test_worker_check_failure_writes_nothing(ctx, line, repo, monkeypatch):
    """A note the rules refuse (here: one with no summary, so the real check finds it) fails at step ``check``
    with the first problem, writes nothing, and keeps the audio."""
    real = worker.render_note
    monkeypatch.setattr(worker, "render_note", lambda *args: "\n".join(
        row for row in real(*args).split("\n") if not row.startswith("summary:")))
    step, message = failure(process, start(line), ctx)
    assert (step, message) == ("check", f"{NOTE}: summary is required")
    assert Path(current(line).audio).is_file() and repo_files(repo) == []
    assert not (repo / "youtube").exists()


def make_junction(link: Path, target: Path) -> None:
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    if made.returncode != 0:
        try:
            os.symlink(target, link, target_is_directory=True)
        except OSError:
            pytest.skip("neither a junction nor a symbolic link could be made here")


def test_a_platform_folder_that_leads_outside_the_repo_is_never_written_to(ctx, line, repo, tmp_path):
    outside = tmp_path / "shared"
    outside.mkdir()
    make_junction(repo / "youtube", outside)  # the repo is marked and its own top folder: only a folder leads out
    step, message = failure(process, start(line), ctx)
    assert (step, message) == ("write", f"{NOTE} would be written outside the transcripts repo, so nothing was written.")
    assert list(outside.iterdir()) == []  # nothing, not even a temporary file
    assert Path(current(line).audio).is_file() and repo_files(repo) == []


def test_a_platform_folder_inside_the_repo_by_a_link_is_refused_before_anything_is_written(ctx, line, repo):
    """Review finding 12: the writer and the commit step agree. A link in the path is no place for a note in either mode
    (every path into the transcripts folder goes through ``note_path``), so the link fails at write, not at "Filed"."""
    real = repo / "kept"
    real.mkdir()
    make_junction(repo / "youtube", real)
    step, message = failure(process, start(line), ctx)
    assert (step, message) == ("write", f"{NOTE} would be written outside the transcripts repo, so nothing was written.")
    assert list(real.iterdir()) == [] and line.outbox_pending() == [] and line.filed_today() == []


def test_taken_name_never_replaced(ctx, line, repo):
    taken = repo / NOTE
    taken.parent.mkdir()
    taken.write_bytes(b"not a note of this tool, no front matter\n")  # so the duplicate check does not see it
    step, message = failure(process, start(line), ctx)
    assert step == "write" and NOTE in message
    assert taken.read_bytes() == b"not a note of this tool, no front matter\n"
    assert repo_files(repo) == [NOTE]  # no temporary file left behind


def test_repo_missing_fails_before_download(ctx, line, settings, ytdlp_calls, tmp_path):
    gone = tmp_path / "no-such-repo"
    ctx = replace(ctx, settings=replace(settings, transcripts=gone))
    step, message = failure(process, start(line), ctx)
    assert step == "download" and "transcripts folder" in message and str(gone) in message
    assert ytdlp_calls() == []


def test_unwritable_repo_fails_before_download(ctx, line, repo, ytdlp_calls, monkeypatch):
    from transcript_shelf import repo as repo_module

    real_open = open

    def read_only(file, mode="r", *args, **kwargs):  # a read-only folder: a file cannot be made in it
        if "x" in mode or "w" in mode:
            raise PermissionError("read-only")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(repo_module, "open", read_only, raising=False)
    step, message = failure(process, start(line), ctx)
    assert step == "download" and "transcripts folder" in message and "cannot be written to" in message
    assert ytdlp_calls() == []


def test_repo_that_is_not_a_repo_fails_before_download(ctx, line, settings, ytdlp_calls, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    ctx = replace(ctx, settings=replace(settings, transcripts=plain))
    step, message = failure(process, start(line), ctx)
    assert step == "download" and "not a git repository" in message and ytdlp_calls() == []


def test_steps_reported_in_order(ctx, line, steps):
    process(start(line), ctx)
    assert [s for s, _ in steps] == ["download", "transcribe", "check", "write"]
    assert dict(steps)["transcribe"] == 84  # the estimate shown for the transcribe step comes from the duration


def test_the_download_byte_count_goes_to_the_context(ctx, line, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_PROGRESS", "1024,2048000")
    counts = []
    process(start(line), replace(ctx, on_bytes=counts.append))
    assert counts == [1024, 2048000]


def test_a_context_without_a_byte_listener_still_downloads(ctx, line, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_PROGRESS", "1024")
    assert process(start(line), ctx).kind == "filed"


def test_each_step_is_saved_on_the_item(ctx, line, steps, monkeypatch):
    seen = []
    ctx = replace(ctx, on_step=lambda step, seconds: seen.append((step, current(line).step)))
    process(start(line), ctx)
    assert seen == [("download", "download"), ("transcribe", "transcribe"), ("check", "check"), ("write", "write")]


def test_retry_reuses_kept_audio(ctx, line, repo, monkeypatch, ytdlp_calls, engine_calls):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit7")
    item = start(line)
    failure(process, item, ctx)
    first = current(line)
    line.fail(first.id, "transcribe", "x")
    assert line.retry(first.id) is True
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit7")
    failure(process, line.next(), ctx)  # a second transcription failure
    second = current(line)
    assert second.run_dir == first.run_dir and second.audio == first.audio and Path(second.audio).is_file()
    assert len(downloads(ytdlp_calls())) == 1  # the second attempt did not download again
    assert len(metadata_calls(ytdlp_calls())) == 2
    line.fail(second.id, "transcribe", "x")
    assert line.retry(second.id) is True
    monkeypatch.setenv("FAKE_ENGINE_MODE", "ok")
    process(line.next(), ctx)  # the third attempt works with the kept audio
    assert len(downloads(ytdlp_calls())) == 1 and repo_files(repo) == [NOTE]
    assert [Path(c["argv"][1]).name for c in engine_calls()] == ["engine-1", "engine-2", "engine-3"]


def test_partial_download_not_reused(ctx, line, home, ytdlp_calls):
    item = start(line)
    stray = home / "runs" / "left-behind"
    stray.mkdir(parents=True)
    (stray / "youtube-abc123.mp3").write_bytes(b"half a download")
    line.set_run_dir(item.id, str(stray))  # recorded, but the download never finished: no audio recorded
    process(current(line), ctx)
    saved = current(line)
    assert len(downloads(ytdlp_calls())) == 1
    assert saved.run_dir != str(stray) and Path(saved.audio).parent == Path(saved.run_dir)
    assert not stray.exists()  # the earlier folder without completed audio is deleted


def test_recorded_audio_that_is_gone_is_downloaded_again(ctx, line, ytdlp_calls):
    item = start(line)
    process(item, ctx)
    first = current(line)
    Path(first.audio).unlink()
    line.fail(first.id, "write", "x")
    assert line.retry(first.id) is True
    # the note was written by the first run; take it away so the second run files again
    for note in ctx.settings.transcripts.rglob("*.md"):
        note.unlink()
    process(line.next(), ctx)
    assert len(downloads(ytdlp_calls())) == 2 and Path(current(line).audio).is_file()


def test_an_old_folder_outside_the_runs_folder_is_never_deleted(ctx, line, tmp_path):
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "keep.txt").write_text("mine")
    item = start(line)
    line.set_run_dir(item.id, str(precious))
    process(current(line), ctx)
    assert (precious / "keep.txt").read_text() == "mine"


@pytest.mark.parametrize("probe_out, probe_exit, expected", [("64.9", "0", 64), ("oops", "0", 0), ("", "1", 0)])
def test_duration_from_ffprobe_when_missing(ctx, line, repo, monkeypatch, probe_out, probe_exit, expected):
    monkeypatch.setenv("FAKE_YTDLP_JSON", json.dumps({
        "id": "abc123", "extractor_key": "Youtube", "title": "A talk", "uploader": "A speaker",
        "webpage_url": "https://www.youtube.com/watch?v=abc123", "is_live": False}))
    monkeypatch.setenv("FAKE_FFPROBE_OUT", probe_out)
    monkeypatch.setenv("FAKE_FFPROBE_EXIT", probe_exit)
    process(start(line), ctx)
    assert front_matter(repo / NOTE)["duration_seconds"] == expected


# -- Task 6a: the downloaded sound must be about as long as the video ----------------------------------

WRONG_LENGTH = ("The sound the site sent (2:00) doesn't match the video's length (1:08), "
                "so it wasn't transcribed.")


def video_of(seconds, key="Youtube") -> str:
    """The fake yt-dlp's metadata line for a video of this length (``None``: the site does not say)."""
    data = {"id": "abc123", "extractor_key": key, "title": "A talk", "uploader": "A speaker",
            "webpage_url": "https://www.youtube.com/watch?v=abc123", "is_live": False}
    if seconds is not None:
        data["duration"] = seconds
    return json.dumps(data)


@pytest.fixture
def probes(monkeypatch):
    """Each file FFprobe was asked about, in order."""
    asked = []
    real = worker.probe_duration
    monkeypatch.setattr(worker, "probe_duration", lambda tools, audio: asked.append(audio) or real(tools, audio))
    return asked


def test_a_sound_of_the_wrong_length_fails_the_download_and_records_no_audio(
        ctx, line, repo, home, monkeypatch, engine_calls):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(68.4))
    monkeypatch.setenv("FAKE_FFPROBE_OUT", "120.2")
    step, message = failure(process, start(line), ctx)
    assert (step, message) == ("download", WRONG_LENGTH)
    saved = current(line)
    assert not saved.audio and saved.run_dir  # nothing recorded as finished, so a retry downloads again
    assert repo_files(repo) == [] and engine_calls() == []


def test_the_wrong_length_reaches_the_line_as_a_failed_download(ctx, line, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(68))
    monkeypatch.setenv("FAKE_FFPROBE_OUT", "120")
    line.add(LINK, "")
    assert work_one(ctx, lambda outcome: None) is True
    failed = line.snapshot().failed
    assert [(f.step, f.message) for f in failed] == [("download", WRONG_LENGTH)]


def test_a_retry_after_the_wrong_length_downloads_again(ctx, line, repo, monkeypatch, ytdlp_calls):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(68))
    monkeypatch.setenv("FAKE_FFPROBE_OUT", "120")
    first = start(line)
    failure(process, first, ctx)
    line.fail(first.id, "download", WRONG_LENGTH)
    assert line.retry(first.id) is True
    monkeypatch.setenv("FAKE_FFPROBE_OUT", "68.5")
    assert process(line.next(), ctx).kind == "filed"
    assert len(downloads(ytdlp_calls())) == 2 and Path(current(line).audio).is_file()


@pytest.mark.parametrize("sound", ["68", "72.9", "63.1", "78.0", "58.0"])  # the gap is at most 10.2 s
def test_a_sound_within_the_tolerance_is_filed(ctx, line, repo, monkeypatch, sound):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(68))
    monkeypatch.setenv("FAKE_FFPROBE_OUT", sound)
    assert process(start(line), ctx).kind == "filed"


@pytest.mark.parametrize("sound", ["79.0", "57.0", "0.4"])  # gaps of 11 s and more
def test_a_sound_just_outside_the_tolerance_is_refused(ctx, line, monkeypatch, sound):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(68))
    monkeypatch.setenv("FAKE_FFPROBE_OUT", sound)
    step, message = failure(process, start(line), ctx)
    assert step == "download" and message.startswith("The sound the site sent (")


# Parked (Task 6a review, 2026-11-19): both lengths are compared in whole seconds, so within a second of the limit
# the answer can be wrong either way. These record the gap and fail today; they pass once fractions are kept.
@pytest.mark.xfail(strict=True, reason="parked: the check compares whole seconds")
def test_a_sound_a_fraction_inside_the_tolerance_is_filed(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(68))
    monkeypatch.setenv("FAKE_FFPROBE_OUT", "57.9")  # a real gap of 10.1 s, inside 10.2 s
    assert process(start(line), ctx).kind == "filed"


@pytest.mark.xfail(strict=True, reason="parked: the check compares whole seconds")
def test_a_sound_a_fraction_outside_the_tolerance_is_refused(ctx, line, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(68))
    monkeypatch.setenv("FAKE_FFPROBE_OUT", "78.9")  # a real gap of 10.9 s, outside 10.2 s
    step, _ = failure(process, start(line), ctx)
    assert step == "download"


@pytest.mark.parametrize("video, probe_out, probe_exit", [
    (84, "", "1"),         # FFprobe cannot say: the check is skipped
    (84, "oops", "0"),
    (None, "", "1"),       # neither length known
])
def test_an_unknown_length_skips_the_check(ctx, line, repo, monkeypatch, video, probe_out, probe_exit):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(video))
    monkeypatch.setenv("FAKE_FFPROBE_OUT", probe_out)
    monkeypatch.setenv("FAKE_FFPROBE_EXIT", probe_exit)
    assert process(start(line), ctx).kind == "filed"


def test_a_video_of_unknown_length_is_filed_with_the_measured_length_after_one_probe(
        ctx, line, repo, monkeypatch, probes, steps):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(None))
    monkeypatch.setenv("FAKE_FFPROBE_OUT", "64.9")
    process(start(line), ctx)
    assert len(probes) == 1
    assert front_matter(repo / NOTE)["duration_seconds"] == 64 and dict(steps)["transcribe"] == 64


def test_a_probe_that_hangs_skips_the_check_and_the_line_moves_on(ctx, line, repo, monkeypatch):
    monkeypatch.setattr(download_module, "_PROBE_SECONDS", 1)
    monkeypatch.setenv("FAKE_FFPROBE_SLEEP", "30")
    monkeypatch.setenv("FAKE_YTDLP_ID_FROM_URL", "1")
    line.add("https://www.youtube.com/watch?v=aaa111", "")
    line.add("https://www.youtube.com/watch?v=bbb222", "")
    finished = []
    started = time.monotonic()
    assert work_one(ctx, finished.append) is True and work_one(ctx, finished.append) is True
    assert [o.kind for o in finished] == ["filed", "filed"]  # the length was unknown, so the check was skipped
    assert time.monotonic() - started < 50  # two stopped probes, never two 30 s sleeps run out
    assert line.snapshot().done == 2 and line.snapshot().failed == []


def test_a_download_of_known_length_is_probed_once(ctx, line, probes):
    process(start(line), ctx)
    assert len(probes) == 1


def test_a_download_is_probed_once_even_when_the_probe_cannot_say(ctx, line, repo, monkeypatch, probes):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(None))
    monkeypatch.setenv("FAKE_FFPROBE_EXIT", "1")
    process(start(line), ctx)
    assert len(probes) == 1 and front_matter(repo / NOTE)["duration_seconds"] == 0


def test_reused_audio_is_not_checked_again(ctx, line, repo, monkeypatch, probes, ytdlp_calls):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit7")
    first = start(line)
    failure(process, first, ctx)  # downloaded and recorded (it passed the check), then the engine failed
    assert len(probes) == 1 and current(line).audio
    line.fail(first.id, "transcribe", "x")
    assert line.retry(first.id) is True
    monkeypatch.setenv("FAKE_ENGINE_MODE", "ok")
    monkeypatch.setenv("FAKE_FFPROBE_OUT", "300")  # would be refused, were the kept audio measured again
    assert process(line.next(), ctx).kind == "filed"
    assert len(probes) == 1 and len(downloads(ytdlp_calls())) == 1


def test_reused_audio_of_a_video_of_unknown_length_is_measured_once_for_its_length(
        ctx, line, repo, monkeypatch, probes):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(None))
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit7")
    first = start(line)
    failure(process, first, ctx)
    line.fail(first.id, "transcribe", "x")
    assert line.retry(first.id) is True
    monkeypatch.setenv("FAKE_ENGINE_MODE", "ok")
    process(line.next(), ctx)
    assert len(probes) == 2 and front_matter(repo / NOTE)["duration_seconds"] == 84  # one per attempt, not two


def test_a_tiktok_is_downloaded_as_its_video_stream(ctx, line, monkeypatch, ytdlp_calls):
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_of(84, key="TikTok"))
    process(start(line), ctx)
    (command,) = downloads(ytdlp_calls())
    assert command[command.index("-f") + 1] == "b/ba"


def test_a_youtube_video_is_downloaded_as_sound_only(ctx, line, ytdlp_calls):
    process(start(line), ctx)
    (command,) = downloads(ytdlp_calls())
    assert command[command.index("-f") + 1] == "ba/b"


@pytest.mark.parametrize("mode", ["nocaptions", "silence", "badbytes", "text"])
def test_caption_failures_keep_audio_through_the_pipeline(ctx, line, repo, monkeypatch, mode):
    monkeypatch.setenv("FAKE_ENGINE_MODE", mode)
    monkeypatch.setenv("FAKE_ENGINE_SRT", "this is not a caption file")
    step, message = failure(process, start(line), ctx)
    saved = current(line)
    assert step == "transcribe" and Path(saved.audio).is_file()
    assert repo_files(repo) == []


def test_retry_uses_a_fresh_engine_folder(ctx, line, repo, monkeypatch, engine_calls):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "nocaptions")
    failure(process, start(line), ctx)
    saved = current(line)
    stale = Path(saved.run_dir) / "engine-1"
    stale.mkdir(exist_ok=True)
    (stale / "captions.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nSTALE WORDS\n", encoding="utf-8")
    line.fail(saved.id, "transcribe", "x")
    assert line.retry(saved.id) is True
    monkeypatch.setenv("FAKE_ENGINE_MODE", "ok")
    process(line.next(), ctx)
    text = (repo / NOTE).read_text(encoding="utf-8")
    assert "STALE WORDS" not in text and "Hello and welcome." in text
    assert Path(engine_calls()[-1]["argv"][1]).name == "engine-2"


def test_a_bug_in_a_step_fails_that_link_with_its_step(ctx, line, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("surprise")

    monkeypatch.setattr(worker, "transcribe", boom)
    step, message = failure(process, start(line), ctx)
    assert step == "transcribe" and "RuntimeError" in message


# -- the worker over the line --------------------------------------------------------------------


def test_work_one_on_an_empty_line_does_nothing(ctx):
    called = []
    assert work_one(ctx, called.append) is False and called == []


def test_work_one_files_the_link_and_marks_it_done(ctx, line, repo):
    line.add(LINK, "")
    finished = []
    assert work_one(ctx, finished.append) is True
    snap = line.snapshot()
    assert snap.done == 1 and snap.current is None and snap.failed == []
    assert finished == [Outcome("filed", repo / NOTE, f"Filed {NOTE}", "A talk", "youtube", (), filing_id=1,
                                captions="kept")]


def test_the_outcome_fields_the_window_needs_have_defaults():
    outcome = Outcome("filed", None, "m")
    assert (outcome.title, outcome.platform, outcome.tags) == ("", "", ())


def test_on_info_hears_the_title_and_platform_before_the_duplicate_check(ctx, line, repo):
    heard = []
    process(start(line), ctx)  # the first filing makes the second a duplicate
    line.done(current(line).id)
    process(start(line, "https://youtu.be/abc123?si=x"), replace(ctx, on_info=lambda t, p: heard.append((t, p))))
    assert heard == [("A talk", "youtube")]  # heard although the link turned out to be a duplicate


def test_on_info_is_heard_once_per_link_and_after_the_download_step_starts(ctx, line):
    order = []
    ctx = replace(ctx, on_info=lambda t, p: order.append("info"),
                  on_step=lambda step, seconds: order.append(step))
    process(start(line), ctx)
    assert order == ["download", "info", "transcribe", "check", "write"]


def test_on_failed_hears_the_url_step_and_message_right_after_line_fail(ctx, line, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    line.add(LINK, "")
    seen = []

    def on_failed(url, step, message):
        (failed,) = line.snapshot().failed  # the line already says it failed
        seen.append((url, step, message, failed.step, failed.message))

    finished = []
    assert work_one(replace(ctx, on_failed=on_failed), finished.append) is True
    ((url, step, message, line_step, line_message),) = seen
    assert url == LINK and step == "download" and "Could not download" in message
    assert (line_step, line_message) == (step, message) and finished == [None]


def test_on_failed_is_not_heard_for_a_filed_link(ctx, line):
    seen = []
    line.add(LINK, "")
    work_one(replace(ctx, on_failed=lambda *args: seen.append(args)), lambda outcome: None)
    assert seen == []


def test_work_one_turns_a_failure_into_a_failed_item(ctx, line, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    line.add(LINK, "")
    finished = []
    assert work_one(ctx, finished.append) is True
    (failed,) = line.snapshot().failed
    assert (failed.state, failed.step) == (FAILED, "download") and "Could not download" in failed.message
    assert finished == [None]  # told it ended, so the window clears the step


def run_worker(ctx, finished=lambda outcome: None):
    """The real worker loop in a thread; returns the thread and a function that stops it."""
    stop = threading.Event()
    thread = threading.Thread(target=worker_loop, args=(ctx, finished), kwargs={"stop": stop}, daemon=True)
    thread.start()

    def finish():
        stop.set()
        thread.join(15)
        assert not thread.is_alive()

    return finish


def wait_for(condition, seconds=30):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def quiet_count(calls: list, quiet: float, seconds: float = 30) -> int:
    """How many calls there are once none has been added for ``quiet`` seconds; fails if they never stop."""
    deadline = time.monotonic() + seconds
    count, since = len(calls), time.monotonic()
    while True:
        time.sleep(0.05)
        now = time.monotonic()
        if len(calls) != count:
            count, since = len(calls), now
        elif now - since >= quiet:
            return count
        assert now < deadline, "git calls never stopped"


def test_worker_updates_ytdlp_once_before_the_first_link(ctx, line, ytdlp_calls, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_ID_FROM_URL", "1")
    line.add("https://example.com/v/one", "")
    line.add("https://example.com/v/two", "")
    finish = run_worker(ctx)
    wait_for(lambda: line.snapshot().done == 2)
    finish()
    calls = ytdlp_calls()
    assert "-U" in calls[0] and sum("-U" in c for c in calls) == 1


@pytest.mark.parametrize("env", [{"FAKE_YTDLP_FAIL_FOR": "bad"}, {"FAKE_YTDLP_LIVE_FOR": "bad"}],
                         ids=["download failure", "live stream filtered to no output"])
def test_failed_link_then_next_is_filed(ctx, line, repo, monkeypatch, env):
    for name, value in {**env, "FAKE_YTDLP_ID_FROM_URL": "1"}.items():
        monkeypatch.setenv(name, value)
    line.add("https://example.com/v/bad", "")
    line.add("https://example.com/v/good", "")
    finish = run_worker(ctx)
    wait_for(lambda: line.snapshot().done == 1)
    finish()
    snap = line.snapshot()
    (failed,) = snap.failed
    assert failed.url.endswith("/bad") and failed.step == "download"
    assert (LIVE if "FAKE_YTDLP_LIVE_FOR" in env else "Could not download") in failed.message
    assert repo_files(repo) == ["youtube/2026-11-02-a-talk-good.md"]
    assert front_matter(repo / "youtube/2026-11-02-a-talk-good.md")["video_id"] == "good"


def test_link_added_while_the_engine_runs_goes_next(ctx, line, repo, tmp_path, monkeypatch, engine_calls):
    started, release = tmp_path / "engine-started", tmp_path / "engine-release"
    monkeypatch.setenv("FAKE_YTDLP_ID_FROM_URL", "1")
    monkeypatch.setenv("FAKE_ENGINE_STARTED", str(started))
    monkeypatch.setenv("FAKE_ENGINE_WAIT_FOR", str(release))
    line.add("https://example.com/v/first", "")
    finish = run_worker(ctx)
    wait_for(started.exists)  # the engine is working on the first link
    assert line.add("https://example.com/v/second", "") == "added"  # the line takes links while the engine runs
    assert line.add("https://example.com/v/third", "") == "added"
    snap = line.snapshot()
    assert snap.current.url.endswith("/first") and [i.url.rsplit("/", 1)[1] for i in snap.waiting] == ["second", "third"]
    release.write_text("go")
    wait_for(lambda: line.snapshot().done == 3)
    finish()
    stems = [Path(c["argv"][0]).stem for c in engine_calls()]
    assert [s.split("-", 1)[1] for s in stems] == ["first", "second", "third"]  # in the order they were added


# -- the outbox and the batched commits ----------------------------------------------------------


def note_for(name: str) -> str:
    return f"youtube/2026-11-02-a-talk-{name}.md"


def link_for(name: str) -> str:
    return f"https://example.com/v/{name}"


def sha_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def subjects(repo) -> list[str]:
    return git(repo, "log", "--format=%s").stdout.splitlines()


def committed_in_head(repo) -> list[str]:
    return git(repo, "show", "--name-only", "--format=", "HEAD").stdout.split()


class CountingGit:
    """The real git, with every call recorded and a way to make chosen calls answer differently."""

    def __init__(self, handler=None):
        self.calls: list[list[str]] = []
        self.handler = handler

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if self.handler is not None:
            answer = self.handler(list(cmd), kwargs)
            if answer is not None:
                return answer
        return run(cmd, **kwargs)

    def pushes(self) -> int:
        return sum("push" in c for c in self.calls)


@pytest.fixture
def ids_from_urls(monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_ID_FROM_URL", "1")


@pytest.fixture
def bare(tmp_path, repo):
    path = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path)], check=True, capture_output=True)
    git(repo, "remote", "add", "origin", str(path))
    return path


@pytest.fixture
def pushing(ctx, settings, bare):
    return replace(ctx, settings=replace(settings, transcripts_remote=str(bare)))


def test_worker_adds_written_note_to_outbox_in_same_step(ctx, line, repo):
    outcome = process(start(line), ctx)
    assert outcome.kind == "filed"
    assert line.outbox_pending() == [(NOTE, sha_of(repo / NOTE))]  # the row holds the hash of the bytes on disk


def test_a_failed_or_duplicate_link_adds_nothing_to_the_outbox(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    failure(process, start(line), ctx)
    assert line.outbox_pending() == []
    monkeypatch.setenv("FAKE_YTDLP_MODE", "ok")
    process(start(line, "https://youtu.be/abc123"), ctx)
    line.outbox_remove(NOTE)
    process(start(line, "https://youtu.be/abc123?si=x"), ctx)  # a duplicate: nothing written, nothing queued
    assert line.outbox_pending() == []


def test_one_commit_per_empty_line(ctx, line, repo, ids_from_urls):
    before = len(subjects(repo))
    for name in ("one", "two", "three"):
        line.add(link_for(name), "")
    finish = run_worker(ctx)
    wait_for(lambda: line.snapshot().done == 3 and line.outbox_pending() == [])
    finish()
    assert len(subjects(repo)) == before + 1
    assert subjects(repo)[0] == "transcripts: file 3 notes"
    assert sorted(committed_in_head(repo)) == sorted(note_for(n) for n in ("one", "two", "three"))
    assert git(repo, "status", "--porcelain").stdout == ""


def test_retried_when_line_empties_after_only_failures(ctx, line, repo, ids_from_urls, backup_counts, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_FAIL_FOR", "bad")
    git(repo, "checkout", "-q", "-b", "scratch")
    line.add(link_for("one"), "")
    finish = run_worker(ctx)
    wait_for(lambda: paused(backup_counts))  # the line emptied and the commit waited
    assert [row[0] for row in line.outbox_pending()] == [note_for("one")]
    git(repo, "checkout", "-q", "main")
    line.add(link_for("bad"), "")  # the next batch is only a failure
    wait_for(lambda: line.outbox_pending() == [])
    finish()
    assert committed_in_head(repo) == [note_for("one")] and subjects(repo)[0] == "transcripts: file 1 note"
    assert line.snapshot().failed[0].url.endswith("/bad")


def paused(states) -> bool:
    return bool(states) and states[-1].state == "paused"


def test_a_pause_keeps_the_outbox_and_is_a_state_not_a_message(ctx, line, repo, ids_from_urls, said,
                                                               backup_counts, monkeypatch):
    """Another branch (or a merge) holds the commit back: the window is told it as the backup's state, which it shows
    as a notice, so the reply line is not used for it."""
    flushes = []
    real = worker.flush_outbox

    def counted(*args, **kwargs):
        result = real(*args, **kwargs)
        flushes.append(result)
        return result

    monkeypatch.setattr(worker, "flush_outbox", counted)
    git(repo, "checkout", "-q", "-b", "scratch")
    line.add(link_for("one"), "")
    finish = run_worker(ctx)
    wait_for(lambda: len(flushes) == 1 and paused(backup_counts))
    assert backup_counts[-1] == commit.BackupState("paused", reason="branch", detail="scratch")
    assert len(line.outbox_pending()) == 1 and said == []
    git(repo, "checkout", "-q", "main")
    line.add(link_for("two"), "")
    wait_for(lambda: line.outbox_pending() == [] and not paused(backup_counts))
    finish()
    assert backup_counts[-1].state == "off"  # no backup address in this test: nothing is ever pushed


def test_refusal_keeps_outbox_and_message_once(ctx, line, repo, ids_from_urls, said, monkeypatch):
    commit_refused = ("commit: git did not accept the commit, so the notes are kept and tried again after the next "
                      "batch.")
    flushes = []
    real = worker.flush_outbox
    hook = {"says": "no"}

    def counted(*args, **kwargs):
        result = real(*args, **kwargs)
        flushes.append(result)
        return result

    def hooked(cmd, **kwargs):  # the repo's commit hook refuses while ``hook["says"]`` is set
        if "commit" in cmd and hook["says"]:
            return Result(1, "", f"error: pre-commit hook said {hook['says']}")
        return run(cmd, **kwargs)

    monkeypatch.setattr(worker, "flush_outbox", counted)
    line.add(link_for("one"), "")
    finish = run_worker(replace(ctx, git=hooked))
    wait_for(lambda: len(flushes) == 1 and line.snapshot().done == 1)  # none at start: the outbox was empty
    line.add(link_for("two"), "")
    wait_for(lambda: len(flushes) == 2 and line.snapshot().done == 2)
    time.sleep(0.3)  # the worker tells the window right after the flush returns
    assert len(line.outbox_pending()) == 2
    assert len(said) == 1 and said[0] == commit_refused  # told once, not per flush, and in fixed words only
    hook["says"] = ""
    line.add(link_for("three"), "")
    wait_for(lambda: line.outbox_pending() == [])
    hook["says"] = "not now"
    line.add(link_for("four"), "")
    wait_for(lambda: len(said) == 2)  # a flush that succeeded, then a refusal again: told again
    finish()
    assert said[1] == commit_refused and "not now" not in said[1] and len(line.outbox_pending()) == 1


def test_retried_at_start(ctx, line, repo):
    path = repo / NOTE
    path.parent.mkdir()
    path.write_bytes(b"left over from the last session\n")
    line.outbox_add(NOTE, sha_of(path))
    finish = run_worker(ctx)
    wait_for(lambda: line.outbox_pending() == [])
    finish()
    assert committed_in_head(repo) == [NOTE] and subjects(repo)[0] == "transcripts: file 1 note"


def test_edited_note_not_sent_and_the_session_is_told(ctx, line, repo, said):
    path = repo / NOTE
    path.parent.mkdir()
    path.write_bytes(b"as filed\n")
    line.outbox_add(NOTE, sha_of(path))
    from transcript_shelf.line import FiledNote, folder_key

    line.add(link_for("filed"), "")  # the filing that wrote it left its row for the board
    line.done(line.next().id, FiledNote(NOTE, "As filed", "youtube", (), time.time(), folder_key(repo)))
    path.write_bytes(b"as a session edited it\n")
    seen = []
    finish = run_worker(replace(ctx, on_hand_changes=seen.append))
    wait_for(lambda: line.outbox_pending() == [] and bool(seen))
    finish()
    # the "Changed in your folder" notice carries it, so there is no second message on the reply line
    assert subjects(repo) == ["first"] and said == []
    assert seen[-1].edited == ((NOTE, NOTE.split("/")[1]),) and seen[-1].added == ()  # the app filed it: not "added by hand"


def in_sync(repo, bare) -> bool:
    """GitHub's copy (the bare repo) has the same main as the repo."""
    there = git(bare, "rev-parse", "--verify", "--quiet", "main", check=False).stdout.strip()
    return there != "" and there == git(repo, "rev-parse", "main").stdout.strip()


def test_push_after_flush(pushing, line, repo, bare, ids_from_urls, backup_counts):
    line.add(link_for("one"), "")
    finish = run_worker(pushing)
    wait_for(lambda: line.snapshot().done == 1 and line.outbox_pending() == [] and in_sync(repo, bare))
    finish()
    assert git(bare, "log", "-1", "--format=%s", "main").stdout.strip() == "transcripts: file 1 note"
    assert backup_counts[-1] == commit.BackupState("up_to_date")


def states(reported) -> list[str]:
    """The backup states in the order reported, with repeats run together."""
    names: list[str] = []
    for each in reported:
        if not names or names[-1] != each.state:
            names.append(each.state)
    return names


def test_the_backup_states_follow_the_batches(pushing, line, repo, bare, ids_from_urls, backup_counts):
    """At start the earlier commits go out; a filed note then waits for the line to empty, goes out with its count,
    and the backup is up to date again."""
    finish = run_worker(pushing)
    wait_for(lambda: in_sync(repo, bare) and backup_counts and backup_counts[-1].state == "up_to_date")
    line.add(link_for("one"), "")
    wait_for(lambda: line.snapshot().done == 1 and line.outbox_pending() == [] and in_sync(repo, bare)
             and backup_counts[-1].state == "up_to_date")
    finish()
    # "pending" is a push held for the privacy check, which the worker does not wait for: the start's, and now the batch's
    # too, because a "private" answer allows one push (it used to stand for the whole session, so only the start waited)
    assert states(backup_counts) == ["pending", "pushing", "up_to_date", "after_line", "pending", "pushing", "up_to_date"]
    sent = [each for each in backup_counts if each.state == "pushing"]
    assert sent[-1].notes == 1


def test_push_at_start_when_ahead_with_empty_outbox(pushing, line, repo, bare, backup_counts):
    (repo / "session.md").write_text("a session committed this\n", encoding="utf-8")
    git(repo, "add", "--", "session.md")
    git(repo, "commit", "-q", "-m", "session work")
    assert line.outbox_pending() == []
    finish = run_worker(pushing)
    wait_for(lambda: in_sync(repo, bare))
    finish()
    assert git(bare, "log", "-1", "--format=%s", "main").stdout.strip() == "session work"
    assert backup_counts[-1] == commit.BackupState("up_to_date")


def test_no_remote_setting_never_pushes_from_the_worker(ctx, line, repo, bare, ids_from_urls):
    spy = CountingGit()
    line.add(link_for("one"), "")
    finish = run_worker(replace(ctx, git=spy))
    wait_for(lambda: line.outbox_pending() == [])
    finish()
    assert spy.pushes() == 0 and git(bare, "rev-parse", "--verify", "--quiet", "main", check=False).returncode != 0


def test_a_failing_push_never_stops_the_worker_or_loses_a_commit(pushing, line, repo, ids_from_urls, said,
                                                                 backup_counts):
    offline = CountingGit(lambda cmd, kw: Result(128, "", "fatal: unable to access 'https://x/': Could not resolve "
                                                 "host: github.com") if "push" in cmd else None)
    line.add(link_for("one"), "")
    finish = run_worker(replace(pushing, git=offline))
    # The first push waits for the privacy check (which the worker does not wait for): it goes at the first settle after
    # the answer is in, then one after each batch.
    wait_for(lambda: line.outbox_pending() == [] and offline.pushes() >= 1)
    line.add(link_for("two"), "")
    wait_for(lambda: line.outbox_pending() == [] and offline.pushes() >= 2 and line.snapshot().done == 2)
    finish()
    assert subjects(repo)[:2] == ["transcripts: file 1 note"] * 2
    assert backup_counts[-1] == commit.BackupState("pending", notes=2)  # both batches' notes are not on GitHub yet
    assert said == []  # the window shows it as a notice, not on the reply line


def test_try_now_pushes_once_the_line_is_idle_and_says_how_it_went(pushing, line, repo, bare, ids_from_urls, said,
                                                                    backup_counts):
    network = {"up": False}
    offline = CountingGit(lambda cmd, kw: None if network["up"] or "push" not in cmd else Result(
        128, "", "fatal: unable to access 'https://x/': Could not resolve host: github.com"))
    asked = threading.Event()

    def wants() -> bool:  # the box's request: taken once
        if asked.is_set():
            asked.clear()
            return True
        return False

    line.add(link_for("one"), "")
    finish = run_worker(replace(pushing, git=offline, wants_backup=wants))
    wait_for(lambda: line.outbox_pending() == [] and backup_counts and backup_counts[-1].state == "pending")
    asked.set()  # Try now, still offline
    wait_for(lambda: not asked.is_set() and len(said) == 1)
    assert said[0] == "The backup still waits; see the notice." and backup_counts[-1].state == "pending"
    network["up"] = True
    asked.set()
    wait_for(lambda: len(said) == 2)
    finish()
    assert said[1] == "Backup: 1 note pushed" and in_sync(repo, bare) and backup_counts[-1].state == "up_to_date"


def test_a_push_asked_for_after_a_delete_goes_out_and_posts_no_reply(pushing, line, repo, bare, said, backup_counts):
    """Design D4: the push a delete asks for is silent (no "Backup: n pushed", no "still waits"), unlike Try now."""
    asked = threading.Event()

    def wants_push() -> bool:  # the box's request: taken once
        if asked.is_set():
            asked.clear()
            return True
        return False

    finish = run_worker(replace(pushing, wants_push=wants_push))
    wait_for(lambda: in_sync(repo, bare))  # the push at start (it waits for the privacy check)
    git(repo, "commit", "-q", "--allow-empty", "-m", "transcripts: delete")  # what a delete leaves
    assert not in_sync(repo, bare)
    asked.set()
    wait_for(lambda: in_sync(repo, bare) and not asked.is_set())
    finish()
    assert said == [] and backup_counts[-1].state == "up_to_date"


def test_a_push_asked_for_after_a_delete_looks_at_the_hand_changes_again(pushing, line, repo, bare, said):
    """After a delete from the app the worker asks for a push; the notices that name hand changes must not go on naming the
    note just deleted, so the same pass looks at the folder again (it shows only what the folder holds now)."""
    asked = threading.Event()
    seen: list = []

    def wants_push() -> bool:  # the box's request: taken once
        if asked.is_set():
            asked.clear()
            return True
        return False

    finish = run_worker(replace(pushing, wants_push=wants_push, on_hand_changes=seen.append))
    wait_for(lambda: in_sync(repo, bare) and bool(seen))  # the first look, at start
    looks = len(seen)
    (repo / "youtube").mkdir(exist_ok=True)
    (repo / "youtube" / "my-own-notes.md").write_text("---\ntitle: \"Mine\"\n---\nx\n", encoding="utf-8")  # a hand change
    asked.set()
    wait_for(lambda: not asked.is_set() and len(seen) > looks)
    finish()
    assert seen[-1].added == (("youtube/my-own-notes.md", "my-own-notes.md"),)  # the look after the push saw the folder now
    assert said == []


def test_a_push_that_blows_up_after_it_started_is_not_left_saying_backing_up(pushing, backup_counts, monkeypatch):
    def broken(settings, git, on_sending=None, privacy=None, still_wanted=None):
        on_sending(2)
        raise RuntimeError("git exploded")

    monkeypatch.setattr(worker, "push_backup", broken)
    backup = worker._Backup(pushing)
    backup.settle(at_start=True)
    assert [each.state for each in backup_counts] == ["pushing", "unknown"]  # back to what it was before


def test_a_push_that_needs_you_says_why_in_its_state(pushing, line, repo, ids_from_urls, backup_counts):
    refused = CountingGit(lambda cmd, kw: Result(1, "", "remote: Invalid username or password.")
                          if "push" in cmd else None)
    line.add(link_for("one"), "")
    finish = run_worker(replace(pushing, git=refused))
    wait_for(lambda: line.outbox_pending() == [] and refused.pushes() >= 1)
    finish()
    assert backup_counts[-1] == commit.BackupState("needs_you", notes=1, reason="refused")


def test_hanging_git_stopped_at_limit_and_the_worker_carries_on(pushing, line, repo, ids_from_urls, said,
                                                                monkeypatch, tmp_path):
    monkeypatch.setattr(commit, "PUSH_SECONDS", 1)
    monkeypatch.setenv("FAKE_GIT_PIDS", str(tmp_path / "pids"))
    hang = CountingGit(lambda cmd, kw: run([sys.executable, str(FAKES / "fake_git_hang.py")], **kw)
                       if "push" in cmd else None)
    line.add(link_for("one"), "")
    finish = run_worker(replace(pushing, git=hang))
    wait_for(lambda: line.outbox_pending() == [] and hang.pushes() >= 1)
    line.add(link_for("two"), "")  # the worker is past a hung push and takes the next link
    wait_for(lambda: line.snapshot().done == 2 and line.outbox_pending() == [] and hang.pushes() >= 2, seconds=60)
    finish()
    assert (repo / note_for("two")).is_file() and committed_in_head(repo) == [note_for("two")]


def test_a_slow_privacy_check_does_not_stall_the_queue_and_the_backup_goes_out_once_it_is_in(
        pushing, line, repo, bare, ids_from_urls, monkeypatch, backup_counts):
    """The check is out on the background thread and blocked. Links keep being filed (and committed in their batches);
    nothing is sent; when the check comes back the worker, idle, sends everything that waited."""
    from transcript_shelf.background import Background

    release = threading.Event()
    asked = []
    monkeypatch.setattr(commit, "backup_privacy", lambda remote, github=None, git=None, cwd=None:
                        (asked.append(remote), release.wait(30), "private")[2])
    bg = Background()
    for name in ("one", "two"):
        line.add(link_for(name), "")
    finish = run_worker(replace(pushing, submit=bg.submit))
    try:
        wait_for(lambda: line.snapshot().done == 2 and line.outbox_pending() == [])  # filed and committed, check blocked
        assert asked and not in_sync(repo, bare)
        line.add(link_for("three"), "")
        wait_for(lambda: line.snapshot().done == 3 and line.outbox_pending() == [])  # still taking links meanwhile
        assert not in_sync(repo, bare) and len(asked) == 1  # nothing sent, and one check, not one per batch
        assert backup_counts and backup_counts[-1].state == "pending" and backup_counts[-1].reason == "checking"
        release.set()
        wait_for(lambda: in_sync(repo, bare))  # the first settle after the answer sends all three notes
        wait_for(lambda: backup_counts[-1].state == "up_to_date")
    finally:
        release.set()
        finish()
        bg.stop()
    assert sorted(committed_in_head(repo)) == [note_for("three")] and len(asked) == 1


def test_words_saved_in_settings_are_used_by_the_next_link_the_worker_starts(ctx, line, repo, ids_from_urls, engine_calls):
    from transcript_shelf.settings import LiveSettings

    live = LiveSettings("Claude Code.", "")
    finish = run_worker(replace(ctx, live=live))
    try:
        line.add(link_for("one"), "")
        wait_for(lambda: line.snapshot().done == 1)
        live.set(word_list="Obsidian, Make.")  # what Settings does at Save
        line.add(link_for("two"), "")
        wait_for(lambda: line.snapshot().done == 2)
    finally:
        finish()
    assert [call["argv"][2] for call in engine_calls()] == ["Claude Code.", "Obsidian, Make."]


def test_a_cleared_backup_address_stops_the_backup_at_once(pushing, line, repo, bare, ids_from_urls, backup_counts):
    from transcript_shelf.settings import LiveSettings

    live = LiveSettings(pushing.settings.word_list, pushing.settings.transcripts_remote)
    asked = threading.Event()
    wants = lambda: asked.is_set() and not asked.clear()  # noqa: E731  (Try now: once per press)
    finish = run_worker(replace(pushing, live=live, wants_backup=wants))
    try:
        line.add(link_for("one"), "")
        wait_for(lambda: in_sync(repo, bare))
        live.set(transcripts_remote="")  # Settings: the backup address was cleared
        line.add(link_for("two"), "")
        wait_for(lambda: line.snapshot().done == 2 and line.outbox_pending() == [])
        assert not in_sync(repo, bare)  # the new note was committed here and sent nowhere
        asked.set()
        wait_for(lambda: backup_counts[-1].state == "off")
    finally:
        finish()
    assert not in_sync(repo, bare)


def test_a_changed_backup_address_is_checked_before_anything_goes_to_it(pushing, line, repo, bare, ids_from_urls,
                                                                         monkeypatch, tmp_path):
    from transcript_shelf.settings import LiveSettings

    other = tmp_path / "other.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(other)], check=True, capture_output=True)
    asked = []
    monkeypatch.setattr(commit, "backup_privacy", lambda remote, github=None, git=None, cwd=None:
                        asked.append(remote) or ("private" if remote == str(other) else "public"))
    live = LiveSettings(pushing.settings.word_list, str(bare))  # the address the worker started with: public
    finish = run_worker(replace(pushing, settings=replace(pushing.settings, transcripts_remote=str(bare)), live=live))
    try:
        line.add(link_for("one"), "")
        wait_for(lambda: line.snapshot().done == 1 and line.outbox_pending() == [] and asked == [str(bare)])
        assert not in_sync(repo, other)  # the old address is public: nothing was sent anywhere
        git(repo, "remote", "set-url", "origin", str(other))  # the person points origin at the replacement...
        live.set(transcripts_remote=str(other))  # ...and Settings saved it
        line.add(link_for("two"), "")
        wait_for(lambda: in_sync(repo, other))
    finally:
        finish()
    assert asked[:1] == [str(bare)] and str(other) in asked  # the new address was checked, and only then sent to


def test_a_note_that_cannot_be_read_is_kept_and_told_once_in_plain_words(ctx, line, repo, said, monkeypatch):
    for name in ("one", "two"):
        path = repo / note_for(name)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(f"note {name}\n".encode())
        line.outbox_add(note_for(name), sha_of(path))
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes",
                        lambda self: (_ for _ in ()).throw(PermissionError(13, "in use")) if "one" in self.name
                        else real(self))
    backup = worker._Backup(ctx)
    backup.settle()
    assert committed_in_head(repo) == [note_for("two")] and [r[0] for r in line.outbox_pending()] == [note_for("one")]
    assert len(said) == 1 and note_for("one") in said[0] and "could not be read" in said[0]
    assert "git could not be run" not in said[0]
    backup.settle()
    assert len(said) == 1  # still unreadable, still the same words: not said again
    monkeypatch.setattr(Path, "read_bytes", real)
    backup.settle()
    assert committed_in_head(repo) == [note_for("one")] and line.outbox_pending() == [] and len(said) == 1


def test_a_git_that_blows_up_never_stops_the_worker(ctx, line, repo, ids_from_urls, said):
    def boom(cmd, **kwargs):
        raise RuntimeError("git exploded")

    line.add(link_for("one"), "")
    finish = run_worker(replace(ctx, git=boom))
    wait_for(lambda: line.snapshot().done == 1 and bool(said))
    line.add(link_for("two"), "")
    wait_for(lambda: line.snapshot().done == 2)
    finish()
    assert (repo / note_for("two")).is_file() and len(line.outbox_pending()) == 2


# -- Task 7: what the worker tells the line (title and site, the filed note) -------------------------------


def spy_on(line, monkeypatch, name):
    """Record each call to the line's ``name`` and still run the real one."""
    calls = []
    real = getattr(line, name)

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(line, name, spy)
    return calls


def test_the_worker_saves_the_title_and_site_on_the_row_once_the_details_are_known(ctx, line, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit7")  # it fails later, so the row stays to be looked at
    calls = spy_on(line, monkeypatch, "set_info")
    item = start(line)
    failure(process, item, ctx)
    assert calls == [((item.id, "A talk", "youtube"), {})]
    line.fail(item.id, "transcribe", "x")
    [failed] = line.snapshot().failed
    assert (failed.title, failed.platform) == ("A talk", "youtube")


def test_the_details_are_saved_before_the_duplicate_check_ends_the_link(ctx, line, repo, monkeypatch):
    process(start(line), ctx)
    line.done(current(line).id)
    calls = spy_on(line, monkeypatch, "set_info")
    item = start(line, "https://youtu.be/abc123?si=x")
    assert process(item, ctx).kind == "duplicate"
    assert calls == [((item.id, "A talk", "youtube"), {})]


def test_a_filed_link_is_done_with_its_note_in_one_call(ctx, line, repo, monkeypatch):
    calls = spy_on(line, monkeypatch, "done")
    line.add(LINK, "Python, n8n")
    before = time.time()
    assert work_one(ctx, lambda outcome: None) is True
    after = time.time()
    [((id, filed), kwargs)] = calls
    assert kwargs == {} and id == 1
    assert isinstance(filed, FiledNote)
    assert (filed.rel, filed.title, filed.platform, filed.tags) == (NOTE, "A talk", "youtube", ("python", "n8n"))
    assert before <= filed.filed_at <= after
    assert "\\" not in filed.rel and not Path(filed.rel).is_absolute()  # inside the repo, with / between parts
    assert line.filed_today() == [filed] and line.snapshot().done == 1 and line.snapshot().current is None


def test_a_duplicate_is_done_without_a_note(ctx, line, repo, monkeypatch):
    line.add(LINK, "")
    work_one(ctx, lambda outcome: None)
    calls = spy_on(line, monkeypatch, "done")
    line.add("https://youtu.be/abc123?si=x", "")
    finished = []
    assert work_one(ctx, finished.append) is True
    assert finished[0].kind == "duplicate"
    [((id, *rest), kwargs)] = calls
    assert id == 2 and rest == [] and kwargs == {}  # done(id): no note
    assert len(line.filed_today()) == 1 and line.snapshot().done == 2  # still the one filed note


def test_a_failed_link_adds_nothing_to_the_filed_list(ctx, line, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    calls = spy_on(line, monkeypatch, "done")
    line.add(LINK, "")
    work_one(ctx, lambda outcome: None)
    assert calls == [] and line.filed_today() == [] and len(line.snapshot().failed) == 1


def test_a_note_through_a_linked_platform_folder_is_never_shown_as_filed(ctx, line, repo):
    real = repo / "kept"
    real.mkdir()
    make_junction(repo / "youtube", real)
    line.add(LINK, "")
    work_one(ctx, lambda outcome: None)
    assert line.filed_today() == [] and len(line.snapshot().failed) == 1  # a failure to look at, never a "Filed" it cannot back up
    assert line.outbox_pending() == [] and list(real.iterdir()) == []

# -- written X posts -------------------------------------------------------------------------------------------

SID = "1234567890123"
X_LINK = f"https://x.com/pennyfield/status/{SID}"
X_NOTE = f"x/2026-11-02-testing-my-little-notebook-{SID}.md"
X_VIDEO_NOTE = f"x/2026-11-02-pennyfield-testing-my-little-notebook-{SID}.md"
X_WORDS = "testing my little notebook"
TWEET_NO_VIDEO = f"ERROR: [twitter] {SID}: No video could be found in this tweet"
EMBED = {"url": X_LINK, "author_name": "pennyfield", "author_url": "https://x.com/pennyfield",
         "html": '<blockquote class="twitter-tweet" data-dnt="true"><p lang="en" dir="ltr">' + X_WORDS
                 + "</p>&mdash; pennyfield (@pennyfield) "
                 f'<a href="https://x.com/pennyfield/status/{SID}?ref_src=twsrc%5Etfw">June 9, 2031</a></blockquote>\n\n'}
X_VIDEO_JSON = json.dumps({"id": SID, "extractor_key": "Twitter", "title": "pennyfield - " + X_WORDS,
                           "uploader": "pennyfield", "duration": 84.4, "webpage_url": X_LINK, "is_live": False})


class Embed:
    """A recorded oEmbed answer handed to the worker through ``Context.get_json``; keeps the addresses asked for."""

    def __init__(self, answer=EMBED, error: BaseException | None = None) -> None:
        self.answer, self.error, self.asked = answer, error, []

    def __call__(self, url):
        self.asked.append(url)
        if self.error is not None:
            raise self.error
        return self.answer


@pytest.fixture
def no_video(monkeypatch):
    """yt-dlp's answer for a post with no video (checked at its source, extractor/twitter.py line 1377)."""
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", TWEET_NO_VIDEO)


@pytest.fixture
def x_video(monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_JSON", X_VIDEO_JSON)


def x_ctx(ctx, embed=None, **changes) -> tuple[Context, Embed]:
    embed = embed if embed is not None else Embed()
    return replace(ctx, get_json=embed, **changes), embed


def test_the_contexts_default_get_json_is_the_net_modules(ctx):
    assert ctx.get_json is net.get_json


# -- X Articles --------------------------------------------------------------------------------------------------

ARTICLE_LINK = f"https://x.com/pennyfield/article/{SID}"
ARTICLE_NOTE = f"x/2026-11-02-mu-a-made-up-title-{SID}.md"
ARTICLE_UNREADABLE = "This link leads to an X Article the app couldn't read. Open the link to read it on X."
ARTICLE_LINK_UNREADABLE = ("This link leads to an X Article, but the app can't read this kind of link. Share the post "
                           "the article came with instead.")


def article_answer(post_id=SID) -> dict:
    """A made-up article in the shape of X's answer."""
    block = {"key": "mu", "type": "unstyled", "text": "MU the article's words", "entity_ranges": []}
    return {"data": {"tweet_result_by_rest_id": {"rest_id": post_id, "result": {
        "core": {"user_results": {"result": {"core": {"name": "MU Author"}}}},
        "article": {"article_results": {"result": {
            "title": "MU a made-up title",
            "content_state": {"blocks": [block], "entity_map": []},
            "metadata": {"first_published_at_secs": 1795996800},
        }}},
    }}}}


class XArticles:
    """X's answer about an article, handed to the worker through ``Context.x_article``; keeps the numbers asked for."""

    def __init__(self, answer=None, error: BaseException | None = None) -> None:
        self.answer, self.error, self.asked = answer, error, []

    def __call__(self, post_id):
        self.asked.append(post_id)
        if self.error is not None:
            raise self.error
        return article_answer(post_id) if self.answer is None else self.answer


@pytest.fixture
def links_to_article(monkeypatch):
    """yt-dlp's answer for a post whose only link is an article (it follows the link and cannot read it)."""
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", "ERROR: Unsupported URL: https://x.com/i/article/2127000000000000001")


def article_ctx(ctx, articles=None, **changes) -> tuple[Context, XArticles]:
    articles = articles if articles is not None else XArticles()
    return replace(ctx, x_article=articles, get_json=Embed(), **changes), articles


def test_the_contexts_default_x_article_is_the_net_modules(ctx):
    assert ctx.x_article is net.x_article


def test_an_article_shared_as_a_post_is_filed(ctx, line, repo, links_to_article, steps, ytdlp_calls, engine_calls):
    heard = []
    ctx, articles = article_ctx(ctx, on_info=lambda title, platform: heard.append((title, platform)))
    outcome = process(start(line, X_LINK + "?s=20", "Python"), ctx)
    assert outcome == Outcome("filed", repo / ARTICLE_NOTE, f"Filed {ARTICLE_NOTE}", "MU a made-up title", "x",
                              ("python",))
    assert repo_files(repo) == [ARTICLE_NOTE] and articles.asked == [SID] and ctx.get_json.asked == []
    meta = front_matter(repo / ARTICLE_NOTE)
    assert rules.check(meta) == []
    assert (meta["platform"], meta["video_id"], meta["creator"], meta["url"]) == ("x", SID, "MU Author", X_LINK)
    text = (repo / ARTICLE_NOTE).read_text(encoding="utf-8")
    assert text.endswith(f"Source: <{X_LINK}>\n\nPosted: November 30, 2026\n\nMU the article's words\n")
    assert heard == [("X Article", "x"), ("MU a made-up title", "x")]
    assert [s for s, _ in steps] == ["download", "details", "check", "write"]
    assert downloads(ytdlp_calls()) == [] and len(metadata_calls(ytdlp_calls())) == 1 and engine_calls() == []
    assert line.outbox_pending() == [(ARTICLE_NOTE, hashlib.sha256(text.encode("utf-8")).hexdigest())]


def test_an_article_address_is_filed_without_asking_yt_dlp(ctx, line, repo, steps, ytdlp_calls):
    ctx, articles = article_ctx(ctx)
    assert process(start(line, ARTICLE_LINK), ctx).kind == "filed"
    assert repo_files(repo) == [ARTICLE_NOTE] and articles.asked == [SID] and ytdlp_calls() == []
    assert front_matter(repo / ARTICLE_NOTE)["url"] == ARTICLE_LINK
    assert [s for s, _ in steps] == ["download", "details", "check", "write"]


def test_both_addresses_of_one_article_file_one_note(ctx, line, repo, links_to_article):
    ctx, articles = article_ctx(ctx)
    process(start(line, ARTICLE_LINK), ctx)
    before = (repo / ARTICLE_NOTE).read_bytes()
    line.done(current(line).id)
    outcome = process(start(line, X_LINK), ctx)
    assert outcome == Outcome("duplicate", repo / ARTICLE_NOTE, f"Already filed as {ARTICLE_NOTE}", "X Article", "x")
    assert repo_files(repo) == [ARTICLE_NOTE] and (repo / ARTICLE_NOTE).read_bytes() == before
    assert articles.asked == [SID]  # the second share never asked X for the article


@pytest.mark.parametrize("given", [
    dict(error=NetError("X did not give an answer this can use.", 429)),
    dict(error=ValueError("not a post number")),
    dict(answer={"data": {"tweet_result_by_rest_id": {"rest_id": SID}}}),  # a post that only links to someone's article
    dict(answer=article_answer("999")),
    dict(answer=[]),
])
def test_an_article_x_does_not_give_says_so_and_retries(ctx, line, repo, links_to_article, steps, given):
    ctx, articles = article_ctx(ctx, XArticles(**given))
    assert failure(process, start(line, X_LINK), ctx) == ("details", ARTICLE_UNREADABLE)
    assert repo_files(repo) == [] and [s for s, _ in steps] == ["download", "details"]
    failed = current(line).id
    line.fail(failed, "details", "x")
    assert line.retry(failed)
    articles.answer, articles.error = None, None
    assert process(line.next(), ctx).kind == "filed" and repo_files(repo) == [ARTICLE_NOTE]


@pytest.mark.parametrize("link", [LINK, "https://t.co/AbCdEf", "https://x.com/pennyfield"])
def test_another_link_that_leads_to_an_article_says_so_and_asks_nobody(ctx, line, repo, links_to_article, link):
    ctx, articles = article_ctx(ctx)
    assert failure(process, start(line, link), ctx) == ("details", ARTICLE_UNREADABLE)
    assert articles.asked == [] and repo_files(repo) == []


@pytest.mark.parametrize("link", [f"https://x.com/i/article/{SID}", "https://twitter.com/i/article/2127?s=20"])
def test_an_i_article_link_says_what_to_share_and_asks_nobody(ctx, line, repo, ytdlp_calls, link):
    ctx, articles = article_ctx(ctx)
    assert failure(process, start(line, link), ctx) == ("details", ARTICLE_LINK_UNREADABLE)
    assert articles.asked == [] and ytdlp_calls() == [] and repo_files(repo) == []


@pytest.mark.parametrize("link", [f"https://x.com/pennyfield/article/{'9' * 21}",
                                  f"https://x.com/pennyfield/status/{'9' * 21}"])
def test_a_number_no_post_can_have_gives_the_honest_message(ctx, line, repo, links_to_article, monkeypatch, link):
    """The real ``net.x_article``, which refuses such a number before anything is sent."""
    def sent(*args):
        raise AssertionError("something was sent")

    monkeypatch.setattr(net, "_ask", sent)
    assert failure(process, start(line, link), ctx) == ("details", ARTICLE_UNREADABLE)
    assert repo_files(repo) == []


def test_a_deleted_article_is_refused_until_again(ctx, line, repo):
    path = _write_deleted(repo, [{"platform": "x", "video_id": SID, "title": "MU gone", "deleted_on": "2026-11-01"}])
    ctx, articles = article_ctx(ctx)
    outcome = process(start(line, ARTICLE_LINK, "ai"), ctx)
    assert outcome == Outcome("deleted", None, "You deleted this on 2026-11-01: MU gone", "MU gone", "x",
                              url=ARTICLE_LINK, topic="ai", deleted_on=date(2026, 11, 1), video_id=SID)
    assert articles.asked == [] and repo_files(repo) == ["deleted.json"]
    line.done(current(line).id)
    line.add(ARTICLE_LINK, "", again=True)
    assert process(line.next(), ctx).kind == "filed"
    assert json.loads(path.read_text(encoding="utf-8")) == []


def test_written_post_files_text_note(ctx, line, repo, no_video, steps, ytdlp_calls, engine_calls):
    ctx, embed = x_ctx(ctx)
    outcome = process(start(line, X_LINK, "Python, n8n"), ctx)
    assert outcome == Outcome("filed", repo / X_NOTE, f"Filed {X_NOTE}", X_WORDS, "x", ("python", "n8n"))
    assert repo_files(repo) == [X_NOTE]
    meta = front_matter(repo / X_NOTE)
    assert rules.check(meta) == []
    assert (meta["platform"], meta["video_id"], meta["duration_seconds"], meta["review"]) == ("x", SID,0, "new")
    assert (meta["title"], meta["creator"], meta["url"], meta["tags"]) == (X_WORDS, "pennyfield", X_LINK, ["python", "n8n"])
    text = (repo / X_NOTE).read_text(encoding="utf-8")
    assert text.endswith(f"Source: <{X_LINK}>\n\nPosted: June 9, 2031\n\n{X_WORDS}\n")
    assert check_note(X_NOTE, text) == []
    assert embed.asked == [oembed_url(X_LINK)]
    assert downloads(ytdlp_calls()) == [] and len(metadata_calls(ytdlp_calls())) == 1 and engine_calls() == []
    assert [s for s, _ in steps] == ["download", "details", "check", "write"]
    assert line.outbox_pending() == [(X_NOTE, hashlib.sha256(text.encode("utf-8")).hexdigest())]
    assert current(line).run_dir in (None, "") and not (ctx.settings.home / "runs").exists()  # no audio, no run folder


def test_written_post_steps_are_saved_on_the_item(ctx, line, no_video):
    seen = []
    ctx, _ = x_ctx(ctx, on_step=lambda step, seconds: seen.append((step, current(line).step)))
    process(start(line, X_LINK), ctx)
    assert seen == [("download", "download"), ("details", "details"), ("check", "check"), ("write", "write")]


def test_a_written_posts_title_and_site_go_to_the_window(ctx, line, no_video):
    heard = []
    ctx, _ = x_ctx(ctx, on_info=lambda title, platform: heard.append((title, platform)))
    process(start(line, X_LINK), ctx)
    assert heard[-1] == (X_WORDS, "x") and all(platform == "x" for _, platform in heard)


def test_written_post_through_other_link_shapes_files_the_same_post(ctx, line, repo, no_video):
    ctx, embed = x_ctx(ctx)
    outcome = process(start(line, "https://mobile.twitter.com/pennyfield/status/1234567890123?s=20&t=abc#top"), ctx)
    assert outcome.kind == "filed" and outcome.note == repo / X_NOTE
    assert front_matter(repo / X_NOTE)["url"] == "https://mobile.twitter.com/pennyfield/status/1234567890123"
    assert embed.asked == [oembed_url("https://mobile.twitter.com/pennyfield/status/1234567890123?s=20&t=abc#top")]
    assert embed.asked == [oembed_url("https://mobile.twitter.com/pennyfield/status/1234567890123")]


def test_written_post_shared_twice_filed_once(ctx, line, repo, no_video, ytdlp_calls):
    ctx, embed = x_ctx(ctx)
    process(start(line, X_LINK), ctx)
    before = (repo / X_NOTE).read_bytes()
    line.done(current(line).id)
    outcome = process(start(line, "https://twitter.com/pennyfield/status/1234567890123?s=20"), ctx)
    assert outcome == Outcome("duplicate", repo / X_NOTE, f"Already filed as {X_NOTE}", "X post", "x", ())
    assert (repo / X_NOTE).read_bytes() == before and repo_files(repo) == [X_NOTE]
    assert len(embed.asked) == 1  # the second share never asked X
    assert len(line.outbox_pending()) == 1


def test_a_duplicate_written_post_reports_no_details_step(ctx, line, no_video, steps):
    ctx, _ = x_ctx(ctx)
    process(start(line, X_LINK), ctx)
    line.done(current(line).id)
    steps.clear()
    process(start(line, X_LINK + "?s=1"), ctx)
    assert [s for s, _ in steps] == ["download"]


def test_a_different_post_is_not_a_duplicate(ctx, line, repo, no_video):
    ctx, embed = x_ctx(ctx)
    process(start(line, X_LINK), ctx)
    line.done(current(line).id)
    assert process(start(line, "https://x.com/pennyfield/status/1234567890124"), ctx).kind == "filed"
    assert len(embed.asked) == 2 and len(repo_files(repo)) == 2


def test_refused_post_fails_at_details(ctx, line, repo, no_video, steps):
    ctx, embed = x_ctx(ctx, Embed(error=NetError("The server did not give the file.")))
    step, message = failure(process, start(line, X_LINK), ctx)
    assert (step, message) == ("details", "This X post can't be read (deleted, protected, or X refused).")
    assert repo_files(repo) == [] and [s for s, _ in steps] == ["download", "details"]


@pytest.mark.parametrize("answer", [None, [], "html", {"html": 5}, {"html": ""},
                                    {"html": "<blockquote></blockquote>", "author_name": ""}])
def test_an_embed_that_gives_no_post_fails_at_details(ctx, line, repo, no_video, answer):
    ctx, _ = x_ctx(ctx, Embed(answer))
    assert failure(process, start(line, X_LINK), ctx) == (
        "details", "This X post can't be read (deleted, protected, or X refused).")
    assert repo_files(repo) == []


def test_a_bug_in_reading_the_embed_is_reported_at_details_in_general_words(ctx, line, repo, no_video):
    ctx, _ = x_ctx(ctx, Embed(error=RuntimeError("boom with SECRET words")))
    step, message = failure(process, start(line, X_LINK), ctx)
    assert step == "details" and message == "Something unexpected went wrong (RuntimeError)." and "SECRET" not in message
    assert repo_files(repo) == []


def test_a_refused_post_can_be_tried_again(ctx, line, repo, no_video):
    ctx, embed = x_ctx(ctx, Embed(error=NetError("The connection to the server failed.")))
    failure(process, start(line, X_LINK), ctx)
    failed = current(line).id
    line.fail(failed, "details", "x")
    assert line.retry(failed)  # Task 7: Retry puts it back (pasting it again answers "needs you")
    embed.error = None
    assert process(line.next(), ctx).kind == "filed" and repo_files(repo) == [X_NOTE]


def test_a_post_with_no_video_and_no_status_id_fails_at_download_as_before(ctx, line, repo, no_video):
    for link in ("https://x.com/pennyfield", "https://t.co/AbCdEf", f"https://x.com/pennyfield/likes/{SID}"):
        ctx, embed = x_ctx(ctx)
        assert failure(process, start(line, link), ctx) == ("download", NO_VIDEO_MESSAGE)
        line.fail(current(line).id, "download", "x")
        assert embed.asked == []
    assert repo_files(repo) == []


def test_instagram_with_no_video_fails_at_download(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", "ERROR: [Instagram] DRk3xYzAbCd: There is no video in this post")
    ctx, embed = x_ctx(ctx)
    assert failure(process, start(line, "https://www.instagram.com/p/DRk3xYzAbCd/"), ctx) == (
        "download", "No video in this post; only X's written posts are saved as text.")
    assert embed.asked == [] and repo_files(repo) == []


def test_an_instagram_link_that_looks_like_an_x_status_is_never_a_written_post(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", "ERROR: [Instagram] a: There is no video in this post")
    ctx, embed = x_ctx(ctx)
    assert failure(process, start(line, "https://www.instagram.com/x.com/pennyfield/status/1234567890123"), ctx)[0] == "download"
    assert embed.asked == []


def test_facebook_with_no_video_stays_a_site_changed_failure(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", "ERROR: [facebook] 123: Cannot parse data")
    ctx, embed = x_ctx(ctx)
    assert failure(process, start(line, "https://www.facebook.com/someone/posts/123"), ctx) == (
        "download", SITE_CHANGED_MESSAGE)
    assert embed.asked == []


def test_video_post_words_above_transcript(ctx, line, repo, x_video, steps, engine_calls):
    ctx, embed = x_ctx(ctx)
    outcome = process(start(line, X_LINK), ctx)
    assert outcome == Outcome("filed", repo / X_VIDEO_NOTE, f"Filed {X_VIDEO_NOTE}", "pennyfield - " + X_WORDS, "x", (),
                              filing_id=1, captions="kept")  # an X video has captions; only a written post has none
    assert embed.asked == [oembed_url(X_LINK)]
    text = (repo / X_VIDEO_NOTE).read_text(encoding="utf-8")
    body = text.partition("\n---\n")[2]
    assert body.splitlines()[:6] == [f"# pennyfield - {X_WORDS}", "", f"Source: <{X_LINK}>", "", X_WORDS, ""]
    assert body.splitlines()[6].startswith("[0:00] Hello and welcome.") and len(body.splitlines()) == 7
    assert "Hello and welcome." in text and len(engine_calls()) == 1
    meta = front_matter(repo / X_VIDEO_NOTE)
    assert (meta["platform"], meta["video_id"], meta["duration_seconds"]) == ("x", SID,84)
    assert check_note(X_VIDEO_NOTE, text) == []
    assert [s for s, _ in steps] == ["download", "transcribe", "check", "write"]  # no step change for the embed


@pytest.mark.parametrize("error", [
    NetError("The connection to the server failed."), ValueError("bad"), RuntimeError("boom"), KeyError("html"),
    TypeError("no"), OSError("gone"), UnicodeError("odd"), RecursionError("deep"), AttributeError("x"),
    Exception("anything at all"),
])
def test_video_post_filed_without_words_when_embed_fails(ctx, line, repo, x_video, steps, error):
    ctx, embed = x_ctx(ctx, Embed(error=error))
    outcome = process(start(line, X_LINK), ctx)
    assert outcome.kind == "filed" and outcome.note == repo / X_VIDEO_NOTE and len(embed.asked) == 1
    text = (repo / X_VIDEO_NOTE).read_text(encoding="utf-8")
    assert "Hello and welcome." in text and "Posted:" not in text
    assert [line_ for line_ in text.partition("\n---\n")[2].splitlines() if line_][:2] == [
        "# pennyfield - " + X_WORDS, f"Source: <{X_LINK}>"]
    assert text.partition("\n---\n")[2].splitlines()[4].startswith("[0:00] ")  # the transcript follows the source line
    assert [s for s, _ in steps] == ["download", "transcribe", "check", "write"]


@pytest.mark.parametrize("answer", [None, [], "html", {"html": 5}, {"html": ""}, {}])
def test_video_post_filed_without_words_when_the_embed_gives_nothing_usable(ctx, line, repo, x_video, answer):
    ctx, _ = x_ctx(ctx, Embed(answer))
    assert process(start(line, X_LINK), ctx).kind == "filed"
    assert X_WORDS not in (repo / X_VIDEO_NOTE).read_text(encoding="utf-8").partition("\n---\n")[2].replace(
        "# pennyfield - " + X_WORDS, "").replace("pennyfield - " + X_WORDS, "")


def test_the_embed_is_asked_only_for_x_videos(ctx, line, repo):
    ctx, embed = x_ctx(ctx)
    assert process(start(line, LINK), ctx).kind == "filed"  # a YouTube link
    assert embed.asked == []


def test_a_video_post_that_is_already_filed_is_a_duplicate_of_its_written_note(ctx, line, repo, no_video, monkeypatch):
    ctx, _ = x_ctx(ctx)
    process(start(line, X_LINK), ctx)
    line.done(current(line).id)
    monkeypatch.setenv("FAKE_YTDLP_MODE", "ok")
    monkeypatch.setenv("FAKE_YTDLP_JSON", X_VIDEO_JSON)
    outcome = process(start(line, X_LINK), ctx)
    assert outcome.kind == "duplicate" and outcome.note == repo / X_NOTE and repo_files(repo) == [X_NOTE]


HOSTILE_EMBED = {
    "author_name": "[a](https://evil.example) <b>pennyfield</b>", "author_url": "https://x.com/pennyfield",
    "html": '<blockquote><p>![p](https://e.invalid/p.png) &lt;img src=x&gt; <script>alert(1)</script><b>bold</b><br>'
            "# heading<br>- item<br>1. one<br>%%hidden%% $x$ | a | b |</p>"
            '&mdash; x <a href="https://x.com/pennyfield/status/1234567890123">![q](https://e.invalid/q.png)</a></blockquote>',
}


def test_markup_in_a_written_post_never_becomes_markup_in_the_note(ctx, line, repo, no_video):
    ctx, _ = x_ctx(ctx, Embed(HOSTILE_EMBED))
    outcome = process(start(line, X_LINK), ctx)
    assert outcome.kind == "filed"
    text = outcome.note.read_text(encoding="utf-8")
    body = text.partition("\n---\n")[2]
    assert "![" not in body and "](" not in body and "<img" not in body and "<script" not in body and "<b>" not in body
    assert "alert(1)" not in body and "evil.example/" not in front_matter(outcome.note)["url"]
    assert check_note(outcome.note.relative_to(repo).as_posix(), text) == []
    assert len(front_matter(outcome.note)) == 12
    live = [line_ for line_ in body.splitlines() if "](" in line_ or "<http" in line_]
    assert live == [f"Source: <{X_LINK}>"]  # the tool's own source link is the only live link


def test_a_written_post_that_fails_the_note_check_writes_nothing(ctx, line, repo, no_video, monkeypatch):
    real = worker.render_post_note
    monkeypatch.setattr(worker, "render_post_note", lambda *args: "\n".join(
        row for row in real(*args).split("\n") if not row.startswith("summary:")))
    ctx, _ = x_ctx(ctx)
    assert failure(process, start(line, X_LINK), ctx) == ("check", f"{X_NOTE}: summary is required")
    assert repo_files(repo) == [] and not (repo / "x").exists() and line.outbox_pending() == []


def test_the_written_note_is_checked_as_it_will_be_filed(ctx, line, repo, no_video, monkeypatch):
    calls = []
    real = worker.check_note
    monkeypatch.setattr(worker, "check_note", lambda rel, text: calls.append((rel, text)) or real(rel, text))
    ctx, _ = x_ctx(ctx)
    process(start(line, X_LINK), ctx)
    assert calls == [(X_NOTE, (repo / X_NOTE).read_text(encoding="utf-8"))]


def test_an_x_folder_that_leads_outside_the_repo_is_never_written_to(ctx, line, repo, tmp_path, no_video):
    outside = tmp_path / "shared"
    outside.mkdir()
    make_junction(repo / "x", outside)
    ctx, _ = x_ctx(ctx)
    assert failure(process, start(line, X_LINK), ctx) == (
        "write", f"{X_NOTE} would be written outside the transcripts repo, so nothing was written.")
    assert list(outside.iterdir()) == [] and repo_files(repo) == []


def test_a_taken_name_is_never_replaced_by_a_written_post(ctx, line, repo, no_video):
    taken = repo / X_NOTE
    taken.parent.mkdir()
    taken.write_bytes(b"not a note of this tool, no front matter\n")
    ctx, _ = x_ctx(ctx)
    step, message = failure(process, start(line, X_LINK), ctx)
    assert step == "write" and X_NOTE in message
    assert taken.read_bytes() == b"not a note of this tool, no front matter\n" and repo_files(repo) == [X_NOTE]


def test_a_written_post_fails_before_anything_when_the_repo_is_missing(ctx, line, settings, tmp_path, no_video):
    ctx, embed = x_ctx(ctx)
    ctx = replace(ctx, settings=replace(settings, transcripts=tmp_path / "no-such-repo"))
    step, message = failure(process, start(line, X_LINK), ctx)
    assert step == "download" and "transcripts folder" in message and embed.asked == []


def test_work_one_hands_a_written_post_to_finished_and_a_refusal_to_the_line(ctx, line, repo, no_video):
    ctx, embed = x_ctx(ctx)
    heard, failed = [], []
    ctx = replace(ctx, on_failed=lambda *args: failed.append(args))
    line.add(X_LINK, "")
    assert work_one(ctx, heard.append) and [o.kind for o in heard] == ["filed"] and failed == []
    embed.error = NetError("The server did not give the file.")
    line.add("https://x.com/pennyfield/status/1234567890124", "")
    assert work_one(ctx, heard.append) and heard[-1] is None
    assert failed == [("https://x.com/pennyfield/status/1234567890124", "details",
                       "This X post can't be read (deleted, protected, or X refused).")]
    assert line.snapshot().failed[0].step == "details"


# -- long X posts: the embed cuts them, the whole words come from yt-dlp's page dump ------------------------

WHOLE = "The first words of a long post.\n\nStep 3. Press “S”\n\nStep 4. MU the last step & the last word."
CUT_HTML = ('<blockquote class="twitter-tweet"><p>The first words of a long post.<br><br>Step 3. Press “S”… '
            '<a href="https://t.co/AbCdEf1234">pic.twitter.com/AbCdEf1234</a></p>&mdash; pennyfield (@pennyfield) '
            f'<a href="{X_LINK}">June 9, 2031</a></blockquote>')
CUT_EMBED = {**EMBED, "html": CUT_HTML}
MAY_BE_CUT = "Only X's preview of this post could be read, so its words may be cut short here. The post's own page has the whole of it."


def pages(text=WHOLE, sid=SID, short="The first words") -> str:
    """yt-dlp's page dump for one X post, in the shape read from X on 2026-12-23."""
    post = {"__typename": "Tweet", "rest_id": sid, "legacy": {"full_text": short}}
    if text is not None:
        post["note_tweet"] = {"note_tweet_results": {"result": {"text": text}}}
    answer = json.dumps({"data": {"tweetResult": {"result": post}}}).encode("utf-8")
    return "[twitter] Dumping request to https://x.com/i/api/graphql/MU\n" + base64.b64encode(answer).decode("ascii")


def page_calls(calls) -> list:
    return [c for c in calls if "--dump-pages" in c]


def body_of(note) -> list[str]:
    text = note.read_text(encoding="utf-8")
    assert check_note(f"x/{note.name}", text) == []
    return [row for row in text.partition("\n---\n")[2].splitlines() if row]


def test_a_long_written_post_is_filed_whole(ctx, line, no_video, ytdlp_calls, steps, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_PAGES", pages())
    ctx, _ = x_ctx(ctx, Embed(CUT_EMBED))
    outcome = process(start(line, X_LINK), ctx)
    assert outcome.kind == "filed" and outcome.title == "The first words of a long post."
    assert body_of(outcome.note) == [
        "# The first words of a long post.", f"Source: <{X_LINK}>", "Posted: June 9, 2031",
        "The first words of a long post.", "Step 3. Press “S”", "Step 4. MU the last step &amp; the last word."]
    assert front_matter(outcome.note)["creator"] == "pennyfield"
    assert len(page_calls(ytdlp_calls())) == 1 and page_calls(ytdlp_calls())[0][-1] == X_LINK
    assert [s for s, _ in steps] == ["download", "details", "check", "write"]


@pytest.mark.parametrize("stderr", [
    "ERROR: Unsupported URL: https://example.org/page", "ERROR: [bbc] technology: Unable to extract playlist data",
])
def test_a_written_post_that_links_to_a_web_page_is_filed_as_its_words(ctx, line, no_video, ytdlp_calls, steps,
                                                                       monkeypatch, stderr):
    monkeypatch.setenv("FAKE_YTDLP_STDERR", stderr)
    ctx, embed = x_ctx(ctx)
    outcome = process(start(line, X_LINK), ctx)
    assert (outcome.kind, outcome.platform, outcome.title) == ("filed", "x", X_WORDS)
    assert body_of(outcome.note)[-1] == X_WORDS and embed.asked == [oembed_url(X_LINK)]
    assert downloads(ytdlp_calls()) == [] and [s for s, _ in steps] == ["download", "details", "check", "write"]


def test_an_x_post_that_links_to_a_youtube_video_still_gives_the_transcript(ctx, line, ytdlp_calls):
    ctx, _ = x_ctx(ctx)
    outcome = process(start(line, X_LINK), ctx)  # the fake's video is a YouTube one
    assert (outcome.kind, outcome.platform) == ("filed", "youtube")
    assert len(downloads(ytdlp_calls())) == 1


def test_a_large_preview_of_a_youtube_video_is_downloaded_from_youtube(ctx, line, ytdlp_calls, monkeypatch):
    address = "https://youtu.be/abc123"
    monkeypatch.setenv("FAKE_YTDLP_FAIL_FOR", "x.com/")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", f"ERROR: [twitter] {SID}: No video formats found!")
    post = {"rest_id": SID, "card": {"legacy": {"name": "summary_large_image", "url": "https://t.co/MU1"}},
            "legacy": {"full_text": "MU words", "entities": {"urls": [{"url": "https://t.co/MU1", "expanded_url": address}]}}}
    monkeypatch.setenv("FAKE_YTDLP_PAGES", base64.b64encode(
        json.dumps({"data": {"tweetResult": {"result": post}}}).encode("utf-8")).decode("ascii"))
    ctx, embed = x_ctx(ctx)
    outcome = process(start(line, X_LINK), ctx)
    assert (outcome.kind, outcome.platform) == ("filed", "youtube") and embed.asked == []
    assert front_matter(outcome.note)["url"] == "https://www.youtube.com/watch?v=abc123"
    assert [call[-1] for call in downloads(ytdlp_calls())] == [address]


def test_a_short_written_post_is_never_asked_for_twice(ctx, line, no_video, ytdlp_calls):
    ctx, _ = x_ctx(ctx)
    assert process(start(line, X_LINK), ctx).kind == "filed"
    assert len(metadata_calls(ytdlp_calls())) == 1 and page_calls(ytdlp_calls()) == []


@pytest.mark.parametrize("answer", ["", "not a dump", pages(sid="999"), pages(5), pages(None)])
def test_a_long_post_whose_whole_words_cannot_be_had_says_so(ctx, line, no_video, monkeypatch, answer):
    monkeypatch.setenv("FAKE_YTDLP_PAGES", answer)
    ctx, _ = x_ctx(ctx, Embed(CUT_EMBED))
    outcome = process(start(line, X_LINK), ctx)
    assert outcome.kind == "filed"
    assert body_of(outcome.note)[3:] == [
        "The first words of a long post.", "Step 3. Press “S”… pic.twitter.com/AbCdEf1234", MAY_BE_CUT]


def test_a_post_its_author_ended_with_an_ellipsis_carries_no_warning(ctx, line, no_video, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_PAGES", pages(None, short="to be continued…"))
    ctx, _ = x_ctx(ctx, Embed({**EMBED, "html": "<blockquote><p>to be continued…</p></blockquote>"}))
    assert body_of(process(start(line, X_LINK), ctx).note)[-1] == "to be continued…"


def test_a_bug_in_reading_the_whole_words_still_files_the_preview(ctx, line, no_video, monkeypatch):
    monkeypatch.setattr(worker, "whole_text", lambda out, sid: 1 / 0)
    ctx, _ = x_ctx(ctx, Embed(CUT_EMBED))
    assert body_of(process(start(line, X_LINK), ctx).note)[-1] == MAY_BE_CUT


def test_markup_in_a_long_posts_whole_words_never_becomes_markup(ctx, line, no_video, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_PAGES", pages("![p](https://e.invalid/p.png) <img src=x>\n---\n# heading\n[[a]] <b>b</b>"))
    ctx, _ = x_ctx(ctx, Embed(CUT_EMBED))
    outcome = process(start(line, X_LINK), ctx)
    body = "\n".join(body_of(outcome.note)[1:])
    assert "![" not in body and "](" not in body and "[[" not in body and "<img" not in body and "<b>" not in body
    assert "\n---" not in body and "\n# " not in body and "p.png" in body


def test_a_long_video_posts_words_are_whole_above_the_transcript(ctx, line, repo, x_video, ytdlp_calls, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_PAGES", pages())
    ctx, _ = x_ctx(ctx, Embed(CUT_EMBED))
    assert process(start(line, X_LINK), ctx).kind == "filed"
    rows = body_of(repo / X_VIDEO_NOTE)
    assert rows[2:5] == ["The first words of a long post.", "Step 3. Press “S”", "Step 4. MU the last step &amp; the last word."]
    assert rows[5].startswith("[0:00] ") and len(page_calls(ytdlp_calls())) == 1


def test_a_long_video_posts_preview_carries_the_warning_before_the_transcript(ctx, line, repo, x_video):
    ctx, _ = x_ctx(ctx, Embed(CUT_EMBED))
    assert process(start(line, X_LINK), ctx).kind == "filed"
    rows = body_of(repo / X_VIDEO_NOTE)
    assert rows[4] == MAY_BE_CUT and rows[5].startswith("[0:00] ")


# -- which address the embed is asked about on the video route ------------------------------------------------------

REDIRECT = "https://share.example/r/private-token-9f3a"


def x_video_json(**changes) -> str:
    return json.dumps({**json.loads(X_VIDEO_JSON), **changes})


def test_the_embed_is_asked_about_the_status_link_yt_dlp_reports_not_the_pasted_redirect(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_JSON", X_VIDEO_JSON)
    ctx, embed = x_ctx(ctx)
    outcome = process(start(line, REDIRECT), ctx)
    assert outcome.kind == "filed"
    assert embed.asked == [oembed_url(X_LINK)]
    assert "share.example" not in embed.asked[0] and "private-token" not in embed.asked[0]
    assert X_WORDS in (repo / X_VIDEO_NOTE).read_text(encoding="utf-8")  # the words still got to the note


def test_the_pasted_link_is_the_fallback_only_when_it_is_an_x_status_link(ctx, line, repo, monkeypatch):
    other = f"https://mobile.twitter.com/pennyfield/status/{SID}?s=20"
    for page_url in ("", "https://x.com/i/broadcasts/1abcdEFGhijkl", "not a link", "https://share.example/p/1"):
        monkeypatch.setenv("FAKE_YTDLP_JSON", x_video_json(webpage_url=page_url))
        ctx, embed = x_ctx(ctx)
        process(start(line, other), ctx)
        assert embed.asked == [oembed_url(other)], page_url
        line.done(current(line).id)
        for note in (repo / "x").glob("*.md"):
            note.unlink()  # so the next round is not a duplicate


@pytest.mark.parametrize("key, page_url", [
    ("TwitterBroadcast", "https://x.com/i/broadcasts/1abcdEFGhijkl"),
    ("TwitterSpaces", "https://x.com/i/spaces/1abcdEFGhijkl"),
    ("Twitter", "https://share.example/video/55"),
    ("Twitter", ""),
])
def test_no_embed_call_when_neither_address_is_an_x_status_link(ctx, line, repo, monkeypatch, key, page_url):
    monkeypatch.setenv("FAKE_YTDLP_JSON", x_video_json(extractor_key=key, webpage_url=page_url))
    ctx, embed = x_ctx(ctx)
    outcome = process(start(line, REDIRECT), ctx)
    assert outcome.kind == "filed" and outcome.platform == "x"
    assert embed.asked == []  # nothing is sent to X: not the redirect, not the broadcast address
    text = (repo / X_VIDEO_NOTE).read_text(encoding="utf-8")
    assert X_WORDS not in text.partition("\n---\n")[2].replace("pennyfield - " + X_WORDS, "")
    assert "Hello and welcome." in text


def test_an_x_video_already_filed_makes_no_embed_call(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_JSON", X_VIDEO_JSON)
    ctx, embed = x_ctx(ctx)
    process(start(line, X_LINK), ctx)
    assert len(embed.asked) == 1
    line.done(current(line).id)
    outcome = process(start(line, X_LINK + "?s=20"), ctx)
    assert outcome.kind == "duplicate" and outcome.note == repo / X_VIDEO_NOTE
    assert len(embed.asked) == 1  # the second share never asked X
    assert repo_files(repo) == [X_VIDEO_NOTE]


# -- Task 10: a video or audio file in place of a link -----------------------------------------------------------

FILE_ID = "file-0123456789ab"
FILE_NOTE = f"other/2026-11-02-course-week-3-{FILE_ID}.md"
DEAD_LINK = "https://www.facebook.com/watch/?v=777&utm_source=share"
DEAD_LINK_CLEAN = "https://www.facebook.com/watch/?v=777"
DEAD_NOTE = f"facebook/2026-11-02-course-week-3-{FILE_ID}.md"
UNREADABLE = "That file can't be read as video or audio."
NETWORK = "That file is on a network drive. Copy it to this laptop first, then drop it."
NOT_FOUND = "File not found: it was moved or deleted after it was added."


@pytest.fixture
def video_file(tmp_path):
    """A file of the person's, with an old modified time so any touch of it shows."""
    folder = tmp_path / "Videos"
    folder.mkdir()
    path = folder / "Course week 3.mp4"
    path.write_bytes(b"pretend this is a video " * 40)
    os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    return path


def add_file(line, path, url="", topic="", file_id=FILE_ID):
    """Add a file item and take it, as the worker does."""
    line.add(url, topic, source="file", file_path=str(path), file_id=file_id)
    return line.next()


def fingerprint(path: Path) -> tuple:
    stat = path.stat()
    return path.read_bytes(), stat.st_mtime_ns, stat.st_size, sorted(p.name for p in path.parent.iterdir())


def runs_of(home: Path) -> list[Path]:
    return sorted((home / "runs").iterdir()) if (home / "runs").exists() else []


@pytest.fixture
def ffprobe_calls(tmp_path, monkeypatch):
    log = tmp_path / "ffprobe.log"
    monkeypatch.setenv("FAKE_FFPROBE_LOG", str(log))
    return lambda: [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def test_original_never_moved_or_changed(ctx, line, repo, home, video_file, engine_calls):
    before = fingerprint(video_file)
    outcome = process(add_file(line, video_file), ctx)
    assert outcome.kind == "filed"
    assert fingerprint(video_file) == before  # bytes, modified time, size and the folder around it
    [run_dir] = runs_of(home)
    [copy] = [p for p in run_dir.iterdir() if p.is_file() and p.name.startswith("file-copy")]
    assert copy.read_bytes() == video_file.read_bytes() and copy != video_file
    assert Path(current(line).audio) == copy and Path(current(line).run_dir) == run_dir
    assert engine_calls()[0]["argv"][0] == str(copy)  # the engine reads the copy, never the original


@pytest.mark.parametrize("mode", ["exit30", "silence", "nocaptions"])
def test_the_original_is_untouched_when_the_run_fails_too(ctx, line, video_file, monkeypatch, mode):
    monkeypatch.setenv("FAKE_ENGINE_MODE", mode)
    before = fingerprint(video_file)
    with pytest.raises(StepFailed):
        process(add_file(line, video_file), ctx)
    assert fingerprint(video_file) == before


def test_the_copy_is_made_inside_the_runs_folder_with_a_fixed_name(ctx, line, home, tmp_path):
    folder = tmp_path / "odd"
    folder.mkdir()
    cases = {"evil name;&.mp4": "file-copy.mp4", "NOEXT": "file-copy", "x.y z": "file-copy", "Loud.MKV": "file-copy.mkv",
             "a.b" + "c" * 20: "file-copy"}
    for number, (name, expected) in enumerate(cases.items()):
        path = folder / name
        path.write_bytes(b"x")
        item = add_file(line, path, file_id=f"file-{number:012d}")
        process(item, ctx)
        copy = Path(current(line).audio)
        assert copy.name == expected and copy.parent.parent == home / "runs", name
        line.done(item.id)


def test_ffprobe_is_asked_about_the_copy_never_the_original(ctx, line, video_file, ffprobe_calls):
    process(add_file(line, video_file), ctx)
    calls = ffprobe_calls()
    copy = current(line).audio
    assert len(calls) == 1 and calls[0][-1] == copy  # one look at the copy gives format, audio and length
    streams = calls[0]
    assert streams[streams.index("-select_streams") + 1] == "a"  # asks for audio streams only
    assert not any(str(video_file) in call for call in calls)


# -- the copy is opened only as a self-contained media file (a playlist or a list of files is refused) ------------

FORMATS = ("mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,aac,ogg,flac,avi,asf")
ALLOWED_FORMAT_NAMES = ["mov,mp4,m4a,3gp,3g2,mj2", "matroska,webm", "mp3", "wav", "aac", "ogg", "flac", "avi", "asf"]


def test_ffprobe_is_given_the_protocol_and_format_whitelists_before_the_file(ctx, line, video_file, ffprobe_calls):
    process(add_file(line, video_file), ctx)
    [call] = ffprobe_calls()
    assert worker.FILE_FORMATS == FORMATS
    assert call[call.index("-protocol_whitelist") + 1] == "file"
    assert call[call.index("-format_whitelist") + 1] == FORMATS
    assert call.index("-protocol_whitelist") < call.index("-format_whitelist") < len(call) - 1  # options, then the file


@pytest.mark.parametrize("format_name", ALLOWED_FORMAT_NAMES)
def test_every_self_contained_format_is_accepted(ctx, line, repo, video_file, monkeypatch, format_name):
    monkeypatch.setenv("FAKE_FFPROBE_FORMAT", format_name)
    assert process(add_file(line, video_file), ctx).kind == "filed"


@pytest.mark.parametrize("format_name", [
    "hls,applehttp", "concat", "mpegts", "image2", "rtsp", "sdp", "lavfi", "dash", "mov,mp4,m4a,3gp,3g2,mj2,evil",
    "mp3,hls", "MP3", "none", "mp",
])
def test_a_format_outside_the_list_is_refused_and_nothing_goes_on(ctx, line, repo, home, video_file, monkeypatch,
                                                                  engine_calls, format_name):
    monkeypatch.setenv("FAKE_FFPROBE_FORMAT", format_name)
    assert failure(process, add_file(line, video_file), ctx) == ("transcribe", UNREADABLE)
    assert engine_calls() == [] and repo_files(repo) == [] and current(line).audio is None


def test_the_engines_ffmpeg_takes_the_same_formats():
    from transcript_shelf import engine_helper

    assert worker.FILE_FORMATS == engine_helper.FORMAT_WHITELIST


@pytest.fixture
def real_tools(tmp_path):
    import shutil

    if not (shutil.which("ffprobe") and shutil.which("ffmpeg")):
        pytest.skip("FFmpeg and FFprobe are not installed here")
    return Tools(ytdlp=[], engine=[], engine_dir=tmp_path, ffprobe=["ffprobe"])


def make_sound(path: Path) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=1", str(path)],
                   check=True)


@pytest.mark.parametrize("name, text", [
    ("list.m3u8", "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nsecret.mp3\n#EXT-X-ENDLIST\n"),
    ("list.mp4", "ffconcat version 1.0\nfile secret.mp3\n"),
    ("list.txt", "ffconcat version 1.0\nfile secret.mp3\n"),
])
def test_a_playlist_named_like_a_video_is_refused_and_the_file_it_points_to_is_never_opened(
        real_tools, tmp_path, name, text):
    folder = tmp_path / "dropped"
    folder.mkdir()
    make_sound(folder / "secret.mp3")
    manifest = folder / name
    manifest.write_text(text, encoding="utf-8")
    verbose = [("verbose" if part == "error" else part) for part in worker._probe_command(real_tools, manifest)]
    refused = subprocess.run(verbose, capture_output=True, text=True)
    assert refused.returncode != 0 and "codec_type=audio" not in refused.stdout
    assert "secret.mp3" not in refused.stderr and "[mp3 @" not in refused.stderr  # never named, never opened as mp3
    # the same file without the guard does read the other file (so this test can fail): the manifest has no sound of
    # its own, yet FFprobe finds audio, and its log shows the mp3 file being opened
    plain = [part for part in verbose if part not in ("-protocol_whitelist", "file", "-format_whitelist", FORMATS)]
    control = subprocess.run(plain, capture_output=True, text=True)
    assert control.returncode == 0 and "codec_type=audio" in control.stdout
    assert "secret.mp3" in control.stderr or "[mp3 @" in control.stderr
    with pytest.raises(StepFailed) as raised:
        worker._probe_file(real_tools, manifest)
    assert raised.value.message == UNREADABLE


def test_the_real_ffprobe_accepts_each_kind_of_file_the_tool_takes(real_tools, tmp_path):
    folder = tmp_path / "media"
    folder.mkdir()
    sound = ["-f", "lavfi", "-i", "sine=duration=1"]
    picture = ["-f", "lavfi", "-i", "testsrc=duration=1:size=64x64:rate=5"]
    made = {"a.mp3": sound, "a.m4a": sound, "a.wav": sound, "a.aac": sound, "a.ogg": sound, "a.opus": sound,
            "a.flac": sound, "a.wma": sound, "v.mp4": picture + sound, "v.mkv": picture + sound,
            "v.webm": picture + sound, "v.mov": picture + sound, "v.avi": picture + sound, "v.wmv": picture + sound}
    for name, inputs in made.items():
        extra = ["-shortest"] if name.startswith("v.") else []
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, *extra, str(folder / name)], check=True)
        seconds = worker._probe_file(real_tools, folder / name)
        assert seconds in (1, 2), name  # readable, with its length
    silent = folder / "silent.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *picture, str(silent)], check=True)
    with pytest.raises(StepFailed):
        worker._probe_file(real_tools, silent)  # no sound: nothing to transcribe


def test_file_without_link_files_under_other_titled_from_name(ctx, line, repo, video_file, ytdlp_calls, steps):
    outcome = process(add_file(line, video_file, topic="Python, n8n"), ctx)
    assert outcome == Outcome("filed", repo / FILE_NOTE, f"Filed {FILE_NOTE}", "Course week 3", "other",
                              ("python", "n8n"), filing_id=1, captions="kept")
    assert repo_files(repo) == [FILE_NOTE]
    text = (repo / FILE_NOTE).read_text(encoding="utf-8")
    meta = front_matter(repo / FILE_NOTE)
    assert rules.check(meta) == [] and check_note(FILE_NOTE, text) == []  # through the real checker
    assert (meta["platform"], meta["url"], meta["source_file"], meta["video_id"]) == (
        "other", "", "Course week 3.mp4", FILE_ID)
    assert (meta["title"], meta["creator"], meta["duration_seconds"], meta["review"], meta["tags"]) == (
        "Course week 3", "unknown", 84, "new", ["python", "n8n"])
    assert "Source:" not in text and "Hello and welcome." in text and str(video_file) not in text
    assert ytdlp_calls() == []  # no link, so yt-dlp was never asked anything
    assert steps == [("file", None), ("transcribe", None), ("transcribe", 84), ("check", None), ("write", None)]
    assert line.outbox_pending() == [(FILE_NOTE, hashlib.sha256(text.encode("utf-8")).hexdigest())]
    assert current(line).step == "write"


def test_a_file_name_from_a_stranger_cannot_break_the_note(ctx, line, repo, tmp_path):
    folder = tmp_path / "strange"
    folder.mkdir()
    path = folder / "a_![p](https;e.invalid) #tag [[wiki]]_%%c%% `code` $m$ ^b ~s~ =h=.mp4"  # valid on Windows
    path.write_bytes(b"x")
    outcome = process(add_file(line, path), ctx)
    assert outcome.kind == "filed"
    text = outcome.note.read_text(encoding="utf-8")
    assert check_note(outcome.note.relative_to(repo).as_posix(), text) == []
    body = text.partition("\n---\n")[2]
    assert "![" not in body and "](" not in body and "[[wiki]]" not in body and "#tag" not in body.replace("\\#tag", "")
    assert front_matter(outcome.note)["source_file"] == path.name


def test_file_with_link_files_under_site_and_dedups(ctx, line, repo, home, video_file, ytdlp_calls, engine_calls, steps):
    outcome = process(add_file(line, video_file, LINK, "ai"), ctx)
    assert outcome == Outcome("filed", repo / NOTE, f"Filed {NOTE}", "A talk", "youtube", ("ai",), filing_id=1,
                              captions="kept")
    meta = front_matter(repo / NOTE)
    assert rules.check(meta) == []
    assert (meta["video_id"], meta["creator"], meta["url"], meta["duration_seconds"]) == (
        "abc123", "A speaker", "https://www.youtube.com/watch?v=abc123", 84)
    assert "source_file" not in meta  # a link's own details are the note's; the file is only its sound
    assert len(metadata_calls(ytdlp_calls())) == 1 and downloads(ytdlp_calls()) == []  # no download of the video
    assert steps == [("file", None), ("details", None), ("transcribe", None), ("transcribe", 84), ("check", None),
                     ("write", None)]
    line.done(current(line).id)
    before = (repo / NOTE).read_bytes()
    again = process(add_file(line, video_file, "https://youtu.be/abc123?si=x", file_id="file-ffffffffffff"), ctx)
    assert again == Outcome("duplicate", repo / NOTE, f"Already filed as {NOTE}", "A talk", "youtube", ())
    assert (repo / NOTE).read_bytes() == before and repo_files(repo) == [NOTE]
    assert len(engine_calls()) == 1 and len(runs_of(home)) == 1  # the duplicate made no copy and ran no engine


def test_same_file_twice_with_link_files_once(ctx, line, repo, video_file, engine_calls):
    first = process(add_file(line, video_file, LINK), ctx)
    line.done(current(line).id)
    second = process(add_file(line, video_file, LINK, file_id="file-aaaaaaaaaaaa"), ctx)
    assert (first.kind, second.kind) == ("filed", "duplicate") and repo_files(repo) == [NOTE]
    assert len(engine_calls()) == 1


def test_same_file_twice_without_link_files_two_notes(ctx, line, repo, video_file, engine_calls):
    first = process(add_file(line, video_file), ctx)
    line.done(current(line).id)
    second = process(add_file(line, video_file, file_id="file-aaaaaaaaaaaa"), ctx)
    assert (first.kind, second.kind) == ("filed", "filed")
    assert repo_files(repo) == [FILE_NOTE, "other/2026-11-02-course-week-3-file-aaaaaaaaaaaa.md"]
    assert len(engine_calls()) == 2


def test_file_with_link_whose_details_fail_is_still_filed(ctx, line, repo, video_file, ytdlp_calls, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", "ERROR: [facebook] 777: The video is not available, Facebook said")
    outcome = process(add_file(line, video_file, DEAD_LINK, "ai"), ctx)
    assert outcome == Outcome("filed", repo / DEAD_NOTE, f"Filed {DEAD_NOTE}", "Course week 3", "facebook", ("ai",),
                              filing_id=1, captions="kept")
    text = (repo / DEAD_NOTE).read_text(encoding="utf-8")
    meta = front_matter(repo / DEAD_NOTE)
    assert rules.check(meta) == [] and check_note(DEAD_NOTE, text) == []
    assert (meta["platform"], meta["title"], meta["creator"], meta["video_id"], meta["url"]) == (
        "facebook", "Course week 3", "unknown", FILE_ID, DEAD_LINK_CLEAN)  # the cleaned link, not the share codes
    assert "source_file" not in meta and f"Source: <{DEAD_LINK_CLEAN}>" in text and "utm_source" not in text
    assert len(ytdlp_calls()) == 1 and downloads(ytdlp_calls()) == []  # only the details call, which failed


@pytest.mark.parametrize("link, platform", [
    ("https://example.org/clips/9?id=3#top", "other"), ("https://x.com/pennyfield/status/55?s=20", "x"),
    ("https://www.tiktok.com/@a/video/5?is_from_webapp=1", "tiktok"), ("https://youtu.be/zzz?si=q", "youtube"),
])
def test_a_dead_link_files_under_the_site_its_host_names(ctx, line, repo, video_file, monkeypatch, link, platform):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    outcome = process(add_file(line, video_file, link), ctx)
    assert outcome.platform == platform and outcome.note.parent.name == platform
    text = outcome.note.read_text(encoding="utf-8")
    assert check_note(outcome.note.relative_to(repo).as_posix(), text) == []
    assert "watch?v=file-" not in text  # no time link into a video the tool could not identify


def test_dead_link_file_dropped_twice_filed_once(ctx, line, repo, home, video_file, monkeypatch, engine_calls):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    first = process(add_file(line, video_file, DEAD_LINK), ctx)
    line.done(current(line).id)
    again = process(add_file(line, video_file, DEAD_LINK_CLEAN + "&fbclid=zz", file_id="file-aaaaaaaaaaaa"), ctx)
    assert first.kind == "filed"
    assert again == Outcome("duplicate", repo / DEAD_NOTE, f"Already filed as {DEAD_NOTE}", "Course week 3", "facebook", ())
    assert repo_files(repo) == [DEAD_NOTE] and len(engine_calls()) == 1 and len(runs_of(home)) == 1
    line.done(current(line).id)
    other = process(add_file(line, video_file, "https://www.facebook.com/watch/?v=778", file_id="file-bbbbbbbbbbbb"), ctx)
    assert other.kind == "filed" and len(repo_files(repo)) == 2  # another link is another video


def test_a_dead_link_never_matches_a_note_filed_without_a_link(ctx, line, repo, video_file, monkeypatch):
    process(add_file(line, video_file), ctx)
    line.done(current(line).id)
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    outcome = process(add_file(line, video_file, DEAD_LINK, file_id="file-aaaaaaaaaaaa"), ctx)
    assert outcome.kind == "filed" and len(repo_files(repo)) == 2


def test_an_x_link_with_a_file_makes_no_embed_call_and_files_no_words(ctx, line, repo, video_file, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_JSON", X_VIDEO_JSON)
    ctx, embed = x_ctx(ctx)
    outcome = process(add_file(line, video_file, X_LINK), ctx)
    assert outcome.kind == "filed" and outcome.platform == "x" and embed.asked == []
    assert X_WORDS not in outcome.note.read_text(encoding="utf-8").partition("\n---\n")[2].replace(
        "pennyfield - " + X_WORDS, "")


def test_failed_row_leaves_once_file_filed(ctx, line, repo, video_file):
    line.add(LINK, "")
    failed_link = line.next()
    line.fail(failed_link.id, "download", "Could not download that video: it was removed or is private.")
    line.add("https://other.example/keep", "")
    kept_link = line.next()
    line.fail(kept_link.id, "download", "Gone.")
    line.add(LINK, "", source="file", file_path=str(video_file.parent / "missing.mp4"), file_id="file-cccccccccccc")
    failed_file = line.next()
    line.fail(failed_file.id, "transcribe", NOT_FOUND)  # a failed *file* row with the same link is not a link row
    item = add_file(line, video_file, LINK)
    assert sorted(i.id for i in line.snapshot().failed) == sorted([failed_link.id, kept_link.id, failed_file.id])
    process(item, ctx)
    assert sorted(i.id for i in line.snapshot().failed) == sorted([kept_link.id, failed_file.id])


def test_failed_row_leaves_when_the_dead_link_file_is_filed_and_not_before(ctx, line, video_file, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    line.add(DEAD_LINK, "")
    failed = line.next()
    line.fail(failed.id, "download", "Gone.")
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit30")
    with pytest.raises(StepFailed):
        process(add_file(line, video_file, DEAD_LINK), ctx)
    assert [i.id for i in line.snapshot().failed] == [failed.id]  # the file failed: the link row stays
    monkeypatch.setenv("FAKE_ENGINE_MODE", "ok")
    line.done(current(line).id)
    process(add_file(line, video_file, DEAD_LINK, file_id="file-aaaaaaaaaaaa"), ctx)
    assert line.snapshot().failed == []


def test_a_file_without_a_link_clears_no_failed_row(ctx, line, video_file):
    line.add("", "")  # even a failed row with an empty link (never made by the tool) is not taken for the file's
    odd = line.next()
    line.fail(odd.id, "download", "Gone.")
    process(add_file(line, video_file), ctx)
    assert [i.id for i in line.snapshot().failed] == [odd.id]


def test_a_failure_while_clearing_the_failed_row_does_not_fail_a_filed_note(ctx, line, repo, video_file, monkeypatch):
    line.add(LINK, "")
    failed = line.next()
    line.fail(failed.id, "download", "Gone.")
    item = add_file(line, video_file, LINK)

    def broken(id):
        raise OSError("disk")

    monkeypatch.setattr(line, "clear", broken)
    assert process(item, ctx).kind == "filed" and repo_files(repo) == [NOTE]


def test_unreadable_file_fails_at_transcribe(ctx, line, repo, video_file, monkeypatch, engine_calls):
    monkeypatch.setenv("FAKE_FFPROBE_STREAMS", "none")  # FFprobe finds no audio stream
    assert failure(process, add_file(line, video_file), ctx) == ("transcribe", UNREADABLE)
    assert repo_files(repo) == [] and engine_calls() == []
    assert current(line).audio is None  # an unreadable copy is not recorded as one to reuse


def test_a_file_ffprobe_cannot_open_fails_at_transcribe(ctx, line, repo, video_file, monkeypatch, engine_calls):
    monkeypatch.setenv("FAKE_FFPROBE_EXIT", "1")
    assert failure(process, add_file(line, video_file), ctx) == ("transcribe", UNREADABLE)
    assert repo_files(repo) == [] and engine_calls() == []


def test_a_stuck_ffprobe_is_stopped_and_the_file_is_unreadable(ctx, line, video_file, monkeypatch):
    monkeypatch.setattr(worker, "_PROBE_SECONDS", 1)
    monkeypatch.setenv("FAKE_FFPROBE_SLEEP", "20")
    started = time.monotonic()
    assert failure(process, add_file(line, video_file), ctx) == ("transcribe", UNREADABLE)
    assert time.monotonic() - started < 10


def test_missing_file_message(ctx, line, repo, home, video_file, ytdlp_calls, engine_calls):
    item = add_file(line, video_file, LINK)
    video_file.unlink()
    assert failure(process, item, ctx) == ("transcribe", NOT_FOUND)
    assert repo_files(repo) == [] and engine_calls() == [] and ytdlp_calls() == [] and runs_of(home) == []


def test_a_file_that_goes_missing_during_the_copy_says_so(ctx, line, video_file, monkeypatch):
    def vanished(source, dest, **kwargs):
        raise FileNotFoundError(source)

    monkeypatch.setattr(worker.shutil, "copyfile", vanished)
    assert failure(process, add_file(line, video_file), ctx) == ("transcribe", NOT_FOUND)


def test_a_copy_that_fails_is_an_unreadable_file_and_leaves_no_part_copy(ctx, line, home, video_file, monkeypatch):
    def partial(source, dest, **kwargs):
        Path(dest).write_bytes(b"half")
        raise OSError("the cloud file is not downloaded")

    monkeypatch.setattr(worker.shutil, "copyfile", partial)
    assert failure(process, add_file(line, video_file), ctx) == ("transcribe", UNREADABLE)
    assert [p for run in runs_of(home) for p in run.iterdir()] == []
    assert current(line).audio is None


def test_a_bug_in_the_file_route_is_reported_at_its_step(ctx, line, video_file, monkeypatch):
    def bug(source, dest, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(worker.shutil, "copyfile", bug)
    assert failure(process, add_file(line, video_file), ctx) == (
        "transcribe", "Something unexpected went wrong (RuntimeError).")


@pytest.mark.parametrize("recorded", [
    "Videos\\talk.mp4", "talk.mp4", "\\Videos\\talk.mp4", "C:talk.mp4", "C:\\a\\b?.mp4", "C:\\x\\CON",
    "C:\\a.mp4:stream",
])
def test_a_recorded_path_that_is_not_a_plain_full_path_is_never_opened(ctx, line, home, recorded, monkeypatch):
    opened = []
    monkeypatch.setattr(worker.shutil, "copyfile", lambda *a, **k: opened.append(a))
    line.add("", "", source="file", file_path=recorded, file_id=FILE_ID)
    assert failure(process, line.next(), ctx) == ("transcribe", UNREADABLE)
    assert opened == [] and runs_of(home) == []  # refused as text: nothing copied, no run folder made


@pytest.mark.parametrize("recorded", ["\\\\server\\share\\a.mp4", "//server/share/a.mp4", "\\\\?\\C:\\a.mp4",
                                      "\\\\.\\COM1"])
def test_a_recorded_network_path_is_refused_as_text_before_any_disk_call(ctx, line, home, recorded, monkeypatch):
    touched = []
    for name in ("is_file", "exists", "is_dir"):
        monkeypatch.setattr(Path, name, lambda self, *a, **k: touched.append(self) or False)
    monkeypatch.setattr(worker.shutil, "copyfile", lambda *a, **k: touched.append(a))
    monkeypatch.setattr(worker, "repo_problem", lambda *a, **k: touched.append("repo") or None)
    line.add("https://a.example/1", "", source="file", file_path=recorded, file_id=FILE_ID)
    item = line.next()
    assert failure(process, item, ctx) == ("transcribe", NETWORK)
    assert touched == []


def test_a_folder_in_place_of_the_file_is_unreadable_not_missing(ctx, line, home, tmp_path):
    folder = tmp_path / "Videos" / "now a folder.mp4"
    folder.mkdir(parents=True)
    assert failure(process, add_file(line, folder), ctx) == ("transcribe", UNREADABLE)
    assert runs_of(home) == []


def test_a_retry_reuses_the_copy_even_when_the_original_is_gone(ctx, line, repo, home, video_file, monkeypatch,
                                                                  engine_calls):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit30")
    item = add_file(line, video_file)
    with pytest.raises(StepFailed) as raised:
        process(item, ctx)
    line.fail(item.id, raised.value.step, raised.value.message)
    [first_run] = runs_of(home)
    assert Path(line.snapshot().failed[0].audio).is_file()
    monkeypatch.setenv("FAKE_ENGINE_MODE", "ok")
    video_file.unlink()  # the original has been moved since
    assert line.retry(item.id)
    outcome = process(line.next(), ctx)
    assert outcome.kind == "filed" and runs_of(home) == [first_run]  # no second copy, no second folder
    assert len(engine_calls()) == 2 and engine_calls()[1]["argv"][0] == engine_calls()[0]["argv"][0]


def test_a_retry_copies_again_when_the_old_copy_is_gone(ctx, line, repo, home, video_file, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit30")
    item = add_file(line, video_file)
    with pytest.raises(StepFailed) as raised:
        process(item, ctx)
    line.fail(item.id, raised.value.step, raised.value.message)
    [first_run] = runs_of(home)
    Path(line.snapshot().failed[0].audio).unlink()
    monkeypatch.setenv("FAKE_ENGINE_MODE", "ok")
    line.retry(item.id)
    outcome = process(line.next(), ctx)
    [second_run] = runs_of(home)
    assert outcome.kind == "filed" and second_run != first_run and not first_run.exists()


def test_a_retry_after_a_file_was_moved_back_works(ctx, line, repo, video_file):
    item = add_file(line, video_file)
    moved = video_file.with_name("moved.mp4")
    video_file.rename(moved)
    assert failure(process, item, ctx) == ("transcribe", NOT_FOUND)
    line.fail(item.id, "transcribe", NOT_FOUND)
    moved.rename(video_file)
    line.retry(item.id)
    assert process(line.next(), ctx).kind == "filed"


def test_file_info_goes_to_the_window_and_the_item(ctx, line, video_file, monkeypatch):
    heard = []
    ctx2 = replace(ctx, on_info=lambda title, platform: heard.append((title, platform)))
    process(add_file(line, video_file), ctx2)
    assert heard == [("Course week 3", "other")]
    assert (current(line).title, current(line).platform) == ("Course week 3", "other")
    line.done(current(line).id)
    process(add_file(line, video_file, LINK, file_id="file-aaaaaaaaaaaa"), ctx2)
    assert heard[-1] == ("A talk", "youtube")
    line.done(current(line).id)
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    process(add_file(line, video_file, DEAD_LINK, file_id="file-bbbbbbbbbbbb"), ctx2)
    assert heard[-1] == ("Course week 3", "facebook")


def test_duration_comes_from_the_file_and_falls_back_to_the_sites_or_zero(ctx, line, repo, video_file, monkeypatch):
    monkeypatch.setenv("FAKE_FFPROBE_OUT", "oops")  # FFprobe cannot say how long it is
    process(add_file(line, video_file), ctx)
    assert front_matter(repo / FILE_NOTE)["duration_seconds"] == 0
    line.done(current(line).id)
    monkeypatch.setenv("FAKE_FFPROBE_OUT", "1000.7")
    process(add_file(line, video_file, LINK, file_id="file-aaaaaaaaaaaa"), ctx)
    assert front_matter(repo / NOTE)["duration_seconds"] == 1000  # the file's own length, not the site's 84


def test_repo_problem_stops_a_file_before_anything_is_copied(ctx, line, repo, home, video_file):
    (repo / MARKER).unlink()
    step, message = failure(process, add_file(line, video_file), ctx)
    assert step == "write" and "not a transcripts repo" in message and runs_of(home) == []


def test_work_one_records_a_file_failure_and_reports_it_with_the_empty_link(ctx, line, video_file):
    failed = []
    ctx3 = replace(ctx, on_failed=lambda url, step, message: failed.append((url, step, message)))
    line.add("", "", source="file", file_path=str(video_file.with_name("gone.mp4")), file_id=FILE_ID)
    work_one(ctx3, lambda outcome: None)
    assert failed == [("", "transcribe", NOT_FOUND)]
    [row] = line.snapshot().failed
    assert (row.step, row.message, row.file_path) == ("transcribe", NOT_FOUND, str(video_file.with_name("gone.mp4")))


# ---- round 6 join: a dropped file whose link is on the deleted list (Tasks 10 and 12) ------------------------------

_DELETED_ENTRY = {"platform": "youtube", "video_id": "abc123", "title": "How to tie a bowline knot",
                  "deleted_on": "2026-11-03"}


def _write_deleted(repo, entries):
    path = repo / "deleted.json"
    path.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def test_a_dropped_file_whose_link_was_deleted_is_refused_before_any_copy(ctx, line, repo, home, video_file,
                                                                           engine_calls):
    path = _write_deleted(repo, [_DELETED_ENTRY])
    outcome = process(add_file(line, video_file, LINK, "ai"), ctx)
    assert (outcome.kind, outcome.url, outcome.topic, outcome.deleted_on) == ("deleted", LINK, "ai", date(2026, 11, 3))
    assert outcome.file_path == str(video_file)  # File it anyway adds the file again, not the (usually dead) link
    assert engine_calls() == [] and runs_of(home) == [] and repo_files(repo) == ["deleted.json"]  # no note, no copy
    assert json.loads(path.read_text(encoding="utf-8")) == [_DELETED_ENTRY]  # a refusal changes nothing


def test_a_dropped_file_already_filed_takes_its_video_off_the_list(ctx, line, repo, video_file):
    first = process(add_file(line, video_file, LINK), ctx)  # filed before the session listed it as deleted
    line.done(current(line).id)
    assert first.kind == "filed"
    path = _write_deleted(repo, [_DELETED_ENTRY])
    line.add(LINK, "", source="file", file_path=str(video_file), file_id="file-aaaaaaaaaaaa", again=True)
    outcome = process(line.next(), ctx)
    assert outcome.kind == "duplicate"
    assert json.loads(path.read_text(encoding="utf-8")) == []  # no entry may outlive its note
    assert "deleted.json" in [rel for rel, _ in line.outbox_pending()]


def test_a_dropped_file_with_no_link_is_never_checked_against_the_list(ctx, line, repo, video_file, monkeypatch):
    _write_deleted(repo, [_DELETED_ENTRY])
    asked = []
    monkeypatch.setattr(worker, "find_deleted", lambda *a: asked.append(a))
    assert process(add_file(line, video_file), ctx).kind == "filed"
    assert asked == []


def test_a_dropped_file_marked_again_is_filed_and_comes_off_the_list(ctx, line, repo, video_file):
    path = _write_deleted(repo, [_DELETED_ENTRY])
    line.add(LINK, "", source="file", file_path=str(video_file), file_id=FILE_ID, again=True)
    outcome = process(line.next(), ctx)
    assert outcome.kind == "filed" and outcome.note == repo / NOTE
    assert json.loads(path.read_text(encoding="utf-8")) == []
    assert [rel for rel, _ in line.outbox_pending()] == [NOTE, "deleted.json"]


# ---- Task 22, half 1: folder mode makes no git call; the parked backup fixes ----------------------------------------

BACKUP_ADDRESS = "https://github.com/someone/transcripts.git"


@pytest.fixture
def folder(tmp_path):
    """A plain folder (not a git repository) with the marker file, as setup makes it."""
    path = tmp_path / "Plain notes"  # (not "Transcripts": Windows reads that as the git repo's folder, "transcripts")
    path.mkdir()
    (path / MARKER).write_bytes(b"")
    return path


@pytest.fixture
def folder_settings(settings, folder):
    return replace(settings, transcripts=folder, keep_as="folder", transcripts_remote=BACKUP_ADDRESS)


@pytest.fixture
def git_processes(monkeypatch):
    """Every start of a program called git, whoever starts it (the worker, the repo check, a helper)."""
    started: list[list[str]] = []
    real = subprocess.Popen

    class Guard(real):
        def __init__(self, args, *more, **named):
            if args and Path(str(args[0] if not isinstance(args, str) else args)).stem.lower() == "git":
                started.append(list(args))
            super().__init__(args, *more, **named)

    monkeypatch.setattr(subprocess, "Popen", Guard)
    return started


def test_the_git_guard_sees_a_git_start_whoever_makes_it(git_processes):
    """The check "no git was started" is not blind: a git started through ``run`` or by hand is recorded."""
    run(["git", "--version"], timeout=30)
    subprocess.run(["git", "--version"], capture_output=True, check=True)
    assert len(git_processes) == 2 and all(Path(started[0]).stem.lower() == "git" for started in git_processes)
    # ``run`` now starts the program by the full path it found (never the current folder's); a start by hand keeps its name
    assert Path(git_processes[0][0]).is_absolute() and git_processes[1][0] == "git"


def test_folder_mode_makes_no_git_call(folder_settings, folder, tools, line, said, backup_counts, git_processes,
                                       ids_from_urls):
    """A populated outbox, a backup address that is set, a git that is told every call: none arrives, through the start,
    a filing, a batch and a "Back up now" pressed while links run and again once the line is idle."""
    rows = [("youtube/old-one.md", "aa" * 32), ("tiktok/old-two.md", "bb" * 32)]
    for rel, sha in rows:
        line.outbox_add(rel, sha)
    spy = CountingGit()
    pressed = threading.Event()
    pressed.set()  # pressed before the worker even starts
    hand, lists = [], []
    ctx = Context(folder_settings, tools, line, lambda: TODAY, lambda step, seconds: None, say=said.append,
                  backup=backup_counts.append, git=spy, wants_backup=lambda: pressed.is_set() and not pressed.clear(),
                  on_hand_changes=hand.append, on_deleted_list=lists.append)
    for name in ("one", "two"):
        line.add(link_for(name), "")
    finish = run_worker(ctx)
    wait_for(lambda: line.snapshot().done == 2)
    pressed.set()  # and again, now that the line is empty
    wait_for(lambda: not pressed.is_set())
    time.sleep(0.6)  # idle passes: a retry of the backup, the hand-change scan, the deleted list would all show here
    finish()
    assert spy.calls == [] and git_processes == []
    assert backup_counts == [] and said == [] and hand == [] and lists == []
    assert line.outbox_pending() == rows  # nothing added (the two notes have no row) and nothing taken away
    assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.md")) == [note_for("one"), note_for("two")]
    assert len(line.filed_today()) == 2


def test_folder_mode_start_checks_and_programs_run_no_git(folder_settings, git_processes, tmp_path):
    from transcript_shelf.repo import repo_problem
    from transcript_shelf.startup import check_tools, programs_found

    assert repo_problem(folder_settings) is None
    check_tools(folder_settings, lambda name: None)
    programs_found(folder_settings, lambda name: None)
    assert git_processes == []


def test_folder_mode_never_reads_or_changes_the_deleted_list(folder_settings, folder, line, tools, monkeypatch):
    path = _write_deleted(folder, [_DELETED_ENTRY])
    before = path.read_bytes()
    asked = []
    for name in ("find_deleted", "take_off", "read_deleted"):
        monkeypatch.setattr(worker, name, lambda *a, _n=name: asked.append(_n))
    ctx = Context(folder_settings, tools, line, lambda: TODAY, lambda step, seconds: None)
    assert process(start(line), ctx).kind == "filed"
    assert asked == [] and path.read_bytes() == before and line.outbox_pending() == []


def test_deleted_folder_note_files_again(folder_settings, folder, line, tools):
    """In a folder a deleted note is simply gone: its link files again, whatever a deleted.json beside it says (the
    deleted list is a library's)."""
    path = _write_deleted(folder, [{**_DELETED_ENTRY, "video_id": "abc123"}])
    ctx = Context(folder_settings, tools, line, lambda: TODAY, lambda step, seconds: None)
    assert process(start(line), ctx).kind == "filed"
    (folder / NOTE).unlink()  # the person deletes the note in Explorer
    again = process(start(line, "https://youtu.be/abc123"), ctx)
    assert again.kind == "filed" and again.note == folder / NOTE and (folder / NOTE).is_file()
    assert json.loads(path.read_text(encoding="utf-8")) == [{**_DELETED_ENTRY, "video_id": "abc123"}]  # untouched


def test_deleted_folder_note_new_share_files_old_issue_only_closed(folder_settings, folder, line, tools, git_processes,
                                                                    ids_from_urls, canary):
    """2026-11-20 amendment, Task 14: collection never depends on the mode. A made-up share is collected, filed through the
    folder-mode worker, and its note deleted by hand; then the old issue (its receipt exists) is only closed, and a new issue
    with the same link files the note again. No git call is made."""
    from fake_github import response
    from fake_inbox import FakeInbox, issue

    from transcript_shelf.inbox import Collected, collect

    settings = replace(folder_settings, inbox_repo="owner/inbox")
    link = link_for("one")
    github = FakeInbox([issue(101, 1, f"look at this {link}")])
    github.close_answers.append(response(500, None))  # the first issue is left open on GitHub
    assert collect(line, settings, canary, github) == Collected(added=1, closed=0, skipped=(), problem=None)
    ctx = Context(settings, tools, line, lambda: TODAY, lambda step, seconds: None)
    assert work_one(ctx, lambda outcome: None) is True  # the worker takes the link and files it
    note = folder / note_for("one")
    assert note.is_file() and len(line.filed_today()) == 1 and line.snapshot().done == 1
    note.unlink()  # the person deletes the note in Explorer

    github = FakeInbox([issue(101, 1, f"look at this {link}"), issue(150, 5, f"again {link}")])
    found = collect(line, settings, canary, github)
    assert found == Collected(added=1, closed=2, skipped=(), problem=None)  # one new share; both issues closed
    assert github.closed == [1, 5] and line.has_receipt(101) and line.has_receipt(150)
    waiting = line.snapshot().waiting
    assert [item.url for item in waiting] == [link] and waiting[0].source == "phone"  # only the new one is in the line
    assert work_one(ctx, lambda outcome: None) is True and note.is_file()  # filed again: the note is back
    assert [p.relative_to(folder).as_posix() for p in folder.rglob("*.md")] == [note_for("one")]
    assert len(line.filed_today()) == 2 and git_processes == []


def test_in_a_library_the_same_deleted_list_still_refuses(ctx, repo, line):
    _write_deleted(repo, [_DELETED_ENTRY])
    assert process(start(line), ctx).kind == "deleted"


def test_folder_mode_writes_through_note_path(folder_settings, folder, line, tools, tmp_path):
    """A platform folder that is a link is refused in folder mode even when it leads somewhere inside the folder."""
    from test_repo import make_dir_link

    real = folder / "kept"
    real.mkdir()
    make_dir_link(folder / "youtube", real)
    ctx = Context(folder_settings, tools, line, lambda: TODAY, lambda step, seconds: None)
    step, message = failure(process, start(line), ctx)
    assert step == "write" and message == f"{NOTE} would be written outside the transcripts folder, so nothing was written."
    assert list(real.iterdir()) == []


def test_a_filed_row_records_the_folder_it_was_filed_in(ctx, line, repo):
    from transcript_shelf.line import folder_key

    line.add(LINK, "")
    work_one(ctx, lambda outcome: None)
    [filed] = line.filed_today()
    assert filed.folder == folder_key(repo) and filed.folder == os.path.normcase(os.path.realpath(repo))


def test_a_finished_privacy_ticket_does_not_repeat_git_calls_while_idle(pushing, line, repo, bare, ids_from_urls,
                                                                         monkeypatch, backup_counts, tmp_path):
    """Review finding R2-3: ``origin`` changes while the check is out and stays different. The check's answer comes in,
    the push cannot go, and the idle worker must not run git again and again for the same finished check."""
    from transcript_shelf.background import Background

    release = threading.Event()
    monkeypatch.setattr(commit, "backup_privacy",
                        lambda remote, github=None, git=None, cwd=None: (release.wait(30), "private")[1])
    bg = Background()
    spy = CountingGit()
    line.add(link_for("one"), "")
    finish = run_worker(replace(pushing, git=spy, submit=bg.submit))
    try:
        wait_for(lambda: line.snapshot().done == 1 and line.outbox_pending() == [] and backup_counts
                 and backup_counts[-1].reason == "checking")
        git(repo, "remote", "set-url", "origin", str(tmp_path / "somewhere-else.git"))  # changed while the check is out
        release.set()
        wait_for(lambda: backup_counts[-1].reason == "address")
        # The settle that said so still has its last git call to make, which can land seconds later on a loaded laptop
        # (a full run saw it after 0.6 s): wait until git has been quiet for longer than many idle passes of 0.2 s. A
        # worker that repeats the check calls git on every idle pass, so it is never quiet and fails here.
        settled = quiet_count(spy.calls, quiet=1.5)
        time.sleep(1.2)  # six more idle passes of 0.2 s
        assert len(spy.calls) == settled
        assert not in_sync(repo, bare)
    finally:
        release.set()
        finish()
        bg.stop()


def test_try_now_still_pushes_after_the_mismatch_is_fixed(pushing, line, repo, bare, ids_from_urls, monkeypatch,
                                                           backup_counts, tmp_path):
    from transcript_shelf.background import Background

    release = threading.Event()
    monkeypatch.setattr(commit, "backup_privacy",
                        lambda remote, github=None, git=None, cwd=None: (release.wait(30), "private")[1])
    bg = Background()
    asked = threading.Event()
    line.add(link_for("one"), "")
    ctx = replace(pushing, submit=bg.submit, wants_backup=lambda: asked.is_set() and not asked.clear())
    finish = run_worker(ctx)
    try:
        wait_for(lambda: backup_counts and backup_counts[-1].reason == "checking")
        git(repo, "remote", "set-url", "origin", str(tmp_path / "somewhere-else.git"))
        release.set()
        wait_for(lambda: backup_counts[-1].reason == "address")
        git(repo, "remote", "set-url", "origin", str(bare))  # fixed by hand
        asked.set()  # "Try now"
        wait_for(lambda: in_sync(repo, bare))
    finally:
        release.set()
        finish()
        bg.stop()


# ---- Task 22, half 2: the device, the gate, and the retry with kept audio ------------------------------------------------

def devices_run(engine_calls) -> list:
    return [row["TRANSCRIPT_SHELF_DEVICE"] for row in engine_calls()]


def test_the_engine_runs_on_the_device_the_settings_name(ctx, line, repo, engine_calls, ids_from_urls):
    process(start(line), ctx)
    process(start(line, "https://www.youtube.com/watch?v=other1"), replace(ctx, settings=replace(ctx.settings, engine_device="cpu")))
    assert devices_run(engine_calls) == ["gpu", "cpu"]


def test_the_worker_follows_the_live_device_for_each_link_it_starts(ctx, line, engine_calls, ids_from_urls):
    from transcript_shelf.settings import LiveSettings

    live = LiveSettings(ctx.settings.word_list, "", "cpu")
    live_ctx = replace(ctx, live=live)
    process(start(line), live_ctx)
    live.set(engine_device="gpu")  # a switch finished between the two links
    process(start(line, "https://www.youtube.com/watch?v=other1"), live_ctx)
    assert devices_run(engine_calls) == ["cpu", "gpu"]


def test_a_link_already_running_keeps_the_device_it_started_with(ctx, line, engine_calls):
    from transcript_shelf.settings import LiveSettings

    live = LiveSettings(ctx.settings.word_list, "", "cpu")

    def switch_when_the_engine_step_starts(step, seconds):
        if step == "transcribe":
            live.set(engine_device="gpu")  # the setting changes under the running link

    process(start(line), replace(ctx, live=live, on_step=switch_when_the_engine_step_starts))
    assert devices_run(engine_calls) == ["cpu"] and live.device() == "gpu"


def test_the_worker_says_the_device_before_the_links_first_step(ctx, line):
    from transcript_shelf.settings import LiveSettings

    order: list = []
    live = LiveSettings(ctx.settings.word_list, "", "cpu")
    process(start(line), replace(ctx, live=live, on_device=lambda device: order.append(("device", device)),
                                 on_step=lambda step, seconds: order.append(("step", step))))
    assert order[0] == ("device", "cpu") and order[1][0] == "step"
    assert order.count(("device", "cpu")) == 1


@pytest.mark.parametrize("device", ["gpu", "cpu"])
@pytest.mark.parametrize("mode, kind", [("exit30", "engine"), ("exit31", ""), ("exit7", ""), ("nocaptions", "")])
def test_a_failed_row_records_what_failed_and_the_device_it_ran_on(ctx, line, monkeypatch, mode, kind, device):
    """Finding 14: the row itself says the engine could not be used, and on which device, in the same write as the failure."""
    monkeypatch.setenv("FAKE_ENGINE_MODE", mode)
    line.add(LINK, "")
    work_one(replace(ctx, settings=replace(ctx.settings, engine_device=device)), lambda outcome: None)
    [failed] = line.snapshot().failed
    assert (failed.failure, failed.attempted_device) == ((kind, device) if kind else ("", ""))


def test_a_later_attempt_that_fails_another_way_replaces_the_engine_failure(ctx, line, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit30")
    line.add(LINK, "")
    work_one(ctx, lambda outcome: None)
    [failed] = line.snapshot().failed
    assert failed.failure == "engine"
    line.retry(failed.id)
    assert line.snapshot().waiting[0].failure == ""  # put back in the line: cleared at once
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit7")
    work_one(ctx, lambda outcome: None)
    [failed] = line.snapshot().failed
    assert (failed.failure, failed.attempted_device) == ("", "") and "exit code 7" in failed.message


def test_a_paused_gate_takes_no_link_and_a_resumed_one_does(ctx, line):
    from transcript_shelf.gate import WorkerGate

    gate = WorkerGate()
    line.add(LINK, "")
    paused = replace(ctx, gate=gate)
    assert gate.pause() is None
    assert work_one(paused, lambda outcome: None) is False
    assert [i.url for i in line.snapshot().waiting] == [LINK] and line.snapshot().current is None
    gate.resume()
    assert work_one(paused, lambda outcome: None) is True
    assert line.snapshot().waiting == [] and not gate.running


def test_the_gate_says_a_link_runs_from_its_take_to_its_end(ctx, line, monkeypatch):
    from transcript_shelf.gate import WorkerGate

    gate = WorkerGate()
    seen: list = []
    line.add(LINK, "")
    work_one(replace(ctx, gate=gate, on_step=lambda step, seconds: seen.append((step, gate.running))),
             lambda outcome: seen.append(("finished", gate.running)))
    assert seen and all(running for step, running in seen if step != "finished")  # held on every step
    assert not gate.running  # and let go when the link is over


@pytest.mark.parametrize("ending", ["failure", "quit"])
def test_the_gate_is_let_go_however_the_link_ends(ctx, line, monkeypatch, ending):
    from transcript_shelf.gate import WorkerGate

    gate = WorkerGate()
    line.add(LINK, "")
    quitting = threading.Event()
    arguments = {"gate": gate, "quitting": quitting}
    if ending == "failure":
        monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    else:
        arguments["on_step"] = lambda step, seconds: quitting.set()
    work_one(replace(ctx, **arguments), lambda outcome: None)
    assert not gate.running


def test_a_quit_between_the_check_and_the_take_lets_the_gate_go(ctx, line):
    from transcript_shelf.gate import WorkerGate

    gate = WorkerGate()
    line.add(LINK, "")
    quitting = threading.Event()
    real_next = line.next

    def next_then_quit():
        item = real_next()
        quitting.set()  # the quit lands right after the take
        return item

    class QuitLine:
        def __getattr__(self, name):
            return next_then_quit if name == "next" else getattr(line, name)

    assert work_one(replace(ctx, line=QuitLine(), gate=gate, quitting=quitting), lambda outcome: None) is False
    assert not gate.running and [i.url for i in line.snapshot().waiting] == [LINK]  # the link went straight back


def test_use_processor_instead_retries_that_link_once_with_its_audio(ctx, line, repo, ytdlp_calls, engine_calls,
                                                                      monkeypatch):
    """The worker's side of "Use the processor instead": the link failed on the graphics card with its audio kept; the
    switch is done; the window puts that one link back. It is not downloaded again: the same audio goes to the engine, now
    on the processor, and the note is filed once."""
    from transcript_shelf.settings import LiveSettings

    live = LiveSettings(ctx.settings.word_list, "", "gpu")
    live_ctx = replace(ctx, live=live)
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit30")
    line.add(LINK, "")
    work_one(live_ctx, lambda outcome: None)
    [failed] = line.snapshot().failed
    assert (failed.failure, failed.attempted_device) == ("engine", "gpu")
    assert failed.step == "transcribe" and failed.audio and Path(failed.audio).is_file()
    assert "on the graphics card" in failed.message and len(downloads(ytdlp_calls())) == 1
    kept_audio = failed.audio
    # the switch (done by the window under its reservation) ends by telling the worker, and the link goes back once
    live.set(engine_device="cpu")
    monkeypatch.setenv("FAKE_ENGINE_MODE", "ok")
    assert line.retry(failed.id) is True
    assert work_one(live_ctx, lambda outcome: None) is True
    assert len(downloads(ytdlp_calls())) == 1  # no new download
    rows = engine_calls()
    assert [row["argv"][0] for row in rows] == [kept_audio, kept_audio]  # the same audio went to the engine again
    assert devices_run(engine_calls) == ["gpu", "cpu"]
    assert repo_files(repo) == [NOTE] and line.snapshot().failed == []


def test_a_second_engine_failure_on_the_processor_is_an_ordinary_failure(ctx, line, monkeypatch):
    from transcript_shelf.settings import LiveSettings

    live = LiveSettings(ctx.settings.word_list, "", "cpu")
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit30")
    line.add(LINK, "")
    work_one(replace(ctx, live=live), lambda outcome: None)
    [failed] = line.snapshot().failed
    assert failed.message.startswith("The speech engine could not be used on the processor. The audio is kept at: ")


# ---- Task 22 fix round: findings 9 and 10, through the worker's own backup ------------------------------------------------

def _backup_ctx(pushing, bare, live, states):
    return replace(pushing, live=live, backup=states.append, submit=None,
                   settings=replace(pushing.settings, transcripts_remote=str(bare)))


def test_a_backup_address_never_regains_an_old_private_verdict(pushing, line, repo, bare, monkeypatch):
    """Finding 9: private, then disabled, then public at the same address: the second time it is asked about afresh."""
    from transcript_shelf.settings import LiveSettings

    verdict = {"now": "private"}
    monkeypatch.setattr(commit, "backup_privacy", lambda remote, github=None, git=None, cwd=None: verdict["now"])
    live = LiveSettings(pushing.settings.word_list, str(bare))
    states = []
    backup = worker._Backup(_backup_ctx(pushing, bare, live, states))
    backup.settle(at_start=True)
    assert in_sync(repo, bare) and states[-1].state == "up_to_date"
    live.set(transcripts_remote="")  # disabled
    backup.settle(asked=True)
    assert states[-1].state == "off"
    verdict["now"] = "public"  # the repository was made public while it was off
    live.set(transcripts_remote=str(bare))  # and the very same address is put back
    (repo / "later.md").write_text("later\n", encoding="utf-8")
    git(repo, "add", "--", "later.md")
    git(repo, "commit", "-q", "-m", "later")
    backup.settle(asked=True)
    assert (states[-1].state, states[-1].reason) == ("needs_you", "public")
    assert not in_sync(repo, bare)  # the new commit was not sent


def test_an_address_changed_and_changed_back_between_two_settles_is_asked_about_afresh(pushing, line, repo, bare,
                                                                                       monkeypatch):
    from transcript_shelf.settings import LiveSettings

    verdict = {"now": "private"}
    monkeypatch.setattr(commit, "backup_privacy", lambda remote, github=None, git=None, cwd=None: verdict["now"])
    live = LiveSettings(pushing.settings.word_list, str(bare))
    states = []
    backup = worker._Backup(_backup_ctx(pushing, bare, live, states))
    backup.settle(at_start=True)
    assert in_sync(repo, bare)
    live.set(transcripts_remote="")
    live.set(transcripts_remote=str(bare))  # no settle saw the empty address
    verdict["now"] = "public"
    (repo / "later.md").write_text("later\n", encoding="utf-8")
    git(repo, "add", "--", "later.md")
    git(repo, "commit", "-q", "-m", "later")
    backup.settle(asked=True)
    assert (states[-1].state, states[-1].reason) == ("needs_you", "public")


def test_a_backup_made_public_while_the_app_runs_gets_no_second_push_through_the_workers_backup(pushing, line, repo, bare,
                                                                                               monkeypatch):
    """The audit's finding: a "private" answer used to stand for the whole session. Now each push asks again, so a repository
    made public while the app runs (the address never changed) is found at the very next push."""
    from transcript_shelf.settings import LiveSettings

    verdict = {"now": "private"}
    asked: list[str] = []
    monkeypatch.setattr(commit, "backup_privacy",
                        lambda remote, github=None, git=None, cwd=None: asked.append(remote) or verdict["now"])
    live = LiveSettings(pushing.settings.word_list, str(bare))
    states = []
    backup = worker._Backup(_backup_ctx(pushing, bare, live, states))
    backup.settle(at_start=True)
    assert in_sync(repo, bare) and states[-1].state == "up_to_date" and len(asked) == 1
    verdict["now"] = "public"  # no address change, no restart
    (repo / "later.md").write_text("later\n", encoding="utf-8")
    git(repo, "add", "--", "later.md")
    git(repo, "commit", "-q", "-m", "later")
    backup.settle(asked=True)
    assert (states[-1].state, states[-1].reason) == ("needs_you", "public")
    assert not in_sync(repo, bare) and len(asked) == 2  # asked again, once, and nothing was sent


def test_clearing_the_backup_while_the_remote_history_is_read_stops_the_send(pushing, line, repo, bare, monkeypatch):
    """Finding 10: Save clears the address during the first-time lookup; nothing is sent when the lookup returns."""
    from transcript_shelf.settings import LiveSettings

    monkeypatch.setattr(commit, "backup_privacy", lambda remote, github=None, git=None, cwd=None: "private")
    live = LiveSettings(pushing.settings.word_list, str(bare))

    def save_during_the_lookup(cmd, kwargs):
        if "ls-remote" in cmd and "--" in cmd and str(bare) in cmd:
            live.set(transcripts_remote="")
        return None

    spy = CountingGit(save_during_the_lookup)
    states = []
    ctx = replace(_backup_ctx(pushing, bare, live, states), git=spy)
    worker._Backup(ctx).settle(at_start=True)
    assert spy.pushes() == 0 and not in_sync(repo, bare)
    assert states[-1].state != "up_to_date"
    worker._Backup(ctx).settle(asked=True)  # with the address still cleared nothing is sent either
    assert spy.pushes() == 0 and states[-1].state == "off"


# ---- Task 24, half 2: subtitles kept per filing ---------------------------------------------------------------------------

import transcript_shelf.captions_store as captions_store  # noqa: E402  (this section's own imports stay with it)
from transcript_shelf.captions_store import CAPTIONS_DIR, OWNED_MARKER as CAPTIONS_MARKER, caption_file  # noqa: E402

DEFAULT_SRT = (
    "1\n00:00:00,000 --> 00:00:04,000\nHello and welcome.\n\n"
    "2\n00:00:04,000 --> 00:00:09,500\nToday we use Claude Code\nto build a small tool.\n"
).encode("utf-8")


def video_json(video_id: str, title: str) -> str:
    """yt-dlp's metadata line for one video (the fake prints it as given)."""
    return json.dumps({"id": video_id, "extractor_key": "Youtube", "title": title, "uploader": "A speaker",
                       "duration": 84.4, "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
                       "is_live": False})


def kept_names(home: Path) -> list[str]:
    folder = home / CAPTIONS_DIR
    return sorted(p.name for p in folder.iterdir() if p.name != CAPTIONS_MARKER) if folder.exists() else []


def test_captions_kept_and_row_records_result_before_run_removed(ctx, line, repo, home, monkeypatch):
    events = []
    real_keep, real_done = captions_store.keep_captions, line.done

    def keep(home_, filing_id, srt):
        events.append(("keep", filing_id, srt.read_bytes(), line.filed_today()))
        return real_keep(home_, filing_id, srt)

    def done(id, filed=None):
        events.append(("done", id, filed))
        return real_done(id, filed)

    monkeypatch.setattr(worker, "keep_captions", keep)
    monkeypatch.setattr(line, "done", done)
    line.add(LINK, "")
    assert work_one(ctx, lambda outcome: events.append(("finished", outcome))) is True
    assert [event[0] for event in events] == ["keep", "done", "finished"]  # the copy, then the row, then the window
    assert events[0][1:] == (1, DEFAULT_SRT, [])  # read from the engine's own file, with no filed row yet
    assert list((home / "runs").iterdir()) == []  # the run folder went only after the row was written (Task 18)
    assert (home / CAPTIONS_DIR / "1.srt").read_bytes() == DEFAULT_SRT  # the kept copy is what outlives it
    assert caption_file(home, 1) == home / CAPTIONS_DIR / "1.srt"
    [row] = line.filed_today()
    assert (row.rel, row.filing_id, row.captions) == (NOTE, 1, "kept")
    assert (events[1][2].filing_id, events[1][2].captions) == (1, "kept") and events[1][2] == row
    assert (events[2][1].filing_id, events[2][1].captions) == (1, "kept")  # the reply line hears the same two


def test_a_dropped_file_keeps_its_captions_the_same_way(ctx, line, repo, home, video_file):
    item = add_file(line, video_file)
    outcome = process(item, ctx)
    assert (outcome.kind, outcome.filing_id, outcome.captions) == ("filed", item.id, "kept")
    assert (home / CAPTIONS_DIR / f"{item.id}.srt").read_bytes() == DEFAULT_SRT
    assert caption_file(home, item.id) is not None


def test_a_dropped_files_row_carries_the_filing_id_and_the_result(ctx, line, repo, home, video_file):
    add_file(line, video_file)
    line.put_back(1)
    assert work_one(ctx, lambda outcome: None) is True
    [row] = line.filed_today()
    assert (row.rel, row.filing_id, row.captions) == (FILE_NOTE, 1, "kept")


def test_refiled_video_gets_its_own_captions(ctx, line, repo, home, monkeypatch):
    first = process(start(line), ctx)
    line.done(current(line).id)
    (repo / NOTE).unlink()  # the person deleted the note; the same video is shared again
    second_srt = "1\n00:00:00,000 --> 00:00:03,000\nSecond time round.\n"
    monkeypatch.setenv("FAKE_ENGINE_MODE", "text")
    monkeypatch.setenv("FAKE_ENGINE_SRT", second_srt)
    second = process(start(line), ctx)
    assert (first.filing_id, second.filing_id) == (1, 2) and first.captions == second.captions == "kept"
    folder = home / CAPTIONS_DIR
    assert (folder / "1.srt").read_bytes() == DEFAULT_SRT  # the first filing's file is untouched
    assert (folder / "2.srt").read_text(encoding="utf-8") == second_srt
    assert kept_names(home) == ["1.srt", "2.srt"]


def test_shared_safe_id_never_shares_captions(ctx, line, repo, home, monkeypatch):
    """Two videos whose ids differ only in a character the file name replaces ('a.b' and 'a_b') share a safe id, so a name
    made from the id would collide; the filing id never does."""
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_json("a.b", "First talk"))
    monkeypatch.setenv("FAKE_ENGINE_MODE", "text")
    monkeypatch.setenv("FAKE_ENGINE_SRT", "1\n00:00:00,000 --> 00:00:01,000\nFirst.\n")
    first = process(start(line, "https://www.youtube.com/watch?v=a.b"), ctx)
    line.done(current(line).id)
    monkeypatch.setenv("FAKE_YTDLP_JSON", video_json("a_b", "Second talk"))
    monkeypatch.setenv("FAKE_ENGINE_SRT", "1\n00:00:00,000 --> 00:00:01,000\nSecond.\n")
    second = process(start(line, "https://www.youtube.com/watch?v=a_b"), ctx)
    assert first.kind == second.kind == "filed" and first.note != second.note
    assert first.note.name.endswith("-a_b.md") and second.note.name.endswith("-a_b.md")  # the safe id is shared
    assert (first.filing_id, second.filing_id) == (1, 2)
    assert caption_file(home, 1).read_text(encoding="utf-8").endswith("First.\n")
    assert caption_file(home, 2).read_text(encoding="utf-8").endswith("Second.\n")


def test_failed_refile_never_offers_older_captions(ctx, line, repo, home, monkeypatch):
    line.add(LINK, "")
    assert work_one(ctx, lambda outcome: None) is True
    (repo / NOTE).unlink()
    real = captions_store.keep_captions
    monkeypatch.setattr(worker, "keep_captions", lambda home_, filing_id, srt: real(home_, filing_id,
                                                                                 srt.with_name("not-there.srt")))
    line.add(LINK, "")  # the same video again: a row of its own
    assert work_one(ctx, lambda outcome: None) is True
    newest, older = line.filed_today()
    assert (newest.filing_id, newest.captions) == (2, "failed") and (older.filing_id, older.captions) == (1, "kept")
    assert caption_file(home, 2) is None  # its own id has nothing, and never the older one's file in its place
    assert caption_file(home, 1) is not None and kept_names(home) == ["1.srt"]


def test_failed_copy_never_fails_the_link(ctx, line, repo, home, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("the store is broken")

    monkeypatch.setattr(worker, "keep_captions", explode)
    outcome = process(start(line), ctx)
    assert outcome == Outcome("filed", repo / NOTE, f"Filed {NOTE}", "A talk", "youtube", (), filing_id=1,
                              captions="failed")
    assert (repo / NOTE).is_file() and line.outbox_pending() != []  # the note is filed and waits for its commit


def test_a_copy_the_store_refuses_never_fails_the_link_and_the_row_says_failed(ctx, line, repo, home, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(home / CAPTIONS_DIR), str(outside)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("a junction could not be made here")
    line.add(LINK, "")
    assert work_one(ctx, lambda outcome: None) is True
    [row] = line.filed_today()
    assert (row.rel, row.filing_id, row.captions) == (NOTE, 1, "failed")
    assert list(outside.iterdir()) == []  # nothing was written through the junction
    assert (repo / NOTE).is_file() and line.snapshot().failed == []


def test_a_written_post_keeps_no_captions(ctx, line, repo, home, no_video):
    ctx, embed = x_ctx(ctx)
    line.add(X_LINK, "")
    outcomes = []
    assert work_one(ctx, outcomes.append) is True
    [outcome] = outcomes
    assert (outcome.kind, outcome.captions) == ("filed", "none")
    [row] = line.filed_today()
    assert (row.rel, row.captions) == (X_NOTE, "none")
    assert not (home / CAPTIONS_DIR).exists()  # no folder is made for a post


def test_a_duplicate_keeps_no_captions(ctx, line, repo, home):
    process(start(line), ctx)
    line.done(current(line).id)
    before = kept_names(home)
    outcome = process(start(line), ctx)
    assert (outcome.kind, outcome.filing_id, outcome.captions) == ("duplicate", None, "none")
    assert kept_names(home) == before == ["1.srt"]  # the second link added nothing


# ---- Task 24b, half 2: the short lines kept as ``short`` when they hold the long captions' speech ------------------------

from transcript_shelf.notetext import MAX_BYTES  # noqa: E402  (this section's own imports stay with it)

# The same speech as DEFAULT_SRT (what the fake engine's long captions say), cut into short lines and timed differently.
SHORT_TEXT = (
    "1\n00:00:00,000 --> 00:00:02,000\nHello and welcome.\n\n"
    "2\n00:00:04,000 --> 00:00:06,000\nToday we use Claude Code\nto build\n\n"
    "3\n00:00:06,000 --> 00:00:09,500\na small tool.\n"
)
SHORT_SRT = SHORT_TEXT.encode("utf-8")
SMALL_LIMIT = 400  # a small ``MAX_BYTES`` for the cases that need a file over it, in the worker and in the store alike
SAVE_LONG_TITLE = "Save long captions (about 30 seconds each)"


@pytest.fixture
def short_file(tmp_path, monkeypatch):
    """Make the fake engine write ``subtitles.srt`` with the given bytes, as the real helper does beside ``captions.srt``."""

    def make(data: bytes) -> Path:
        path = tmp_path / "short-made-by-the-test.srt"
        path.write_bytes(data)
        monkeypatch.setenv("FAKE_ENGINE_SHORT_FILE", str(path))
        return path

    return make


def test_the_frozen_names_of_the_helpers_files():
    assert worker.SUBTITLES_NAME == "subtitles.srt"
    assert worker.CAPTIONS_NAME == "captions.srt"


def test_a_valid_short_file_is_kept_as_the_filings_subtitles_and_the_row_says_short(ctx, line, repo, home, short_file):
    short_file(SHORT_SRT)
    line.add(LINK, "")
    outcomes = []
    assert work_one(ctx, outcomes.append) is True
    assert (outcomes[0].filing_id, outcomes[0].captions) == (1, "short")
    assert (home / CAPTIONS_DIR / "1.srt").read_bytes() == SHORT_SRT  # the short lines, not the long captions
    assert kept_names(home) == ["1.srt"]  # one file, no temporary file
    [row] = line.filed_today()
    assert (row.rel, row.filing_id, row.captions) == (NOTE, 1, "short")
    assert list((home / "runs").iterdir()) == []  # the run folder, long file and all, goes once the link is filed (Task 18)


def test_the_short_file_is_tried_first_with_the_check_and_the_long_one_only_when_it_is_not_kept(ctx, line, repo, home,
                                                                                               short_file, monkeypatch):
    calls = []
    real = captions_store.keep_captions

    def spy(home_, filing_id, srt, check=None):
        calls.append((srt.name, check is not None))
        return real(home_, filing_id, srt, check)

    monkeypatch.setattr(worker, "keep_captions", spy)
    short_file(SHORT_SRT)
    process(start(line), ctx)
    assert calls == [("subtitles.srt", True)]  # kept: the long file is not tried
    calls.clear()
    short_file(b"not subtitles at all")
    line.done(current(line).id)
    (repo / NOTE).unlink()
    process(start(line), ctx)
    assert calls == [("subtitles.srt", True), ("captions.srt", False)]  # refused: then the long one, with no check


def test_a_run_without_a_short_file_keeps_the_long_captions_as_before(ctx, line, repo, home, monkeypatch):
    calls = []
    real = captions_store.keep_captions

    def spy(home_, filing_id, srt, check=None):
        calls.append(srt.name)
        return real(home_, filing_id, srt, check)

    monkeypatch.setattr(worker, "keep_captions", spy)
    outcome = process(start(line), ctx)
    assert (outcome.captions, calls) == ("kept", ["captions.srt"])  # a missing file is not even asked about
    assert (home / CAPTIONS_DIR / "1.srt").read_bytes() == DEFAULT_SRT


def padded(text: str, size: int) -> bytes:
    """``text`` made exactly ``size`` bytes long with spaces at the end of its last line (white space the reader strips)."""
    data = text.encode("utf-8")
    assert len(data) <= size
    return data[:-1] + b" " * (size - len(data)) + data[-1:]


BAD_SHORT_FILES = {
    "over the limit": padded(SHORT_TEXT, SMALL_LIMIT + 1),
    "not UTF-8": SHORT_SRT.replace(b"small", b"sm\xffll"),
    "no cue at all": b"just some words\n",
    "empty": b"",
    "a block that is not a cue": SHORT_SRT + b"\nthis block is no cue\nnor is this one\n",
    "the last cue missing": SHORT_TEXT.split("\n\n3\n")[0].encode("utf-8") + b"\n",
    "a cue's words missing": SHORT_SRT.replace(b"a small tool.", b"a small"),
    "a word of a cue changed": SHORT_SRT.replace(b"Hello and welcome.", b"Hello and welcom."),
    "a cue too many": SHORT_SRT + b"\n4\n00:00:09,500 --> 00:00:10,000\nand more.\n",
}
GOOD_SHORT_FILES = {
    "exactly the limit": padded(SHORT_TEXT, SMALL_LIMIT),
    "other line breaks and spaces": SHORT_TEXT.replace("Hello and welcome.", "Hello\nand   welcome.").encode("utf-8"),
    "a byte order mark and Windows line ends": b"\xef\xbb\xbf" + SHORT_TEXT.replace("\n", "\r\n").encode("utf-8"),
}


@pytest.mark.parametrize("why", sorted(BAD_SHORT_FILES))
def test_a_short_file_that_fails_the_check_falls_back_to_the_long_captions_as_kept(ctx, line, repo, home, short_file,
                                                                                    monkeypatch, why):
    monkeypatch.setattr(worker, "MAX_BYTES", SMALL_LIMIT)
    monkeypatch.setattr(captions_store, "MAX_BYTES", SMALL_LIMIT)
    short_file(BAD_SHORT_FILES[why])
    outcome = process(start(line), ctx)
    assert outcome.captions == "kept", why
    assert (home / CAPTIONS_DIR / "1.srt").read_bytes() == DEFAULT_SRT  # the long file, exactly
    assert kept_names(home) == ["1.srt"]  # no temporary file of the refused short one
    assert (repo / NOTE).is_file() and line.snapshot().failed == []  # the note is filed whatever happened to the subtitles


@pytest.mark.parametrize("why", sorted(GOOD_SHORT_FILES))
def test_a_short_file_with_the_same_speech_is_kept_whatever_its_spacing(ctx, line, repo, home, short_file, monkeypatch,
                                                                         why):
    monkeypatch.setattr(worker, "MAX_BYTES", SMALL_LIMIT)
    monkeypatch.setattr(captions_store, "MAX_BYTES", SMALL_LIMIT)
    short_file(GOOD_SHORT_FILES[why])
    outcome = process(start(line), ctx)
    assert outcome.captions == "short", why
    assert (home / CAPTIONS_DIR / "1.srt").read_bytes() == GOOD_SHORT_FILES[why]


def test_the_check_by_itself_says_true_only_for_the_same_speech_within_the_limit(monkeypatch):
    """The worker's check on its own, apart from the store's bounded copy: each rule refuses by itself."""
    monkeypatch.setattr(worker, "MAX_BYTES", SMALL_LIMIT)
    check = worker._same_speech(long_cues())
    assert check(SHORT_SRT) is True
    assert check(GOOD_SHORT_FILES["exactly the limit"]) is True
    assert check(BAD_SHORT_FILES["over the limit"]) is False  # one byte over, though it is otherwise good
    for why in sorted(BAD_SHORT_FILES):
        assert check(BAD_SHORT_FILES[why]) is False, why
    assert check(SHORT_TEXT.encode("utf-16")) is False  # not UTF-8
    assert check("1\n00:00:00,000 --> 00:00:01,000\nHello and welcome.\n".encode("utf-8")) is False  # a cue missing


def test_the_cases_differ_from_a_good_file_by_one_thing_each():
    """The check on the two tables above: the over-limit file is the exactly-at-limit one plus a byte, and every bad case
    is a real change to the good file (so none of them could be passing for another reason)."""
    assert len(BAD_SHORT_FILES["over the limit"]) == len(GOOD_SHORT_FILES["exactly the limit"]) + 1 == SMALL_LIMIT + 1
    assert len(BAD_SHORT_FILES) == 9
    for why, data in BAD_SHORT_FILES.items():
        assert data != SHORT_SRT, why


def test_a_dropped_file_keeps_its_short_lines_and_checks_them_against_its_own_long_captions(ctx, line, repo, home,
                                                                                          video_file, short_file):
    short_file(SHORT_SRT)
    item = add_file(line, video_file)
    outcome = process(item, ctx)
    assert (outcome.kind, outcome.filing_id, outcome.captions) == ("filed", item.id, "short")
    assert (home / CAPTIONS_DIR / f"{item.id}.srt").read_bytes() == SHORT_SRT


def test_a_dropped_files_short_lines_with_other_words_are_refused_too(ctx, line, repo, home, video_file, short_file):
    short_file(SHORT_SRT.replace(b"a small tool.", b"a big tool."))
    item = add_file(line, video_file)
    outcome = process(item, ctx)
    assert outcome.captions == "kept"  # both places that keep captions pass the long cues to the check
    assert (home / CAPTIONS_DIR / f"{item.id}.srt").read_bytes() == DEFAULT_SRT


def test_a_store_that_raises_for_the_short_file_still_keeps_the_long_one(ctx, line, repo, home, short_file, monkeypatch):
    real = captions_store.keep_captions

    def explode_for_the_short_file(home_, filing_id, srt, check=None):
        if check is not None:
            raise RuntimeError("the store is broken")
        return real(home_, filing_id, srt)

    monkeypatch.setattr(worker, "keep_captions", explode_for_the_short_file)
    short_file(SHORT_SRT)
    outcome = process(start(line), ctx)
    assert outcome.captions == "kept" and (repo / NOTE).is_file()


def test_a_store_that_fails_for_both_files_records_failed(ctx, line, repo, home, short_file, monkeypatch):
    monkeypatch.setattr(worker, "keep_captions", lambda *args, **kwargs: "failed")
    short_file(SHORT_SRT)
    assert process(start(line), ctx).captions == "failed"


def prepared_engine_dir(home: Path, short: bytes | None) -> Path:
    """An engine folder as a run leaves it, with the long captions and (when given) a plain ``subtitles.srt``."""
    engine_dir = home / "runs" / "1-run" / "engine-1"
    engine_dir.mkdir(parents=True)
    (engine_dir / "captions.srt").write_bytes(DEFAULT_SRT)
    if short is not None:
        (engine_dir / "subtitles.srt").write_bytes(short)
    return engine_dir


def long_cues():
    from transcript_shelf.captions import parse_srt

    return parse_srt(DEFAULT_SRT.decode("utf-8"))


class FakeItem:
    id = 5


def test_a_short_file_that_is_a_link_is_never_followed_and_the_long_captions_are_kept(ctx, home, tmp_path, monkeypatch):
    engine_dir = prepared_engine_dir(home, None)
    real_short = tmp_path / "elsewhere.srt"
    real_short.write_bytes(SHORT_SRT)
    link = engine_dir / "subtitles.srt"
    try:
        os.symlink(real_short, link)
    except OSError:  # no right to make one here: a plain copy that is reported as a link, which the same refusal handles
        link.write_bytes(SHORT_SRT)
        real_islink = os.path.islink
        monkeypatch.setattr(captions_store.os.path, "islink", lambda path: Path(path) == link or real_islink(path))
    assert worker._keep_captions(ctx, FakeItem(), engine_dir, long_cues()) == "kept"
    assert (home / CAPTIONS_DIR / "5.srt").read_bytes() == DEFAULT_SRT
    assert kept_names(home) == ["5.srt"]


def test_the_same_short_file_as_a_plain_file_is_kept_so_the_link_was_the_reason(ctx, home):
    engine_dir = prepared_engine_dir(home, SHORT_SRT)
    assert worker._keep_captions(ctx, FakeItem(), engine_dir, long_cues()) == "short"
    assert (home / CAPTIONS_DIR / "5.srt").read_bytes() == SHORT_SRT


def test_a_run_folder_behind_a_junction_is_not_kept_from_at_all(ctx, home, tmp_path):
    real = tmp_path / "real-run"
    (real / "engine-1").mkdir(parents=True)
    (real / "engine-1" / "captions.srt").write_bytes(DEFAULT_SRT)
    (real / "engine-1" / "subtitles.srt").write_bytes(SHORT_SRT)
    runs = home / "runs"
    runs.mkdir()
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(runs / "1-run"), str(real)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("a junction could not be made here")
    assert worker._keep_captions(ctx, FakeItem(), runs / "1-run" / "engine-1", long_cues()) == "failed"
    assert not (home / CAPTIONS_DIR).exists() or kept_names(home) == []  # neither file was taken from behind the junction


# -- the two tests across the process boundary --------------------------------------------------------------------------


def test_a_run_stopped_between_the_two_renames_files_nothing(ctx, line, repo, home, short_file, monkeypatch):
    """The engine leaves ``subtitles.srt`` and ``captions.srt.part`` and exits non-zero: no note, no captions."""
    monkeypatch.setenv("FAKE_ENGINE_MODE", "between")
    short_file(SHORT_SRT)
    step, message = failure(process, start(line), ctx)
    assert step == "transcribe" and "exit code 1" in message
    assert repo_files(repo) == []  # no note
    assert not (home / CAPTIONS_DIR).exists()  # and no captions of either kind
    [run_dir] = list((home / "runs").iterdir())
    assert sorted(p.name for p in (run_dir / "engine-1").iterdir() if p.name != "engine.err") == [
        "captions.srt.part", "subtitles.srt"]  # the failed run's folder is kept, as today
    assert line.filed_today() == []


def write_big_short_file(path: Path, extra: int) -> None:
    """A valid short file of ``MAX_BYTES + extra`` bytes with the long captions' speech: its last line ends in spaces. It is
    written once, here."""
    path.write_bytes(padded(SHORT_TEXT, MAX_BYTES + extra))


@pytest.mark.parametrize("extra, recorded", [(1, "kept"), (0, "short")])
def test_end_to_end_a_short_file_one_byte_over_the_limit_files_as_kept_and_read_saves_the_long_file(
        ctx, line, repo, home, tmp_path, monkeypatch, qapp, extra, recorded):
    from transcript_shelf import theme
    from transcript_shelf.read_screen import ReadScreen

    theme.apply(qapp, "dark")
    big = tmp_path / "big-short.srt"
    write_big_short_file(big, extra)
    assert big.stat().st_size == MAX_BYTES + extra
    monkeypatch.setenv("FAKE_ENGINE_SHORT_FILE", str(big))
    line.add(LINK, "")
    outcomes = []
    assert work_one(ctx, outcomes.append) is True
    assert outcomes[0].captions == recorded
    [row] = line.filed_today()
    assert (row.rel, row.captions) == (NOTE, recorded)
    from transcript_shelf import savefile

    chosen = tmp_path / "chosen"
    chosen.mkdir()
    asked = []

    def save(parent, stem, extension, data, forbidden, *, title="", forbidden_dirs=frozenset()):
        """The real save, answered for at the file picker only: the person picks ``chosen\\mine``."""
        return savefile.save_as(parent, stem, extension, data, forbidden, title=title, forbidden_dirs=forbidden_dirs,
                                ask=lambda parent_, title_, name, ext: asked.append((title_, name, ext)) or str(chosen / "mine"),
                                confirm=lambda *a: False)

    screen = ReadScreen(repo, row.rel, home=home, filing_id=row.filing_id, captions=row.captions,
                        open_outside=lambda target: None, save=save)
    try:
        screen.saveSubsButton.click()
    finally:
        screen.close()
        screen.deleteLater()
    written = chosen / "mine.srt"
    assert [entry.name for entry in chosen.iterdir()] == ["mine.srt"]  # the destination is really there, and alone
    assert len(asked) == 1 and asked[0][2] == ".srt"
    if recorded == "kept":
        assert asked[0][0] == SAVE_LONG_TITLE
        assert written.read_bytes() == DEFAULT_SRT  # exactly the long file on disk, and not a byte of the big one
        assert (home / CAPTIONS_DIR / "1.srt").read_bytes() == DEFAULT_SRT
    else:
        assert asked[0][0] == "Save subtitles"  # the same file one byte smaller is the short one
        assert written.stat().st_size == MAX_BYTES and written.read_bytes() == (home / CAPTIONS_DIR / "1.srt").read_bytes()
    assert kept_names(home) == ["1.srt"]  # no temporary file of the big one


# ---- Task 18: a filed link's run folder goes once its row is written, a failed link's stays -----------------------------


@pytest.fixture
def removals(monkeypatch, line):
    """Each call the worker makes to ``remove_run`` (the real one still runs), with what the folder held and what the line
    already said at that moment: how many links were done, and the filed rows as ``(filing_id, captions)``."""
    seen = []
    real = worker.remove_run

    def spy(home, run_dir):
        folder = Path(run_dir) if run_dir else None
        files = sorted(p.name for p in folder.iterdir()) if folder is not None and folder.is_dir() else None
        seen.append({"run_dir": run_dir, "files": files, "done": line.snapshot().done,
                     "filed": list(line._conn().execute("SELECT filing_id, captions FROM filed"))})
        return real(home, run_dir)

    monkeypatch.setattr(worker, "remove_run", spy)
    return seen


def fail_in_the_engine(ctx, line, monkeypatch, url=LINK) -> Path:
    """A link that fails at transcribe, keeping its run folder (with the audio in it); returns that folder."""
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit7")
    line.add(url, "")
    assert work_one(ctx, lambda outcome: None) is True
    monkeypatch.delenv("FAKE_ENGINE_MODE")
    failed = line.snapshot().failed[-1]
    folder = Path(failed.run_dir)
    assert folder.is_dir() and Path(failed.audio).is_file()
    return folder


def test_filed_run_removed(ctx, line, repo, home, removals):
    line.add(LINK, "")
    finished = []
    assert work_one(ctx, finished.append) is True
    (call,) = removals
    assert "engine-1" in call["files"] and len(call["files"]) >= 2  # the audio and the engine's folder were there to remove
    assert call["done"] == 1 and call["filed"] == [(1, "kept")]  # the row, with its captions result, came first
    assert not Path(call["run_dir"]).exists() and runs_of(home) == []
    assert (repo / NOTE).is_file() and line.snapshot().done == 1 and [o.kind for o in finished] == ["filed"]
    assert [row.filing_id for row in line.filed_today()] == [1]  # the line's rows are not touched


def test_failed_run_kept(ctx, line, home, removals, monkeypatch):
    folder = fail_in_the_engine(ctx, line, monkeypatch)
    assert removals == [] and runs_of(home) == [folder]
    (failed,) = line.snapshot().failed
    assert line.retry(failed.id) is True
    assert work_one(ctx, lambda outcome: None) is True  # the retry files from the kept audio, and only then the folder goes
    assert [call["run_dir"] for call in removals] == [str(folder)] and not folder.exists()


def test_a_duplicates_run_folder_is_kept_and_no_other_is_touched(ctx, line, home, removals, monkeypatch):
    """A duplicate files no row, so no captions result is recorded for its folder: only a filed link's folder goes at once
    (the sweep takes the other after 7 days if no link refers to it)."""
    kept = fail_in_the_engine(ctx, line, monkeypatch)
    line.add("https://youtu.be/abc123?si=x", "")  # the same video, from another link: this one files it
    assert work_one(ctx, lambda outcome: None) is True
    assert len(removals) == 1 and kept.is_dir() and runs_of(home) == [kept]  # the filed link's folder went, the failed one's did not
    (failed,) = line.snapshot().failed
    assert line.retry(failed.id) is True
    finished = []
    assert work_one(ctx, finished.append) is True
    assert [o.kind for o in finished] == ["duplicate"]
    assert len(removals) == 1 and runs_of(home) == [kept] and (kept / "engine-1").is_dir()  # nothing more was removed
    assert line.snapshot().done == 2


def test_a_deleted_outcomes_run_folder_is_kept(ctx, line, repo, home, removals, monkeypatch):
    kept = fail_in_the_engine(ctx, line, monkeypatch)
    _write_deleted(repo, [_DELETED_ENTRY])  # the video is now on the deleted list
    (failed,) = line.snapshot().failed
    assert line.retry(failed.id) is True
    finished = []
    assert work_one(ctx, finished.append) is True
    assert [o.kind for o in finished] == ["deleted"]
    assert removals == [] and kept.is_dir() and (kept / "engine-1").is_dir() and line.snapshot().done == 1


class _Stopped(BaseException):
    """The tool stopped (not an ``Exception``: nothing in the worker catches it)."""


def test_a_stop_before_the_captions_are_copied_leaves_the_folder_to_the_recovered_duplicate(ctx, line, repo, home,
                                                                                            removals, monkeypatch):
    """The note is written, then the tool stops before its captions are copied. After recovery the link finds its own note and
    ends as a duplicate; the engine's captions in the run folder are still the only copy, so the folder must stay."""
    stopped = []

    def stop(*args, **kwargs):
        stopped.append(True)
        raise _Stopped()

    monkeypatch.setattr(worker, "keep_captions", stop)
    line.add(LINK, "")
    with pytest.raises(_Stopped):
        work_one(ctx, lambda outcome: None)
    assert stopped and (repo / NOTE).is_file() and line.snapshot().done == 0
    (folder,) = runs_of(home)
    line.recover()  # the next start: the link is back in the line
    finished = []
    assert work_one(ctx, finished.append) is True
    assert [o.kind for o in finished] == ["duplicate"] and line.snapshot().done == 1
    assert removals == [] and (folder / "engine-1" / "captions.srt").is_file()  # the engine's captions, and the audio, are still there
    assert any(path.suffix == ".mp3" for path in folder.iterdir())


def test_the_unfinished_folder_of_a_retry_is_never_deleted_through_a_junctioned_runs_folder(ctx, line, home, tmp_path):
    """``runs`` is a junction to a folder outside the working folder, which holds the folder the row records. The retry that
    replaces an unfinished run folder goes through the guarded removal, which refuses a ``runs`` that is a link."""
    outside = tmp_path / "outside"
    old = outside / "1-20261101-100000"
    old.mkdir(parents=True)
    (old / "sentinel.txt").write_text("not yours to delete")
    make_junction(home / "runs", outside)
    item = start(line)
    line.set_run_dir(item.id, str(home / "runs" / old.name))  # recorded, with no finished download: the retry replaces it
    process(current(line), ctx)
    assert (old / "sentinel.txt").read_text() == "not yours to delete"


def test_a_dropped_files_copy_goes_and_the_file_itself_is_never_touched(ctx, line, repo, home, removals, video_file):
    before = fingerprint(video_file)
    line.add("", "", source="file", file_path=str(video_file), file_id=FILE_ID)
    finished = []
    assert work_one(ctx, finished.append) is True and [o.kind for o in finished] == ["filed"]
    (call,) = removals
    assert any(name.startswith("file-copy") for name in call["files"]) and runs_of(home) == []
    assert fingerprint(video_file) == before


def test_the_run_folder_is_still_there_if_done_raises(ctx, line, home, removals, monkeypatch):
    import sqlite3

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    line.add(LINK, "")
    monkeypatch.setattr(line, "done", broken)
    with pytest.raises(sqlite3.OperationalError):
        work_one(ctx, lambda outcome: None)
    (folder,) = runs_of(home)
    assert removals == [] and (folder / "engine-1").is_dir()  # the note is written but the row is not: the folder stays
    assert line.snapshot().done == 0


def test_nothing_is_removed_when_the_app_is_quitting(ctx, line, home, removals):
    quitting = threading.Event()
    stopping = replace(ctx, quitting=quitting, on_step=lambda step, seconds: quitting.set() if step == "write" else None)
    line.add(LINK, "")
    assert work_one(stopping, lambda outcome: None) is False  # the quit came while the link was in hand
    (folder,) = runs_of(home)
    assert removals == [] and (folder / "engine-1").is_dir() and line.snapshot().done == 0


@pytest.mark.parametrize("how", ["raises", "leaves it"])
def test_a_removal_that_fails_does_not_fail_the_link(ctx, line, home, monkeypatch, how):
    if how == "raises":
        def broken(home, run_dir):
            raise OSError("access denied")

        monkeypatch.setattr(worker, "remove_run", broken)
    else:  # a file in use: the folder cannot go and ``remove_run`` says so (its answer is not raised)
        monkeypatch.setattr(worker.shutil, "rmtree", lambda path, *args, **kwargs: None)
    line.add(LINK, "")
    finished = []
    assert work_one(ctx, finished.append) is True
    assert [o.kind for o in finished] == ["filed"] and line.snapshot().done == 1 and line.snapshot().failed == []
    assert len(runs_of(home)) == 1  # left for the sweep at the next start


def test_the_run_folder_comes_back_from_done_and_the_queue_is_not_read_for_it(ctx, line, home, monkeypatch):
    asked = []
    real = line.snapshot
    monkeypatch.setattr(line, "snapshot", lambda: asked.append(True) or real())
    line.add(LINK, "")
    line.add("https://youtu.be/other1", "")  # a longer line costs the filing of the first nothing extra
    assert work_one(ctx, lambda outcome: None) is True
    assert asked == [] and len(runs_of(home)) == 0


def test_the_run_folder_is_taken_from_the_line_not_from_the_item_taken_before_the_download(ctx, line, home, removals):
    """The link's row got its folder while it was running; the copy handed to the worker at the take has none."""
    line.add(LINK, "")
    taken = line.next()
    assert taken.run_dir is None
    line.put_back(taken.id)
    assert work_one(ctx, lambda outcome: None) is True
    assert len(removals) == 1 and removals[0]["run_dir"] is not None and runs_of(home) == []
