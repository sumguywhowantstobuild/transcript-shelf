"""Filing a note: finding an earlier one, writing without replacing, and the repo boundary (its own git repo,
with the marker file)."""

import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from transcript_shelf.download import VideoInfo
from transcript_shelf.note import note_rel, render_note, yaml_text
from transcript_shelf.paragraphs import Paragraph
from transcript_shelf.proc import Result
from transcript_shelf import repo as repo_module
from transcript_shelf.repo import (
    MARKER, existing_tags, find_by_url, find_existing, note_path, repo_problem, write_new,
)
from transcript_shelf.settings import Settings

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


def test_write_new_never_deletes_or_truncates_somebody_elses_temporary_file(tmp_path, monkeypatch):
    """Review finding 8: the temporary name is fresh and made exclusively; a file under any name it could have is untouched,
    including the old predictable one, and only the file this call made is removed."""
    path = tmp_path / "youtube" / "n.md"
    path.parent.mkdir()
    others = {path.with_name(f"n.md.tmp-{os.getpid()}"): b"somebody's data", path.with_name("n.md.tmp-t0"): b"a synced copy",
              path.with_name("n.md.tmp-t1"): b"another writer's temp"}
    for other, data in others.items():
        other.write_bytes(data)
    feed = iter(["t0", "t1", "t2"])  # the first two names are taken: the third is the write's own
    monkeypatch.setattr(repo_module.secrets, "token_hex", lambda n=None: next(feed))
    write_new(path, "the note\n")
    assert path.read_bytes() == b"the note\n"
    assert {other: other.read_bytes() for other in others} == others  # nobody's file was deleted or truncated
    assert sorted(p.name for p in path.parent.iterdir()) == sorted(["n.md", *(o.name for o in others)])


def test_write_new_gives_up_when_every_temporary_name_is_taken_and_touches_nothing(tmp_path, monkeypatch):
    path = tmp_path / "n.md"
    taken = path.with_name("n.md.tmp-same")
    taken.write_bytes(b"theirs")
    monkeypatch.setattr(repo_module.secrets, "token_hex", lambda n=None: "same")
    with pytest.raises(OSError):
        write_new(path, "x")
    assert taken.read_bytes() == b"theirs" and not path.exists()


def test_write_new_makes_its_temporary_file_exclusively(tmp_path, monkeypatch):
    made = []
    real_open = open

    def watch(file, mode="r", *a, **k):
        made.append((Path(file).name, mode))
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(repo_module, "open", watch, raising=False)
    write_new(tmp_path / "a.md", "1")
    assert len(made) == 1 and made[0][0].startswith("a.md.tmp-") and "x" in made[0][1]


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


def test_unwritable_folder_refused(tmp_path, monkeypatch):
    repo = git_init(tmp_path / "transcripts")
    real_open = open

    def refuse(file, mode="r", *args, **kwargs):  # a read-only folder: a file cannot be created in it
        if "x" in mode or "w" in mode:
            raise PermissionError("read-only")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(repo_module, "open", refuse, raising=False)
    monkeypatch.setattr(repo_module, "ransomware_protection_on", lambda: False)
    message = repo_problem(make_settings(tmp_path, repo))
    assert "transcripts folder" in message and message.endswith("cannot be written to.")
    assert list(repo.glob(".write-probe*")) == []


def test_a_refused_write_with_ransomware_protection_on_names_it(tmp_path, monkeypatch):
    """Task 19 live check: Windows' Controlled folder access blocked the installed app in Documents (Defender event 1123)."""
    repo = git_init(tmp_path / "transcripts")
    real_open = open

    def refuse(file, mode="r", *args, **kwargs):
        if "x" in mode or "w" in mode:
            raise PermissionError("blocked")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(repo_module, "open", refuse, raising=False)
    monkeypatch.setattr(repo_module, "ransomware_protection_on", lambda: True)
    message = repo_problem(make_settings(tmp_path, repo))
    assert message == f"The transcripts folder at {repo} cannot be written to{repo_module.BLOCKED_BY_PROTECTION}"


def _windows_block(file, mode="r", *args, **kwargs):
    """How Windows' Controlled folder access really refuses an unknown program's new file (a probe exe, 2026-11-28):
    ``FileNotFoundError`` errno 2, not access denied, although the folder is there."""
    raise FileNotFoundError(2, "No such file or directory", str(file))


def test_the_protections_real_refusal_not_found_in_a_folder_that_is_there_names_it(tmp_path, monkeypatch):
    """Task 19 live re-run: the notice said only "cannot be written to" because the block comes back as file-not-found."""
    repo = git_init(tmp_path / "transcripts")
    real_open = open

    def blocked(file, mode="r", *args, **kwargs):
        if "x" in mode or "w" in mode:
            return _windows_block(file, mode)
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(repo_module, "open", blocked, raising=False)
    monkeypatch.setattr(repo_module, "ransomware_protection_on", lambda: True)
    message = repo_problem(make_settings(tmp_path, repo))
    assert message == f"The transcripts folder at {repo} cannot be written to{repo_module.BLOCKED_BY_PROTECTION}"
    assert list(repo.glob(".write-probe*")) == []


def test_not_found_with_the_protection_off_keeps_the_plain_words(tmp_path, monkeypatch):
    folder = tmp_path / "notes"
    folder.mkdir()
    monkeypatch.setattr(repo_module, "open", _windows_block, raising=False)
    monkeypatch.setattr(repo_module, "ransomware_protection_on", lambda: False)
    assert repo_module._probe_problem(folder, "The folder") == "The folder cannot be written to."


def test_not_found_because_the_folder_is_gone_never_blames_the_protection(tmp_path, monkeypatch):
    monkeypatch.setattr(repo_module, "open", _windows_block, raising=False)
    monkeypatch.setattr(repo_module, "ransomware_protection_on", lambda: True)
    assert repo_module._probe_problem(tmp_path / "gone", "The folder") == "The folder cannot be written to."


def test_a_write_that_fails_for_another_reason_never_blames_the_protection(tmp_path, monkeypatch):
    repo = git_init(tmp_path / "transcripts")
    real_open = open

    def full(file, mode="r", *args, **kwargs):
        if "x" in mode:
            raise OSError(28, "No space left on device")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(repo_module, "open", full, raising=False)
    monkeypatch.setattr(repo_module, "ransomware_protection_on", lambda: True)
    assert repo_problem(make_settings(tmp_path, repo)).endswith("cannot be written to.")


def test_the_protection_setting_is_read_from_its_policy_first_and_never_raises(monkeypatch):
    import winreg

    assert isinstance(repo_module.ransomware_protection_on(), bool)  # the real machine's setting, read only
    values = {repo_module._PROTECTION_POLICY_KEY: 2, repo_module._PROTECTION_KEY: 1}

    class Opened:
        def __init__(self, key):
            self.key = key

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def open_key(root, key):
        if key not in values:
            raise FileNotFoundError(key)
        return Opened(key)

    monkeypatch.setattr(winreg, "OpenKey", open_key)
    monkeypatch.setattr(winreg, "QueryValueEx", lambda opened, name: (values[opened.key], winreg.REG_DWORD))
    assert repo_module.ransomware_protection_on() is False  # a policy of 2 (audit only) wins over the setting's 1
    del values[repo_module._PROTECTION_POLICY_KEY]
    assert repo_module.ransomware_protection_on() is True
    values.clear()
    assert repo_module.ransomware_protection_on() is False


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


# -- Task 22, half 1: folder mode (no git), the probes, the marker, note_path ------------------------------------------

NO_LINKS = ("Notes can't be saved on this drive (it doesn't support the way the tool saves files safely). "
            "Pick a folder on your main drive.")


def folder_settings(tmp_path: Path, folder: Path) -> Settings:
    from dataclasses import replace

    return replace(make_settings(tmp_path, folder), keep_as="folder")


def plain_folder(path: Path, marker: bool = True) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if marker:
        (path / MARKER).write_bytes(b"")
    return path


class GitMustNotRun:
    def __init__(self):
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        raise AssertionError("folder mode must not run git")


def test_folder_mode_accepts_a_plain_folder_with_the_marker_and_runs_no_git(tmp_path):
    folder = plain_folder(tmp_path / "Transcripts")  # not a git repository
    spy = GitMustNotRun()
    assert repo_problem(folder_settings(tmp_path, folder), git=spy) is None
    assert spy.calls == [] and list(folder.glob(".write-probe*")) == []
    assert "not a git repository" in repo_problem(make_settings(tmp_path, folder))  # a library still needs the repo


def test_folder_mode_refuses_a_missing_folder_and_a_folder_without_the_marker(tmp_path):
    spy = GitMustNotRun()
    message = repo_problem(folder_settings(tmp_path, tmp_path / "nowhere"), git=spy)
    assert message == f"The transcripts folder was not found at {tmp_path / 'nowhere'}."
    bare = plain_folder(tmp_path / "bare", marker=False)
    message = repo_problem(folder_settings(tmp_path, bare), git=spy)
    assert message == f"The transcripts folder at {bare} is not a transcripts folder (no {MARKER} file)."
    assert spy.calls == [] and list(bare.iterdir()) == []  # nothing was written to it, not even a probe


def test_folder_inside_another_repo_accepted_in_folder_mode(tmp_path):
    outer = git_init(tmp_path / "somebody-elses-repo")
    folder = plain_folder(outer / "Documents" / "Transcripts")  # inside another repo, not its top
    spy = GitMustNotRun()
    assert repo_problem(folder_settings(tmp_path, folder), git=spy) is None and spy.calls == []
    assert "top folder" in repo_problem(make_settings(tmp_path, folder))  # a library would refuse it


def test_the_marker_in_a_parent_folder_does_not_count_in_folder_mode(tmp_path):
    parent = plain_folder(tmp_path / "parent")
    child = plain_folder(parent / "child", marker=False)
    assert "no .study-transcriber-repo file" in repo_problem(folder_settings(tmp_path, child))


def link_to_a_file(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("a file link needs a privilege this account does not have")


@pytest.mark.parametrize("mode", ["folder", "library"])
def test_marker_must_be_a_regular_file_at_the_top(tmp_path, mode, monkeypatch):
    def settings_for(path: Path) -> Settings:
        return folder_settings(tmp_path, path) if mode == "folder" else make_settings(tmp_path, path)

    def made(name: str) -> Path:
        return git_init(tmp_path / name, marker=False) if mode == "library" else plain_folder(tmp_path / name, marker=False)

    wrong = f"is not a transcripts {'folder' if mode == 'folder' else 'repo'} (no {MARKER} file)."
    as_folder = made("marker-is-a-folder")
    (as_folder / MARKER).mkdir()
    assert repo_problem(settings_for(as_folder)).endswith(wrong)
    real_target = tmp_path / "somewhere-else.txt"
    real_target.write_bytes(b"")
    as_link = made("marker-is-a-link")
    try:
        os.symlink(real_target, as_link / MARKER)
    except OSError:
        pass  # this account may not make a link: the next case judges a link the way the system says it is one
    else:
        assert repo_problem(settings_for(as_link)).endswith(wrong)
    on_the_system_says = made("system-says-link")  # where a link cannot be made: the link check decides
    (on_the_system_says / MARKER).write_bytes(b"")
    real = os.path.islink
    with monkeypatch.context() as patch:
        patch.setattr(os.path, "islink", lambda p: Path(p).name == MARKER and "system-says-link" in str(p) or real(p))
        assert repo_problem(settings_for(on_the_system_says)).endswith(wrong)
    fine = made("marker-is-a-file")
    (fine / MARKER).write_bytes(b"")
    assert repo_problem(settings_for(fine)) is None


def test_probe_never_touches_an_existing_file(tmp_path, monkeypatch):
    """A file under every name the probe could pick keeps its bytes, and what the probe made is all it removes."""
    tokens = [f"t{i}" for i in range(40)]
    for mode in ("folder", "library"):
        folder = git_init(tmp_path / f"{mode}-all-taken") if mode == "library" else plain_folder(tmp_path / f"{mode}-all-taken")
        settings = folder_settings(tmp_path, folder) if mode == "folder" else make_settings(tmp_path, folder)
        taken = {}
        for token in tokens:
            path = folder / f".write-probe-{token}"
            path.write_bytes(f"mine {token}".encode())
            taken[path] = path.read_bytes()
        feed = iter(tokens * 3)
        with monkeypatch.context() as patch:
            patch.setattr(repo_module.secrets, "token_hex", lambda n=None: next(feed))
            message = repo_problem(settings)
        assert message is not None and "cannot be written to" in message  # every name was taken: nothing could be made
        assert {path: path.read_bytes() for path in folder.glob(".write-probe*")} == taken  # all kept their bytes
    folder = plain_folder(tmp_path / "some-taken")
    occupied = {folder / ".write-probe-t0": b"keep zero", folder / ".write-probe-t1": b"keep one",
                folder / ".write-probe-t3": b"the link's name"}
    for path, data in occupied.items():
        path.write_bytes(data)
    feed = iter(tokens)  # t0 and t1 are taken (file name), t2 is made, t3 is taken (link name), t4 is the link's
    monkeypatch.setattr(repo_module.secrets, "token_hex", lambda n=None: next(feed))
    assert repo_problem(folder_settings(tmp_path, folder)) is None
    assert {p: p.read_bytes() for p in folder.glob(".write-probe*")} == occupied  # the probe's own two files are gone


def test_each_probe_picks_its_own_random_name(tmp_path, monkeypatch):
    folder = plain_folder(tmp_path / "Transcripts")
    seen = []
    real_open = open

    def watch(file, mode="r", *args, **kwargs):
        if "x" in mode:
            seen.append(Path(file).name)
        return real_open(file, mode, *args, **kwargs)

    tokens = iter(["aaaa1111", "bbbb2222"])
    asked = []
    linked = []
    real_link = os.link
    monkeypatch.setattr(repo_module, "open", watch, raising=False)
    monkeypatch.setattr(repo_module.secrets, "token_hex", lambda n=None: asked.append(n) or next(tokens))
    monkeypatch.setattr(os, "link", lambda a, b, *r, **k: linked.append((Path(a).name, Path(b).name)) or real_link(a, b))
    assert repo_problem(folder_settings(tmp_path, folder)) is None
    # two deterministic tokens: the probe asks for a random name twice (the file, then the link) and uses both
    assert len(asked) == 2 and seen == [".write-probe-aaaa1111"]
    assert linked == [(".write-probe-aaaa1111", ".write-probe-bbbb2222")]


@pytest.mark.parametrize("mode", ["folder", "library"])
def test_folder_without_hard_links_refused_in_plain_words(tmp_path, mode, monkeypatch):
    folder = git_init(tmp_path / "t") if mode == "library" else plain_folder(tmp_path / "t")
    settings = folder_settings(tmp_path, folder) if mode == "folder" else make_settings(tmp_path, folder)
    made = []

    def no_link(source, destination, *args, **kwargs):
        made.append((source, destination))
        raise OSError(1, "Incorrect function")  # what FAT32 and exFAT answer

    monkeypatch.setattr(os, "link", no_link)
    assert repo_problem(settings) == NO_LINKS
    assert made and list(folder.glob(".write-probe*")) == []  # the probe's own file is removed all the same


def test_a_hard_link_probe_that_works_leaves_nothing(tmp_path):
    folder = plain_folder(tmp_path / "t")
    assert repo_problem(folder_settings(tmp_path, folder)) is None
    assert sorted(p.name for p in folder.iterdir()) == [MARKER]


SHAPES_REFUSED = [
    "", "a.md", "youtube", "youtube/", "/youtube/a.md", "youtube//a.md", "youtube/a.txt", "youtube/a.md/", "youtube/.md",
    "youtube/sub/a.md", "../youtube/a.md", "youtube/../a.md", "youtube/..", "./youtube/a.md", "unknown/a.md",
    "YOUTUBE/a.md", "youtube\\a.md", "youtube/..\\a.md", "C:/x/a.md", "youtube/C:a.md", "youtube/a:b.md",
    "youtube/a.md:stream.md", "youtube/a\x00.md", "youtube/a\nb.md", "youtube/a*.md", "youtube/a?.md",
    "youtube/a|b.md", "youtube/a\"b.md", "\\\\host\\share\\youtube\\a.md",
]


@pytest.mark.parametrize("rel", SHAPES_REFUSED)
def test_note_path_refuses_a_shape_that_is_not_platform_slash_name_md(tmp_path, rel):
    assert note_path(tmp_path, rel) is None


def test_note_path_reads_long_and_odd_input_fast(tmp_path):
    """The shape check is a pattern over outside text: many inputs, the slowest measured in CPU time."""
    import time

    inputs = ["youtube/" + "a" * 500_000, "youtube/" + ".md" * 100_000, "youtube/" + "a." * 200_000 + "txt",
              "x" * 1_000_000, "youtube/" + "\\" * 100_000 + ".md", "youtube/" + "é" * 200_000 + ".md",
              "youtube/" + "a/" * 100_000 + ".md", "/" * 1_000_000]
    inputs += ["youtube/" + "a" * n + ".md" for n in (1, 10, 100, 1000)] * 5
    slowest = 0.0
    for text in inputs:
        started = time.thread_time()
        note_path(tmp_path, text)
        slowest = max(slowest, time.thread_time() - started)
    assert len(inputs) > 20 and slowest < 0.5


@pytest.mark.parametrize("rel", [None, 5, b"youtube/a.md", Path("youtube/a.md")])
def test_note_path_refuses_what_is_not_text(tmp_path, rel):
    assert note_path(tmp_path, rel) is None


@pytest.mark.parametrize("rel", ["youtube/2026-11-02-a-talk-abc123.md", "x/2026-11-02-x-1234567890123.md",
                                 "other/a note with spaces and é.md", "tiktok/2026-11-02-a.b-c.md"])
def test_note_path_gives_the_path_for_a_note_that_is_not_there_yet(tmp_path, rel):
    assert note_path(tmp_path, rel) == tmp_path / rel


def test_note_path_refuses_a_platform_folder_that_is_a_link_or_junction(tmp_path):
    root = plain_folder(tmp_path / "root")
    inside_root = root / "kept"
    inside_root.mkdir()
    make_dir_link(root / "youtube", inside_root)  # inside the folder, but still a link
    outside = tmp_path / "unrelated"
    outside.mkdir()
    make_dir_link(root / "tiktok", outside)
    assert note_path(root, "youtube/a.md") is None and note_path(root, "tiktok/a.md") is None
    assert note_path(root, "other/a.md") == root / "other" / "a.md"  # a plain folder (not made yet) is fine


def test_note_path_refuses_a_note_that_is_a_link(tmp_path):
    root = plain_folder(tmp_path / "root")
    outside = put(tmp_path / "unrelated", "secret.md", "x")
    (root / "youtube").mkdir()
    link_to_a_file(root / "youtube" / "linked.md", outside)
    assert note_path(root, "youtube/linked.md") is None


def test_note_path_refuses_what_the_system_says_is_a_link_without_resolving_it(tmp_path, monkeypatch):
    root = plain_folder(tmp_path / "root")
    put(root, "youtube/linked.md", "x")
    put(root, "youtube/plain.md", "x")
    real = os.path.islink
    monkeypatch.setattr(os.path, "islink", lambda p: Path(p).name == "linked.md" or real(p))
    resolved = []
    real_real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: resolved.append(Path(p).name) or real_real(p, *a, **k))
    assert note_path(root, "youtube/linked.md") is None
    assert "linked.md" not in resolved  # refused before it was resolved (a share behind a link is never touched)
    assert note_path(root, "youtube/plain.md") == root / "youtube" / "plain.md"


def test_note_path_refuses_a_path_whose_real_place_is_outside_the_folder(tmp_path, monkeypatch):
    root = plain_folder(tmp_path / "root")
    put(root, "youtube/odd.md", "x")
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: tmp_path / "elsewhere" / Path(p).name
                        if Path(p).name == "odd.md" else real(p, *a, **k))
    assert note_path(root, "youtube/odd.md") is None


def test_find_existing_skips_links_and_junctions(tmp_path, monkeypatch):
    outside = tmp_path / "unrelated"
    file_note(outside, info())  # outside/youtube/<note>
    root = tmp_path / "root"
    root.mkdir()
    make_dir_link(root / "youtube", outside / "youtube")
    assert find_existing(root, "youtube", "abc123") is None  # the linked platform folder is not offered
    touched = []
    real_glob = Path.glob
    with monkeypatch.context() as patch:
        patch.setattr(Path, "glob", lambda self, *a, **k: touched.append(self) or real_glob(self, *a, **k))
        assert find_existing(root, "youtube", "abc123") is None
    assert root / "youtube" not in touched  # not even listed
    # a note that is a link (where one cannot be made: as the system says) is not opened, and one resolving outside is not used
    plain = tmp_path / "plain"
    good = file_note(plain, info(video_id="zzz1"))
    linked = plain / "youtube" / "2026-11-02-linked-abc123.md"
    linked.write_bytes(good.read_bytes().replace(b"zzz1", b"abc123"))
    real_islink = os.path.islink
    opened = []
    real_open = Path.open
    with monkeypatch.context() as patch:
        patch.setattr(os.path, "islink", lambda p: Path(p).name == linked.name or real_islink(p))
        patch.setattr(Path, "open", lambda self, *a, **k: opened.append(self.name) or real_open(self, *a, **k))
        assert find_existing(plain, "youtube", "abc123") is None
    assert linked.name not in opened
    real_real = os.path.realpath
    odd = file_note(tmp_path / "odd-root", info(video_id="odd1"))
    with monkeypatch.context() as patch:
        patch.setattr(os.path, "realpath", lambda p, *a, **k: tmp_path / "elsewhere" / Path(p).name
                      if Path(p).name == odd.name else real_real(p, *a, **k))
        assert find_existing(tmp_path / "odd-root", "youtube", "odd1") is None
    assert find_existing(plain, "youtube", "zzz1") == good  # an ordinary note is still found


def test_front_matter_value_undoes_the_writers_escapes_in_one_pass(tmp_path):
    """The one reader with no YAML loader: ``\\"``, ``\\\\`` and ``\\x3c`` (the writer's ``<`` in a Templater tag), so a
    value that really holds the characters ``\\x3c%`` reads back as it was."""
    path = tmp_path / "note.md"
    for value in ('<% MU "a" %>', "\\x3c% as characters", "\\\\x3c%", 'MU \\ "<%', "a\\nb"):
        path.write_text(f"---\ntitle: {yaml_text(value)}\n---\n", encoding="utf-8", newline="\n")
        assert repo_module._front_matter_value(path, "title") == value
        assert "<%" not in path.read_text(encoding="utf-8")

