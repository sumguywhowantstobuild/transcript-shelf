"""The first-setup logic (Task 16, half 1): the steps' checks, the engine setup on its own thread, the transcripts folder
step in both modes, the backup's test push, the shortcuts, Make it a study library and the live mode the worker follows.

Real git runs on temporary folders with a test identity and settings kept in a temporary global config (never the
person's); the network, the engine and the graphics card are fakes; the shortcuts are made by a real PowerShell, but only
into temporary folders. Nothing here touches the real working folder, the real Start menu or desktop, or the real key."""

import builtins
import json
import os
import subprocess
import sys
import threading
import time
import wave
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from transcript_shelf import captions, engine_setup, net, repo, resources, worker
from transcript_shelf import setup_steps as steps
from transcript_shelf.captions import Cue, EngineUnusable
from transcript_shelf.download import StepFailed, VideoInfo
from transcript_shelf.engine_setup import SetupResult, SetupStep
from transcript_shelf.gate import ALREADY_CHANGING, LINK_RUNNING, WorkerGate
from transcript_shelf.line import FiledNote, MemoryLine
from transcript_shelf.linestore import LineStore
from transcript_shelf.note import note_rel, render_note
from transcript_shelf.paragraphs import Paragraph
from transcript_shelf.proc import Result, run
from transcript_shelf.setup_steps import LibraryPreview, StepResult
from transcript_shelf.settings import LiveSettings, Settings, load_settings

TODAY = date(2026, 11, 20)
NEW_LIBRARY = "Folder ready. No backup yet: you can add one in Settings."


def wait_until(condition, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


# ---- fixtures ------------------------------------------------------------------------------------------------------

@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    return path


@pytest.fixture
def settings(tmp_path, home):
    return Settings(transcripts=tmp_path / "transcripts", transcripts_remote="", engine=home / "engine",
                    ytdlp=home / "yt-dlp.exe", word_list="Claude Code.", home=home, keep_as="folder")


@pytest.fixture
def git_env(tmp_path, monkeypatch):
    """A global git config of the test's own (no identity, no signing, no hooks, a default branch that is not ``main``), no
    system config and no identity from the environment: so the person's setup never decides what a test sees."""
    config = tmp_path / "gitconfig"
    config.write_text("[commit]\n\tgpgsign = false\n[core]\n\tautocrlf = false\n\thooksPath = "
                      + (tmp_path / "no-hooks").as_posix() + "\n[init]\n\tdefaultBranch = master\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
        monkeypatch.delenv(name, raising=False)
    return config


def give_identity(config: Path, name: str = "Test Person", email: str = "person@example.invalid") -> None:
    with config.open("a", encoding="utf-8") as out:
        out.write(f"[user]\n\tname = {name}\n\temail = {email}\n")


@pytest.fixture
def with_identity(git_env):
    give_identity(git_env)
    return git_env


def git(folder, *args, check=True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=check)


def tracked(folder) -> list[str]:
    return sorted(git(folder, "ls-files").stdout.split())


def subjects(folder) -> list[str]:
    return git(folder, "log", "--format=%s").stdout.splitlines()


class Spy:
    """Records every git call and passes it on to the real ``run`` unless ``handler`` answers (or raises)."""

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

    def words(self, name: str) -> list[list[str]]:
        return [call for call in self.calls if name in call]


class NoGit:
    """A git that must never be called."""

    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        return Result(0, "", "")


class Crash(BaseException):
    """The process dying at a chosen moment: not an Exception, so no failure path (and no clean-up) runs."""


def shipped(stored: str) -> bytes:
    return resources.path(f"scaffold/{stored}").read_bytes()


def info(platform="youtube", video_id="abc123", title="A talk", url="https://www.youtube.com/watch?v=abc123"):
    return VideoInfo(platform, video_id, title, "Someone", 60, url, False)


def write_note(folder: Path, platform="youtube", video_id="abc123", title="A talk",
               url="https://www.youtube.com/watch?v=abc123") -> str:
    video = info(platform, video_id, title, url)
    rel = note_rel(video, TODAY)
    text = render_note(video, ["ai"], [Paragraph(0.0, "Hello there.")], TODAY, url)
    (folder / platform).mkdir(parents=True, exist_ok=True)
    (folder / rel).write_text(text, encoding="utf-8", newline="")
    return rel


def make_folder(path: Path) -> Path:
    """A transcripts folder as the folder step leaves it: the marker and the folder README."""
    path.mkdir(parents=True, exist_ok=True)
    for stored, target in resources.FOLDER_SCAFFOLD.items():
        (path / target).write_bytes(shipped(stored))
    return path


def make_dir_link(link: Path, target: Path) -> None:
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("a junction could not be made here")
    assert os.path.isjunction(link)


def snapshot(folder: Path, with_git: bool = True) -> dict[str, bytes | None]:
    """Every file and folder under ``folder`` (and what each file holds), to prove nothing was changed."""
    found: dict[str, bytes | None] = {}
    for root, dirs, files in os.walk(folder):
        if not with_git and ".git" in dirs:
            dirs.remove(".git")
        for name in dirs:
            found[os.path.relpath(Path(root) / name, folder)] = None
        for name in files:
            found[os.path.relpath(Path(root) / name, folder)] = (Path(root) / name).read_bytes()
    assert found, "nothing to compare: an empty snapshot equals every other empty snapshot"
    return found


# ---- the steps and their marks -------------------------------------------------------------------------------------

def test_the_steps_and_their_names():
    assert steps.STEPS == ("programs", "engine", "folder", "phone", "shortcut", "test")
    assert steps.REQUIRED_STEPS == ("programs", "engine", "folder")  # Try one link is recommended, not needed (Task 16b)
    assert (steps.SETUP_DONE_KEY, steps.MARKS_KEY, steps.TEST_ITEM_KEY) == ("setup_done", "setup_marks", "setup_test_item")
    assert steps.CONVERSION_RECORD == "library-conversion.json"
    assert steps.CONVERSION_ID_FILE == "study-transcriber-conversion"


def test_finish_needs_three_steps_and_never_the_test_link():
    everything = {"programs": True, "engine": True, "folder": True}
    assert steps.can_finish(everything) == (True, [])
    assert steps.can_finish({**everything, "test": True}) == (True, [])
    assert steps.can_finish({**everything, "test": False}) == (True, [])  # Try one link is recommended, never needed
    assert steps.can_finish({**everything, "phone": False, "shortcut": False}) == (True, [])  # optional ones never hold it
    words = {"programs": "Programs", "engine": "Speech engine", "folder": "Transcripts folder"}
    for step, name in words.items():
        assert steps.can_finish({**everything, step: False}) == (False, [name])
    assert steps.can_finish({}) == (False, ["Programs", "Speech engine", "Transcripts folder"])
    assert steps.can_finish({"programs": True, "folder": True}) == (False, ["Speech engine"])
    assert "Try one link" not in steps.can_finish({"test": False})[1]


def test_marks_round_trip_and_an_unknown_mark_is_refused(line):
    assert steps.marks(line) == set()
    steps.add_mark(line, "mode")
    steps.add_mark(line, "test")
    steps.add_mark(line, "mode")  # twice is once
    assert steps.marks(line) == {"mode", "test"}
    steps.add_mark(line, "phone-later")
    steps.add_mark(line, "shortcut")
    assert steps.marks(line) == {"mode", "test", "phone-later", "shortcut"}
    for bad in ("", "folder", "mode,test", "x"):
        with pytest.raises(ValueError):
            steps.add_mark(line, bad)
    assert steps.marks(line) == {"mode", "test", "phone-later", "shortcut"}


def test_an_unknown_mark_in_the_stored_list_is_ignored(line):
    line.meta_set(steps.MARKS_KEY, "mode,not-a-mark,,test")
    assert steps.marks(line) == {"mode", "test"}


def add_filed_row(line) -> None:
    line.add("https://www.youtube.com/watch?v=abc123", "")
    item = line.next()
    line.done(item.id, FiledNote("youtube/2026-11-20-a-talk-abc123.md", "A talk", "youtube", (), time.time()))
    assert line.filed_since(0) == 1  # (counted: the row is really there)


def test_working_install_skips_setup(line):
    assert steps.needs_setup(line, start_held=True) is True  # nothing filed, a start check holds: shown
    assert line.meta_get(steps.SETUP_DONE_KEY) is None
    add_filed_row(line)
    assert steps.needs_setup(line, start_held=True) is False  # a line with a filed note: a working install
    assert line.meta_get(steps.SETUP_DONE_KEY) == "1"


def test_setup_is_skipped_when_every_start_check_passes(line):
    assert steps.needs_setup(line, start_held=False) is False
    assert line.meta_get(steps.SETUP_DONE_KEY) == "1"


def test_setup_done_stays_done(line):
    steps.finish(line)
    assert line.meta_get(steps.SETUP_DONE_KEY) == "1"
    assert steps.needs_setup(line, start_held=True) is False  # a start problem later never sends it through again


def test_save_values_writes_with_a_fresh_stamp(home):
    assert steps.save_values(home, {"KEEP_AS": "folder"}) is None
    (home / "settings.env").write_text((home / "settings.env").read_text() + "# a hand edit\n", encoding="utf-8")
    assert steps.save_values(home, {"ENGINE_DEVICE": "cpu"}) is None  # the stamp is read just before: a hand edit is no clash
    text = (home / "settings.env").read_text()
    assert "KEEP_AS=folder" in text and "ENGINE_DEVICE=cpu" in text and "# a hand edit" in text


def test_save_values_says_so_when_it_cannot_write(home):
    (home / "settings.env").mkdir()  # a folder where the file should be: the file can be neither read nor replaced
    assert steps.save_values(home, {"KEEP_AS": "folder"}) == (
        "The settings file could not be written, so nothing was saved.")
    (home / "settings.env").rmdir()
    assert steps.save_values(home, {"NOT_A_SETTING": "x"}) == (
        "The settings file could not be written, so nothing was saved.")
    assert not (home / "settings.env").exists()


# ---- Programs ------------------------------------------------------------------------------------------------------

def test_program_rows_words_and_winget_ids(settings):
    def found(*names):
        return lambda name: f"C:\\tools\\{name}.exe" if name in names else None

    rows = steps.program_rows(settings, "library", found("ffmpeg", "ffprobe", "git", "deno"))
    assert [(row.name, row.required, row.why, row.winget) for row in rows] == [
        ("FFmpeg and FFprobe", True, "Read the sound out of each video.", "Gyan.FFmpeg"),
        ("yt-dlp", True, "Downloads the video from its site.", None),
        ("Git", True, "Keeps the history of your notes, and the backup.", "Git.Git"),
        ("Deno", False, "Lets the downloader open YouTube videos. Other sites work without it.", "DenoLand.Deno"),
    ]
    assert [row.found for row in rows] == [True, False, True, True]  # yt-dlp is not at its path and not on PATH
    assert steps.programs_done(rows) is False
    settings.ytdlp.write_bytes(b"x")
    rows = steps.program_rows(settings, "library", found("ffmpeg", "ffprobe", "git"))
    assert [row.found for row in rows] == [True, True, True, False] and steps.programs_done(rows) is True  # Deno: optional


def test_ffmpeg_needs_ffprobe_too_and_git_only_matters_for_a_library(settings):
    settings.ytdlp.write_bytes(b"x")
    only_ffmpeg = steps.program_rows(settings, "folder", lambda name: "x" if name == "ffmpeg" else None)
    assert only_ffmpeg[0].found is False and steps.programs_done(only_ffmpeg) is False
    nothing_but_the_basics = lambda name: "x" if name in ("ffmpeg", "ffprobe") else None  # noqa: E731
    folder_rows = steps.program_rows(settings, "folder", nothing_but_the_basics)
    library_rows = steps.program_rows(settings, "library", nothing_but_the_basics)
    assert [row.required for row in folder_rows] == [True, True, False, False]
    assert steps.programs_done(folder_rows) is True  # no Git, and still done: it is for a library only
    assert [row.required for row in library_rows] == [True, True, True, False]
    assert steps.programs_done(library_rows) is False  # the same machine, a library: Git is missing


def test_yt_dlp_on_the_path_counts(settings):
    rows = steps.program_rows(settings, "folder", lambda name: "found" if name in ("ffmpeg", "ffprobe", str(settings.ytdlp))
                              else None)
    assert rows[1].found is True


# ---- yt-dlp, checked against its sums ------------------------------------------------------------------------------

EXE = b"MZ not really yt-dlp " * 50


def sums_text(digest: str, name: str = "yt-dlp.exe") -> bytes:
    other = "0" * 64
    return (f"{other}  yt-dlp\n{digest}  {name}\n{other}  yt-dlp_x86.exe\n").encode()


class FakeFetch:
    """Stands in for ``net.download_to_file``: writes what it was told for each address, and records the call."""

    def __init__(self, files: dict[str, bytes | Exception]):
        self.files = files
        self.calls: list[tuple[str, Path]] = []

    def __call__(self, url, dest, on_bytes=None, max_bytes=None, **more):
        self.calls.append((url, Path(dest)))
        answer = self.files[url]
        if isinstance(answer, Exception):
            raise answer
        Path(dest).write_bytes(answer)
        if on_bytes is not None:
            on_bytes(len(answer))


def digest_of(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def test_ytdlp_checked_against_sums(home):
    target = home / "yt-dlp.exe"
    fetch = FakeFetch({steps.YTDLP_URL: EXE, steps.YTDLP_SUMS_URL: sums_text(digest_of(EXE))})
    seen: list[int] = []
    result = steps.fetch_ytdlp(home, target, fetch=fetch, on_bytes=seen.append)
    assert result.ok and target.read_bytes() == EXE
    assert [url for url, _ in fetch.calls] == [steps.YTDLP_URL, steps.YTDLP_SUMS_URL]  # both were fetched (counted)
    assert all(dest.parent == target.parent and dest != target for _, dest in fetch.calls)  # staged beside the target
    assert seen == [len(EXE)]  # the byte count is the program's, not the sums file's
    assert [path.name for path in home.iterdir()] == ["yt-dlp.exe"]  # no staging file is left


MISMATCH = "A file didn't match its fingerprint. It was deleted, nothing was installed. Try again; if it happens twice, report it."
NOT_DOWNLOADED = "yt-dlp could not be downloaded. Check the internet connection and try again."


@pytest.mark.parametrize("sums", [
    sums_text(digest_of(b"some other file")),  # a different fingerprint
    sums_text(digest_of(EXE), name="yt-dlp"),  # a line, but not for this file
    b"",  # no line at all
    b"\xff\xfe not text",
    sums_text(digest_of(EXE)) + (digest_of(b"x") + "  yt-dlp.exe\n").encode(),  # two lines for the file that disagree
], ids=["other digest", "other file's line", "empty", "not text", "two lines"])
def test_ytdlp_that_does_not_match_is_deleted_and_not_installed(home, sums):
    target = home / "yt-dlp.exe"
    fetch = FakeFetch({steps.YTDLP_URL: EXE, steps.YTDLP_SUMS_URL: sums})
    result = steps.fetch_ytdlp(home, target, fetch=fetch)
    assert result == StepResult(False, MISMATCH)
    assert len(fetch.calls) == 2 and not target.exists()
    assert list(home.iterdir()) == []  # only what this call made was removed, and all of it


# Three lines of the real SHA2-256SUMS of yt-dlp's latest release, read on 2026-11-27 (two spaces, LF, no star).
REAL_SUMS = (b"e8665ed64d6b9172773e812f891fb707a0cb1ee8d9ef4fc1acb00cabee4c5256  yt-dlp\n"
             b"622ed48023cac1daa52a3bf3a6ac38f03514de214b5f0fa069389fd0f6d17e5c  yt-dlp.exe\n"
             b"7761097c234a9b21126dcc586e22c563680978223a94b401cc6fe71eca02463c  yt-dlp_x86.exe\n")


def test_the_real_sums_file_shape_is_read(tmp_path):
    path = tmp_path / "SHA2-256SUMS"
    path.write_bytes(REAL_SUMS)
    assert steps._listed_sum(path) == "622ed48023cac1daa52a3bf3a6ac38f03514de214b5f0fa069389fd0f6d17e5c"
    path.write_bytes(REAL_SUMS.replace(b"\n", b"\r\n"))  # a file saved with Windows line ends reads the same
    assert steps._listed_sum(path) == "622ed48023cac1daa52a3bf3a6ac38f03514de214b5f0fa069389fd0f6d17e5c"
    path.write_bytes(REAL_SUMS.replace(b"  yt-dlp.exe", b" *yt-dlp.exe"))  # the binary-mode spelling of the same line
    assert steps._listed_sum(path) == "622ed48023cac1daa52a3bf3a6ac38f03514de214b5f0fa069389fd0f6d17e5c"


def test_a_big_sums_file_is_read_in_time(tmp_path):
    """The sums file is outside text, capped at 1 MB by the download: whatever its shape it is read in a moment."""
    import random

    generator = random.Random(20261127)
    shapes = [
        lambda: ("%064x  name%d\n" % (generator.getrandbits(256), generator.getrandbits(20))).encode(),
        lambda: b"\n" * 1000,
        lambda: b"x" * 5000 + b"\n",
        lambda: (" " * 3000 + "a\n").encode(),
        lambda: ("%064x  yt-dlp.exe  extra\n" % generator.getrandbits(256)).encode(),
    ]
    slowest = 0.0
    for shape in shapes:
        body = b""
        while len(body) < steps._SUMS_MAX_BYTES:
            body += shape()
        path = tmp_path / "sums"
        path.write_bytes(body[:steps._SUMS_MAX_BYTES])
        started = time.monotonic()
        assert steps._listed_sum(path) is None  # (none of these holds a good line for the program)
        slowest = max(slowest, time.monotonic() - started)
    assert slowest < 3.0, slowest
    path.write_bytes(REAL_SUMS + b"x" * 900_000)  # a good line first, then a long tail: found all the same
    assert steps._listed_sum(path) == "622ed48023cac1daa52a3bf3a6ac38f03514de214b5f0fa069389fd0f6d17e5c"


def test_a_failed_check_leaves_an_existing_program_and_other_files_alone(home):
    target = home / "yt-dlp.exe"
    target.write_bytes(b"the old one")
    (home / "settings.env").write_text("x", encoding="utf-8")
    fetch = FakeFetch({steps.YTDLP_URL: EXE, steps.YTDLP_SUMS_URL: sums_text(digest_of(b"wrong"))})
    assert steps.fetch_ytdlp(home, target, fetch=fetch).message == MISMATCH
    assert target.read_bytes() == b"the old one" and (home / "settings.env").read_text() == "x"
    assert sorted(path.name for path in home.iterdir()) == ["settings.env", "yt-dlp.exe"]


@pytest.mark.parametrize("failing", ["exe", "sums"])
@pytest.mark.parametrize("error", [net.NetError("The connection to the server failed."), OSError("disk")])
def test_ytdlp_that_cannot_be_downloaded_says_so(home, failing, error):
    files = {steps.YTDLP_URL: EXE, steps.YTDLP_SUMS_URL: sums_text(digest_of(EXE))}
    files[steps.YTDLP_URL if failing == "exe" else steps.YTDLP_SUMS_URL] = error
    result = steps.fetch_ytdlp(home, home / "yt-dlp.exe", fetch=FakeFetch(files))
    assert result == StepResult(False, NOT_DOWNLOADED)
    assert list(home.iterdir()) == []


def test_ytdlp_goes_into_a_folder_that_is_not_there_yet(tmp_path):
    target = tmp_path / "new" / "place" / "yt-dlp.exe"
    fetch = FakeFetch({steps.YTDLP_URL: EXE, steps.YTDLP_SUMS_URL: sums_text(digest_of(EXE))})
    assert steps.fetch_ytdlp(tmp_path, target, fetch=fetch).ok and target.read_bytes() == EXE


def test_the_ytdlp_addresses_are_the_projects_release_files():
    assert steps.YTDLP_URL == "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
    assert steps.YTDLP_SUMS_URL == "https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS"


# ---- the engine step -----------------------------------------------------------------------------------------------

class FakeSetup:
    """Stands in for ``engine_setup.setup_engine``: takes the reservation as the real one does, reports a step, waits for the
    test to let it end, and records its call and the thread it ran on."""

    def __init__(self, result=SetupResult(True, "The speech engine is set up."), hold=True):
        self.result = result
        self.calls: list[tuple] = []
        self.threads: list[threading.Thread] = []
        self.go = threading.Event()
        self.started = threading.Event()
        if not hold:
            self.go.set()

    def __call__(self, home, engine, report, reserve, device="gpu", **more):
        self.threads.append(threading.current_thread())
        refusal = reserve.take()
        self.calls.append((home, engine, device, refusal))
        try:
            if refusal is None:
                report(SetupStep("packages", "", None, None))
            self.started.set()
            if refusal is not None:
                return SetupResult(False, refusal)
            assert self.go.wait(10)
            return self.result
        finally:
            if refusal is None:
                reserve.give_back()


class FakeClip:
    def __init__(self, result=StepResult(True, "Engine works: a 6-second test clip came out as text in 1.0 s."), hold=False):
        self.result = result
        self.calls: list[tuple] = []
        self.threads: list[threading.Thread] = []
        self.go = threading.Event()
        self.started = threading.Event()
        if not hold:
            self.go.set()

    def __call__(self, home, settings, device):
        self.threads.append(threading.current_thread())
        self.calls.append((home, settings, device))
        self.started.set()
        assert self.go.wait(10)
        return self.result


def test_engine_step_reports_progress_and_failure(home, settings):
    gate = WorkerGate()
    setup, clip = FakeSetup(), FakeClip()
    run_ = steps.start_engine(home, settings, "cpu", gate, setup=setup, clip=clip)
    assert setup.started.wait(10)
    assert run_.device == "cpu" and not run_.done and run_.result is None
    assert run_.step == SetupStep("packages", "", None, None)
    assert run_.text() == "installing the engine's packages"
    assert gate.paused  # the worker is held while the engine is changed
    setup.go.set()
    assert wait_until(lambda: run_.done)
    assert run_.result == StepResult(True, "Engine works: a 6-second test clip came out as text in 1.0 s.")
    assert not gate.paused
    assert [call[:3] for call in setup.calls] == [(home, settings.engine, "cpu")] and len(clip.calls) == 1
    assert load_settings(home, {}).engine_device == "cpu"  # saved once the engine is in place

    failing = FakeSetup(SetupResult(False, "The setup could not finish because a file or folder could not be used."),
                        hold=False)
    clip2 = FakeClip()
    other_home = home.parent / "home2"
    other_home.mkdir()
    bad = steps.start_engine(other_home, settings, "gpu", gate, setup=failing, clip=clip2)
    assert wait_until(lambda: bad.done)
    assert bad.result == StepResult(False, "The setup could not finish because a file or folder could not be used.")
    assert clip2.calls == [] and not (other_home / "settings.env").exists()  # a failed setup runs no clip, saves nothing
    assert not gate.paused


def test_the_progress_words_follow_each_step(home, settings):
    setup = FakeSetup()
    run_ = steps.start_engine(home, settings, "gpu", WorkerGate(), setup=setup, clip=FakeClip())
    assert setup.started.wait(10)
    run_.report(SetupStep("download", "model.bin", 1024 * 1024, 2 * 1024 * 1024))
    assert run_.text() == "downloading model.bin: 1.0 of 2.0 MB"
    run_.report(SetupStep("self-check", "", None, None))
    assert run_.text() == "checking the new engine"
    setup.go.set()
    assert wait_until(lambda: run_.done)


def test_the_test_clip_has_its_own_words_while_it_runs(home, settings):
    clip = FakeClip(hold=True)
    run_ = steps.start_engine(home, settings, "cpu", WorkerGate(), setup=FakeSetup(hold=False), clip=clip)
    assert clip.started.wait(10)
    assert not run_.done and run_.text() == "checking the engine with a test clip"
    clip.go.set()
    assert wait_until(lambda: run_.done)


def test_a_failed_graphics_card_check_offers_the_processor(home, settings):
    stop = SetupResult(False, engine_setup._GRAPHICS_STOP)
    for device, offered in (("gpu", True), ("cpu", False)):
        run_ = steps.start_engine(home, settings, device, WorkerGate(), setup=FakeSetup(stop, hold=False), clip=FakeClip())
        assert wait_until(lambda: run_.done)
        assert run_.result == StepResult(False, engine_setup._GRAPHICS_STOP, offer_processor=offered)
    other = SetupResult(False, "The engine's packages could not be installed. Check the internet connection and run the "
                               "setup again.")
    run_ = steps.start_engine(home, settings, "gpu", WorkerGate(), setup=FakeSetup(other, hold=False), clip=FakeClip())
    assert wait_until(lambda: run_.done) and run_.result.offer_processor is False  # only the card's own failure offers it


def test_a_test_clip_that_fails_offers_the_processor_on_the_graphics_card_only(home, settings):
    wrong = StepResult(False, "The engine ran but the test clip did not come out right. Run the setup again.")
    for device, offered in (("gpu", True), ("cpu", False)):
        run_ = steps.start_engine(home, settings, device, WorkerGate(), setup=FakeSetup(hold=False),
                                  clip=FakeClip(wrong))
        assert wait_until(lambda: run_.done)
        assert run_.result == StepResult(False, wrong.message, offer_processor=offered)
        assert load_settings(home, {}).engine_device == device  # the engine on disk is for this device: the setting follows it


def test_the_device_is_saved_for_the_engine_that_was_set_up_even_when_the_clip_failed(home, settings):
    wrong = StepResult(False, "The engine ran but the test clip did not come out right. Run the setup again.")
    run_ = steps.start_engine(home, settings, "cpu", WorkerGate(), setup=FakeSetup(hold=False), clip=FakeClip(wrong))
    assert wait_until(lambda: run_.done)
    assert (home / "settings.env").read_text().strip() == "ENGINE_DEVICE=cpu"


def test_a_setting_that_cannot_be_saved_fails_the_step(home, settings):
    (home / "settings.env").mkdir()
    run_ = steps.start_engine(home, settings, "cpu", WorkerGate(), setup=FakeSetup(hold=False), clip=FakeClip())
    assert wait_until(lambda: run_.done)
    assert run_.result == StepResult(False, "The settings file could not be written, so nothing was saved.")


def test_engine_step_refused_while_link_runs(home, settings):
    gate = WorkerGate()
    gate.claim(lambda: "a link")  # a link is running
    clip = FakeClip()
    run_ = steps.start_engine(home, settings, "cpu", gate, clip=clip)  # the real setup: it refuses before it touches anything
    assert wait_until(lambda: run_.done)
    assert run_.result == StepResult(False, LINK_RUNNING)
    assert clip.calls == [] and not settings.engine.exists() and not (home / "settings.env").exists()
    assert not gate.paused and gate.running  # the link is still the gate's


def test_second_engine_setup_in_same_window_refused(home, settings):
    gate = WorkerGate()
    setup, clip = FakeSetup(), FakeClip()
    first = steps.start_engine(home, settings, "gpu", gate, setup=setup, clip=clip)
    assert setup.started.wait(10)
    second = steps.start_engine(home, settings, "cpu", gate, setup=setup, clip=clip)
    assert wait_until(lambda: second.done)
    assert second.result == StepResult(False, ALREADY_CHANGING)
    assert [call[3] for call in setup.calls] == [None]  # the second was turned away by the window's hold, before any setup
    assert not first.done and gate.paused and clip.calls == []  # the first goes on, untouched, with its hold
    setup.go.set()
    assert wait_until(lambda: first.done)
    assert first.result.ok and not gate.paused and len(clip.calls) == 1
    assert load_settings(home, {}).engine_device == "gpu"


def test_engine_setup_runs_off_the_main_thread(home, settings):
    setup, clip = FakeSetup(), FakeClip()
    started = time.monotonic()
    run_ = steps.start_engine(home, settings, "cpu", WorkerGate(), setup=setup, clip=clip)
    assert time.monotonic() - started < 5 and not run_.done  # it returned at once, with the setup still held
    assert setup.started.wait(10)
    setup.go.set()
    assert wait_until(lambda: run_.done)
    for thread in (*setup.threads, *clip.threads):
        assert thread is not threading.main_thread() and thread.name == "first-setup-engine"
    assert len(setup.threads) == len(clip.threads) == 1


@pytest.mark.parametrize("error", [RuntimeError("secret C:\\path"), KeyboardInterrupt()])
def test_an_unexpected_error_ends_the_run_in_plain_words(home, settings, error):
    gate = WorkerGate()

    def broken(home, engine, report, reserve, device="gpu", **more):
        assert reserve.take() is None
        raise error

    run_ = steps.start_engine(home, settings, "cpu", gate, setup=broken, clip=FakeClip())
    assert wait_until(lambda: run_.done)  # a run that never ended would leave the screen at WORKING for ever
    assert run_.result.ok is False and "secret" not in run_.result.message
    assert run_.result.message == ("The speech engine could not be changed because of an unexpected problem. Close "
                                   "Transcript Shelf, open it again and try again.")
    assert not gate.paused


def test_engine_step_suggests_processor_without_driver(tmp_path, monkeypatch):
    system = tmp_path / "System32"
    system.mkdir()
    monkeypatch.setattr(steps, "_system_folder", lambda: system)
    assert steps.nvidia_driver_present() is False and steps.suggested_device() == "cpu"
    (system / "nvcuda.dll").write_bytes(b"")
    assert steps.nvidia_driver_present() is True and steps.suggested_device() == "gpu"
    (system / "nvcuda.dll").unlink()
    (system / "nvcuda.dll").mkdir()  # a folder of that name is no driver
    assert steps.nvidia_driver_present() is False and steps.suggested_device() == "cpu"
    assert steps.PROCESSOR_NOTE == ("Transcribing on the processor is slower: a 10-minute video takes about 1 to 4 "
                                    "minutes on a recent laptop.")


def test_the_graphics_card_name_comes_from_the_system_folders_own_program(tmp_path, monkeypatch):
    system = tmp_path / "System32"
    system.mkdir()
    monkeypatch.setattr(steps, "_system_folder", lambda: system)
    asked: list[tuple] = []

    def smi(cmd, **kwargs):
        asked.append((cmd, kwargs))
        return Result(0, "NVIDIA GeForce RTX 3060 Laptop GPU\nsecond card\n", "")

    assert steps.graphics_card_name(smi) == "NVIDIA GeForce RTX 3060 Laptop GPU"
    command, kwargs = asked[0]
    assert command == [str(system / "nvidia-smi.exe"), "--query-gpu=name", "--format=csv,noheader"]  # never one from PATH
    assert kwargs["timeout"] == 10


@pytest.mark.parametrize("answer", [Result(1, "", "no driver"), Result(0, "", ""), Result(0, "\n \n", ""),
                                    Result(-1, "NVIDIA", "", True), OSError("no such program")])
def test_no_graphics_card_name_when_the_program_fails(tmp_path, monkeypatch, answer):
    monkeypatch.setattr(steps, "_system_folder", lambda: tmp_path)

    def smi(cmd, **kwargs):
        if isinstance(answer, Exception):
            raise answer
        return answer

    assert steps.graphics_card_name(smi) is None


def test_the_graphics_card_name_is_plain_and_short(tmp_path, monkeypatch):
    monkeypatch.setattr(steps, "_system_folder", lambda: tmp_path)
    loud = "<b>NVIDIA\x07 Card</b>\x1b[31m " + "x" * 300
    name = steps.graphics_card_name(lambda cmd, **kw: Result(0, loud + "\n", ""))
    assert name is not None and len(name) <= 100 and name.isprintable() and name.startswith("<b>NVIDIA Card")


# ---- the test clip -------------------------------------------------------------------------------------------------

def test_the_packaged_clip_is_found_and_is_the_format_the_engine_reads():
    path = resources.path("data/test-clip.wav")
    assert path.is_file() and path.stat().st_size > 1000
    with wave.open(str(path), "rb") as clip:
        assert (clip.getframerate(), clip.getnchannels(), clip.getsampwidth(), clip.getcomptype()) == (16000, 1, 2, "NONE")
        seconds = clip.getnframes() / clip.getframerate()
    assert 3 <= seconds <= 10


def test_the_clip_is_part_of_the_package_data():
    import tomllib

    pyproject = Path(resources.__file__).parents[2] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))["tool"]["setuptools"]["package-data"]["transcript_shelf"]
    assert "data/*.wav" in data


def clip_seconds() -> int:
    with wave.open(str(resources.path("data/test-clip.wav")), "rb") as clip:
        return round(clip.getnframes() / clip.getframerate())


def test_try_clip_passes_and_fails(home, settings, monkeypatch):
    seen: list[dict] = []
    answer: dict = {"cues": [Cue(0.0, 2.0, "This is the Transcript Shelf test clip."), Cue(2.0, 3.0, "One, two, three.")]}

    def fake_transcribe(tools, used, audio, out_dir, **more):
        seen.append({"tools": tools, "settings": used, "audio": audio, "out_dir": out_dir, "more": more,
                     "run_dir_exists": out_dir.parent.exists()})
        if isinstance(answer["cues"], Exception):
            raise answer["cues"]
        return answer["cues"]

    monkeypatch.setattr(captions, "transcribe", fake_transcribe)
    result = steps.try_clip(home, settings, "cpu")
    assert result.ok and result.offer_processor is False
    assert result.message.startswith(f"Engine works: a {clip_seconds()}-second test clip came out as text in ")
    assert result.message.endswith(" s.")
    call = seen[0]
    assert call["audio"] == resources.path("data/test-clip.wav")  # the packaged clip itself
    assert call["settings"].engine_device == "cpu" and call["settings"].word_list == settings.word_list
    assert call["tools"].engine_dir == settings.engine
    assert call["out_dir"].parent.parent == home / "runs" and call["run_dir_exists"]
    assert not (home / "runs").exists() or list((home / "runs").iterdir()) == []  # its own run folder is gone

    wrong = "The engine ran but the test clip did not come out right. Run the setup again."
    for outcome in ([Cue(0.0, 2.0, "Something else entirely.")], StepFailed("transcribe", "no"),
                    captions.NoSpeech(), EngineUnusable("x", "gpu"), RuntimeError("secret C:\\path")):
        answer["cues"] = outcome
        failed = steps.try_clip(home, settings, "gpu")
        assert failed == StepResult(False, wrong)
        assert seen[-1]["settings"].engine_device == "gpu"
        assert not (home / "runs").exists() or list((home / "runs").iterdir()) == []
    assert len(seen) == 6


def test_the_clips_run_folder_has_a_name_the_sweep_at_start_would_remove(home, settings, monkeypatch):
    from transcript_shelf.cleanup import is_run_folder_name

    names: list[str] = []

    def fake_transcribe(tools, used, audio, out_dir, **more):
        names.append(out_dir.parent.name)
        return [Cue(0.0, 1.0, "a test")]

    monkeypatch.setattr(captions, "transcribe", fake_transcribe)
    assert steps.try_clip(home, settings, "cpu").ok
    assert len(names) == 1 and names[0].startswith("setup-clip-") and is_run_folder_name(names[0]), names


def test_try_clip_reads_the_word_test_whatever_its_case(home, settings, monkeypatch):
    monkeypatch.setattr(captions, "transcribe", lambda *a, **k: [Cue(0.0, 1.0, "this is a TEST.")])
    assert steps.try_clip(home, settings, "cpu").ok
    monkeypatch.setattr(captions, "transcribe", lambda *a, **k: [Cue(0.0, 1.0, "Test"), Cue(1.0, 2.0, "x")])
    assert steps.try_clip(home, settings, "cpu").ok
    monkeypatch.setattr(captions, "transcribe", lambda *a, **k: [Cue(0.0, 1.0, "tes t")])
    assert not steps.try_clip(home, settings, "cpu").ok


def test_try_clip_leaves_other_run_folders_alone(home, settings, monkeypatch):
    other = home / "runs" / "7-20261120"
    other.mkdir(parents=True)
    (other / "audio.mp3").write_bytes(b"x")
    monkeypatch.setattr(captions, "transcribe", lambda *a, **k: [Cue(0.0, 1.0, "a test")])
    assert steps.try_clip(home, settings, "cpu").ok
    assert [path.name for path in (home / "runs").iterdir()] == ["7-20261120"] and (other / "audio.mp3").read_bytes() == b"x"


# ---- the transcripts folder ----------------------------------------------------------------------------------------

def test_suggested_folder_is_in_the_user_folder_not_documents(tmp_path, monkeypatch):
    """Documents is guarded by Windows' ransomware protection when it is on (Task 19 live check); the user folder is not."""
    user = tmp_path / "Users" / "someone"
    monkeypatch.setattr(steps, "_known_folder", lambda which: {"profile": user, "documents": user / "Documents"}.get(which))
    assert steps.suggested_folder() == user / "Transcripts"
    monkeypatch.setattr(steps, "_known_folder", lambda which: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    assert steps.suggested_folder() == tmp_path / "profile" / "Transcripts"


def test_the_real_documents_and_user_folders_are_found_and_not_touched():
    for which in ("documents", "profile"):
        found = steps._known_folder(which)
        assert found is not None and found.is_absolute() and found.name, which  # (read only: nothing is made)
    assert steps._known_folder("profile") == Path(os.environ["USERPROFILE"])


def test_the_other_software_note_is_the_designs_words():
    assert steps.OTHER_SOFTWARE == ("If this folder is inside OneDrive or another git repository, that software may copy "
                                    "your notes too.")


def test_empty_folder_passes_setup(tmp_path, home, settings, monkeypatch):
    """The marker is made before ``repo_problem`` looks, so an empty folder passes."""
    folder = tmp_path / "Plain notes"
    folder.mkdir()
    looked: list[tuple[bool, list[str]]] = []
    real = steps.repo_problem

    def watching(used, git=run):
        looked.append(((Path(used.transcripts) / repo.MARKER).is_file(), sorted(p.name for p in folder.iterdir())))
        return real(used, git)

    monkeypatch.setattr(steps, "repo_problem", watching)
    result = steps.prepare_folder(home, settings, folder, "folder", git=NoGit())
    assert result.ok and result.message == "Folder ready."
    assert looked == [(True, [".study-transcriber-repo", "README.md"])]  # looked once, with the marker already there
    assert repo.repo_problem(replace(settings, transcripts=folder)) is None


def _guarded(tmp_path, monkeypatch, *, on: bool):
    """Windows' ransomware protection set ``on`` or off, and a suggested folder that is a fixed place in the test folder."""
    monkeypatch.setattr(repo, "ransomware_protection_on", lambda: on)
    monkeypatch.setattr(steps, "suggested_folder", lambda: tmp_path / "Users" / "someone" / "Transcripts")


def test_a_folder_the_protection_will_not_let_be_made_names_it_with_what_to_do(tmp_path, home, settings, monkeypatch):
    _guarded(tmp_path, monkeypatch, on=True)
    folder = tmp_path / "Documents" / "Transcripts"

    def refused(self, *args, **kwargs):
        raise PermissionError("blocked")

    monkeypatch.setattr(Path, "mkdir", refused)
    result = steps.prepare_folder(home, settings, folder, "folder", git=NoGit())
    assert not result.ok
    assert result.message.startswith(f"The folder at {folder} could not be created{repo.BLOCKED_BY_PROTECTION}")
    assert str(tmp_path / "Users" / "someone" / "Transcripts") in result.message  # a place it does not guard
    assert repo.ALLOW_PATH in result.message  # or allow Transcript Shelf, by Windows Security's own path
    assert "Recently blocked apps" in result.message and "TranscriptShelf.exe" in result.message  # what to pick there
    assert "Programs" not in result.message  # no long install path to type (Task 19 live re-run)


def test_the_protections_real_refusal_of_a_new_folder_names_it(tmp_path, home, settings, monkeypatch):
    """How Windows really refuses an unknown program's new folder in Documents (a probe exe, 2026-11-28): WinError 2,
    file not found, though the folder above it is there."""
    _guarded(tmp_path, monkeypatch, on=True)
    (tmp_path / "Documents").mkdir()
    folder = tmp_path / "Documents" / "Transcripts"

    def blocked(self, *args, **kwargs):
        raise FileNotFoundError(2, "The system cannot find the file specified", str(self))

    monkeypatch.setattr(Path, "mkdir", blocked)
    result = steps.prepare_folder(home, settings, folder, "folder", git=NoGit())
    assert not result.ok
    assert result.message.startswith(f"The folder at {folder} could not be created{repo.BLOCKED_BY_PROTECTION}")
    assert repo.ALLOW_PATH in result.message


def test_not_found_on_a_drive_that_is_not_there_keeps_the_plain_words(tmp_path, home, settings, monkeypatch):
    _guarded(tmp_path, monkeypatch, on=True)
    missing_drive = Path("Q:\\") if not Path("Q:\\").exists() else None
    if missing_drive is None:
        pytest.skip("this machine has a Q: drive")

    def not_found(self, *args, **kwargs):
        raise FileNotFoundError(2, "The system cannot find the path specified", str(self))

    monkeypatch.setattr(Path, "mkdir", not_found)
    result = steps.prepare_folder(home, settings, missing_drive / "Notes", "folder", git=NoGit())
    assert result == StepResult(False, "The folder could not be created. Pick another folder.")


def test_the_protections_real_refusal_of_a_write_in_setup_says_what_to_do(tmp_path, home, settings, monkeypatch):
    _guarded(tmp_path, monkeypatch, on=True)
    folder = tmp_path / "Documents" / "Transcripts"
    folder.mkdir(parents=True)
    real_open = open

    def blocked(file, mode="r", *args, **kwargs):
        if "x" in mode or "w" in mode:
            raise FileNotFoundError(2, "No such file or directory", str(file))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(repo, "open", blocked, raising=False)
    result = steps.prepare_folder(home, settings, folder, "folder", git=NoGit())
    assert result.message.startswith(f"The folder at {folder} cannot be written to{repo.BLOCKED_BY_PROTECTION}")
    assert repo.ALLOW_PATH in result.message


def test_a_folder_not_made_with_the_protection_off_keeps_the_plain_words(tmp_path, home, settings, monkeypatch):
    _guarded(tmp_path, monkeypatch, on=False)

    def refused(self, *args, **kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "mkdir", refused)
    result = steps.prepare_folder(home, settings, tmp_path / "Notes", "folder", git=NoGit())
    assert result == StepResult(False, "The folder could not be created. Pick another folder.")


def test_a_write_the_protection_refuses_in_setup_says_what_to_do(tmp_path, home, settings, monkeypatch):
    _guarded(tmp_path, monkeypatch, on=True)
    folder = tmp_path / "Documents" / "Transcripts"
    folder.mkdir(parents=True)
    real_open = open

    def refuse(file, mode="r", *args, **kwargs):
        if "x" in mode or "w" in mode:
            raise PermissionError("blocked")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(repo, "open", refuse, raising=False)
    result = steps.prepare_folder(home, settings, folder, "folder", git=NoGit())
    assert not result.ok
    assert result.message.startswith(f"The folder at {folder} cannot be written to{repo.BLOCKED_BY_PROTECTION}")
    assert str(tmp_path / "Users" / "someone" / "Transcripts") in result.message and repo.ALLOW_PATH in result.message
    assert "Recently blocked apps" in result.message
    assert list(folder.iterdir()) == []  # nothing was left behind


def test_the_notice_and_setup_name_the_same_windows_security_path():
    from transcript_shelf import notices
    assert repo.ALLOW_PATH in notices.protection_steps()[0]
    assert repo.ALLOW_PATH == ("Windows Security, then Virus & threat protection, then Manage ransomware protection, then "
                               "Allow an app through Controlled folder access")


def test_the_folder_is_created_when_it_is_missing(tmp_path, home, settings):
    folder = tmp_path / "a" / "b" / "Notes"
    result = steps.prepare_folder(home, settings, folder, "folder", git=NoGit())
    assert result.ok and (folder / repo.MARKER).is_file()


def test_fresh_folder_gets_the_folder_scaffold_only(tmp_path, home, settings):
    folder = tmp_path / "Plain notes"
    result = steps.prepare_folder(home, settings, folder, "folder", git=NoGit())
    assert result == StepResult(True, "Folder ready.", kept=())
    assert sorted(path.name for path in folder.iterdir()) == sorted(resources.FOLDER_SCAFFOLD.values())
    assert len(resources.FOLDER_SCAFFOLD) == 2  # (counted: there is something to compare)
    for stored, target in resources.FOLDER_SCAFFOLD.items():
        assert (folder / target).read_bytes() == shipped(stored)
    assert not (folder / ".git").exists() and not (folder / "how-to.md").exists()
    assert load_settings(home, {}).transcripts == folder  # TRANSCRIPTS_PATH is saved


def test_folder_mode_needs_no_git(tmp_path, home, settings):
    no_git = NoGit()
    folder = tmp_path / "Plain notes"
    remote = replace(settings, transcripts_remote="https://github.com/o/n.git")
    assert steps.prepare_folder(home, remote, folder, "folder", git=no_git).ok
    assert steps.prepare_folder(home, remote, folder, "folder", git=no_git).ok  # and again, over what it made
    assert no_git.calls == []


def test_existing_marker_and_readme_kept(tmp_path, home, settings):
    folder = tmp_path / "Mine"
    folder.mkdir()
    (folder / "README.md").write_bytes(b"my own readme\r\n")
    (folder / repo.MARKER).write_bytes(b"my marker")
    (folder / "notes.txt").write_bytes(b"x")
    result = steps.prepare_folder(home, settings, folder, "folder", git=NoGit())
    assert result.ok and result.kept == ("README.md", repo.MARKER)
    assert (folder / "README.md").read_bytes() == b"my own readme\r\n"
    assert (folder / repo.MARKER).read_bytes() == b"my marker"
    assert (folder / "notes.txt").read_bytes() == b"x"


def test_a_marker_that_is_not_a_plain_file_is_not_taken(tmp_path, home, settings):
    folder = tmp_path / "Mine"
    (folder / repo.MARKER).mkdir(parents=True)  # a folder with the marker's name
    result = steps.prepare_folder(home, settings, folder, "folder", git=NoGit())
    assert result.ok is False and "transcripts folder" in result.message and not (home / "settings.env").exists()


def test_folder_inside_captions_or_engine_refused(tmp_path, home, settings):
    inside = "That folder is inside Transcript Shelf's own files. Pick another folder."
    elsewhere = replace(settings, engine=tmp_path / "somewhere" / "engine")
    for used, folder in ((settings, home / "captions"), (settings, home / "captions" / "mine"),
                         (settings, home / "engine" / "notes"), (elsewhere, tmp_path / "somewhere" / "engine"),
                         (elsewhere, tmp_path / "somewhere" / "engine" / "a" / "b")):
        result = steps.prepare_folder(home, used, folder, "folder", git=NoGit())
        assert result == StepResult(False, inside), folder
        assert not folder.exists() and not (home / "settings.env").exists()  # nothing was made, nothing saved
    # next to those, not inside them: allowed (a shared start of the name is not "inside")
    for folder in (home / "captions2", tmp_path / "somewhere" / "engine-notes"):
        assert steps.prepare_folder(home, elsewhere, folder, "folder", git=NoGit()).ok, folder


def test_a_folder_that_is_a_link_is_refused(tmp_path, home, settings):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    make_dir_link(link, real)
    result = steps.prepare_folder(home, settings, link, "folder", git=NoGit())
    assert result == StepResult(False, "That folder is a link to somewhere else. Pick the real folder.")
    assert list(real.iterdir()) == []


def test_a_drive_that_cannot_hard_link_is_refused_in_the_designs_words(tmp_path, home, settings, monkeypatch):
    def no_link(source, target):
        raise OSError("not supported")

    monkeypatch.setattr(repo.os, "link", no_link)
    folder = tmp_path / "Plain notes"
    result = steps.prepare_folder(home, settings, folder, "folder", git=NoGit())
    assert result == StepResult(False, repo.NO_HARD_LINKS)
    assert list(folder.iterdir()) == []  # the probe's own files are gone, and nothing else was made before the probe


def test_library_mode_checks_the_folder_the_same_way_first(tmp_path, home, settings, git_env):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    make_dir_link(link, real)
    assert steps.prepare_folder(home, settings, link, "library", git=NoGit()).message == (
        "That folder is a link to somewhere else. Pick the real folder.")
    assert steps.prepare_folder(home, settings, home / "captions" / "x", "library", git=NoGit()).message == (
        "That folder is inside Transcript Shelf's own files. Pick another folder.")


# ---- the transcripts folder as a library ---------------------------------------------------------------------------

def test_empty_folder_initialised_on_main(tmp_path, home, settings, with_identity):
    folder = tmp_path / "Library"
    result = steps.prepare_folder(home, settings, folder, "library")
    assert result == StepResult(True, NEW_LIBRARY, kept=())
    assert git(folder, "symbolic-ref", "--short", "HEAD").stdout.strip() == "main"  # (the global default is master)
    assert subjects(folder) == ["transcripts: start"]
    assert repo.repo_problem(replace(settings, transcripts=folder, keep_as="library")) is None
    assert load_settings(home, {}).transcripts == folder


def test_fresh_library_gets_every_required_scaffold_file(tmp_path, home, settings, with_identity):
    folder = tmp_path / "Library"
    assert steps.prepare_folder(home, settings, folder, "library").ok
    assert len(resources.REQUIRED_SCAFFOLD) == 7  # (counted: there is something to compare)
    for stored, target in resources.REQUIRED_SCAFFOLD.items():
        assert (folder / target).read_bytes() == shipped(stored), target  # under its real name, as stored
    assert sorted(path.name for path in folder.iterdir()) == sorted([*resources.REQUIRED_SCAFFOLD.values(), ".git"])


def test_scaffold_committed_as_first_commit(tmp_path, home, settings, with_identity):
    folder = tmp_path / "Library"
    assert steps.prepare_folder(home, settings, folder, "library").ok
    assert subjects(folder) == ["transcripts: start"]  # one commit, the first
    expected = sorted(target for target in resources.REQUIRED_SCAFFOLD.values() if target != "CLAUDE.md")
    assert tracked(folder) == expected and len(expected) == 6
    assert git(folder, "status", "--porcelain").stdout == ""  # nothing left over: the local CLAUDE.md is ignored


def test_local_claude_md_excluded_from_git(tmp_path, home, settings, with_identity):
    folder = tmp_path / "Library"
    assert steps.prepare_folder(home, settings, folder, "library").ok
    exclude = (folder / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert exclude.count("/CLAUDE.md") == 1
    assert (folder / "CLAUDE.md").is_file() and "CLAUDE.md" not in tracked(folder)
    (folder / ".gitignore").unlink()  # the exclusion does not rest on the .gitignore the scaffold brings
    assert git(folder, "check-ignore", "-q", "CLAUDE.md", check=False).returncode == 0
    assert steps.prepare_folder(home, settings, folder, "library").ok  # again: still once
    assert (folder / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines().count("/CLAUDE.md") == 1


def test_scaffold_copied_without_replacing(tmp_path, home, settings, with_identity):
    folder = tmp_path / "Library"
    folder.mkdir()
    (folder / "how-to.md").write_bytes(b"my own how-to\r\n")
    result = steps.prepare_folder(home, settings, folder, "library")
    assert result.ok and result.kept == ("how-to.md",)
    assert (folder / "how-to.md").read_bytes() == b"my own how-to\r\n"  # its bytes are kept
    assert (folder / "transcripts.base").read_bytes() == shipped("transcripts.base")  # the rest is made
    assert "how-to.md" not in tracked(folder)  # a file the tool did not make is not committed by it
    assert git(folder, "status", "--porcelain").stdout.split() == ["??", "how-to.md"]


def test_a_second_run_over_a_finished_library_changes_nothing(tmp_path, home, settings, with_identity):
    folder = tmp_path / "Library"
    assert steps.prepare_folder(home, settings, folder, "library").ok
    head = git(folder, "rev-parse", "HEAD").stdout
    again = steps.prepare_folder(home, settings, folder, "library")
    assert again == StepResult(True, NEW_LIBRARY, kept=()) and git(folder, "rev-parse", "HEAD").stdout == head


def test_a_library_folder_with_other_files_is_refused_and_untouched(tmp_path, home, settings, with_identity):
    folder = tmp_path / "Library"
    folder.mkdir()
    (folder / "photos").mkdir()
    (folder / "photos" / "a.jpg").write_bytes(b"x")
    (folder / "youtube").mkdir()
    before = snapshot(folder)
    result = steps.prepare_folder(home, settings, folder, "library")
    assert result == StepResult(False, "That folder has other files in it. Pick an empty folder, or one Transcript Shelf made "
                                       "before.")
    assert snapshot(folder) == before and not (folder / ".git").exists() and not (home / "settings.env").exists()


def test_a_git_folder_without_the_committed_marker_is_refused(tmp_path, home, settings, with_identity):
    folder = tmp_path / "Library"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    (folder / "a.txt").write_text("x", encoding="utf-8")
    git(folder, "add", "--", "a.txt")
    git(folder, "commit", "-q", "-m", "someone's own history")
    before = snapshot(folder, with_git=False)
    result = steps.prepare_folder(home, settings, folder, "library")
    assert result.ok is False and result.message.startswith("That folder has other files in it.")
    assert subjects(folder) == ["someone's own history"] and snapshot(folder, with_git=False) == before
    assert not (home / "settings.env").exists()


def test_a_finished_library_is_accepted_unchanged(tmp_path, home, settings, with_identity):
    folder = tmp_path / "Library"
    assert steps.prepare_folder(home, settings, folder, "library").ok
    write_note(folder)
    git(folder, "add", "--", "youtube")
    git(folder, "commit", "-q", "-m", "transcripts: file 1 note")
    before = snapshot(folder / ".git" / "refs")
    other_home = tmp_path / "home-2"
    other_home.mkdir()
    result = steps.prepare_folder(other_home, replace(settings, home=other_home), folder, "library")
    assert result == StepResult(True, NEW_LIBRARY, kept=()) and subjects(folder)[0] == "transcripts: file 1 note"
    assert snapshot(folder / ".git" / "refs") == before and len(subjects(folder)) == 2  # no new commit
    assert load_settings(other_home, {}).transcripts == folder


def test_missing_git_identity_asked_and_set_locally(tmp_path, home, settings, git_env):
    folder = tmp_path / "Library"
    assert steps.git_identity_missing(home) is True
    global_before = git_env.read_bytes()
    asked = steps.prepare_folder(home, settings, folder, "library")
    assert asked == StepResult(False, asked.message, needs_identity=True) and asked.message
    assert not folder.exists() and not (home / "settings.env").exists()  # nothing was changed before the question
    done = steps.prepare_folder(home, settings, folder, "library", identity=("Test Person", "person@example.invalid"))
    assert done.ok and done.needs_identity is False
    assert git(folder, "config", "--local", "--get", "user.name").stdout.strip() == "Test Person"
    assert git(folder, "config", "--local", "--get", "user.email").stdout.strip() == "person@example.invalid"
    assert git_env.read_bytes() == global_before  # this repo only: the person's own git setup is not touched
    assert git(folder, "log", "-1", "--format=%an <%ae>").stdout.strip() == "Test Person <person@example.invalid>"


@pytest.mark.parametrize("setting,expected", [("user.name", True), ("user.email", True), ("both", False)])
def test_git_identity_missing_needs_both_name_and_email(git_env, home, setting, expected):
    if setting == "both":
        give_identity(git_env)
    else:
        with git_env.open("a", encoding="utf-8") as out:
            out.write("[user]\n\t" + setting.split(".")[1] + " = Someone\n")
    assert steps.git_identity_missing(home) is expected


def test_git_identity_is_read_outside_any_repository(tmp_path, home, git_env):
    """A repo's own identity (which could be anywhere above the working folder) is not what a new repo will have."""
    parent = tmp_path / "outer"
    parent.mkdir()
    git(parent, "init", "-q")
    git(parent, "config", "user.name", "Local Name")
    git(parent, "config", "user.email", "local@example.invalid")
    inside = parent / "home"
    inside.mkdir()
    assert steps.git_identity_missing(inside) is True


def test_a_git_that_cannot_be_run_is_said_in_plain_words(tmp_path, home, settings, with_identity):
    def broken(cmd, **kwargs):
        raise FileNotFoundError("git")

    result = steps.prepare_folder(home, settings, tmp_path / "Library", "library", git=broken)
    assert result.ok is False and result.message == "Git could not be run. Check that it is installed, then try again."


def test_a_library_step_that_git_refuses_says_so_and_saves_nothing(tmp_path, home, settings, with_identity):
    spy = Spy(lambda cmd, kw: Result(1, "", "fatal: nope") if "commit" in cmd else None)
    result = steps.prepare_folder(home, settings, tmp_path / "Library", "library", git=spy)
    assert result == StepResult(False, "Git could not finish setting up the folder. Try again.")
    assert not (home / "settings.env").exists()
    again = steps.prepare_folder(home, settings, tmp_path / "Library", "library")  # a repeat finishes the job
    assert again.ok and subjects(tmp_path / "Library") == ["transcripts: start"]
    exclude = (tmp_path / "Library" / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert exclude.count("/CLAUDE.md") == 1  # added once, however many times the step ran
    assert git(tmp_path / "Library", "symbolic-ref", "--short", "HEAD").stdout.strip() == "main"


# ---- the backup ----------------------------------------------------------------------------------------------------

ADDRESS = "https://github.com/someone/notes-backup.git"


def github_says(status, body=None):
    return lambda method, path, key=None, body_=None: net.Response(status, body, {})


def ls_remote_ok(cmd, kwargs):
    return Result(0, "", "") if "ls-remote" in cmd else None


def push_test(home, library, address, git, github):
    """``test_push`` for the folder the check was made for (the library's own)."""
    return steps.test_push(home, library, address, folder=library.transcripts, git=git, github=github)


@pytest.fixture
def library(tmp_path, home, settings, with_identity):
    folder = tmp_path / "Library"
    assert steps.prepare_folder(home, settings, folder, "library").ok
    return replace(settings, transcripts=folder, keep_as="library")


def test_check_backup_gives_the_privacy_answer(library):
    assert steps.check_backup(ADDRESS, library.transcripts, github_says(200, {"private": False}), NoGit()) == "public"
    assert steps.check_backup(ADDRESS, library.transcripts, github_says(500), NoGit()) == "unknown"
    assert steps.check_backup(ADDRESS, library.transcripts, github_says(200, {"private": True}), NoGit()) == "unknown"
    asked: list[tuple] = []

    def probe(cmd, **kwargs):
        asked.append((cmd, kwargs))
        return Result(0, "", "")

    assert steps.check_backup(ADDRESS, library.transcripts, github_says(404), probe) == "private"
    assert asked[0][0] == ["git", "ls-remote", "--", ADDRESS] and asked[0][1]["cwd"] == library.transcripts


def raising(error):
    def github(method, path, key=None, body=None):
        raise error

    return github


@pytest.mark.parametrize("address", ["", "C:\\some\\folder", "/srv/repo.git", "https://example.com/o/n.git",
                                     "http://github.com/o/n.git", "-oProxyCommand=x", "https://github.com/o/n/extra",
                                     "ssh://git@github.com/o/n.git", " https://github.com/o/n.git"])
def test_an_address_that_is_not_github_is_said_so_without_asking_anyone(library, address):
    no_git = NoGit()
    called: list[tuple] = []
    assert steps.check_backup(address, library.transcripts, lambda *a, **k: called.append(a), no_git) == "not-github"
    assert called == [] and no_git.calls == []


def saved_remote(home) -> str:
    return load_settings(home, {}).transcripts_remote


def test_public_backup_refused_in_setup(library, home):
    spy = Spy()
    github = github_says(200, {"private": False})
    assert steps.check_backup(ADDRESS, library.transcripts, github, spy) == "public"
    head = git(library.transcripts, "rev-parse", "HEAD").stdout
    result = push_test(home, library, ADDRESS, spy, github)
    assert result.ok is False and "public" in result.message
    assert [call for call in spy.calls if any(word in call for word in ("push", "commit", "remote"))] == []
    assert saved_remote(home) == ""  # nothing saved
    assert git(library.transcripts, "rev-parse", "HEAD").stdout == head and git(library.transcripts, "remote").stdout == ""


@pytest.mark.parametrize("github,handler", [
    (raising(net.NetError("The connection to the server failed.")), None),
    (raising(OSError("offline")), None),
    (github_says(500), None),
    (github_says(403, {"message": "rate limit"}), None),
    (github_says(404), lambda cmd, kw: Result(128, "", "fatal: could not read") if "ls-remote" in cmd else None),
    (github_says(404), lambda cmd, kw: Result(-1, "", "", True) if "ls-remote" in cmd else None),
], ids=["net error", "os error", "server busy", "rate limit", "not readable", "timed out"])
def test_unknown_visibility_refused_and_nothing_pushed(library, home, github, handler):
    spy = Spy(handler)
    assert steps.check_backup(ADDRESS, library.transcripts, github, spy) == "unknown"
    head = git(library.transcripts, "rev-parse", "HEAD").stdout
    result = push_test(home, library, ADDRESS, spy, github)
    assert result.ok is False and "private" in result.message
    assert [call for call in spy.calls if any(word in call for word in ("push", "commit", "remote"))] == []
    assert saved_remote(home) == ""  # nothing saved
    assert git(library.transcripts, "rev-parse", "HEAD").stdout == head  # no test commit
    assert git(library.transcripts, "remote").stdout == ""


def test_not_github_pushes_nothing_and_saves_nothing(library, home):
    spy = Spy()
    result = push_test(home, library, "C:\\some\\folder", spy, raising(AssertionError("asked GitHub")))
    assert result.ok is False and "GitHub" in result.message
    assert [call for call in spy.calls if any(word in call for word in ("push", "commit", "remote", "ls-remote"))] == []
    assert saved_remote(home) == ""


def push_handler(pushed: list[list[str]], code: int = 0, err: str = ""):
    def handle(cmd, kwargs):
        if "ls-remote" in cmd:
            return Result(0, "", "")
        if "push" in cmd:
            pushed.append(cmd)
            return Result(code, "", err)
        return None

    return handle


def test_test_push_makes_the_empty_commit_and_pushes_once_private(library, home):
    pushed: list[list[str]] = []
    spy = Spy(push_handler(pushed))
    result = push_test(home, library, ADDRESS, spy, github_says(404))
    assert result == StepResult(True, "Backup works: a test push to GitHub went through.")
    folder = library.transcripts
    assert load_settings(home, {}).transcripts_remote == ADDRESS  # saved
    assert subjects(folder) == ["transcripts: backup test", "transcripts: start"]
    assert git(folder, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").stdout == ""  # an empty commit
    assert git(folder, "remote", "get-url", "--push", "--all", "origin").stdout.split() == [ADDRESS]
    sent = git(folder, "rev-parse", "HEAD").stdout.strip()
    assert len(pushed) == 1 and pushed[0][-3:] == ["--", ADDRESS, f"{sent}:refs/heads/main"]  # to the address that was checked


def test_the_backup_tests_own_git_writes_run_under_the_git_lock(library, home):
    """Setup's origin and its ``transcripts: backup test`` commit are git writes in the library, so they take the one lock a
    delete, a batch and a push take (a delete landing at the same moment would otherwise meet ``index.lock``)."""
    from transcript_shelf import commit

    owned: dict[str, bool] = {}
    delegate = push_handler([])

    def handle(cmd, kwargs):
        if cmd[3:5] == ["remote", "add"]:
            owned["remote add"] = commit._GIT_LOCK._is_owned()
        if "commit" in cmd:
            owned["commit"] = commit._GIT_LOCK._is_owned()
        return delegate(cmd, kwargs)

    result = push_test(home, library, ADDRESS, Spy(handle), github_says(404))
    assert result.ok and owned == {"remote add": True, "commit": True}


def test_a_rejected_test_push_says_what_the_backup_says(library, home):
    pushed: list[list[str]] = []
    result = push_test(home, library, ADDRESS, Spy(push_handler(pushed, 1, "rejected")), github_says(404))
    assert result.ok is False and "GitHub did not accept the push" in result.message and len(pushed) == 1


def test_a_backup_that_already_sends_somewhere_else_is_left_alone(library, home):
    git(library.transcripts, "remote", "add", "origin", "https://github.com/someone/other.git")
    pushed: list[list[str]] = []
    head = git(library.transcripts, "rev-parse", "HEAD").stdout
    result = push_test(home, library, ADDRESS, Spy(push_handler(pushed)), github_says(404))
    assert result.ok is False and "different address" in result.message and pushed == []
    assert git(library.transcripts, "rev-parse", "HEAD").stdout == head and saved_remote(home) == ""
    assert git(library.transcripts, "remote", "get-url", "origin").stdout.strip() == "https://github.com/someone/other.git"


def test_a_test_commit_that_fails_pushes_nothing(library, home):
    pushed: list[list[str]] = []

    def handle(cmd, kwargs):
        if "commit" in cmd:
            return Result(1, "", "fatal: no")
        return push_handler(pushed)(cmd, kwargs)

    result = push_test(home, library, ADDRESS, Spy(handle), github_says(404))
    assert result.ok is False and pushed == []
    assert git(library.transcripts, "log", "-1", "--format=%s").stdout.strip() == "transcripts: start"


# ---- the shortcuts -------------------------------------------------------------------------------------------------

def test_shortcut_step_done_when_installed(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert steps.shortcut_by_installer() is True
    monkeypatch.delattr(sys, "frozen")
    assert steps.shortcut_by_installer() is False
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert steps.shortcut_by_installer() is False


class FakePowerShell:
    def __init__(self, result=Result(0, "", "")):
        self.calls: list[tuple[list[str], dict]] = []
        self.result = result

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        return self.result


def test_shortcut_paths_passed_as_arguments(tmp_path, monkeypatch):
    system = tmp_path / "System32"
    monkeypatch.setattr(steps, "_system_folder", lambda: system)
    places = {"programs": tmp_path / "Start' Menu; $(evil)", "desktop": tmp_path / "Desk top & more"}
    monkeypatch.setattr(steps, "_known_folder", lambda which: places.get(which))
    fake = FakePowerShell()
    assert steps.make_shortcuts(True, True, run=fake) == StepResult(True, "Added to the Start menu and to the desktop.")
    other = {"programs": tmp_path / "other" / "Programs", "desktop": tmp_path / "other" / "Desktop"}
    monkeypatch.setattr(steps, "_known_folder", lambda which: other.get(which))
    steps.make_shortcuts(True, True, run=fake)
    assert len(fake.calls) == 2
    for (cmd, kwargs), expected in zip(fake.calls, (places, other)):
        assert cmd[0] == str(system / "WindowsPowerShell" / "v1.0" / "powershell.exe")  # never one found on PATH
        assert cmd[1:4] == ["-NoProfile", "-NonInteractive", "-Command"]
        assert cmd[4] == steps.SHORTCUT_SCRIPT  # the script is the same text whatever the paths are
        pythonw = str(Path(sys.executable).with_name("pythonw.exe"))
        assert cmd[5:] == [pythonw, str(Path(sys.executable).parent), str(expected["programs"] / "Transcript Shelf.lnk"),
                           str(expected["desktop"] / "Transcript Shelf.lnk")]
        assert "shell" not in kwargs and kwargs.get("timeout")
        script = cmd[4]
        for text in (*map(str, expected.values()), pythonw, "evil", "Start", "Desk"):
            assert text not in script  # no path (and nothing from one) is formatted into the script
    assert steps.SHORTCUT_SCRIPT.rstrip().endswith("#")  # what PowerShell appends after the script is only a comment


def test_shortcut_places_are_chosen_by_the_two_boxes(tmp_path, monkeypatch):
    monkeypatch.setattr(steps, "_system_folder", lambda: tmp_path)
    monkeypatch.setattr(steps, "_known_folder", lambda which: tmp_path / which)
    fake = FakePowerShell()
    assert steps.make_shortcuts(False, False, run=fake) == StepResult(False, "Tick at least one place.")
    assert fake.calls == []
    only_menu = steps.make_shortcuts(True, False, run=fake)
    assert only_menu == StepResult(True, "Added to the Start menu.")
    assert fake.calls[0][0][5:][2:] == [str(tmp_path / "programs" / "Transcript Shelf.lnk"), ""]  # the unused place is empty
    only_desktop = steps.make_shortcuts(False, True, run=fake)
    assert only_desktop == StepResult(True, "Added to the desktop.")
    assert fake.calls[1][0][5:][2:] == ["", str(tmp_path / "desktop" / "Transcript Shelf.lnk")]


@pytest.mark.parametrize("answer", [Result(1, "", "boom: C:\\secret"), Result(-1, "", "", True), OSError("no powershell")])
def test_a_shortcut_that_fails_says_so_in_plain_words(tmp_path, monkeypatch, answer):
    monkeypatch.setattr(steps, "_system_folder", lambda: tmp_path)
    monkeypatch.setattr(steps, "_known_folder", lambda which: tmp_path / which)

    def powershell(cmd, **kwargs):
        if isinstance(answer, Exception):
            raise answer
        return answer

    result = steps.make_shortcuts(True, True, run=powershell)
    assert result == StepResult(False, "The shortcut could not be added.")


def test_a_known_folder_that_is_missing_or_holds_a_line_break_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(steps, "_system_folder", lambda: tmp_path)
    fake = FakePowerShell()
    monkeypatch.setattr(steps, "_known_folder", lambda which: None)
    assert steps.make_shortcuts(True, True, run=fake) == StepResult(False, "The shortcut could not be added.")
    monkeypatch.setattr(steps, "_known_folder", lambda which: Path(str(tmp_path) + "\nCalc"))
    assert steps.make_shortcuts(True, True, run=fake) == StepResult(False, "The shortcut could not be added.")
    assert fake.calls == []  # a path that could end the script's one line is never sent


def test_the_shortcuts_really_are_made_from_paths_with_awkward_characters(tmp_path, monkeypatch):
    """One real PowerShell, into temporary folders only: paths with a space, an apostrophe, a dollar sign and an ampersand
    reach the script whole, and the links point where they should."""
    programs = tmp_path / "Start Menu's $x & (y)" / "Programs"
    desktop = tmp_path / "Desk top é"
    programs.mkdir(parents=True)
    desktop.mkdir()
    monkeypatch.setattr(steps, "_known_folder", lambda which: {"programs": programs, "desktop": desktop}.get(which))
    (desktop / "already-here.txt").write_text("mine", encoding="utf-8")
    before = make_listing(tmp_path)
    assert before == ["Desk top é\\already-here.txt"]  # (counted: something is there to be left alone)
    result = steps.make_shortcuts(True, True)
    assert result == StepResult(True, "Added to the Start menu and to the desktop.")
    links = [programs / "Transcript Shelf.lnk", desktop / "Transcript Shelf.lnk"]
    after = make_listing(tmp_path)  # before the read-back below, which makes nothing
    assert added_files(before, after) == sorted(os.path.relpath(link, tmp_path) for link in links)  # the two links, nothing else
    assert all(link.is_file() and link.stat().st_size > 0 for link in links)
    reader = ("$a = [Environment]::GetCommandLineArgs(); $s = (New-Object -ComObject WScript.Shell).CreateShortcut($a[5]); "
              "[Console]::Out.Write($s.TargetPath + '|' + $s.Arguments + '|' + $s.WorkingDirectory); exit 0 #")
    pythonw = str(Path(sys.executable).with_name("pythonw.exe"))
    for link in links:
        done = run([str(steps._system_folder() / "WindowsPowerShell" / "v1.0" / "powershell.exe"), "-NoProfile",
                    "-NonInteractive", "-Command", reader, str(link)], timeout=30)
        assert done.code == 0
        target, arguments, working = done.out.split("|")
        assert (target.lower(), arguments, working.lower()) == (pythonw.lower(), "-m transcript_shelf",
                                                                 str(Path(sys.executable).parent).lower())
    assert make_listing(tmp_path) == after  # the read-back made nothing either


def make_listing(folder: Path) -> list[str]:
    return sorted(os.path.relpath(Path(root) / name, folder) for root, _, files in os.walk(folder) for name in files)


def added_files(before: list[str], after: list[str]) -> list[str]:
    """What is in ``after`` and not in ``before``; a file that went missing is an error here, not a quiet difference."""
    assert set(before) <= set(after), "a file that was there is gone"
    return sorted(set(after) - set(before))


def test_the_listing_comparison_sees_extra_and_missing_files_and_no_change():
    assert added_files(["a"], ["a", "b", "c"]) == ["b", "c"]  # a wrong result: extra writes are named
    assert added_files(["a"], ["a"]) == []  # no change: nothing added
    with pytest.raises(AssertionError):
        added_files(["a", "b"], ["a"])


# ---- Make it a study library ---------------------------------------------------------------------------------------

@pytest.fixture
def notes_folder(tmp_path, home, settings):
    """A transcripts folder as the folder step leaves it, with two filed notes: (settings, folder, the notes' paths)."""
    folder = make_folder(tmp_path / "Plain notes")
    rels = [write_note(folder), write_note(folder, "tiktok", "77", "Another", "https://www.tiktok.com/@a/video/77")]
    used = replace(settings, transcripts=folder, keep_as="folder")
    return used, folder, rels


def expected_scaffold() -> tuple[str, ...]:
    return tuple(sorted([".gitignore", ".study-transcriber-repo", "deleted.json", "how-to.md", "transcripts.base"]))


def preview_of(home, used, git=run) -> LibraryPreview:
    found = steps.library_preview(home, used, git)
    assert isinstance(found, LibraryPreview), found
    return found


def test_library_preview_lists_what_will_be_committed(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    (folder / "notes.txt").write_text("mine", encoding="utf-8")
    (folder / "photos").mkdir()
    preview = preview_of(home, used)
    assert preview.notes == tuple(sorted(rels)) and len(preview.notes) == 2
    assert preview.scaffold == expected_scaffold()
    assert preview.readme == "replace" and preview.resume is False
    assert sorted(preview.untracked) == ["notes.txt", "photos"]
    assert not (folder / ".git").exists() and not (home / steps.CONVERSION_RECORD).exists()  # looking changes nothing
    assert sorted(path.name for path in folder.iterdir()) == sorted(
        [".study-transcriber-repo", "README.md", "notes.txt", "photos", "tiktok", "youtube"])


def test_make_library_commits_only_listed_paths(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    (folder / "notes.txt").write_text("mine", encoding="utf-8")
    (folder / "youtube" / "readme.md").write_text("not a transcript", encoding="utf-8")
    (folder / "photos").mkdir()
    (folder / "photos" / "a.jpg").write_bytes(b"x")
    preview = preview_of(home, used)
    result = steps.make_library(home, used, preview, WorkerGate())
    assert result.ok and result.needs_identity is False
    assert tracked(folder) == sorted([*rels, *expected_scaffold(), "README.md"])  # exactly the listed paths
    assert subjects(folder) == ["transcripts: start"]
    status = git(folder, "status", "--porcelain", "-uall").stdout.splitlines()
    assert sorted(line[3:] for line in status) == ["notes.txt", "photos/a.jpg", "youtube/readme.md"]  # named, left alone
    assert load_settings(home, {}).keep_as == "library"
    assert not (home / steps.CONVERSION_RECORD).exists() and not steps.conversion_running(home)
    assert repo.repo_problem(replace(used, keep_as="library")) is None


def test_the_notes_are_never_changed(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    before = {rel: (folder / rel).read_bytes() for rel in rels}
    assert steps.make_library(home, used, preview_of(home, used), WorkerGate()).ok
    assert {rel: (folder / rel).read_bytes() for rel in rels} == before and len(before) == 2


def test_make_library_skips_non_transcript_markdown(home, notes_folder, with_identity, tmp_path):
    used, folder, rels = notes_folder
    (folder / "youtube" / "readme.md").write_text("# not a transcript\n", encoding="utf-8")
    (folder / "other").mkdir()
    (folder / "other" / "2026-11-20-bad-1.md").write_text("---\ntype: transcript\n---\nno\n", encoding="utf-8")  # fails the checker
    wrong_folder = (folder / "youtube" / rels[1].split("/")[1])  # a tiktok note placed under youtube/
    wrong_folder.write_bytes((folder / rels[1]).read_bytes())
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    write_note(outside, "other", "zzz", "Outside", "https://example.com/zzz")
    make_dir_link(folder / "facebook", outside / "other")  # a platform folder that is a link: its files are not ours
    preview = preview_of(home, used)
    assert preview.notes == tuple(sorted(rels))  # only the two real notes (counted)
    assert {"youtube/readme.md", "other/2026-11-20-bad-1.md", f"youtube/{wrong_folder.name}"} <= set(preview.untracked)
    assert steps.make_library(home, used, preview, WorkerGate()).ok
    assert tracked(folder) == sorted([*rels, *expected_scaffold(), "README.md"])
    assert (outside / "other").is_dir() and not (outside / ".git").exists()


def test_make_library_replaces_shipped_readme_keeps_changed_one(home, notes_folder, with_identity, tmp_path):
    used, folder, rels = notes_folder
    assert (folder / "README.md").read_bytes() == shipped("folder-readme.md")
    preview = preview_of(home, used)
    assert preview.readme == "replace"
    result = steps.make_library(home, used, preview, WorkerGate())
    assert result.ok and (folder / "README.md").read_bytes() == shipped("README.md")  # the library README
    assert "README.md" in tracked(folder) and "README.md" not in result.kept

    other_home = tmp_path / "home-b"
    other_home.mkdir()
    changed = make_folder(tmp_path / "Edited notes")
    (changed / "README.md").write_bytes(b"# My own words about this folder\n")
    write_note(changed)
    used2 = replace(used, transcripts=changed, home=other_home)
    preview2 = preview_of(other_home, used2)
    assert preview2.readme == "keep" and "README.md" in preview2.untracked
    result2 = steps.make_library(other_home, used2, preview2, WorkerGate())
    assert result2.ok and "README.md" in result2.kept
    assert (changed / "README.md").read_bytes() == b"# My own words about this folder\n"  # kept, and not replaced
    assert "README.md" not in tracked(changed) and len(tracked(changed)) == 1 + len(expected_scaffold())


README_0_2_0 = Path(__file__).parent / "data" / "folder_readme_0_2_0.md"  # the exact bytes 0.2.0's folder step wrote
README_0_2_0_SHA256 = "e26ad69bedfabfa51b457e677052f91b29973ce88759be78868bee8d07cdad70"


def test_a_folder_readme_from_0_2_0_is_still_the_apps_own(home, notes_folder, with_identity, tmp_path):
    import hashlib

    used, folder, rels = notes_folder
    old = README_0_2_0.read_bytes()
    assert hashlib.sha256(old).hexdigest() == README_0_2_0_SHA256 and len(old) > 500  # the fixture is 0.2.0's own bytes
    assert old != shipped("folder-readme.md")  # this version's folder README is another text: the old one is kept beside it
    assert README_0_2_0_SHA256 in steps.EARLIER_FOLDER_READMES
    (folder / "README.md").write_bytes(old)
    preview = preview_of(home, used)
    assert preview.readme == "replace" and "README.md" not in preview.untracked  # the app's own: not "changed by the person"
    result = steps.make_library(home, used, preview, WorkerGate())
    assert result.ok and "README.md" not in result.kept
    assert (folder / "README.md").read_bytes() == shipped("README.md") and "README.md" in tracked(folder)  # replaced as before
    # one byte different is the person's own README: kept, named, never replaced
    mine = make_folder(tmp_path / "Edited notes")
    (mine / "README.md").write_bytes(old + b"My own line.\n")
    write_note(mine)
    other_home = tmp_path / "home-b"
    other_home.mkdir()
    used_mine = replace(used, transcripts=mine, home=other_home)
    kept = preview_of(other_home, used_mine)
    assert kept.readme == "keep" and "README.md" in kept.untracked
    assert steps.make_library(other_home, used_mine, kept, WorkerGate()).ok
    assert (mine / "README.md").read_bytes() == old + b"My own line.\n"


def test_a_failed_conversion_puts_0_2_0s_folder_readme_back_byte_for_byte(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    (folder / "README.md").write_bytes(README_0_2_0.read_bytes())
    preview = preview_of(home, used)
    before = snapshot(folder)
    refuse_commit = Spy(lambda cmd, kw: Result(1, "", "fatal: no") if "commit" in cmd else None)
    result = steps.make_library(home, used, preview, WorkerGate(), git=refuse_commit)
    assert result.ok is False and len(refuse_commit.words("commit")) == 1  # it got as far as the commit, after the README
    assert snapshot(folder) == before and (folder / "README.md").read_bytes() == README_0_2_0.read_bytes()


def test_a_folder_that_has_other_scaffold_named_files_keeps_them(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    (folder / "how-to.md").write_bytes(b"my own how-to")
    (folder / "deleted.json").write_text('[{"platform": "youtube", "video_id": "z", "title": "t", "deleted_on": '
                                         '"2026-11-01"}]', encoding="utf-8")
    preview = preview_of(home, used)
    assert preview.scaffold == tuple(sorted({".gitignore", ".study-transcriber-repo", "transcripts.base"}))
    assert {"how-to.md", "deleted.json"} <= set(preview.untracked)
    result = steps.make_library(home, used, preview, WorkerGate())
    assert result.ok and set(result.kept) >= {"how-to.md", "deleted.json"}
    assert (folder / "how-to.md").read_bytes() == b"my own how-to" and "how-to.md" not in tracked(folder)


def test_make_library_refuses_git_inside_or_link(tmp_path, home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    before = snapshot(folder)

    git(folder, "init", "-q", "-b", "main")  # a .git of someone else's
    refusal = steps.library_preview(home, used)
    assert isinstance(refusal, str) and "git" in refusal
    (folder / ".git" / steps.CONVERSION_ID_FILE).write_text("not the id", encoding="utf-8")
    assert isinstance(steps.library_preview(home, used), str)
    shutil_rmtree(folder / ".git")

    (folder / ".git").write_text("gitdir: ../elsewhere\n", encoding="utf-8")  # a .git that is a file
    assert isinstance(steps.library_preview(home, used), str)
    (folder / ".git").unlink()
    assert snapshot(folder) == before and not (home / steps.CONVERSION_RECORD).exists()

    outer = tmp_path / "outer"
    outer.mkdir()
    git(outer, "init", "-q", "-b", "main")
    inner = make_folder(outer / "notes")
    write_note(inner)
    inside = steps.library_preview(home, replace(used, transcripts=inner))
    assert isinstance(inside, str) and "another git repository" in inside
    assert not (inner / ".git").exists()

    real = make_folder(tmp_path / "real-notes")
    link = tmp_path / "linked"
    make_dir_link(link, real)
    linked = steps.library_preview(home, replace(used, transcripts=link))
    assert isinstance(linked, str) and "link" in linked
    assert not (real / ".git").exists() and not (home / steps.CONVERSION_RECORD).exists()


def shutil_rmtree(path: Path) -> None:
    import shutil
    import stat

    def writable(function, target, error):
        os.chmod(target, stat.S_IWRITE)
        function(target)

    shutil.rmtree(path, onexc=writable)


def test_make_library_refuses_a_folder_that_is_already_a_library_or_missing(tmp_path, home, notes_folder):
    used, folder, rels = notes_folder
    assert steps.library_preview(home, replace(used, keep_as="library")) == (
        "Your transcripts are already kept as a study library.")
    gone = steps.library_preview(home, replace(used, transcripts=tmp_path / "nowhere"))
    assert isinstance(gone, str) and "not found" in gone
    bare = tmp_path / "bare"
    bare.mkdir()  # no marker
    assert isinstance(steps.library_preview(home, replace(used, transcripts=bare)), str)


def test_a_git_that_cannot_run_is_a_refusal_in_the_preview(home, notes_folder):
    used, folder, rels = notes_folder

    def broken(cmd, **kwargs):
        raise FileNotFoundError("git")

    refusal = steps.library_preview(home, used, broken)
    assert refusal == "Git could not be run. Check that it is installed, then try again."


def test_make_library_pauses_worker_and_refuses_command_filing(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    gate = WorkerGate()
    observed: list[tuple[list[str], bool, bool]] = []

    def watch(cmd, kwargs):
        observed.append((cmd, gate.paused, steps.conversion_running(home)))

    preview = preview_of(home, used)
    result = steps.make_library(home, used, preview, gate, git=Spy(watch))
    assert result.ok
    assert len(observed) >= 5  # (counted: git ran several times under the hold)
    assert all(paused for _, paused, _ in observed)  # the worker is held for every git call
    changing = [(cmd, record) for cmd, _, record in observed if any(word in cmd for word in ("init", "add", "commit"))]
    assert len(changing) >= 3 and all(record for _, record in changing)  # command filing is refused while it changes anything
    assert not gate.paused and not steps.conversion_running(home)  # given back, record gone
    assert gate.claim(lambda: "the next link") == "the next link"  # the worker can take links again


def test_make_library_is_refused_while_a_link_runs_and_changes_nothing(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    preview = preview_of(home, used)
    gate = WorkerGate()
    gate.claim(lambda: "a link")
    before = snapshot(folder)
    result = steps.make_library(home, used, preview, gate)
    assert result == StepResult(False, LINK_RUNNING)
    assert snapshot(folder) == before and not (home / steps.CONVERSION_RECORD).exists()
    assert not gate.paused and gate.running and not (home / "settings.env").exists()


def test_make_library_is_refused_while_another_change_holds_the_gate(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    preview = preview_of(home, used)
    gate = WorkerGate()
    assert gate.pause() is None  # the engine setup holds it
    assert steps.make_library(home, used, preview, gate) == StepResult(False, ALREADY_CHANGING)
    assert gate.paused  # the other change's hold is not undone by this refusal


def test_make_library_changes_nothing_when_git_appeared_since_the_preview(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    preview = preview_of(home, used)
    git(folder, "init", "-q", "-b", "main")  # someone ran git init in between
    before = snapshot(folder)
    gate = WorkerGate()
    result = steps.make_library(home, used, preview, gate)
    assert result.ok is False and "git" in result.message
    assert snapshot(folder) == before and not steps.conversion_running(home) and not gate.paused


def test_make_library_bad_deleted_json_stops_first(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    preview = preview_of(home, used)
    (folder / "deleted.json").write_text("this is not json", encoding="utf-8")
    refusal = steps.library_preview(home, used)
    assert isinstance(refusal, str) and "deleted.json" in refusal
    gate = WorkerGate()
    before = snapshot(folder)
    result = steps.make_library(home, used, preview, gate)  # the file went bad after the preview: it stops first all the same
    assert result.ok is False and "deleted.json" in result.message
    assert snapshot(folder) == before and not (folder / ".git").exists()
    assert not (home / steps.CONVERSION_RECORD).exists() and not (home / "settings.env").exists() and not gate.paused


def test_missing_git_identity_is_asked_before_the_library_is_touched(home, notes_folder, git_env):
    used, folder, rels = notes_folder
    preview = preview_of(home, used)
    before = snapshot(folder)
    gate = WorkerGate()
    asked = steps.make_library(home, used, preview, gate)
    assert asked.ok is False and asked.needs_identity is True and snapshot(folder) == before
    assert not (home / steps.CONVERSION_RECORD).exists() and not gate.paused
    done = steps.make_library(home, used, preview, gate, identity=("Test Person", "person@example.invalid"))
    assert done.ok and git(folder, "config", "--local", "--get", "user.email").stdout.strip() == "person@example.invalid"


def crash_at(word: str):
    def handle(cmd, kwargs):
        if word in cmd:
            raise Crash(word)

    return handle


@pytest.mark.parametrize("moment", ["init", "add", "commit", "after the commit"])
def test_make_library_repeat_after_crash_finishes(home, notes_folder, with_identity, monkeypatch, moment):
    used, folder, rels = notes_folder
    preview = preview_of(home, used)
    gate = WorkerGate()
    if moment == "after the commit":
        real_save = steps.save_values

        def dies(*args, **kwargs):
            raise Crash("save")

        monkeypatch.setattr(steps, "save_values", dies)
        with pytest.raises(Crash):
            steps.make_library(home, used, preview, gate)
        monkeypatch.setattr(steps, "save_values", real_save)
        assert len(subjects(folder)) == 1  # the commit was made before the run died
    else:
        with pytest.raises(Crash):
            steps.make_library(home, used, preview, gate, git=Spy(crash_at(moment)))
    assert not gate.paused  # the hold is given back even when the run dies
    assert steps.conversion_running(home)  # the record stays: filing by command stays refused until it is finished
    assert not (home / "settings.env").exists()  # KEEP_AS was not written

    again = preview_of(home, used)
    assert again.resume is True
    result = steps.make_library(home, used, again, gate)
    assert result.ok
    assert subjects(folder) == ["transcripts: start"]  # one commit, whenever the first run stopped (counted)
    assert tracked(folder) == sorted([*rels, *expected_scaffold(), "README.md"])
    assert (folder / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines().count("/CLAUDE.md") == 1
    assert (folder / "README.md").read_bytes() == shipped("README.md")
    assert (home / "settings.env").read_text().split() == ["KEEP_AS=library", "TRANSCRIPTS_REMOTE="]
    assert not steps.conversion_running(home) and not gate.paused
    assert repo.repo_problem(replace(used, keep_as="library")) is None


def test_make_library_resumes_only_its_own_conversion(home, notes_folder, with_identity, tmp_path):
    used, folder, rels = notes_folder
    preview = preview_of(home, used)
    with pytest.raises(Crash):
        steps.make_library(home, used, preview, WorkerGate(), git=Spy(crash_at("add")))
    record = json.loads((home / steps.CONVERSION_RECORD).read_text(encoding="utf-8"))
    assert set(record) == {"folder", "id"} and len(record["id"]) >= 16
    assert (folder / ".git" / steps.CONVERSION_ID_FILE).read_text(encoding="utf-8").strip() == record["id"]
    assert preview_of(home, used).resume is True

    id_file = folder / ".git" / steps.CONVERSION_ID_FILE
    id_file.write_text("someone else's id", encoding="utf-8")  # a .git whose id is not the record's
    assert isinstance(steps.library_preview(home, used), str)
    id_file.unlink()  # a .git with no id at all
    assert isinstance(steps.library_preview(home, used), str)
    id_file.write_text(record["id"], encoding="utf-8")
    assert preview_of(home, used).resume is True

    other = make_folder(tmp_path / "Other notes")  # the record is for another folder
    write_note(other)
    refusal = steps.library_preview(home, replace(used, transcripts=other))
    assert isinstance(refusal, str) and not (other / ".git").exists()
    assert json.loads((home / steps.CONVERSION_RECORD).read_text(encoding="utf-8")) == record  # the record is not replaced


def test_a_record_with_no_git_yet_is_resumed(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    with pytest.raises(Crash):
        steps.make_library(home, used, preview_of(home, used), WorkerGate(), git=Spy(crash_at("init")))
    assert not (folder / ".git").exists() and steps.conversion_running(home)
    assert preview_of(home, used).resume is True


def test_make_library_failure_removes_only_its_own_files(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    (folder / "how-to.md").write_bytes(b"my own how-to")  # not made by this run: stays
    (folder / "notes.txt").write_text("mine", encoding="utf-8")
    preview = preview_of(home, used)
    before = snapshot(folder)
    gate = WorkerGate()
    refuse_commit = Spy(lambda cmd, kw: Result(1, "", "fatal: no") if "commit" in cmd else None)
    result = steps.make_library(home, used, preview, gate, git=refuse_commit)
    assert result.ok is False and result.message
    assert len(refuse_commit.words("commit")) == 1  # the failure was the commit's (counted), after files were made
    assert snapshot(folder) == before  # byte for byte what it was: .git, scaffold files and the README all back
    assert not (folder / ".git").exists() and (folder / "README.md").read_bytes() == shipped("folder-readme.md")
    assert not steps.conversion_running(home) and not gate.paused and not (home / "settings.env").exists()
    assert (folder / "how-to.md").read_bytes() == b"my own how-to"


def test_a_failure_after_the_commit_keeps_the_record_and_the_history(home, notes_folder, with_identity, monkeypatch):
    used, folder, rels = notes_folder
    preview = preview_of(home, used)
    real_save = steps.save_values
    monkeypatch.setattr(steps, "save_values", lambda *a, **k: "The settings file could not be written, so nothing was saved.")
    result = steps.make_library(home, used, preview, WorkerGate())
    assert result == StepResult(False, "The settings file could not be written, so nothing was saved.", kept=result.kept)
    assert subjects(folder) == ["transcripts: start"] and steps.conversion_running(home)
    assert tracked(folder)  # the history stays; the record stays for a resume
    monkeypatch.setattr(steps, "save_values", real_save)
    assert preview_of(home, used).resume is True and steps.make_library(home, used, preview_of(home, used), WorkerGate()).ok
    assert subjects(folder) == ["transcripts: start"] and not steps.conversion_running(home)


def test_a_resumed_run_that_fails_before_the_commit_leaves_the_earlier_git_alone(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    with pytest.raises(Crash):
        steps.make_library(home, used, preview_of(home, used), WorkerGate(), git=Spy(crash_at("commit")))
    refuse = Spy(lambda cmd, kw: Result(1, "", "fatal: no") if "commit" in cmd else None)
    result = steps.make_library(home, used, preview_of(home, used), WorkerGate(), git=refuse)
    assert result.ok is False
    assert (folder / ".git").is_dir() and steps.conversion_running(home)  # this run did not make the .git: it stays for a resume
    assert steps.make_library(home, used, preview_of(home, used), WorkerGate()).ok


# ---- Task 17, parked finding 12 of Task 16: a leftover record of a library that is already finished ------------------------

def finished_library_with_a_leftover_record(home, notes_folder):
    """A conversion that did finish (the library is committed and ``KEEP_AS=library`` is saved for its folder) whose record was
    never removed (the process ended between the save and the removal)."""
    used, folder, rels = notes_folder
    assert steps.make_library(home, used, preview_of(home, used), WorkerGate()).ok
    assert steps.save_values(home, {"TRANSCRIPTS_PATH": str(folder)}) is None  # the settings name the folder, as a real one does
    steps._write_record(home, folder, "leftover-record-id")
    assert (home / steps.CONVERSION_RECORD).is_file()
    return folder


def test_a_record_whose_folder_is_already_a_committed_library_is_finished_and_removed(home, notes_folder, with_identity):
    finished_library_with_a_leftover_record(home, notes_folder)
    assert steps.conversion_running(home) is False
    assert not (home / steps.CONVERSION_RECORD).exists()  # removed by this first reader
    assert steps.conversion_running(home) is False  # and stays answered


def test_a_record_pointing_at_another_folder_still_answers_true_and_stays(home, notes_folder, with_identity, tmp_path):
    finished_library_with_a_leftover_record(home, notes_folder)  # the folder the settings name is a finished library...
    steps._write_record(home, tmp_path / "somewhere else", "other-id")  # ...but the record is another folder's conversion
    assert steps.conversion_running(home) is True
    assert (home / steps.CONVERSION_RECORD).is_file()


def test_a_record_stays_while_the_mode_saved_is_not_library_yet(home, notes_folder, with_identity):
    """Committed, but the settings still say folder (the crash was before ``KEEP_AS`` was written): the record is the resume."""
    folder = finished_library_with_a_leftover_record(home, notes_folder)
    assert steps.save_values(home, {"KEEP_AS": "folder"}) is None
    assert steps.conversion_running(home) is True and (home / steps.CONVERSION_RECORD).is_file()
    assert (folder / ".git").is_dir()


def test_a_record_stays_while_nothing_is_committed_on_main(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    git(folder, "init", "-q", "-b", "main")  # a repository with no commit yet, the marker there but not committed
    assert steps.save_values(home, {"TRANSCRIPTS_PATH": str(folder), "KEEP_AS": "library"}) is None
    steps._write_record(home, folder, "an-id")
    assert steps.conversion_running(home) is True and (home / steps.CONVERSION_RECORD).is_file()


def test_a_record_stays_when_the_marker_is_not_in_the_commit(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    git(folder, "init", "-q", "-b", "main")
    git(folder, "add", "--", rels[0])
    git(folder, "commit", "-q", "-m", "a note only")  # main has a commit, but the marker is not in it
    assert steps.save_values(home, {"TRANSCRIPTS_PATH": str(folder), "KEEP_AS": "library"}) is None
    steps._write_record(home, folder, "an-id")
    assert steps.conversion_running(home) is True and (home / steps.CONVERSION_RECORD).is_file()


def test_a_record_stays_when_git_cannot_be_asked(home, notes_folder, with_identity):
    finished_library_with_a_leftover_record(home, notes_folder)

    def no_git(cmd, **kwargs):
        raise OSError("git is not installed")

    assert steps.conversion_running(home, git=no_git) is True and (home / steps.CONVERSION_RECORD).is_file()
    assert steps.conversion_running(home) is False  # asked again with a git, it is finished


def test_no_record_means_no_conversion_and_no_git_call(home):
    spy = Spy()
    assert steps.conversion_running(home, git=spy) is False and spy.calls == []


def test_a_record_that_cannot_be_read_still_answers_true(home, notes_folder, with_identity):
    finished_library_with_a_leftover_record(home, notes_folder)
    (home / steps.CONVERSION_RECORD).write_text("not json", encoding="utf-8")
    assert steps.conversion_running(home) is True and (home / steps.CONVERSION_RECORD).is_file()


def pathspec_reader(seen: dict[str, list[set[str]]]):
    """A Spy handler that reads the NUL-separated path file an ``add`` or a ``commit`` is given, at the moment it is given."""

    def handle(cmd, kwargs):
        for name in ("add", "commit"):
            if name in cmd:
                given = [arg for arg in cmd if arg.startswith("--pathspec-from-file=")]
                assert len(given) == 1 and "--pathspec-file-nul" in cmd and "--" not in cmd, cmd
                data = Path(given[0].split("=", 1)[1]).read_bytes().decode("utf-8")
                seen.setdefault(name, []).append({path for path in data.split("\0") if path})
                assert kwargs["env"].get("GIT_LITERAL_PATHSPECS") == "1"  # a path is a path, never a pattern

    return handle


def test_the_commit_is_given_its_paths_in_a_file_not_on_the_command_line(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    odd = write_note(folder, "other", "o1", "-rf oddly named", "https://example.com/o1")
    seen: dict[str, list[set[str]]] = {}
    spy = Spy(pathspec_reader(seen))
    assert steps.make_library(home, used, preview_of(home, used), WorkerGate(), git=spy).ok
    wanted = set(tracked(folder))
    assert seen["add"] == [wanted] and seen["commit"] == [wanted]  # exactly the listed paths, once each (counted)
    assert odd in wanted and len(wanted) == 3 + len(expected_scaffold()) + 1  # three notes, the scaffold, the README
    assert not any(path.name.startswith("study-transcriber-paths") for path in (folder / ".git").iterdir())  # file removed


def test_a_listed_note_that_is_gone_is_left_out_and_the_rest_committed(home, notes_folder, with_identity):
    used, folder, rels = notes_folder
    preview = preview_of(home, used)
    (folder / rels[0]).unlink()  # the person deleted one after the preview
    assert steps.make_library(home, used, preview, WorkerGate()).ok
    assert tracked(folder) == sorted([rels[1], *expected_scaffold(), "README.md"])


# ---- the mode the worker follows -----------------------------------------------------------------------------------

def test_live_keep_as_reaches_the_worker(tmp_path, settings):
    live = LiveSettings("words.", "")
    assert live.keep_as() == "library"  # the legacy default
    assert LiveSettings("words.", "", "gpu", keep_as="folder").keep_as() == "folder"
    live.set(keep_as="folder")
    assert live.keep_as() == "folder"
    live.set(word_list="other.")  # a call that does not mention the mode leaves it
    assert live.keep_as() == "folder"
    for bad in ("", "Folder", "both", "library "):
        with pytest.raises(ValueError):
            live.set(keep_as=bad)
        with pytest.raises(ValueError):
            LiveSettings("words.", "", keep_as=bad)
    assert live.keep_as() == "folder"

    def context(used, live_settings):
        return worker.Context(settings=used, tools=None, line=MemoryLine(), today=lambda: TODAY,
                              on_step=lambda *a: None, live=live_settings)

    notes = make_folder(tmp_path / "Plain notes")  # a folder that is there, so the check goes on to ask git
    as_folder = replace(settings, keep_as="folder", transcripts=notes)
    as_library = replace(settings, keep_as="library", transcripts=notes)
    assert worker._in_folder_mode(context(as_folder, None)) is True  # no live settings: the start settings decide
    assert worker._in_folder_mode(context(as_library, None)) is False
    live = LiveSettings("words.", "", keep_as="folder")
    ctx = context(as_folder, live)
    assert worker._in_folder_mode(ctx) is True
    live.set(keep_as="library")  # a finished conversion
    assert worker._in_folder_mode(ctx) is False  # the next link follows it
    assert worker._current(ctx).settings.keep_as == "library"  # and so does the check on the folder it files into
    no_git = NoGit()
    assert repo.repo_problem(worker._current(ctx).settings, no_git) is not None and no_git.calls  # a library check: git was asked
    assert worker._in_folder_mode(context(as_library, LiveSettings("words.", "", keep_as="folder"))) is True


def test_a_conversion_makes_the_loop_start_its_backup_from_the_next_pass(tmp_path, settings, monkeypatch):
    """A worker started in folder mode makes no git call; once the mode is library it starts the backup and looks at the
    notes the way a library worker does."""
    live = LiveSettings("words.", "", keep_as="folder")
    folder_settings = replace(settings, keep_as="folder", transcripts=make_folder(tmp_path / "Plain notes"))
    spy = NoGit()
    store = LineStore(tmp_path / "line.db")  # (the backup reads the outbox, which the in-memory line has none of)
    ctx = worker.Context(settings=folder_settings, tools=None, line=store, today=lambda: TODAY,
                         on_step=lambda *a: None, live=live, git=spy)
    monkeypatch.setattr(worker, "update_ytdlp", lambda tools: None)
    monkeypatch.setattr(worker, "work_one", lambda ctx, finished: False)
    stop = threading.Event()
    calls_at_sleep: list[int] = []

    def sleep(seconds):
        calls_at_sleep.append(len(spy.calls))
        if len(calls_at_sleep) == 2:
            live.set(keep_as="library")  # the conversion finished
        if len(calls_at_sleep) >= 4:
            stop.set()

    try:
        worker.worker_loop(ctx, lambda outcome: None, sleep=sleep, stop=stop)
    finally:
        store.close()
    assert calls_at_sleep[:2] == [0, 0]  # folder mode: no git call at all
    assert calls_at_sleep[-1] > 0 and any("status" in call for call in spy.calls)  # library mode: it looks at the repo
    assert spy.calls and all(call[:1] == ["git"] for call in spy.calls)


def test_a_folder_worker_with_no_conversion_never_calls_git(tmp_path, settings, monkeypatch):
    live = LiveSettings("words.", "", keep_as="folder")
    folder_settings = replace(settings, keep_as="folder", transcripts=make_folder(tmp_path / "Plain notes"))
    spy = NoGit()
    ctx = worker.Context(settings=folder_settings, tools=None, line=MemoryLine(), today=lambda: TODAY,
                         on_step=lambda *a: None, live=live, git=spy)
    monkeypatch.setattr(worker, "update_ytdlp", lambda tools: None)
    monkeypatch.setattr(worker, "work_one", lambda ctx, finished: False)
    stop = threading.Event()
    passes: list[int] = []

    def sleep(seconds):
        passes.append(1)
        if len(passes) >= 3:
            stop.set()

    worker.worker_loop(ctx, lambda outcome: None, sleep=sleep, stop=stop)
    assert len(passes) == 3 and spy.calls == []  # (counted: the loop really went round)


def test_the_real_class_of_each_name_the_other_half_imports():
    """The names the screens' half is told to import, with the shapes the frozen connection gives."""
    import dataclasses
    import inspect

    assert dataclasses.is_dataclass(StepResult) and dataclasses.is_dataclass(LibraryPreview)
    assert [field.name for field in dataclasses.fields(StepResult)] == ["ok", "message", "offer_processor", "needs_identity",
                                                                        "kept"]
    assert [field.name for field in dataclasses.fields(LibraryPreview)] == ["notes", "scaffold", "readme", "untracked",
                                                                            "resume"]
    assert [field.name for field in dataclasses.fields(steps.ProgramRow)] == ["name", "found", "required", "why", "winget"]
    for name, parameters in {
        "needs_setup": ["line", "start_held"], "can_finish": ["done"], "finish": ["line"], "save_values": ["home", "changes"],
        "program_rows": ["settings", "keep_as", "which"], "programs_done": ["rows"],
        "fetch_ytdlp": ["home", "target", "fetch", "on_bytes"], "graphics_card_name": ["run"],
        "try_clip": ["home", "settings", "device"],
        "start_engine": ["home", "settings", "device", "gate", "setup", "clip"],
        "git_identity_missing": ["home", "git"],
        "prepare_folder": ["home", "settings", "folder", "mode", "identity", "git"],
        "check_backup": ["address", "folder", "github", "git"],
        "test_push": ["home", "settings", "address", "folder", "git", "github"],
        "library_note_count": ["folder", "git"],
        "make_shortcuts": ["start_menu", "desktop", "run"], "conversion_running": ["home"],
        "library_preview": ["home", "settings", "git"],
        "make_library": ["home", "settings", "preview", "gate", "identity", "publish", "git"],
    }.items():
        names = list(inspect.signature(getattr(steps, name)).parameters)
        assert set(parameters) <= set(names), (name, names)


# ---- the fix round: findings 1 to 20 and 27 of the Task 16 review (half 1) ---------------------------------------------

CHANGED_FOLDER = "The folder changed while the backup was being checked. Test the backup again."


def test_the_test_commit_takes_nothing_that_is_staged(library, home):
    """Finding 1: ``git commit --allow-empty`` alone takes whatever is staged; the test commit takes only itself."""
    folder = library.transcripts
    (folder / "private.txt").write_text("private", encoding="utf-8")
    git(folder, "add", "--", "private.txt")
    pushed: list[list[str]] = []
    result = push_test(home, library, ADDRESS, Spy(push_handler(pushed)), github_says(404))
    assert result.ok and len(pushed) == 1
    assert subjects(folder)[0] == "transcripts: backup test"
    assert git(folder, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD").stdout == ""  # an empty commit
    assert "private.txt" not in git(folder, "ls-tree", "-r", "--name-only", "HEAD").stdout.split()  # not in what is pushed
    assert git(folder, "diff", "--cached", "--name-only").stdout.split() == ["private.txt"]  # and still staged, for its own commit


def test_library_note_count_counts_the_notes_committed_on_main(library, tmp_path):
    """Finding 2: the confirm text says how much history a test push would send."""
    folder = library.transcripts
    assert steps.library_note_count(folder) == 0  # a fresh library: the scaffold is not a note
    write_note(folder)
    write_note(folder, "tiktok", "77", "Another", "https://www.tiktok.com/@a/video/77")
    assert steps.library_note_count(folder) == 0  # written, not committed: not history
    (folder / "youtube" / "readme.md").write_text("not a note", encoding="utf-8")
    git(folder, "add", "--", "youtube", "tiktok")
    git(folder, "commit", "-q", "-m", "transcripts: file 2 notes")
    assert steps.library_note_count(folder) == 2  # counted: two notes, not the readme in the same folder
    other = tmp_path / "unborn"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    assert steps.library_note_count(other) == 0  # no commit at all
    assert steps.library_note_count(tmp_path / "not-a-repo-at-all") == 0
    assert steps.library_note_count(folder, git=lambda cmd, **kw: (_ for _ in ()).throw(FileNotFoundError("git"))) == 0


def test_conversion_clears_a_backup_address_left_from_folder_mode(home, notes_folder, with_identity, monkeypatch):
    """Finding 3: a dormant address must not be used by the new library unasked, and mode and address change in one write."""
    used, folder, rels = notes_folder
    assert steps.save_values(home, {"TRANSCRIPTS_REMOTE": ADDRESS, "WORD_LIST": "Kept words."}) is None
    used = replace(used, transcripts_remote=ADDRESS)
    writes: list[dict[str, str]] = []
    real_save = steps.save_values

    def recording(where, changes):
        writes.append(dict(changes))
        return real_save(where, changes)

    monkeypatch.setattr(steps, "save_values", recording)
    assert steps.make_library(home, used, preview_of(home, used), WorkerGate()).ok
    assert writes == [{"KEEP_AS": "library", "TRANSCRIPTS_REMOTE": ""}]  # one write holds both
    saved = load_settings(home, {})
    assert saved.keep_as == "library" and saved.transcripts_remote == "" and saved.word_list == "Kept words."


def test_an_unborn_git_that_setup_did_not_make_is_refused_untouched(tmp_path, home, settings, with_identity):
    """Finding 4: an empty repository somebody else made is not taken over (its config, branch and hooks stay theirs)."""
    folder = tmp_path / "Library"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "trunk")
    git(folder, "config", "--local", "alias.mine", "status")  # something of theirs in the repo's own config
    config = (folder / ".git" / "config").read_bytes()
    head = (folder / ".git" / "HEAD").read_bytes()
    before = snapshot(folder)
    spy = Spy()
    result = steps.prepare_folder(home, settings, folder, "library", git=spy)
    assert result == StepResult(False, "That folder has other files in it. Pick an empty folder, or one Transcript Shelf made "
                                       "before.")
    assert (folder / ".git" / "config").read_bytes() == config and (folder / ".git" / "HEAD").read_bytes() == head
    assert snapshot(folder) == before and not (home / "settings.env").exists()
    assert [call for call in spy.calls if any(word in call for word in ("config", "commit", "add", "symbolic-ref", "init"))] == []


def test_a_repo_setup_made_is_resumed_by_its_own_mark(tmp_path, home, settings, with_identity):
    folder = tmp_path / "Library"
    spy = Spy(lambda cmd, kw: Result(1, "", "fatal: no") if "commit" in cmd else None)
    assert steps.prepare_folder(home, settings, folder, "library", git=spy).ok is False
    assert (folder / ".git" / steps.SETUP_ID_FILE).is_file()  # written at the git init this step made
    assert steps.prepare_folder(home, settings, folder, "library").ok
    (folder / ".git" / steps.SETUP_ID_FILE).unlink()  # a finished library does not need it
    assert steps.prepare_folder(home, settings, folder, "library").ok


@pytest.mark.parametrize("change", ["mode", "other folder", "not the top folder", "marker not committed"])
def test_test_push_refuses_a_changed_folder_or_mode(library, home, tmp_path, change):
    """Finding 5 (the check's side): the folder and mode the check was made for must still be the ones that are pushed."""
    folder = library.transcripts
    used = library
    if change == "mode":
        used = replace(library, keep_as="folder")
    elif change == "other folder":
        other = tmp_path / "Other"
        assert steps.prepare_folder(home, library, other, "library").ok
        used = replace(library, transcripts=other)
        git(other, "remote", "add", "origin", "https://github.com/someone/other.git")
    elif change == "not the top folder":
        (folder / "youtube").mkdir()
        used = replace(library, transcripts=folder / "youtube")
        folder = folder / "youtube"
    else:
        git(folder, "rm", "-q", "--cached", "--", repo.MARKER)
        git(folder, "commit", "-q", "-m", "someone took the marker out of history")
        assert (folder / repo.MARKER).is_file()  # still a file, so ``repo_problem`` alone is content
    head = git(library.transcripts, "rev-parse", "HEAD").stdout
    remotes = git(library.transcripts, "remote").stdout
    spy = Spy()
    result = steps.test_push(home, used, ADDRESS, folder=folder, git=spy,
                             github=raising(AssertionError("GitHub was asked")))
    assert result == StepResult(False, CHANGED_FOLDER)
    assert [call for call in spy.calls if any(word in call for word in ("push", "commit", "remote", "ls-remote"))] == []
    assert saved_remote(home) == "" and git(library.transcripts, "rev-parse", "HEAD").stdout == head
    assert git(library.transcripts, "remote").stdout == remotes


def test_test_push_needs_the_folder_it_was_checked_for(library, home, tmp_path):
    other = tmp_path / "Elsewhere"
    assert steps.prepare_folder(home, library, other, "library").ok
    spy = Spy()
    result = steps.test_push(home, library, ADDRESS, folder=other, git=spy, github=raising(AssertionError("asked")))
    assert result == StepResult(False, CHANGED_FOLDER) and not spy.words("push") and not spy.words("commit")
    pushed: list[list[str]] = []
    ok = steps.test_push(home, library, ADDRESS, folder=library.transcripts, git=Spy(push_handler(pushed)),
                         github=github_says(404))
    assert ok.ok and len(pushed) == 1  # the same folder, written another way, is the same folder
    pushed.clear()
    spelled = Path(str(library.transcripts).upper())
    again = steps.test_push(home, library, ADDRESS, folder=spelled, git=Spy(push_handler(pushed)), github=github_says(404))
    assert again.ok and len(pushed) == 1


def test_conversion_refuses_a_note_that_changed_after_the_preview(home, notes_folder, with_identity):
    """Finding 6: a listed note that no longer passes the transcript checker is never committed."""
    used, folder, rels = notes_folder
    preview = preview_of(home, used)
    (folder / rels[0]).write_text("# Somebody's private text\n\nnothing like a transcript.\n", encoding="utf-8")
    before = snapshot(folder)
    gate = WorkerGate()
    result = steps.make_library(home, used, preview, gate)
    assert result.ok is False and "note changed" in result.message
    assert snapshot(folder) == before and not steps.conversion_running(home) and not gate.paused
    assert not (home / "settings.env").exists()


def test_conversion_refuses_a_note_that_changed_just_before_staging(home, notes_folder, with_identity):
    """Finding 6, the later moment: the check is made again right before the files are staged."""
    used, folder, rels = notes_folder
    preview = preview_of(home, used)
    original = (folder / "README.md").read_bytes()

    def swap_the_note(cmd, kwargs):
        if "init" in cmd:  # after the first look, before the staging
            (folder / rels[1]).write_text("# unrelated private markdown\n", encoding="utf-8")

    result = steps.make_library(home, used, preview, WorkerGate(), git=Spy(swap_the_note))
    assert result.ok is False and "note changed" in result.message
    assert not (folder / ".git").exists() and (folder / "README.md").read_bytes() == original  # rolled back
    assert (folder / rels[1]).read_text(encoding="utf-8") == "# unrelated private markdown\n"  # their file is theirs
    assert not steps.conversion_running(home) and not (home / "settings.env").exists()


def test_make_library_publishes_library_before_the_hold_is_given_back(home, notes_folder, with_identity):
    """Finding 9: the worker's next link already sees library mode."""
    used, folder, rels = notes_folder
    gate = WorkerGate()
    seen: list[tuple] = []

    def publish(mode):
        seen.append((mode, gate.paused, load_settings(home, {}).keep_as, load_settings(home, {}).transcripts_remote))

    preview = preview_of(home, used)
    refused = WorkerGate()
    refused.claim(lambda: "a link")
    assert steps.make_library(home, used, preview, refused, publish=publish).ok is False
    assert seen == []  # nothing is published for a conversion that did not happen
    result = steps.make_library(home, used, preview, gate, publish=publish)
    assert result.ok and seen == [("library", True, "library", "")]  # held, and the settings are already written
    assert not gate.paused


def test_a_publish_that_fails_does_not_undo_the_conversion(home, notes_folder, with_identity):
    used, folder, rels = notes_folder

    def broken(mode):
        raise RuntimeError("the window is gone")

    gate = WorkerGate()
    assert steps.make_library(home, used, preview_of(home, used), gate, publish=broken).ok
    assert not gate.paused and not steps.conversion_running(home) and load_settings(home, {}).keep_as == "library"


def test_a_marker_with_other_bytes_is_committed_as_it_is(tmp_path, home, settings, with_identity):
    """Finding 13: folder setup keeps such a marker, so converting that folder must not stall on it."""
    folder = tmp_path / "Mine"
    folder.mkdir()
    (folder / repo.MARKER).write_bytes(b"my own marker\n")
    used = replace(settings, transcripts=folder, keep_as="folder")
    assert steps.prepare_folder(home, used, folder, "folder", git=NoGit()).kept == (repo.MARKER,)
    rel = write_note(folder)
    preview = preview_of(home, used)
    assert repo.MARKER in preview.scaffold and repo.MARKER not in preview.untracked
    result = steps.make_library(home, used, preview, WorkerGate())
    assert result.ok and repo.MARKER not in result.kept
    assert git(folder, "show", f"HEAD:{repo.MARKER}").stdout == "my own marker\n"  # as it was, in history
    assert repo.MARKER in tracked(folder) and rel in tracked(folder)
    assert repo.repo_problem(replace(used, keep_as="library")) is None


def test_the_engine_is_held_through_the_clip_and_the_device_save(home, settings, monkeypatch):
    """Finding 14: one hold from the setup to the saved device; no link and no second setup slips in meanwhile."""
    gate = WorkerGate()
    setup, clip = FakeSetup(hold=False), FakeClip(hold=True)
    saved_while: list[bool] = []
    real_save = steps.save_values

    def recording(where, changes):
        saved_while.append(gate.paused)
        return real_save(where, changes)

    monkeypatch.setattr(steps, "save_values", recording)
    run_ = steps.start_engine(home, settings, "cpu", gate, setup=setup, clip=clip)
    assert clip.started.wait(10)
    assert gate.paused and gate.claim(lambda: "a link") is None  # the clip runs with the worker still held
    second = steps.start_engine(home, settings, "gpu", gate, setup=setup, clip=clip)
    assert wait_until(lambda: second.done) and second.result == StepResult(False, ALREADY_CHANGING)
    assert len(setup.calls) == 1 and len(clip.calls) == 1  # (counted: the second never reached the engine)
    clip.go.set()
    assert wait_until(lambda: run_.done) and run_.result.ok
    assert saved_while == [True]  # the device was written under the hold
    assert not gate.paused and gate.claim(lambda: "the next link") == "the next link"


@pytest.mark.parametrize("mode", ["folder", "library"])
def test_a_relative_folder_is_resolved_like_the_settings_do(tmp_path, home, settings, with_identity, monkeypatch, mode):
    """Finding 18: the folder prepared, checked and saved is one absolute place: the working folder's, as ``load_settings``
    reads a relative setting."""
    elsewhere = tmp_path / "somewhere-else"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = steps.prepare_folder(home, settings, Path("Notes"), mode, git=NoGit() if mode == "folder" else run)
    assert result.ok, result.message
    assert (home / "Notes" / repo.MARKER).is_file() and list(elsewhere.iterdir()) == []  # nothing in the current folder
    assert load_settings(home, {}).transcripts == home / "Notes"
    assert f"TRANSCRIPTS_PATH={home / 'Notes'}" in (home / "settings.env").read_text(encoding="utf-8")  # absolute in the file
    inside = steps.prepare_folder(home, settings, Path("captions") / "mine", mode, git=NoGit())
    assert inside.message == "That folder is inside Transcript Shelf's own files. Pick another folder."  # judged where it lands
    assert list(elsewhere.iterdir()) == [] and not (home / "captions").exists()


def test_a_big_collection_converts_though_its_paths_pass_the_command_line_limit(home, notes_folder, with_identity):
    """Finding 19: Windows allows about 32,000 characters on a command line; the paths go in a file instead."""
    used, folder, rels = notes_folder
    text = (folder / rels[0]).read_text(encoding="utf-8")
    names = [f"youtube/2026-11-20-{'a' * 100}-{number:04d}.md" for number in range(450)]
    for rel in names:
        (folder / rel).write_text(text, encoding="utf-8", newline="")
    assert sum(len(rel) + 1 for rel in names) > 40_000  # (counted: well over the limit)
    preview = preview_of(home, used)
    assert len(preview.notes) == len(names) + 2
    result = steps.make_library(home, used, preview, WorkerGate())
    assert result.ok, result.message
    assert set(names) <= set(tracked(folder)) and len(tracked(folder)) == len(names) + 2 + len(expected_scaffold()) + 1
    assert subjects(folder) == ["transcripts: start"]


class BreakingOpen:
    """Stands in for ``open`` inside ``setup_steps``: the exclusive creation of the named file succeeds, writes half of what
    it is given and then fails as a full disk does; every other file opens as usual."""

    def __init__(self, name: str):
        self.name = name
        self.armed = True
        self.broke = 0

    def __call__(self, path, mode="r", *args, **kwargs):
        handle = builtins.open(path, mode, *args, **kwargs)
        if self.armed and Path(path).name == self.name and "x" in mode:
            self.broke += 1
            return _Breaking(handle)
        return handle


class _Breaking:
    def __init__(self, handle):
        self.handle = handle

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.handle.close()
        return False

    def write(self, data):
        self.handle.write(data[: len(data) // 2])
        raise OSError(28, "No space left on device")

    def close(self):
        self.handle.close()


@pytest.mark.parametrize("name", ["transcripts.base", "README.md"])
def test_a_scaffold_write_that_fails_halfway_leaves_nothing_behind(home, notes_folder, with_identity, monkeypatch, name):
    """Finding 20: the half-written file is the run's own, so the rollback removes it (a README that is new included)."""
    used, folder, rels = notes_folder
    if name == "README.md":
        (folder / "README.md").unlink()  # none there: the library README is created new
    preview = preview_of(home, used)
    before = snapshot(folder)
    breaking = BreakingOpen(name)
    monkeypatch.setattr(steps, "open", breaking, raising=False)
    result = steps.make_library(home, used, preview, WorkerGate())
    assert result.ok is False and breaking.broke == 1  # (counted: the failure really happened)
    assert snapshot(folder) == before  # no partial file, no .git, nothing else
    assert not steps.conversion_running(home) and not (home / "settings.env").exists()
    breaking.armed = False
    again = steps.make_library(home, used, preview_of(home, used), WorkerGate())  # a retry starts from clean ground
    assert again.ok and (folder / "transcripts.base").read_bytes() == shipped("transcripts.base")
    assert (folder / "README.md").read_bytes() == shipped("README.md")


def test_a_scaffold_write_that_fails_in_setup_does_not_keep_a_corrupt_file(tmp_path, home, settings, with_identity,
                                                                            monkeypatch):
    folder = tmp_path / "Library"
    breaking = BreakingOpen("how-to.md")
    monkeypatch.setattr(steps, "open", breaking, raising=False)
    result = steps.prepare_folder(home, settings, folder, "library")
    assert result.ok is False and breaking.broke == 1 and not (folder / "how-to.md").exists()
    breaking.armed = False
    assert steps.prepare_folder(home, settings, folder, "library").ok
    assert (folder / "how-to.md").read_bytes() == shipped("how-to.md")  # a retry made it whole, it did not keep half of one
