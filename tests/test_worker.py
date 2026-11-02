"""The worker: one link from the line to a checked note in the transcripts repo, with fake yt-dlp, Buzz,
FFprobe and checker. The failure tests also prove what a failure leaves behind: the audio kept, the repo untouched."""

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

import transcript_rules
from study_transcriber import worker
from study_transcriber.download import StepFailed
from study_transcriber.line import FAILED
from study_transcriber.linestore import LineStore
from study_transcriber.note import note_rel
from study_transcriber.settings import Settings
from study_transcriber.startup import Tools
from study_transcriber.worker import Context, Outcome, process, work_one, worker_loop

FAKES = Path(__file__).parent / "fakes"
TODAY = date(2026, 11, 2)
LINK = "https://www.youtube.com/watch?v=abc123"
NOTE = "youtube/2026-11-02-a-talk-abc123.md"
LIVE = "This is a live stream; paste it again once it has ended."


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
    return path


@pytest.fixture
def settings(tmp_path, home, repo):
    return Settings(hub=tmp_path / "hub", hub_python=tmp_path / "hub" / "python.exe", transcripts=repo,
                    transcripts_remote="", buzz=tmp_path / "Buzz.exe", ytdlp=tmp_path / "yt-dlp.exe",
                    model_size="small", word_list="Claude Code.", home=home)


@pytest.fixture
def tools():
    return Tools(ytdlp=[sys.executable, str(FAKES / "fake_ytdlp.py")],
                 buzz=[sys.executable, str(FAKES / "fake_buzz.py")],
                 ffprobe=[sys.executable, str(FAKES / "fake_ffprobe.py")],
                 hub_python=[sys.executable, str(FAKES / "fake_checker.py")])


@pytest.fixture
def line(home):
    store = LineStore(home / "line.db")
    yield store
    store.close()


@pytest.fixture
def steps():
    return []


@pytest.fixture
def ctx(settings, tools, line, steps):
    return Context(settings, tools, line, lambda: TODAY, lambda step, seconds: steps.append((step, seconds)))


@pytest.fixture
def ytdlp_calls(tmp_path, monkeypatch):
    log = tmp_path / "ytdlp.log"
    monkeypatch.setenv("FAKE_YTDLP_LOG", str(log))
    return lambda: [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.fixture
def buzz_calls(tmp_path, monkeypatch):
    log = tmp_path / "buzz.log"
    monkeypatch.setenv("FAKE_BUZZ_LOG", str(log))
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
    """Everything in the repo outside .git, as relative paths."""
    return sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*") if ".git" not in p.relative_to(repo).parts
                  and p.is_file())


def front_matter(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")[4:].partition("\n---\n")[0])


# -- one link, start to finish -------------------------------------------------------------------


def test_success_writes_one_note(ctx, line, repo, home):
    item = start(line, topic="Python, n8n")
    outcome = process(item, ctx)
    assert outcome == Outcome("filed", repo / NOTE, f"Filed {NOTE}")
    assert repo_files(repo) == [NOTE]
    meta = front_matter(repo / NOTE)
    assert transcript_rules.check(meta) == []
    assert meta["video_id"] == "abc123" and meta["tags"] == ["python", "n8n"] and meta["duration_seconds"] == 84
    text = (repo / NOTE).read_text(encoding="utf-8")
    assert "Hello and welcome." in text and "to build a small tool." in text
    saved = current(line)
    run_dir = Path(saved.run_dir)
    assert run_dir.parent == home / "runs" and saved.audio and Path(saved.audio).parent == run_dir
    assert Path(saved.audio).is_file()


def test_the_note_is_checked_as_it_will_be_filed(ctx, line, repo, tools, tmp_path, monkeypatch):
    log = tmp_path / "checker.log"
    monkeypatch.setenv("FAKE_CHECKER_LOG", str(log))
    process(start(line), ctx)
    (call,) = [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()]
    assert call["argv"][1:] == ["--root", str(repo), NOTE]
    assert call["text"] == (repo / NOTE).read_text(encoding="utf-8")


def test_duplicate_skips_download(ctx, line, repo, ytdlp_calls, buzz_calls):
    process(start(line), ctx)
    before = (repo / NOTE).read_bytes()
    line.done(current(line).id)
    ytdlp_calls_before = len(ytdlp_calls())
    outcome = process(start(line, "https://youtu.be/abc123?si=x"), ctx)
    assert outcome == Outcome("duplicate", repo / NOTE, f"Already filed as {NOTE}")
    new_calls = ytdlp_calls()[ytdlp_calls_before:]
    assert len(new_calls) == 1 and "-j" in new_calls[0]  # only the metadata call
    assert len(buzz_calls()) == 1 and (repo / NOTE).read_bytes() == before and repo_files(repo) == [NOTE]


def test_download_failure_leaves_hub_untouched(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    step, message = failure(process, start(line), ctx)
    assert step == "download" and "Could not download" in message
    assert repo_files(repo) == []


def test_buzz_failure_keeps_audio(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_BUZZ_MODE", "fail")
    step, message = failure(process, start(line), ctx)
    saved = current(line)
    assert step == "transcribe" and saved.audio in message
    assert Path(saved.audio).is_file() and repo_files(repo) == []


def test_checker_rejection_not_written(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_CHECKER_MODE", "problems")
    monkeypatch.setenv("FAKE_CHECKER_LINES", f"{NOTE}: summary is required|{NOTE}: url must start with http")
    step, message = failure(process, start(line), ctx)
    assert (step, message) == ("check", f"{NOTE}: summary is required")
    assert Path(current(line).audio).is_file() and repo_files(repo) == []


def test_checker_that_cannot_run_blocks_the_note(ctx, line, repo, monkeypatch):
    monkeypatch.setenv("FAKE_CHECKER_MODE", "usage")
    step, message = failure(process, start(line), ctx)
    assert step == "check" and "could not run" in message and repo_files(repo) == []


def test_taken_name_never_replaced(ctx, line, repo):
    taken = repo / NOTE
    taken.parent.mkdir()
    taken.write_bytes(b"not a note of this tool, no front matter\n")  # so the duplicate check does not see it
    step, message = failure(process, start(line), ctx)
    assert step == "write" and NOTE in message
    assert taken.read_bytes() == b"not a note of this tool, no front matter\n"
    assert repo_files(repo) == [NOTE]  # no temporary file left behind


def test_hub_missing_fails_before_download(ctx, line, settings, ytdlp_calls, tmp_path):
    gone = tmp_path / "no-such-repo"
    ctx = replace(ctx, settings=replace(settings, transcripts=gone))
    step, message = failure(process, start(line), ctx)
    assert step == "download" and "transcripts folder" in message and str(gone) in message
    assert ytdlp_calls() == []


def test_unwritable_hub_fails_before_download(ctx, line, repo, ytdlp_calls):
    (repo / f".write-probe-{os.getpid()}").mkdir()  # the probe file cannot be created over a folder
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


def test_each_step_is_saved_on_the_item(ctx, line, steps, monkeypatch):
    seen = []
    ctx = replace(ctx, on_step=lambda step, seconds: seen.append((step, current(line).step)))
    process(start(line), ctx)
    assert seen == [("download", "download"), ("transcribe", "transcribe"), ("check", "check"), ("write", "write")]


def test_retry_reuses_kept_audio(ctx, line, repo, monkeypatch, ytdlp_calls, buzz_calls):
    monkeypatch.setenv("FAKE_BUZZ_MODE", "fail")
    item = start(line)
    failure(process, item, ctx)
    first = current(line)
    line.fail(first.id, "transcribe", "x")
    assert line.add(LINK, "") == "requeued"
    monkeypatch.setenv("FAKE_BUZZ_MODE", "fail")
    failure(process, line.next(), ctx)  # a second transcription failure
    second = current(line)
    assert second.run_dir == first.run_dir and second.audio == first.audio and Path(second.audio).is_file()
    assert len(downloads(ytdlp_calls())) == 1  # the second attempt did not download again
    assert len(metadata_calls(ytdlp_calls())) == 2
    line.fail(second.id, "transcribe", "x")
    line.add(LINK, "")
    monkeypatch.setenv("FAKE_BUZZ_MODE", "ok")
    process(line.next(), ctx)  # the third attempt works with the kept audio
    assert len(downloads(ytdlp_calls())) == 1 and repo_files(repo) == [NOTE]
    assert [Path(c["argv"][c["argv"].index("-d") + 1]).name for c in buzz_calls()] == ["buzz-1", "buzz-2", "buzz-3"]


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
    line.add(LINK, "")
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


@pytest.mark.parametrize("mode", ["none", "two", "empty", "badbytes", "text"])
def test_caption_failures_keep_audio_through_the_pipeline(ctx, line, repo, monkeypatch, mode):
    monkeypatch.setenv("FAKE_BUZZ_MODE", mode)
    monkeypatch.setenv("FAKE_BUZZ_SRT", "this is not a caption file")
    step, message = failure(process, start(line), ctx)
    saved = current(line)
    assert step == "transcribe" and Path(saved.audio).is_file()
    assert repo_files(repo) == []


def test_retry_uses_a_fresh_buzz_folder(ctx, line, repo, monkeypatch, buzz_calls):
    monkeypatch.setenv("FAKE_BUZZ_MODE", "none")
    failure(process, start(line), ctx)
    saved = current(line)
    stale = Path(saved.run_dir) / "buzz-1"
    stale.mkdir(exist_ok=True)
    (stale / "old.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nSTALE WORDS\n", encoding="utf-8")
    line.fail(saved.id, "transcribe", "x")
    line.add(LINK, "")
    monkeypatch.setenv("FAKE_BUZZ_MODE", "ok")
    process(line.next(), ctx)
    text = (repo / NOTE).read_text(encoding="utf-8")
    assert "STALE WORDS" not in text and "Hello and welcome." in text
    assert Path(buzz_calls()[-1]["argv"][buzz_calls()[-1]["argv"].index("-d") + 1]).name == "buzz-2"


def test_a_bug_in_a_step_fails_that_link_with_its_step(ctx, line, monkeypatch):
    def boom(*args):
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
    assert finished == [Outcome("filed", repo / NOTE, f"Filed {NOTE}")]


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


def test_link_added_while_buzz_runs_goes_next(ctx, line, repo, tmp_path, monkeypatch, buzz_calls):
    started, release = tmp_path / "buzz-started", tmp_path / "buzz-release"
    monkeypatch.setenv("FAKE_YTDLP_ID_FROM_URL", "1")
    monkeypatch.setenv("FAKE_BUZZ_STARTED", str(started))
    monkeypatch.setenv("FAKE_BUZZ_WAIT_FOR", str(release))
    line.add("https://example.com/v/first", "")
    finish = run_worker(ctx)
    wait_for(started.exists)  # Buzz is working on the first link
    assert line.add("https://example.com/v/second", "") == "added"  # the line takes links while Buzz runs
    assert line.add("https://example.com/v/third", "") == "added"
    snap = line.snapshot()
    assert snap.current.url.endswith("/first") and [i.url.rsplit("/", 1)[1] for i in snap.waiting] == ["second", "third"]
    release.write_text("go")
    wait_for(lambda: line.snapshot().done == 3)
    finish()
    stems = [Path(c["argv"][-1]).stem for c in buzz_calls()]
    assert [s.split("-", 1)[1] for s in stems] == ["first", "second", "third"]  # in the order they were added
