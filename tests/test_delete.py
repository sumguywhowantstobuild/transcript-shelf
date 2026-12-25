"""Deleting a note from a study library and bringing it back, against temp git repos only (nothing here touches a real
library, key or Recycle Bin): the one commit with the deleted-list entry, the checked path, the one git lock, and
everything put back when a step fails.

The words are the design note's own (``docs/design/2026-12-08-delete-and-obsidian-design.md``), written out here in
full so a change to them is a failing test."""

import hashlib
import json
import os
import threading
import time
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_captions_store import make_file_link
from test_commit import Spy, commit_count, git, head, make_bare
from test_repo import make_dir_link

from transcript_shelf import commit, deleted, worker
from transcript_shelf.commit import flush_outbox
from transcript_shelf.deleted import find_deleted
from transcript_shelf.download import VideoInfo
from transcript_shelf.line import FiledNote
from transcript_shelf.linestore import LineStore
from transcript_shelf.note import note_rel, render_note
from transcript_shelf.notetext import note_text
from transcript_shelf.paragraphs import Paragraph
from transcript_shelf.proc import Result, run
from transcript_shelf.settings import Settings

TODAY = date(2026, 12, 8)
PARAGRAPHS = [Paragraph(0.0, "First, make a loop."), Paragraph(14.0, "Then the rabbit goes round the tree.")]
CHANGED = "Not deleted: the note changed while the question was open. Open it again from the board."
STATE = ("Not deleted: the library is in the middle of a merge, or not on its main branch. Finish that first, then "
         "try again.")
SAVE_FAILED = ("Not deleted: the library's history couldn't be saved, so the note was put back as it was. Try again "
               "in a moment.")
LIST_UNREADABLE = "Not deleted: the deleted list (deleted.json) can't be read. Fix that first (see the notice above)."
NO_COPY = "No saved copy of this note was found in the library's history. File it anyway transcribes it again."
IN_THE_WAY = "Not brought back: a note is already at that place in your folder."


@pytest.fixture
def repo(tmp_path, repo_copy):
    return repo_copy(tmp_path / "transcripts")


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


@pytest.fixture
def store(tmp_path):
    line = LineStore(tmp_path / "line.db")
    yield line
    line.close()


@pytest.fixture
def settings(tmp_path, repo, home):
    return Settings(transcripts=repo, transcripts_remote="", engine=tmp_path / "engine",
                    ytdlp=tmp_path / "yt-dlp.exe", word_list="x.", home=home)


def info(**changes) -> VideoInfo:
    fields = dict(platform="youtube", video_id="abc123", title="How to tie a bowline knot", creator="Knot Lab",
                  duration_seconds=120, page_url="https://www.youtube.com/watch?v=abc123", is_live=False)
    fields.update(changes)
    return VideoInfo(**fields)


def file_it(repo: Path, *, committed: bool = True, text: str | None = None, **changes) -> str:
    """A note as the tool writes it (the real renderer), committed the way a batch commits it unless ``committed`` is
    False; its name in the repo."""
    made = info(**changes)
    rel = note_rel(made, TODAY)
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((text if text is not None else render_note(made, ["knots"], PARAGRAPHS, TODAY, "")).encode("utf-8"))
    if committed:
        git(repo, "add", "--", rel)
        git(repo, "commit", "-q", "--only", "-m", f"add {rel}", "--", rel)
    return rel


def add_tag(path: Path, tag: str) -> str:
    """A tag added by hand, as Obsidian's editor would: the note's text after it (the same note, still valid)."""
    text = path.read_text(encoding="utf-8").replace('"knots"', f'"knots", "{tag}"')
    assert tag in text
    path.write_text(text, encoding="utf-8", newline="")
    return text


def state(repo: Path) -> dict:
    """Everything a delete may touch, as git and the folder say it: the commit, the index, the status and every file's
    bytes. Two of these being equal is "put back as it was"."""
    files = {p.relative_to(repo).as_posix(): p.read_bytes() for p in repo.rglob("*")
             if p.is_file() and ".git" not in p.relative_to(repo).parts}
    return {"head": head(repo), "index": git(repo, "ls-files", "-s").stdout,
            "status": git(repo, "status", "--porcelain", "-z", "--untracked-files=all").stdout, "files": files}


def subjects(repo: Path, count: int = 5) -> list[str]:
    return git(repo, "log", f"-{count}", "--format=%s").stdout.splitlines()


def committed_paths(repo: Path) -> list[str]:
    return sorted(git(repo, "show", "--name-only", "--format=", "HEAD").stdout.split())


def delete(repo, rel, home, **kwargs):
    return commit.delete_note(repo, rel, home=home, today=lambda: TODAY, **kwargs)


class FailOn:
    """Real git, except that a call whose arguments hold ``word`` fails the way a refusing hook does."""

    def __init__(self, word: str) -> None:
        self.word = word
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if self.word in cmd:
            return Result(1, "", "hook said no")
        return run(cmd, **kwargs)


class Faults:
    """Real git, except that chosen calls fail the way a refusing hook or a taken ``index.lock`` does. Each rule is
    ``(word, first, count)``: the calls whose arguments hold ``word`` fail from the ``first``-th of them on, ``count`` of them
    (None: every one after)."""

    def __init__(self, *rules) -> None:
        self.rules = [[word, first, count, 0] for word, first, count in rules]
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        for rule in self.rules:
            word, first, count, _ = rule
            if word in cmd:
                rule[3] += 1
                if rule[3] >= first and (count is None or rule[3] < first + count):
                    return Result(1, "", "fatal: Unable to create index.lock: File exists.")
        return run(cmd, **kwargs)


class Blocking:
    """Real git, except that the first call whose arguments hold ``word`` waits, inside the call, until released."""

    def __init__(self, word: str) -> None:
        self.word = word
        self.inside = threading.Event()
        self.release = threading.Event()
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        if self.word in cmd and not self.inside.is_set():
            self.inside.set()
            assert self.release.wait(30), "the test never released the call"
        return run(cmd, **kwargs)


def in_thread(function, *args, **kwargs):
    """Start ``function`` on its own thread; the result (or error) is on the returned object once it has ended."""
    outcome = SimpleNamespace(value=None, error=None)

    def target():
        try:
            outcome.value = function(*args, **kwargs)
        except BaseException as error:  # noqa: BLE001  (handed back to the test)
            outcome.error = error

    outcome.thread = threading.Thread(target=target, daemon=True)
    outcome.thread.start()
    return outcome


def ended(outcome, seconds: float = 30):
    outcome.thread.join(seconds)
    assert not outcome.thread.is_alive(), "the call never ended"
    assert outcome.error is None, outcome.error
    return outcome.value


# -- the delete itself ---------------------------------------------------------------------------------------------


def test_delete_removes_the_note_and_adds_its_entry_in_one_commit(repo, home):
    rel = file_it(repo)
    before = commit_count(repo)
    result = delete(repo, rel, home)
    assert result == commit.DeleteResult(True, "Deleted: How to tie a bowline knot.")
    assert commit_count(repo) == before + 1
    assert subjects(repo, 1) == ["transcripts: delete"]
    assert committed_paths(repo) == sorted([rel, "deleted.json"])  # exactly these two paths, and nothing else
    assert not (repo / rel).exists()
    found = find_deleted(repo, "youtube", "abc123")
    assert found is not None and found.title == "How to tie a bowline knot" and found.deleted_on == TODAY
    assert git(repo, "show", f"HEAD^:{rel}").stdout.startswith("---")  # the note stays in the history
    assert git(repo, "status", "--porcelain").stdout == ""  # nothing half done


def test_delete_refuses_a_junction_platform_folder_and_a_linked_note(repo, home, tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    kept = file_it(repo, committed=False)  # a real note, to be moved out and linked in below
    name = kept.partition("/")[2]
    (outside / name).write_bytes((repo / kept).read_bytes())
    (repo / kept).unlink()
    (repo / "youtube").rmdir()
    make_dir_link(repo / "youtube", outside)
    before_outside = (outside / name).read_bytes()
    spy = Spy()
    result = delete(repo, kept, home, git=spy)
    assert result == commit.DeleteResult(False, CHANGED)
    assert (outside / name).read_bytes() == before_outside  # the outside file is untouched
    assert not any("rm" in cmd or "commit" in cmd for cmd, _ in spy.calls)  # nothing was asked of git
    os.rmdir(repo / "youtube")  # the junction itself, never what it points to
    # a note that is itself a link (the folder is real)
    real = file_it(repo, video_id="def456", title="Another one")
    target = tmp_path / "elsewhere.md"
    target.write_bytes((repo / real).read_bytes())
    (repo / real).unlink()
    make_file_link(repo / real, target, monkeypatch)
    spy = Spy()
    assert delete(repo, real, home, git=spy) == commit.DeleteResult(False, CHANGED)
    assert target.read_bytes() and not any("rm" in cmd or "commit" in cmd for cmd, _ in spy.calls)


def test_delete_refuses_a_folder_named_like_a_note(repo, home):
    rel = "youtube/2026-12-08-looks-like-a-note-x1.md"
    (repo / rel).mkdir(parents=True)
    (repo / rel / "inside.txt").write_bytes(b"not a note")
    result = delete(repo, rel, home)
    assert result == commit.DeleteResult(False, CHANGED)
    assert (repo / rel / "inside.txt").read_bytes() == b"not a note"
    assert delete(repo, "youtube/2026-12-08-not-there-x2.md", home) == commit.DeleteResult(False, CHANGED)  # gone too


def test_a_separator_in_the_title_never_reaches_the_path(repo, home):
    title = "a/b\\c"
    wrong = file_it(repo, video_id="sep1", title=title)
    right = file_it(repo, video_id="sep2", title="plain")
    assert not (repo / "youtube" / "a").exists() and "a/b" not in wrong
    result = delete(repo, wrong, home)
    assert result.ok and result.message == "Deleted: a/b\\c."
    assert not (repo / wrong).exists() and (repo / right).is_file()
    assert find_deleted(repo, "youtube", "sep1").title == title
    assert not (repo / "youtube" / "a").exists()  # no folder was made from the title


def test_a_note_not_yet_committed_is_committed_then_deleted_and_its_outbox_row_goes(repo, home, store, settings):
    rel = file_it(repo, committed=False)
    other = file_it(repo, committed=False, video_id="zzz9", title="Waiting for its batch")
    for each in (rel, other):
        store.outbox_add(each, hashlib.sha256((repo / each).read_bytes()).hexdigest())
    before = commit_count(repo)
    result = delete(repo, rel, home, store=store)
    assert result.ok
    assert commit_count(repo) == before + 2  # the note saved first, then deleted
    assert subjects(repo, 2) == ["transcripts: delete", "transcripts: file 1 note"]
    assert [row[0] for row in store.outbox_pending()] == [other]  # its row went, the other note's stayed
    assert git(repo, "log", "--format=%H", "--", rel).stdout.split().__len__() == 2  # in the history, added then deleted
    batch = flush_outbox(store, settings)  # the next batch reports nothing missing
    assert batch.committed == [other] and batch.dropped == [] and batch.refused is None
    brought = commit.bring_back(repo, rel, home=home)
    assert brought.ok and (repo / rel).is_file()  # and it can come back like any other


def test_a_deleted_list_change_waiting_in_the_outbox_goes_with_the_delete_commit(repo, home, store):
    gone = file_it(repo)
    (repo / "deleted.json").write_text(json.dumps([{"platform": "tiktok", "video_id": "old1", "title": "Old",
                                                    "deleted_on": "2026-11-03"}]) + "\n", encoding="utf-8")
    store.outbox_add("deleted.json", hashlib.sha256((repo / "deleted.json").read_bytes()).hexdigest())
    assert delete(repo, gone, home, store=store).ok
    assert store.outbox_pending() == []
    assert "deleted.json" in committed_paths(repo)
    assert {entry.video_id for entry in deleted.read_deleted(repo).entries} == {"old1", "abc123"}


def test_a_failed_delete_commit_puts_the_note_the_index_and_the_list_back(repo, home):
    gone = file_it(repo)
    other = file_it(repo, video_id="o2", title="Another note")
    (repo / "deleted.json").write_text(json.dumps([{"platform": "tiktok", "video_id": "old1", "title": "Old",
                                                    "deleted_on": "2026-11-03"}]) + "\n", encoding="utf-8")
    git(repo, "add", "--", "deleted.json")
    git(repo, "commit", "-q", "--only", "-m", "a list", "--", "deleted.json")
    # Another note staged beforehand, then changed again in the folder: its staged bytes are not the folder's.
    staged_text = (repo / other).read_text(encoding="utf-8") + "\nstaged line\n"
    (repo / other).write_text(staged_text, encoding="utf-8", newline="")
    git(repo, "add", "--", other)
    (repo / other).write_text(staged_text + "\nfolder line\n", encoding="utf-8", newline="")
    before = state(repo)
    assert len(before["files"]) >= 3 and before["index"] and before["status"]  # something was there to put back
    failing = FailOn("commit")
    result = delete(repo, gone, home, git=failing)
    assert result == commit.DeleteResult(False, SAVE_FAILED)
    assert any("commit" in cmd for cmd in failing.calls)  # the failure was reached after the first change
    assert state(repo) == before  # folder, index, status, commit and deleted.json bytes: all as they were
    staged = git(repo, "show", f":{other}").stdout
    assert "staged line" in staged and "folder line" not in staged  # the other note kept its staged bytes
    assert delete(repo, gone, home).ok  # and a later try works


def test_a_failure_before_any_commit_puts_back_what_it_touched_too(repo, home):
    gone = file_it(repo, committed=False)  # needs saving first: the first commit is the one that fails
    git(repo, "add", "--", gone)  # a note someone staged keeps its staged bytes, though the folder has moved on since
    add_tag(repo / gone, "added-after-staging")
    before = state(repo)
    assert delete(repo, gone, home, git=FailOn("commit")) == commit.DeleteResult(False, SAVE_FAILED)
    assert state(repo) == before


def test_a_delete_off_main_or_mid_merge_is_refused_in_plain_words(repo, home):
    rel = file_it(repo)
    git(repo, "checkout", "-q", "-b", "scratch")
    before = state(repo)
    assert delete(repo, rel, home) == commit.DeleteResult(False, STATE)
    assert state(repo) == before
    git(repo, "checkout", "-q", "main")
    marker = repo / ".git" / "MERGE_HEAD"
    marker.write_text("abc\n")
    before = state(repo)
    assert delete(repo, rel, home) == commit.DeleteResult(False, STATE)
    assert state(repo) == before
    marker.unlink()
    assert delete(repo, rel, home).ok
    assert commit.bring_back(repo, rel, home=home).ok
    git(repo, "checkout", "-q", "scratch")
    assert commit.bring_back(repo, rel, home=home) == commit.DeleteResult(False, STATE.replace("Not deleted", "Not brought back"))


def test_git_that_cannot_be_run_refuses_and_changes_nothing(repo, home):
    rel = file_it(repo)
    before = state(repo)

    def broken(cmd, **kwargs):
        raise FileNotFoundError("git")

    result = delete(repo, rel, home, git=broken)
    assert not result.ok and result.message.startswith("Not deleted: ")
    assert state(repo) == before


def test_delete_leaves_other_staged_and_changed_files_alone(repo, home):
    gone = file_it(repo)
    staged = file_it(repo, video_id="s2", title="Staged one")
    changed = file_it(repo, video_id="c3", title="Changed one")
    (repo / staged).write_text((repo / staged).read_text(encoding="utf-8") + "\nstaged\n", encoding="utf-8", newline="")
    git(repo, "add", "--", staged)
    (repo / changed).write_text((repo / changed).read_text(encoding="utf-8") + "\nchanged\n", encoding="utf-8",
                                newline="")
    (repo / "session.md").write_text("a session's own file\n", encoding="utf-8")
    index_before = {line.split("\t")[1]: line for line in git(repo, "ls-files", "-s").stdout.splitlines()}
    folder_before = {rel: (repo / rel).read_bytes() for rel in (staged, changed, "session.md")}
    assert delete(repo, gone, home).ok
    assert committed_paths(repo) == sorted([gone, "deleted.json"])
    index_after = {line.split("\t")[1]: line for line in git(repo, "ls-files", "-s").stdout.splitlines()}
    assert index_after[staged] == index_before[staged]  # still staged, with its staged bytes
    assert index_after[changed] == index_before[changed]
    assert {rel: (repo / rel).read_bytes() for rel in folder_before} == folder_before
    status = git(repo, "status", "--porcelain").stdout.splitlines()
    assert f"M  {staged}" in status and f" M {changed}" in status and "?? session.md" in status


def test_a_note_edited_by_hand_is_saved_first_and_comes_back_with_its_edit(repo, home):
    rel = file_it(repo)
    other = file_it(repo, video_id="o2", title="Left alone")
    edited = add_tag(repo / rel, "my-own-tag")
    (repo / other).write_text((repo / other).read_text(encoding="utf-8") + "\nunrelated edit\n", encoding="utf-8",
                              newline="")
    facts = commit.delete_facts(repo, rel, home=home)
    assert facts == commit.DeleteFacts("How to tie a bowline knot", "youtube", "link", True)
    assert delete(repo, rel, home).ok
    assert subjects(repo, 2) == ["transcripts: delete", "transcripts: save an edit"]
    saved = git(repo, "show", "--name-only", "--format=", "HEAD~1").stdout.split()
    assert saved == [rel]  # the save took that note only (--only)
    assert git(repo, "status", "--porcelain").stdout.splitlines() == [f" M {other}"]  # the other edit stays an edit
    assert commit.bring_back(repo, rel, home=home).ok
    assert (repo / rel).read_text(encoding="utf-8") == edited and "my-own-tag" in edited  # the edit came back
    assert note_text(repo / rel) is not None  # and it still reads as a note


def test_bring_back_my_note_restores_it_with_its_edits_and_takes_the_entry_off(repo, home):
    rel = file_it(repo)
    edited = add_tag(repo / rel, "a-hand-added-tag").encode("utf-8")
    (repo / "deleted.json").write_text(json.dumps([{"platform": "tiktok", "video_id": "old1", "title": "Old",
                                                    "deleted_on": "2026-11-03", "why": "kept field"}]) + "\n",
                                       encoding="utf-8")
    assert delete(repo, rel, home).ok and find_deleted(repo, "youtube", "abc123") is not None
    before = commit_count(repo)
    result = commit.bring_back(repo, rel, home=home)
    assert result == commit.DeleteResult(True, "Brought back: How to tie a bowline knot.")
    assert (repo / rel).read_bytes() == edited  # byte for byte the deleted version
    assert commit_count(repo) == before + 1 and subjects(repo, 1) == ["transcripts: restore"]
    assert committed_paths(repo) == sorted([rel, "deleted.json"])
    assert find_deleted(repo, "youtube", "abc123") is None  # the entry is gone,
    assert find_deleted(repo, "tiktok", "old1") is not None  # and only that one
    assert "kept field" in (repo / "deleted.json").read_text(encoding="utf-8")
    assert git(repo, "status", "--porcelain").stdout == ""


def test_bring_back_refuses_while_something_is_in_the_way_and_puts_back_a_failed_commit(repo, home):
    rel = file_it(repo)
    assert delete(repo, rel, home).ok
    (repo / rel).parent.mkdir(exist_ok=True)  # git took the emptied folder away with the note
    (repo / rel).write_bytes(b"a different file, put there since")
    before = state(repo)
    assert commit.bring_back(repo, rel, home=home) == commit.DeleteResult(False, IN_THE_WAY)
    assert state(repo) == before
    (repo / rel).unlink()
    before = state(repo)
    result = commit.bring_back(repo, rel, home=home, git=FailOn("commit"))
    assert result == commit.DeleteResult(False, "Not brought back: the library's history couldn't be saved, so "
                                         "nothing was changed. Try again in a moment.")
    assert state(repo) == before and not (repo / rel).exists()  # the restored file and the list are as before
    assert find_deleted(repo, "youtube", "abc123") is not None


def test_bring_back_refuses_a_video_that_was_filed_again(repo, home):
    rel = file_it(repo)
    assert delete(repo, rel, home).ok
    again = file_it(repo, title="How to tie a bowline knot, again")  # "File it anyway" files it under a new name
    assert again != rel
    result = commit.bring_back(repo, rel, home=home)
    assert result == commit.DeleteResult(False, "Not brought back: this video is already filed in your folder.")
    assert not (repo / rel).exists() and (repo / again).is_file()


def test_bring_back_my_note_finds_the_latest_deletion_by_front_matter_and_says_when_none(repo, home):
    # 0.2.0's procedure by hand (git rm, an entry, one commit), and a note renamed before it was deleted
    first = file_it(repo, video_id="v1", title="Deleted by hand")
    git(repo, "rm", "-q", "--", first)
    (repo / "deleted.json").write_text(json.dumps([{"platform": "youtube", "video_id": "v1", "title": "Deleted by hand",
                                                    "deleted_on": "2026-11-03"}]) + "\n", encoding="utf-8")
    git(repo, "add", "--", "deleted.json")
    git(repo, "commit", "-q", "--only", "-m", "transcripts: delete", "--", first, "deleted.json")
    assert commit.find_deletion(repo, "youtube", "v1") == first
    old = file_it(repo, video_id="v2", title="Renamed before it went")
    renamed = old.replace("renamed-before-it-went", "a-new-name")
    assert renamed != old
    git(repo, "mv", old, renamed)
    git(repo, "commit", "-q", "-m", "a rename", "--", old, renamed)
    assert commit.find_deletion(repo, "youtube", "v2") is None  # a rename is not a deletion
    assert delete(repo, renamed, home).ok
    assert commit.find_deletion(repo, "youtube", "v2") == renamed  # found by what the note says, not its name
    # deleted, brought back, edited and deleted again: the latest deletion is the one found, with its edit
    assert commit.bring_back(repo, renamed, home=home).ok
    add_tag(repo / renamed, "later-tag")
    assert delete(repo, renamed, home).ok
    assert commit.find_deletion(repo, "youtube", "v2") == renamed
    assert commit.bring_back(repo, renamed, home=home).ok and b"later-tag" in (repo / renamed).read_bytes()
    # none
    assert commit.find_deletion(repo, "youtube", "never-deleted") is None
    assert commit.find_deletion(repo, "tiktok", "v1") is None  # another site's id is another video
    assert commit.bring_back(repo, "youtube/2026-12-08-never-there-x9.md", home=home) == commit.DeleteResult(False, NO_COPY)


def rename_in_history(repo: Path, rel: str, new: str) -> None:
    """A rename the person made (Obsidian renames to whatever is typed, spaces and capitals included), saved as a commit."""
    git(repo, "mv", rel, new)
    git(repo, "commit", "-q", "-m", "a rename", "--", rel, new)


def test_a_note_renamed_to_a_name_with_spaces_is_found_entered_and_brought_back_by_what_it_says(repo, home):
    # The checker's file-name rule (<date>-<letters, digits, _ or ->.md) is not applied to a copy read from the history: the
    # video is told by the front matter's platform and id (design 2026-12-08), so Obsidian's usual "My talk.md" is still that
    # video.
    old = file_it(repo, video_id="sp1", title="Spaced out")
    renamed = "youtube/My talk.md"
    rename_in_history(repo, old, renamed)
    assert delete(repo, renamed, home).ok  # the app's own Delete: the entry comes from the note's front matter
    entry = find_deleted(repo, "youtube", "sp1")
    assert entry is not None and entry.title == "Spaced out"
    assert commit.find_deletion(repo, "youtube", "sp1") == renamed  # found by the front matter, not by the name
    assert commit.find_deletion(repo, "youtube", "sp2") is None  # another video is not it
    assert commit.bring_back(repo, renamed, home=home).ok and (repo / renamed).is_file()
    assert find_deleted(repo, "youtube", "sp1") is None  # the entry came off, so the copy was read


def test_a_spaced_name_is_no_way_round_the_rest_of_the_checker(repo, home):
    # Only the file-name rule is left out: a copy whose front matter is not a valid note, or says another site than its
    # folder, is still refused, so it is neither found nor entered.
    good = render_note(info(video_id="sp3", title="Wrong folder"), ["knots"], PARAGRAPHS, TODAY, "")
    other = good.replace('platform: "youtube"', 'platform: "tiktok"')
    assert other != good
    spaced = "youtube/Wrong folder.md"
    (repo / "youtube").mkdir(exist_ok=True)
    (repo / spaced).write_text(other, encoding="utf-8", newline="")
    git(repo, "add", "--", spaced)
    git(repo, "commit", "-q", "-m", "a note", "--", spaced)
    git(repo, "rm", "-q", "--", spaced)
    git(repo, "commit", "-q", "-m", "gone", "--", spaced)
    assert commit.find_deletion(repo, "tiktok", "sp3") is None  # not under its own site's folder
    assert commit.find_deletion(repo, "youtube", "sp3") is None  # and not as its folder's site
    broken = file_it(repo, video_id="sp4", title="Broken", text="---\nbroken: [\n---\nx\n")
    git(repo, "rm", "-q", "--", broken)
    git(repo, "commit", "-q", "-m", "gone", "--", broken)
    assert commit.find_deletion(repo, "youtube", "sp4") is None


def test_a_file_note_gets_no_entry_and_the_dropped_file_words(repo, home):
    rel = file_it(repo, video_id="file-3", title="Lecture 4", platform="other", page_url="https://e.invalid/lecture")
    facts = commit.delete_facts(repo, rel, home=home)
    assert facts == commit.DeleteFacts("Lecture 4", "other", "file", False)
    result = delete(repo, rel, home)
    assert result == commit.DeleteResult(True, "Deleted: Lecture 4.")
    assert committed_paths(repo) == [rel]  # the note only: no entry, the list never touched
    assert not (repo / "deleted.json").exists() and deleted.read_deleted(repo).entries == ()
    assert commit.bring_back(repo, rel, home=home).ok and (repo / rel).is_file()  # it comes back from the reply's rel


def test_a_note_the_checker_refuses_is_deleted_with_the_entry_from_its_last_saved_copy_or_none(repo, home):
    good = file_it(repo, video_id="r1", title="Saved fine")
    (repo / good).write_text("---\nbroken: [\n---\nhand edit\n", encoding="utf-8", newline="")  # refused now, fine at HEAD
    facts = commit.delete_facts(repo, good, home=home)
    assert facts.kind == "link" and facts.title == "Saved fine" and facts.edited
    assert delete(repo, good, home).ok and find_deleted(repo, "youtube", "r1").title == "Saved fine"
    never = file_it(repo, video_id="r2", title="Never fine", text="not a note at all\n")  # refused at HEAD too
    assert commit.delete_facts(repo, never, home=home).kind == "unknown"
    assert delete(repo, never, home).ok and find_deleted(repo, "youtube", "r2") is None
    assert deleted.read_deleted(repo).entries[0].video_id == "r1" and len(deleted.read_deleted(repo).entries) == 1


def test_an_unreadable_deleted_list_refuses_the_delete_and_changes_nothing(repo, home):
    rel = file_it(repo)
    (repo / "deleted.json").write_text("{ not json", encoding="utf-8")
    git(repo, "add", "--", "deleted.json")
    git(repo, "commit", "-q", "--only", "-m", "a broken list", "--", "deleted.json")
    before = state(repo)
    assert delete(repo, rel, home) == commit.DeleteResult(False, LIST_UNREADABLE)
    assert state(repo) == before and (repo / "deleted.json").read_text(encoding="utf-8") == "{ not json"
    assert commit.bring_back(repo, rel, home=home).message.startswith("Not brought back: the deleted list")


# -- the one git lock ----------------------------------------------------------------------------------------------


def pause() -> None:
    time.sleep(0.4)


def test_a_delete_and_a_batch_never_run_at_once(repo, home, store, settings, tmp_path):
    # 1) the batch commit holds the lock while a delete waits
    gone = file_it(repo)
    waiting = file_it(repo, committed=False, video_id="w1", title="Waiting")
    store.outbox_add(waiting, hashlib.sha256((repo / waiting).read_bytes()).hexdigest())
    batch_git = Blocking("commit")
    batch = in_thread(flush_outbox, store, settings, batch_git)
    assert batch_git.inside.wait(30)
    delete_git = Spy()
    deleting = in_thread(delete, repo, gone, home, git=delete_git)
    pause()
    assert delete_git.calls == [] and deleting.thread.is_alive()  # not one git call while the batch holds the lock
    batch_git.release.set()
    assert ended(batch).committed == [waiting]
    assert ended(deleting).ok
    # 2) a delete holds the lock while a batch waits
    other = file_it(repo, video_id="d2", title="Second to go")
    late = file_it(repo, committed=False, video_id="w2", title="Waiting too")
    store.outbox_add(late, hashlib.sha256((repo / late).read_bytes()).hexdigest())
    delete_git = Blocking("commit")
    deleting = in_thread(delete, repo, other, home, git=delete_git)
    assert delete_git.inside.wait(30)
    batch_git = Spy()
    batch = in_thread(flush_outbox, store, settings, batch_git)
    pause()
    assert batch_git.calls == [] and batch.thread.is_alive()
    delete_git.release.set()
    assert ended(deleting).ok
    assert ended(batch).committed == [late]
    assert {entry.video_id for entry in deleted.read_deleted(repo).entries} == {"abc123", "d2"}  # no entry lost


def test_a_push_holds_the_lock_and_so_does_the_worker_taking_a_video_off_the_list(repo, home, store, settings, tmp_path,
                                                                                   monkeypatch):
    monkeypatch.setattr(commit, "backup_privacy", lambda remote, github=None, git=None, cwd=None: "private")
    bare = make_bare(tmp_path / "remote.git")
    git(repo, "remote", "add", "origin", str(bare))
    pushing = replace(settings, transcripts_remote=str(bare))
    gone = file_it(repo)
    push_git = Blocking("push")
    push = in_thread(commit.push_backup, pushing, push_git, privacy=lambda remote: "private")
    assert push_git.inside.wait(30)
    delete_git = Spy()
    deleting = in_thread(delete, repo, gone, home, git=delete_git)
    pause()
    assert delete_git.calls == [] and deleting.thread.is_alive()
    push_git.release.set()
    assert ended(push).state == "pushed"
    assert ended(deleting).ok
    # the worker's take_off
    listed = json.loads((repo / "deleted.json").read_text(encoding="utf-8"))
    (repo / "deleted.json").write_text(json.dumps(listed + [{"platform": "tiktok", "video_id": "old1", "title": "Old",
                                                             "deleted_on": "2026-11-03"}]) + "\n", encoding="utf-8")
    other = file_it(repo, video_id="d3", title="Third")
    inside, release = threading.Event(), threading.Event()
    real_take_off = deleted.take_off

    def slow_take_off(repo_path, platform, video_id):
        inside.set()
        assert release.wait(30)
        return real_take_off(repo_path, platform, video_id)

    monkeypatch.setattr(worker, "take_off", slow_take_off)
    ctx = SimpleNamespace(settings=settings, line=store, live=None, say=lambda words: None)
    taking = in_thread(worker._take_off_the_list, ctx, "tiktok", "old1", "Old")
    assert inside.wait(30)
    delete_git = Spy()
    deleting = in_thread(delete, repo, other, home, git=delete_git)
    pause()
    assert delete_git.calls == [] and deleting.thread.is_alive()  # the list is the worker's while it rewrites it
    release.set()
    ended(taking)
    assert ended(deleting).ok
    assert {entry.video_id for entry in deleted.read_deleted(repo).entries} == {"d3", "abc123"}  # no entry lost


def test_the_lock_is_one_for_every_caller(repo):
    assert commit.git_lock() is commit.git_lock()
    with commit.git_lock():
        with commit.git_lock():  # a delete that saves first goes through the same lock twice on one thread
            pass


# -- the deleted list's writer -------------------------------------------------------------------------------------


ENTRY = {"platform": "youtube", "video_id": "abc123", "title": "A talk", "deleted_on": "2026-12-08"}


def test_add_entry_appends_keeps_the_others_and_replaces_the_same_video(repo):
    repo_file = repo / "deleted.json"
    repo_file.write_text(json.dumps([{"platform": "tiktok", "video_id": "t1", "title": "T", "deleted_on": "2026-11-03",
                                      "note": "kept"}]), encoding="utf-8")
    deleted.add_entry(repo, ENTRY)
    deleted.add_entry(repo, {**ENTRY, "title": "A talk again"})
    written = json.loads(repo_file.read_text(encoding="utf-8"))
    assert [(e["platform"], e["video_id"]) for e in written] == [("tiktok", "t1"), ("youtube", "abc123")]
    assert written[0]["note"] == "kept" and written[1]["title"] == "A talk again"
    assert repo_file.read_bytes().endswith(b"\n") and b"\r" not in repo_file.read_bytes()
    assert [p.name for p in repo.iterdir() if p.name.startswith(".deleted-")] == []  # no temporary file left


def test_add_entry_starts_a_list_and_refuses_an_unreadable_one_without_touching_it(repo):
    deleted.add_entry(repo, ENTRY)
    assert find_deleted(repo, "youtube", "abc123") is not None
    (repo / "deleted.json").write_text("[{\"platform\": 1}]", encoding="utf-8")
    with pytest.raises(deleted.ListUnreadable):
        deleted.add_entry(repo, ENTRY)
    assert (repo / "deleted.json").read_text(encoding="utf-8") == "[{\"platform\": 1}]"
    (repo / "deleted.json").unlink()
    with pytest.raises(ValueError):
        deleted.add_entry(repo, {**ENTRY, "deleted_on": "not a date"})


def test_the_filed_row_of_a_deleted_note_can_be_taken_off_the_board(store):
    note = FiledNote("youtube/2026-12-08-a-x.md", "A", "youtube", (), time.time(), "folder-a")
    other = FiledNote("youtube/2026-12-08-b-y.md", "B", "youtube", (), time.time(), "folder-a")
    elsewhere = FiledNote("youtube/2026-12-08-a-x.md", "A in another folder", "youtube", (), time.time(), "folder-b")
    for each in (note, other, elsewhere):
        store.add("https://e.invalid/" + each.title.replace(" ", "-"), "")
        store.done(store.next().id, each)
    assert len(store.filed_today()) == 3
    removed = store.filed_remove(note.rel, "folder-a")
    assert removed == [note]  # the row that went is handed back, so a bring back can put it on the board again
    assert sorted(row.title for row in store.filed_today()) == ["A in another folder", "B"]
    assert store.filed_remove(note.rel, "folder-a") == []
    store.filed_add(removed[0])  # H1: the same row, with its time, tags and folder
    assert sorted(row.title for row in store.filed_today()) == ["A", "A in another folder", "B"]
    assert note in store.filed_today()


def test_the_filed_rows_name_every_note_the_app_filed_in_a_folder_whatever_the_day(store):
    """The hand-change scan knows a note the app filed by its row (design 2026-12-08), also one filed days ago."""
    old = FiledNote("youtube/2026-11-01-old-x.md", "Old", "youtube", (), time.time() - 5 * 86400, "folder-a")
    unstamped = FiledNote("tiktok/2026-12-08-u-y.md", "Unstamped", "tiktok", (), time.time(), None)
    elsewhere = FiledNote("youtube/2026-12-08-e-z.md", "Elsewhere", "youtube", (), time.time(), "folder-b")
    for each in (old, unstamped, elsewhere):
        store.add("https://e.invalid/" + each.title, "")
        store.done(store.next().id, each)
    assert len(store.filed_today()) == 2  # the old one is not "today": the board's own list would have missed it
    assert store.filed_rels("folder-a") == {old.rel, unstamped.rel}  # a row from before folders were recorded counts
    assert store.filed_rels("folder-b") == {elsewhere.rel, unstamped.rel}
    assert store.filed_rels("folder-c") == {unstamped.rel}


# -- a put-back that fails, names that look like patterns, a save before a failed delete ----------------------------------

STUCK = ("Not deleted: the library's history could not be put back as it was, and the note's deletion may still be waiting "
         "in it. Look at the library before you try again.")
STUCK_BACK = ("Not brought back: the library's history could not be put back as it was, and the note may be waiting in it. "
              "Look at the library before you try again.")


@pytest.fixture(autouse=True)
def no_waiting_between_tries(monkeypatch):
    monkeypatch.setattr(commit, "_RETRY_SECONDS", 0, raising=False)


def test_a_put_back_that_cannot_reach_the_index_says_so_and_does_not_claim_it_put_it_back(repo, home):
    gone = file_it(repo)
    before = state(repo)
    stuck = Faults(("commit", 1, None), ("update-index", 1, None))  # index.lock taken for good
    result = delete(repo, gone, home, git=stuck)
    assert result == commit.DeleteResult(False, STUCK) and result.message != SAVE_FAILED
    assert (repo / gone).is_file()  # the file is back,
    assert gone not in git(repo, "ls-files").stdout.split()  # and the staged deletion is still there: said, not hidden
    assert state(repo) != before
    assert "index.lock" in (home / "commit-failure.log").read_text(encoding="utf-8")  # git's own words are kept


def test_a_put_back_tries_again_when_the_index_is_only_busy_a_moment(repo, home):
    gone = file_it(repo)
    before = state(repo)
    busy = Faults(("commit", 1, None), ("update-index", 1, 2))  # taken for two tries, free for the third
    assert delete(repo, gone, home, git=busy) == commit.DeleteResult(False, SAVE_FAILED)
    assert sum("update-index" in call for call in busy.calls) >= 3 and state(repo) == before
    assert delete(repo, gone, home).ok


def test_a_bring_back_whose_put_back_fails_says_so_too(repo, home):
    gone = file_it(repo)
    assert delete(repo, gone, home).ok
    result = commit.bring_back(repo, gone, home=home, git=Faults(("commit", 1, None), ("update-index", 1, None)))
    assert result == commit.DeleteResult(False, STUCK_BACK)


def test_git_reads_the_names_as_they_are_and_not_as_patterns(repo, home):
    sibling = "youtube/2026-12-08-week-3.md"  # what the pattern [3] would also match
    bracketed = "youtube/2026-12-08-week-[3].md"
    (repo / "youtube").mkdir()
    for rel in (sibling, bracketed):
        (repo / rel).write_bytes(f"notes of {rel}\n".encode())
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"add {rel}")
    (repo / sibling).write_bytes(b"an edit not saved yet\n")
    before_sibling = (repo / sibling).read_bytes()
    assert delete(repo, bracketed, home).ok
    assert not (repo / bracketed).exists() and (repo / sibling).read_bytes() == before_sibling
    assert committed_paths(repo) == [bracketed]  # the one note, not the one the pattern also names
    assert git(repo, "status", "--porcelain").stdout.splitlines() == [f" M {sibling}"]
    assert commit.bring_back(repo, bracketed, home=home).ok
    assert (repo / sibling).read_bytes() == before_sibling  # the restore did not overwrite its sibling
    assert (repo / bracketed).read_bytes() == f"notes of {bracketed}\n".encode()
    assert committed_paths(repo) == [bracketed]


def test_a_save_first_that_worked_takes_its_outbox_row_even_when_the_delete_then_fails(repo, home, store, settings):
    rel = file_it(repo, committed=False)
    store.outbox_add(rel, hashlib.sha256((repo / rel).read_bytes()).hexdigest())
    result = delete(repo, rel, home, store=store, git=Faults(("commit", 2, None)))  # the save is the first commit
    assert result == commit.DeleteResult(False, SAVE_FAILED)
    assert subjects(repo, 1) == ["transcripts: file 1 note"] and (repo / rel).is_file()  # the note is saved and still here
    assert store.outbox_pending() == []
    batch = flush_outbox(store, settings)
    assert batch.dropped == [] and batch.refused is None  # nothing is dropped as "already committed"
