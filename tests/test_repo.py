"""Filing a note: finding an earlier one, writing without replacing, and the repo boundary (its own git repo,
with the marker file)."""

import os
import subprocess
from datetime import date
from pathlib import Path

import pytest

from study_transcriber.download import VideoInfo
from study_transcriber.note import note_rel, render_note
from study_transcriber.paragraphs import Paragraph
from study_transcriber.proc import Result
from study_transcriber.repo import MARKER, find_existing, repo_problem, write_new
from study_transcriber.settings import Settings

TODAY = date(2026, 11, 2)


def git_init(path: Path, marker: bool = True) -> Path:
    """A git repo of its own at ``path``, with the marker file a transcripts repo has."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True, capture_output=True)
    if marker:
        (path / MARKER).write_bytes(b"")
    return path


def make_settings(tmp_path: Path, transcripts: Path) -> Settings:
    return Settings(transcripts=transcripts, transcripts_remote="", engine=tmp_path / "engine",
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


def test_repo_without_marker_refused(tmp_path):
    # A git repo's top folder that is not a transcripts repo (a notes hub, say): no marker file in it.
    other = git_init(tmp_path / "notes", marker=False)
    (other / "_meta").mkdir()
    (other / "_meta" / "schema.md").write_text("not transcripts\n", encoding="utf-8")
    message = repo_problem(make_settings(tmp_path, other))
    assert message == f"The transcripts folder at {other} is not a transcripts repo (no .study-transcriber-repo file)."
    assert MARKER == ".study-transcriber-repo"
    assert list(other.glob(".write-probe*")) == []  # nothing was written to it, not even the probe file


def test_a_marker_that_is_a_folder_does_not_count(tmp_path):
    repo = git_init(tmp_path / "transcripts", marker=False)
    (repo / MARKER).mkdir()
    assert repo_problem(make_settings(tmp_path, repo)) == (
        f"The transcripts folder at {repo} is not a transcripts repo (no .study-transcriber-repo file).")


def test_the_marker_in_a_parent_repo_does_not_make_a_subfolder_a_repo(tmp_path):
    repo = git_init(tmp_path / "transcripts")
    inner = git_init(repo / "inner", marker=False)  # a repo of its own inside the marked one, without a marker
    assert "not a transcripts repo" in repo_problem(make_settings(tmp_path, inner))


def test_the_marker_is_looked_for_after_the_git_checks(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert "not a git repository" in repo_problem(make_settings(tmp_path, plain))  # not the marker message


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

