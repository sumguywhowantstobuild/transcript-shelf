"""Filing a note: finding an earlier one, the hub's check, writing without replacing, and the repo boundary."""

import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from study_transcriber import hub
from study_transcriber.download import VideoInfo
from study_transcriber.hub import check_with_hub, find_existing, repo_problem, write_new
from study_transcriber.note import note_rel, render_note
from study_transcriber.paragraphs import Paragraph
from study_transcriber.proc import Result
from study_transcriber.settings import Settings
from study_transcriber.startup import Tools

FAKES = Path(__file__).parent / "fakes"
TODAY = date(2026, 11, 2)


@pytest.fixture
def tools():
    return Tools(ytdlp=["yt-dlp"], engine=["engine"], engine_dir=Path("engine"), ffprobe=["ffprobe"],
                 hub_python=[sys.executable, str(FAKES / "fake_checker.py")])


@pytest.fixture
def checker_calls(tmp_path, monkeypatch):
    log = tmp_path / "checker.log"
    monkeypatch.setenv("FAKE_CHECKER_LOG", str(log))
    return lambda: [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def git_init(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True, capture_output=True)
    return path


def make_settings(tmp_path: Path, transcripts: Path, hub_dir: Path | None = None) -> Settings:
    return Settings(hub=hub_dir or tmp_path / "hub", hub_python=tmp_path / "hub" / "python.exe",
                    transcripts=transcripts, transcripts_remote="", engine=tmp_path / "engine",
                    ytdlp=tmp_path / "yt-dlp.exe", word_list="Python.", home=tmp_path)


def info(**changes) -> VideoInfo:
    fields = dict(platform="youtube", video_id="abc123", title="A talk", creator="A speaker", duration_seconds=84,
                  page_url="https://www.youtube.com/watch?v=abc123", is_live=False)
    fields.update(changes)
    return VideoInfo(**fields)


def note_for(video: VideoInfo, tags=()) -> str:
    return render_note(video, list(tags), [Paragraph(0.0, "hello there")], TODAY, "https://youtu.be/abc123")


# -- find_existing -------------------------------------------------------------------------------


def file_note(repo: Path, video: VideoInfo, text: str | None = None) -> Path:
    path = repo / note_rel(video, TODAY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text is not None else note_for(video), encoding="utf-8", newline="\n")
    return path


def test_find_existing_returns_the_note_with_that_id(tmp_path):
    path = file_note(tmp_path, info())
    assert find_existing(tmp_path, "youtube", "abc123") == path


def test_find_existing_is_none_for_another_video_platform_or_an_empty_repo(tmp_path):
    assert find_existing(tmp_path, "youtube", "abc123") is None  # no platform folder yet
    file_note(tmp_path, info())
    assert find_existing(tmp_path, "youtube", "zzz999") is None
    assert find_existing(tmp_path, "tiktok", "abc123") is None


def test_find_existing_needs_the_id_in_the_front_matter_not_just_the_name(tmp_path):
    # "a/b" and "a_b" share the file-name part "a_b"; only the front matter tells them apart.
    file_note(tmp_path, info(video_id="a/b"))
    assert find_existing(tmp_path, "youtube", "a_b") is None
    assert find_existing(tmp_path, "youtube", "a/b") is not None


def test_find_existing_does_not_match_a_longer_id_ending_the_same_way(tmp_path):
    file_note(tmp_path, info(video_id="x-abc123"))
    assert find_existing(tmp_path, "youtube", "abc123") is None


def test_find_existing_reads_an_id_that_obsidian_rewrote_without_quotes(tmp_path):
    video = info()
    text = note_for(video).replace('video_id: "abc123"', "video_id: abc123")
    path = file_note(tmp_path, video, text)
    assert 'video_id: abc123' in path.read_text(encoding="utf-8")
    assert find_existing(tmp_path, "youtube", "abc123") == path


def test_find_existing_ignores_a_file_without_front_matter(tmp_path):
    video = info()
    file_note(tmp_path, video, "just some words\nvideo_id: \"abc123\"\n")
    assert find_existing(tmp_path, "youtube", "abc123") is None


def test_find_existing_ignores_a_half_written_temporary_file(tmp_path):
    video = info()
    path = file_note(tmp_path, video)
    path.rename(path.with_name(path.name + ".tmp-1234"))
    assert find_existing(tmp_path, "youtube", "abc123") is None


# -- check_with_hub ------------------------------------------------------------------------------


def run_check(tools, tmp_path, text="---\n---\n", rel="youtube/x.md"):
    return check_with_hub(tools, tmp_path / "hub", tmp_path / "repo", rel, text)


def test_check_runs_the_hub_script_with_root_and_the_text_on_stdin(tools, tmp_path, monkeypatch, checker_calls):
    monkeypatch.setenv("FAKE_CHECKER_MODE", "ok")
    assert run_check(tools, tmp_path, text="héllo\n", rel="youtube/x.md") == []
    (call,) = checker_calls()
    script = str(tmp_path / "hub" / "_meta" / "scripts" / "check_note.py")
    assert call["argv"] == [script, "--root", str(tmp_path / "repo"), "youtube/x.md"]
    assert call["text"] == "héllo\n"


def test_check_passes_a_rendered_note(tools, tmp_path):
    assert run_check(tools, tmp_path, text=note_for(info(), ["python"])) == []


def test_check_returns_the_problems_it_printed(tools, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CHECKER_MODE", "problems")
    monkeypatch.setenv("FAKE_CHECKER_LINES", "youtube/x.md: summary is required|youtube/x.md: url must start with http")
    assert run_check(tools, tmp_path) == ["youtube/x.md: summary is required", "youtube/x.md: url must start with http"]


def test_check_with_the_copy_of_the_rules_rejects_a_bad_note(tools, tmp_path):
    problems = run_check(tools, tmp_path, text="---\ntype: transcript\n---\nbody\n")
    assert problems and all(line.startswith("youtube/x.md: ") for line in problems)


@pytest.mark.parametrize("mode, detail", [
    ("usage", "usage: check_note.py"),        # exit 2: wrong usage
    ("silent_fail", "exit code 1"),            # says there are problems but names none
    ("chatty", "looks fine to me"),            # exit 0 but printed something: not a clean pass
])
def test_check_fails_closed_on_anything_but_a_clean_pass_or_a_list(tools, tmp_path, monkeypatch, mode, detail):
    monkeypatch.setenv("FAKE_CHECKER_MODE", mode)
    (line,) = run_check(tools, tmp_path)
    assert line.startswith("the hub's check could not run: ") and detail in line


def test_check_fails_closed_when_the_program_cannot_start(tmp_path):
    tools = Tools(ytdlp=["y"], engine=["e"], engine_dir=tmp_path, ffprobe=["f"],
                  hub_python=[str(tmp_path / "no-such-python.exe")])
    (line,) = run_check(tools, tmp_path)
    assert line.startswith("the hub's check could not run: ")


def test_check_that_hangs_is_stopped_and_fails_closed(tools, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CHECKER_MODE", "hang")
    monkeypatch.setattr(hub, "_CHECK_SECONDS", 1)
    assert run_check(tools, tmp_path) == ["the hub's check could not run: it took too long"]


# -- write_new -----------------------------------------------------------------------------------


def test_write_new_writes_the_text_as_utf8_with_unix_line_ends(tmp_path):
    path = tmp_path / "youtube" / "n.md"
    write_new(path, "héllo\nworld\n")
    assert path.read_bytes() == "héllo\nworld\n".encode("utf-8")
    assert [p.name for p in path.parent.iterdir()] == ["n.md"]  # no temporary file left


def test_write_new_never_replaces_a_file(tmp_path):
    path = tmp_path / "n.md"
    path.write_bytes(b"mine")
    with pytest.raises(FileExistsError):
        write_new(path, "other")
    assert path.read_bytes() == b"mine"
    assert [p.name for p in tmp_path.iterdir()] == ["n.md"]


def test_write_new_leftover_temp_linked_to_the_note_does_not_change_it(tmp_path):
    # A crash between the link and the removal leaves the temporary name and the note as one file. The next
    # write under the same temporary name must not write through it.
    path = tmp_path / "n.md"
    path.write_bytes(b"mine")
    os.link(path, path.with_name(f"n.md.tmp-{os.getpid()}"))
    with pytest.raises(FileExistsError):
        write_new(path, "other")
    assert path.read_bytes() == b"mine"


# -- repo_problem --------------------------------------------------------------------------------


def test_good_repo_accepted(tmp_path):
    repo = git_init(tmp_path / "transcripts")
    assert repo_problem(make_settings(tmp_path, repo)) is None
    assert list(repo.glob(".write-probe*")) == []  # the probe file is removed


def test_missing_folder_refused_and_named(tmp_path):
    message = repo_problem(make_settings(tmp_path, tmp_path / "nowhere"))
    assert "transcripts folder" in message and str(tmp_path / "nowhere") in message


def test_not_a_git_repo_refused(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    message = repo_problem(make_settings(tmp_path, folder))
    assert "transcripts folder" in message and "not a git repository" in message


def test_repo_subfolder_refused(tmp_path):
    repo = git_init(tmp_path / "transcripts")
    (repo / "youtube").mkdir()
    message = repo_problem(make_settings(tmp_path, repo / "youtube"))
    assert "transcripts folder" in message and "top folder" in message


def test_repo_inside_hub_refused(tmp_path):
    hub_dir = git_init(tmp_path / "hub")
    inner = git_init(hub_dir / "transcripts")  # a real repo of its own, but inside the hub
    message = repo_problem(make_settings(tmp_path, inner, hub_dir))
    assert "transcripts folder" in message and "inside the notes hub" in message


def test_the_hub_itself_refused(tmp_path):
    hub_dir = git_init(tmp_path / "hub")
    assert "inside the notes hub" in repo_problem(make_settings(tmp_path, hub_dir, hub_dir))


def test_junction_to_hub_refused(tmp_path):
    hub_dir = git_init(tmp_path / "hub")
    link = tmp_path / "looks-innocent"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(hub_dir)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("a junction could not be made here")
    message = repo_problem(make_settings(tmp_path, link, hub_dir))
    assert "inside the notes hub" in message
    assert (hub_dir / ".git").is_dir()  # nothing was written into the hub
    assert list(hub_dir.glob(".write-probe*")) == []


def test_repo_path_in_another_letter_case_accepted(tmp_path):
    repo = git_init(tmp_path / "transcripts")
    shouted = repo.parent / "TRANSCRIPTS"
    assert repo_problem(make_settings(tmp_path, shouted)) is None


def test_unwritable_folder_refused(tmp_path):
    repo = git_init(tmp_path / "transcripts")
    (repo / f".write-probe-{os.getpid()}").mkdir()  # the probe file cannot be created over a folder
    message = repo_problem(make_settings(tmp_path, repo))
    assert "transcripts folder" in message and "cannot be written to" in message


def test_git_that_cannot_run_refused(tmp_path):
    repo = git_init(tmp_path / "transcripts")

    def no_git(command, **kwargs):
        raise FileNotFoundError("git")

    assert "git could not be run" in repo_problem(make_settings(tmp_path, repo), git=no_git)


def test_git_is_asked_with_an_argument_list_in_the_folder_and_never_for_a_password(tmp_path):
    repo = git_init(tmp_path / "transcripts")
    seen = []

    def spy(command, **kwargs):
        seen.append((command, kwargs))
        return Result(0, str(repo) + "\n", "")

    assert repo_problem(make_settings(tmp_path, repo), git=spy) is None
    ((command, kwargs),) = seen
    assert command == ["git", "rev-parse", "--show-toplevel"] and kwargs["cwd"] == repo
    assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0" and kwargs["timeout"]


# -- the real checker ----------------------------------------------------------------------------


def test_real_hub_accepts_rendered_note(tmp_path):
    hub_dir = Path(os.environ.get("HUB_PATH") or Path.home() / "projects" / "notes")
    if not (hub_dir / "_meta" / "scripts" / "check_note.py").is_file():
        pytest.skip("notes hub not found")
    python = Path(os.environ.get("HUB_PYTHON") or hub_dir / ".venv" / "Scripts" / "python.exe")
    real = Tools(ytdlp=["y"], engine=["e"], engine_dir=tmp_path, ffprobe=["f"],
                 hub_python=[str(python) if python.is_file() else sys.executable])
    video = info(platform="tiktok", video_id="7696244076152229151", title='say "hi" ![p](https://e.invalid/p.png)',
                 page_url="https://www.tiktok.com/@c/video/7696244076152229151")
    text = note_for(video, ["python", "n8n"])
    assert check_with_hub(real, hub_dir, tmp_path, note_rel(video, TODAY), text) == []
    bad = text.replace("review: new", "review: maybe")
    assert check_with_hub(real, hub_dir, tmp_path, note_rel(video, TODAY), bad) != []
