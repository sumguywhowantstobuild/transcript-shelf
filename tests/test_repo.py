"""Filing a note: finding an earlier one, writing without replacing, and the repo boundary (its own git repo,
with the marker file)."""

import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from study_transcriber.download import VideoInfo
from study_transcriber.note import note_rel, render_note
from study_transcriber.paragraphs import Paragraph
from study_transcriber.proc import Result
from study_transcriber.repo import MARKER, existing_tags, find_by_url, find_existing, repo_problem, write_new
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


# -- find_by_url (Task 10): a note filed under a link whose details could not be read ---------------------------


def dead_link_note(repo: Path, url: str, video_id: str = "file-aaaaaaaaaaaa", platform: str = "facebook") -> Path:
    video = info(platform=platform, video_id=video_id, title="From a file", creator="unknown", page_url=url)
    return file_note(repo, video, render_note(video, [], [Paragraph(0.0, "hello")], TODAY, url))


def test_find_by_url_returns_the_note_whose_url_is_this(tmp_path):
    url = "https://www.facebook.com/watch/?v=1"
    path = dead_link_note(tmp_path, url)
    assert find_by_url(tmp_path, "facebook", url) == path


def test_find_by_url_is_none_for_another_link_platform_or_an_empty_repo(tmp_path):
    assert find_by_url(tmp_path, "facebook", "https://www.facebook.com/watch/?v=1") is None  # no folder yet
    dead_link_note(tmp_path, "https://www.facebook.com/watch/?v=1")
    assert find_by_url(tmp_path, "facebook", "https://www.facebook.com/watch/?v=2") is None
    assert find_by_url(tmp_path, "facebook", "https://www.facebook.com/watch/?v=1&x=1") is None
    assert find_by_url(tmp_path, "tiktok", "https://www.facebook.com/watch/?v=1") is None


def test_find_by_url_compares_the_address_as_the_note_stores_it(tmp_path):
    # the note keeps the address with ( ) and spaces percent-encoded; the cleaned link is looked up the same way
    url = "https://other.example/a(b)?id=1"
    path = dead_link_note(tmp_path, url, platform="other")
    assert "%28b%29" in path.read_text(encoding="utf-8")
    assert find_by_url(tmp_path, "other", url) == path


def test_find_by_url_never_matches_an_empty_url(tmp_path):
    video = info(platform="other", video_id="file-bbbbbbbbbbbb", page_url="")
    text = render_note(video, [], [Paragraph(0.0, "x")], TODAY, "", source_file="a.mp4")
    file_note(tmp_path, video, text)
    assert find_by_url(tmp_path, "other", "") is None


def test_find_by_url_ignores_a_note_without_front_matter_and_a_temporary_file(tmp_path):
    url = "https://www.facebook.com/watch/?v=1"
    path = dead_link_note(tmp_path, url)
    (tmp_path / "facebook" / "2026-11-02-junk-x.md").write_text(f'url: "{url}"\n', encoding="utf-8")
    path.rename(path.with_name(path.name + ".tmp-1234"))
    assert find_by_url(tmp_path, "facebook", url) is None


URL = "https://www.facebook.com/watch/?v=1"


def test_find_by_url_does_not_follow_a_platform_folder_that_is_a_junction(tmp_path):
    outside = tmp_path / "unrelated"
    dead_link_note(outside, URL)  # outside/facebook/<note>
    repo = tmp_path / "repo"
    repo.mkdir()
    make_dir_link(repo / "facebook", outside / "facebook")
    assert find_by_url(repo, "facebook", URL) is None  # not offered as the existing note


def test_find_by_url_never_enumerates_or_resolves_a_linked_platform_folder(tmp_path, monkeypatch):
    outside = tmp_path / "unrelated"
    dead_link_note(outside, URL)
    repo = tmp_path / "repo"
    repo.mkdir()
    make_dir_link(repo / "facebook", outside / "facebook")
    touched = []
    real_glob, real_real = Path.glob, os.path.realpath
    monkeypatch.setattr(Path, "glob", lambda self, *a, **k: touched.append(("glob", self)) or real_glob(self, *a, **k))
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: touched.append(("real", Path(p))) or real_real(p, *a, **k))
    assert find_by_url(repo, "facebook", URL) is None
    assert repo / "facebook" not in [path for _, path in touched]  # neither listed nor resolved


def test_find_by_url_does_not_open_a_note_that_is_a_link(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    good = dead_link_note(repo, "https://www.facebook.com/watch/?v=2", video_id="file-bbbbbbbbbbbb")
    linked = repo / "facebook" / "2026-11-02-linked-x.md"
    linked.write_bytes(good.read_bytes().replace(b"v=2", b"v=1"))  # a note that holds the address looked for
    real = os.path.islink
    monkeypatch.setattr(os.path, "islink", lambda p: Path(p).name == linked.name or real(p))  # the system says: a link
    opened = []
    real_open = Path.open
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: opened.append(self.name) or real_open(self, *a, **k))
    assert find_by_url(repo, "facebook", URL) is None
    assert linked.name not in opened  # the link was refused before it was opened


def test_find_by_url_does_not_use_a_note_that_resolves_outside_the_repo(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    odd = dead_link_note(repo, URL)
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: tmp_path / "elsewhere" / Path(p).name
                        if Path(p).name == odd.name else real(p, *a, **k))
    assert find_by_url(repo, "facebook", URL) is None


def test_find_by_url_still_finds_a_note_in_a_plain_platform_folder(tmp_path):
    path = dead_link_note(tmp_path / "repo", URL)
    assert find_by_url(tmp_path / "repo", "facebook", URL) == path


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


# -- existing_tags (the add box offers them as completions) ---------------------------------------------


def put(repo: Path, rel: str, text: str | bytes) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return path


def front(tags: str) -> str:
    return f"---\ntype: transcript\ntags: {tags}\nsummary: x\n---\n\nbody\n"


def test_tag_completions_from_repo(tmp_path):
    put(tmp_path, "youtube/a.md", note_for(info(), tags=["python", "n8n"]))  # as the tool writes a note
    put(tmp_path, "tiktok/b.md", front("[python, ai/agents]"))
    put(tmp_path, "facebook/c.md", front("[Zeta]"))
    put(tmp_path, "instagram/d.md", front("[_private-1]"))
    put(tmp_path, "other/e.md", front("[misc]"))
    assert existing_tags(tmp_path) == ["Zeta", "_private-1", "ai/agents", "misc", "n8n", "python"]


def test_existing_tags_with_nothing_to_read_is_empty_and_never_raises(tmp_path):
    assert existing_tags(tmp_path) == []  # no platform folders
    assert existing_tags(tmp_path / "never-made") == []  # no repo folder
    (tmp_path / "youtube").mkdir()
    assert existing_tags(tmp_path) == []  # an empty folder
    put(tmp_path, "tiktok/no-tags.md", "---\ntype: transcript\n---\n")
    assert existing_tags(tmp_path) == []


def test_only_tags_obsidian_accepts_are_offered(tmp_path):
    put(tmp_path, "youtube/a.md", front('["ok", "has space", "123", "café", "a#b", "", 7, null, "fine-2"]'))
    assert existing_tags(tmp_path) == ["fine-2", "ok"]


def test_folders_outside_the_platform_folders_and_nested_ones_are_not_read(tmp_path):
    put(tmp_path, "notes/a.md", front("[elsewhere]"))
    put(tmp_path, "youtube/older/b.md", front("[nested]"))
    put(tmp_path, "youtube/c.txt", front("[not-markdown]"))
    put(tmp_path, "youtube/d.md", front("[here]"))
    assert existing_tags(tmp_path) == ["here"]


@pytest.mark.parametrize("text", [
    b"\xff\xfe\x00 not text at all",
    "no front matter at all",
    "---\ntags: [unclosed\n---\n",
    "---\ntags: just-a-string\n---\n",
    "---\ntags: {a: b}\n---\n",
    "---\n- a list\n- not a mapping\n---\n",
    "---\ntags: &x [one]\nmore: *x\n---\n",  # anchors and aliases are refused, as the checker refuses them
    "---\ntags: !!python/object/apply:os.getcwd []\n---\n",
])
def test_an_unreadable_note_is_skipped_and_the_others_still_count(tmp_path, text):
    put(tmp_path, "youtube/bad.md", text)
    put(tmp_path, "youtube/good.md", front("[kept]"))
    assert existing_tags(tmp_path) == ["kept"]


def test_a_folder_named_like_a_note_is_skipped(tmp_path):
    (tmp_path / "youtube" / "dir.md").mkdir(parents=True)
    put(tmp_path, "youtube/good.md", front("[kept]"))
    assert existing_tags(tmp_path) == ["kept"]


def test_a_note_that_cannot_be_opened_is_skipped(tmp_path, monkeypatch):
    put(tmp_path, "youtube/a.md", front("[one]"))
    put(tmp_path, "youtube/b.md", front("[two]"))
    real = Path.open

    def refuse_a(self, *args, **kwargs):
        if self.name == "a.md":
            raise PermissionError("locked")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", refuse_a)
    assert existing_tags(tmp_path) == ["two"]


def test_only_the_first_8_kib_of_a_note_is_read(tmp_path):
    big = front("[top]") + ("word " * 100_000) + "\n---\ntags: [from-the-body]\n---\n"
    put(tmp_path, "youtube/big.md", big)
    padded = "---\ntype: transcript\nsummary: " + ("x" * 9000) + "\ntags: [past-the-limit]\n---\n"
    put(tmp_path, "youtube/padded.md", padded)  # the closing line is beyond the first 8 KiB: not read as a whole
    assert existing_tags(tmp_path) == ["top"]


def make_dir_link(link: Path, target: Path) -> None:
    """A junction on Windows (a symbolic link where one cannot be made, and on other systems)."""
    if sys.platform == "win32":
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        if made.returncode == 0:
            assert os.path.isjunction(link)
            return
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        pytest.skip("neither a junction nor a symbolic link could be made here")


def test_a_platform_folder_that_is_a_link_to_somewhere_else_is_not_read(tmp_path):
    repo = tmp_path / "repo"
    outside = tmp_path / "unrelated"
    put(outside, "a.md", front("[leaked]"))
    put(repo, "tiktok/b.md", front("[mine]"))
    make_dir_link(repo / "youtube", outside)
    assert existing_tags(repo) == ["mine"]


def test_a_platform_folder_that_is_a_link_inside_the_repo_is_skipped_too(tmp_path):
    repo = tmp_path / "repo"
    put(repo, "kept/a.md", front("[behind-a-link]"))
    make_dir_link(repo / "youtube", repo / "kept")
    put(repo, "tiktok/b.md", front("[mine]"))
    assert existing_tags(repo) == ["mine"]


def test_a_link_is_never_resolved_so_a_share_behind_it_is_not_touched(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    put(repo, "tiktok/b.md", front("[mine]"))
    (tmp_path / "unrelated").mkdir()
    make_dir_link(repo / "youtube", tmp_path / "unrelated")
    resolved = []
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: resolved.append(Path(p)) or real(p, *a, **k))
    assert existing_tags(repo) == ["mine"]
    assert repo / "youtube" not in resolved and resolved  # resolving was used, but never on the link


def test_a_note_that_is_a_link_is_not_read(tmp_path):
    repo = tmp_path / "repo"
    outside = put(tmp_path / "unrelated", "secret.md", front("[leaked]"))
    put(repo, "youtube/good.md", front("[mine]"))
    try:
        os.symlink(outside, repo / "youtube" / "linked.md")
    except OSError:
        pytest.skip("a file link needs a privilege this account does not have")
    assert existing_tags(repo) == ["mine"]


def test_a_note_the_system_says_is_a_link_is_not_opened(tmp_path, monkeypatch):
    """The same rule where a file link cannot be made: the link check decides before the note is opened."""
    repo = tmp_path / "repo"
    put(repo, "youtube/linked.md", front("[leaked]"))
    put(repo, "youtube/good.md", front("[mine]"))
    real = os.path.islink
    monkeypatch.setattr(os.path, "islink", lambda p: Path(p).name == "linked.md" or real(p))
    opened = []
    real_open = Path.open
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: opened.append(self.name) or real_open(self, *a, **k))
    assert existing_tags(repo) == ["mine"]
    assert opened == ["good.md"]


def test_a_note_that_resolves_outside_the_repo_is_not_read(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    put(repo, "youtube/odd.md", front("[leaked]"))
    put(repo, "youtube/good.md", front("[mine]"))
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: tmp_path / "elsewhere" / Path(p).name
                        if Path(p).name == "odd.md" else real(p, *a, **k))
    assert existing_tags(repo) == ["mine"]


def test_a_note_with_windows_line_ends_and_a_byte_order_mark_is_read(tmp_path):
    put(tmp_path, "youtube/a.md", b"\xef\xbb\xbf" + front("[crlf]").replace("\n", "\r\n").encode("utf-8"))
    assert existing_tags(tmp_path) == ["crlf"]

