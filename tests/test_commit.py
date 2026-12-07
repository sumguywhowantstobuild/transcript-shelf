"""Committing filed notes in batches and pushing them to the transcripts backup, against temp git repos and a
local bare remote. Nothing here touches a real repo or the network."""

import hashlib
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from transcript_shelf import commit
from transcript_shelf.commit import FlushResult, PushResult, flush_outbox, push_backup
from transcript_shelf.linestore import LineStore
from transcript_shelf.proc import Result, run
from transcript_shelf.settings import Settings
from pid_guard import open_listed, stop_and_close
from test_proc import wait_until_gone

FAKE_GIT_HANG = Path(__file__).parent / "fakes" / "fake_git_hang.py"
NOTE = "youtube/2026-11-02-a-talk-abc123.md"
OTHER = "tiktok/2026-11-02-another-77.md"
THIRD = "other/2026-11-02-third-9.md"


def git(repo, *args, check=True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check)


def local_identity(path: Path) -> None:
    """The repo's own identity (CI has none), no signing, and no hooks: a laptop's machine-wide hooks path may
    refuse commits by an author it does not know."""
    for name, value in (("user.name", "Test"), ("user.email", "test@example.invalid"),
                        ("commit.gpgsign", "false"), ("core.autocrlf", "false"),
                        ("core.hooksPath", str(path.parent / "no-hooks"))):
        git(path, "config", name, value)


def make_repo(path: Path) -> Path:
    """A repo on main with its own identity and one commit."""
    path.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True, capture_output=True)
    local_identity(path)
    (path / "README.md").write_text("transcripts\n", encoding="utf-8")
    git(path, "add", "--", "README.md")
    git(path, "commit", "-q", "-m", "first")
    return path


def make_bare(path: Path) -> Path:
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path)], check=True, capture_output=True)
    return path


@pytest.fixture(autouse=True)
def backup_is_private(monkeypatch):
    """These tests are about commits and pushes to a local bare folder, which is not a GitHub address; the privacy check
    that stands in front of every push (``test_backup_privacy.py`` tests it) is told "private" here, and no test in this
    file reaches GitHub."""
    monkeypatch.setattr(commit, "backup_privacy", lambda remote, github=None, git=None, cwd=None: "private")


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "transcripts")


@pytest.fixture
def remote(tmp_path, repo):
    bare = make_bare(tmp_path / "remote.git")
    git(repo, "remote", "add", "origin", str(bare))
    return bare


@pytest.fixture
def settings(tmp_path, repo):
    return Settings(transcripts=repo,
                    transcripts_remote="", engine=tmp_path / "engine", ytdlp=tmp_path / "yt-dlp.exe",
                    word_list="x.", home=tmp_path / "home")


@pytest.fixture
def pushing(settings, remote):
    """Settings with the backup address set to the local bare remote."""
    from dataclasses import replace

    return replace(settings, transcripts_remote=str(remote))


@pytest.fixture
def store(tmp_path):
    line = LineStore(tmp_path / "line.db")
    yield line
    line.close()


class Spy:
    """Passes every call to ``real`` (or ``handler`` when it answers) and records the arguments."""

    def __init__(self, handler=None, real=run):
        self.calls: list[tuple[list[str], dict]] = []
        self.handler = handler
        self.real = real

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        if self.handler is not None:
            answer = self.handler(list(cmd), kwargs)
            if answer is not None:
                return answer
        return self.real(cmd, **kwargs)

    def commands(self, word) -> list[list[str]]:
        return [c for c, _ in self.calls if word in c]


def file_note(store, repo, rel=NOTE, text="---\ntype: transcript\n---\nHello\n") -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    path.write_bytes(data)
    store.outbox_add(rel, hashlib.sha256(data).hexdigest())
    return rel


def last_commit_files(repo) -> list[str]:
    return git(repo, "show", "--name-only", "--format=", "HEAD").stdout.split()


def head(repo) -> str:
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def commit_count(repo) -> int:
    return int(git(repo, "rev-list", "--count", "HEAD").stdout)


# -- flush_outbox: what gets committed -----------------------------------------------------------


def test_flush_with_an_empty_outbox_makes_no_git_calls(store, settings):
    spy = Spy()
    assert flush_outbox(store, settings, git=spy) == FlushResult([], [], None)
    assert spy.calls == []


def test_commit_only_takes_outbox_notes(store, settings, repo):
    (repo / "session.md").write_text("a session's own edit\n", encoding="utf-8")
    git(repo, "add", "--", "session.md")  # staged by someone else, not in the outbox
    file_note(store, repo)
    result = flush_outbox(store, settings)
    assert result == FlushResult([NOTE], [], None)
    assert last_commit_files(repo) == [NOTE]
    assert git(repo, "diff", "--cached", "--name-only").stdout.split() == ["session.md"]  # still staged, not committed
    assert git(repo, "log", "-1", "--format=%s").stdout.strip() == "transcripts: file 1 note"
    assert store.outbox_pending() == []


def test_one_commit_for_a_batch_and_the_message_counts_the_notes(store, settings, repo):
    before = commit_count(repo)
    rels = [file_note(store, repo, rel) for rel in (NOTE, OTHER, THIRD)]
    result = flush_outbox(store, settings)
    assert result.committed == rels and result.refused is None and result.dropped == []
    assert commit_count(repo) == before + 1
    assert sorted(last_commit_files(repo)) == sorted(rels)
    assert git(repo, "log", "-1", "--format=%s").stdout.strip() == "transcripts: file 3 notes"
    assert store.outbox_pending() == []


def test_git_runs_as_argument_lists_with_the_notes_after_dashes(store, settings, repo):
    rels = [file_note(store, repo, NOTE), file_note(store, repo, OTHER)]
    spy = Spy()
    flush_outbox(store, settings, git=spy)
    assert spy.calls and all(isinstance(cmd, list) and cmd[0] == "git" for cmd, _ in spy.calls)
    assert all(kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0" for _, kwargs in spy.calls)
    (add,) = spy.commands("add")
    (commit_call,) = spy.commands("commit")
    assert add[:3] == ["git", "-C", str(repo)] and add[3:] == ["add", "--", *rels]
    assert commit_call[:3] == ["git", "-C", str(repo)]
    assert commit_call[3:] == ["commit", "--only", "-m", "transcripts: file 2 notes", "--", *rels]
    for cmd, _ in spy.calls:
        assert not {"pull", "fetch", "push", "--force", "-f"} & set(cmd)


# -- flush_outbox: refusals ----------------------------------------------------------------------


def test_not_on_main_refused_then_retried(store, settings, repo):
    git(repo, "checkout", "-q", "-b", "scratch")
    file_note(store, repo)
    before = head(repo)
    result = flush_outbox(store, settings)
    assert result.committed == [] and result.dropped == []
    assert result.refused.startswith("commit: ") and "scratch" in result.refused and "main" in result.refused
    assert store.outbox_pending() == [(NOTE, hashlib.sha256((repo / NOTE).read_bytes()).hexdigest())]
    assert head(repo) == before and git(repo, "diff", "--cached", "--name-only").stdout.strip() == ""
    git(repo, "checkout", "-q", "main")
    again = flush_outbox(store, settings)
    assert again == FlushResult([NOTE], [], None) and last_commit_files(repo) == [NOTE]
    assert store.outbox_pending() == []


def test_detached_head_refused(store, settings, repo):
    git(repo, "checkout", "-q", "--detach")
    file_note(store, repo)
    result = flush_outbox(store, settings)
    assert result.refused and "main" in result.refused and len(store.outbox_pending()) == 1


@pytest.mark.parametrize("marker, kind", [("MERGE_HEAD", "file"), ("rebase-merge", "dir"), ("rebase-apply", "dir")])
def test_rebase_in_progress_refused(store, settings, repo, marker, kind):
    gitdir = repo / ".git" / marker
    gitdir.write_text("abc\n") if kind == "file" else gitdir.mkdir()
    file_note(store, repo)
    before = head(repo)
    result = flush_outbox(store, settings)
    assert result.committed == [] and result.refused.startswith("commit: ") and "merge or rebase" in result.refused
    assert head(repo) == before and len(store.outbox_pending()) == 1
    if kind == "file":
        gitdir.unlink()
    else:
        gitdir.rmdir()
    assert flush_outbox(store, settings).committed == [NOTE]


def test_the_commit_message_names_the_count_in_plain_words(store, settings, repo):
    assert [commit_message(store, settings, repo, [NOTE]), commit_message(store, settings, repo, [OTHER, THIRD])] == [
        "transcripts: file 1 note", "transcripts: file 2 notes"]


def commit_message(store, settings, repo, rels) -> str:
    for rel in rels:
        file_note(store, repo, rel)
    assert flush_outbox(store, settings).committed == rels
    return git(repo, "log", "-1", "--format=%s").stdout.strip()


def test_a_refused_commit_keeps_the_rows_and_shows_only_fixed_words(store, settings, repo):
    file_note(store, repo)
    hook_words = "error: pre-commit hook said no (C:\\Users\\someone\\secret-token-1234)"
    refuse = Spy(lambda cmd, kw: Result(1, "", hook_words + "\nsecond line") if "commit" in cmd else None)
    result = flush_outbox(store, settings, git=refuse)
    assert result.committed == [] and result.refused == COMMIT_REFUSED
    assert "hook" not in result.refused and "secret" not in result.refused and "second line" not in result.refused
    assert len(store.outbox_pending()) == 1


COMMIT_REFUSED = "commit: git did not accept the commit, so the notes are kept and tried again after the next batch."


def test_git_own_words_about_a_refused_commit_go_to_the_log_only(store, settings, repo):
    file_note(store, repo)
    refuse = Spy(lambda cmd, kw: Result(1, "out words", "error: pre-commit hook said no\nsecond line")
                 if "commit" in cmd else None)
    flush_outbox(store, settings, git=refuse)
    log = settings.home / "commit-failure.log"
    text = log.read_text(encoding="utf-8")
    assert "pre-commit hook said no" in text and "second line" in text and "out words" in text
    flush_outbox(store, settings, git=Spy(lambda cmd, kw: Result(1, "", "a newer refusal") if "commit" in cmd else None))
    assert "a newer refusal" in log.read_text(encoding="utf-8") and "pre-commit" not in log.read_text(encoding="utf-8")


def test_the_log_is_cut_short_and_a_log_that_cannot_be_written_never_stops_the_commit_step(store, settings, repo,
                                                                                          monkeypatch):
    file_note(store, repo)
    huge = Spy(lambda cmd, kw: Result(1, "", "x" * 500_000) if "commit" in cmd else None)
    flush_outbox(store, settings, git=huge)
    assert 0 < (settings.home / "commit-failure.log").stat().st_size < 20_000
    (settings.home / "commit-failure.log").unlink()
    (settings.home / "commit-failure.log").mkdir()  # a folder in the way: the log cannot be written
    result = flush_outbox(store, settings, git=huge)
    assert result.refused == COMMIT_REFUSED and len(store.outbox_pending()) == 1


def test_a_state_problem_shows_no_raw_git_words(store, settings, repo):
    file_note(store, repo)
    raw = Spy(lambda cmd, kw: Result(128, "", "fatal: not a git repository (secret-path-9)") if "rev-parse" in cmd else None)
    result = flush_outbox(store, settings, git=raw)
    assert result.refused == "commit: git could not read the transcripts repo. The notes are kept."
    assert "secret-path" in (settings.home / "commit-failure.log").read_text(encoding="utf-8")


def test_git_that_cannot_run_refuses_and_keeps_the_rows(store, settings, repo):
    file_note(store, repo)

    def broken(cmd, **kwargs):
        raise FileNotFoundError("git (the system cannot find C:\\hidden\\path)")

    result = flush_outbox(store, settings, git=broken)
    assert result.refused == "commit: git could not be run. The notes are kept."
    assert "hidden" not in result.refused
    assert len(store.outbox_pending()) == 1


def test_an_outbox_row_reaches_a_file_only_through_note_path(store, settings, repo, tmp_path):
    """A platform folder that is a link inside the repo is no place for a note the tool commits: the row is dropped
    unread, not followed."""
    from test_repo import make_dir_link

    real = repo / "kept"
    real.mkdir()
    (real / "x.md").write_text("a note behind a link\n", encoding="utf-8")
    make_dir_link(repo / "youtube", real)
    store.outbox_add("youtube/x.md", hashlib.sha256((real / "x.md").read_bytes()).hexdigest())
    spy = Spy()
    result = flush_outbox(store, settings, git=spy)
    assert result.committed == [] and result.dropped == [("youtube/x.md", "only notes and the deleted list are committed")]
    assert spy.commands("add") == [] and store.outbox_pending() == []


def test_hand_changes_never_look_at_a_note_behind_a_link(repo, tmp_path):
    from test_repo import make_dir_link

    real = repo / "kept"
    real.mkdir()
    (real / "x.md").write_text("---\ntitle: Behind a link\n---\n", encoding="utf-8")
    make_dir_link(repo / "youtube", real)
    fake = Spy(lambda cmd, kw: Result(0, "?? youtube/x.md\0", "") if "status" in cmd else None)
    assert commit.hand_changes(repo, git=fake) == commit.HandChanges((), (), None)  # not reported, not opened


def test_git_that_hangs_on_the_commit_refuses_and_keeps_the_rows(store, settings, repo):
    file_note(store, repo)
    hang = Spy(lambda cmd, kw: Result(-1, "", "", True) if "commit" in cmd else None)
    result = flush_outbox(store, settings, git=hang)
    assert result.refused and "took too long" in result.refused and len(store.outbox_pending()) == 1


# -- flush_outbox: notes that leave the outbox without a commit ----------------------------------


def test_edited_note_not_sent(store, settings, repo):
    file_note(store, repo)
    file_note(store, repo, OTHER)
    (repo / NOTE).write_bytes(b"---\ntype: transcript\n---\nA session changed this\n")
    before = commit_count(repo)
    spy = Spy()
    result = flush_outbox(store, settings, git=spy)
    assert result.committed == [OTHER] and result.refused is None
    assert result.dropped == [(NOTE, "changed since it was filed; left for the session that edited it")]
    assert last_commit_files(repo) == [OTHER] and commit_count(repo) == before + 1
    assert all(NOTE not in cmd for cmd, _ in spy.calls if "add" in cmd or "commit" in cmd)  # never handed to git add
    assert store.outbox_pending() == []


def test_already_committed_dropped(store, settings, repo):
    file_note(store, repo)
    git(repo, "add", "--", NOTE)
    git(repo, "commit", "-q", "-m", "someone committed it first")
    before = commit_count(repo)
    result = flush_outbox(store, settings)
    assert result == FlushResult([], [(NOTE, "already committed")], None)
    assert commit_count(repo) == before and store.outbox_pending() == []


def test_missing_file_dropped(store, settings, repo):
    file_note(store, repo)
    (repo / NOTE).unlink()
    result = flush_outbox(store, settings)
    assert result == FlushResult([], [(NOTE, "the file is gone")], None)
    assert store.outbox_pending() == []


def deny_reading(monkeypatch, name: str, error=PermissionError):
    """Reading the note called ``name`` fails (an editor's lock, a sharing violation); others read as usual."""
    real = Path.read_bytes

    def read_bytes(self):
        if self.name == name:
            raise error(13, "in use by another process")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    return lambda: monkeypatch.setattr(Path, "read_bytes", real)


def test_a_note_that_cannot_be_read_just_now_keeps_its_row_and_the_others_commit(store, settings, repo, monkeypatch):
    file_note(store, repo, NOTE)
    file_note(store, repo, OTHER)
    allow_reading = deny_reading(monkeypatch, Path(NOTE).name)
    spy = Spy()
    result = flush_outbox(store, settings, git=spy)
    assert result.committed == [OTHER] and result.dropped == [] and result.refused is None
    assert result.unreadable == [NOTE]
    assert last_commit_files(repo) == [OTHER]
    assert [row[0] for row in store.outbox_pending()] == [NOTE]
    assert all(NOTE not in cmd for cmd, _ in spy.calls if "add" in cmd or "commit" in cmd)
    allow_reading()
    again = flush_outbox(store, settings)
    assert again.committed == [NOTE] and again.unreadable == [] and last_commit_files(repo) == [NOTE]
    assert store.outbox_pending() == []


def test_when_no_note_can_be_read_nothing_is_committed_and_nothing_is_lost(store, settings, repo, monkeypatch):
    file_note(store, repo, NOTE)
    deny_reading(monkeypatch, Path(NOTE).name, error=OSError)
    before = head(repo)
    result = flush_outbox(store, settings)
    assert result == FlushResult([], [], None, [NOTE]) and head(repo) == before
    assert len(store.outbox_pending()) == 1


def test_a_note_that_cannot_be_read_just_now_is_not_taken_for_committed(store, settings, repo, monkeypatch):
    file_note(store, repo)
    git(repo, "add", "--", NOTE)
    git(repo, "commit", "-q", "-m", "already in")
    deny_reading(monkeypatch, Path(NOTE).name)
    assert flush_outbox(store, settings).dropped == []  # unreadable is not "gone", and not decided from git alone
    assert len(store.outbox_pending()) == 1


def test_a_note_in_the_outbox_that_is_still_uncommitted_is_not_taken_for_committed(store, settings, repo):
    file_note(store, repo)
    assert flush_outbox(store, settings).dropped == []
    file_note(store, repo)  # the same name filed again with the same bytes after being committed
    assert flush_outbox(store, settings).dropped == [(NOTE, "already committed")]


# -- push_backup ---------------------------------------------------------------------------------


def test_no_remote_setting_never_pushes(settings, remote, repo):
    spy = Spy()
    assert push_backup(settings, git=spy) == PushResult("off", 0, "")
    assert spy.calls == []
    assert git(remote, "rev-parse", "--verify", "--quiet", "main", check=False).returncode != 0  # nothing arrived


def test_push_after_flush(store, pushing, remote, repo):
    file_note(store, repo)
    assert flush_outbox(store, pushing).committed == [NOTE]
    result = push_backup(pushing)
    assert result.state == "pushed" and result.ahead == 0
    assert git(remote, "rev-parse", "main").stdout == git(repo, "rev-parse", "main").stdout
    assert push_backup(pushing) == PushResult("nothing", 0, "")  # a second call has nothing to send


def test_the_first_push_happens_when_origin_main_does_not_exist_yet(pushing, remote, repo):
    assert git(repo, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main", check=False).returncode != 0
    result = push_backup(pushing)
    assert result.state == "pushed" and result.ahead == 0
    assert git(remote, "rev-parse", "main").stdout == git(repo, "rev-parse", "main").stdout


def test_a_repo_with_no_commits_and_no_origin_main_has_nothing_to_push(tmp_path):
    bare = make_bare(tmp_path / "r.git")
    empty = tmp_path / "empty"
    empty.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(empty)], check=True, capture_output=True)
    git(empty, "remote", "add", "origin", str(bare))
    settings = Settings(transcripts=empty, transcripts_remote=str(bare),
                        engine=tmp_path, ytdlp=tmp_path, word_list="x.", home=tmp_path)
    assert push_backup(settings) == PushResult("nothing", 0, "")


def test_push_sends_exactly_origin_main_without_prompts_and_with_the_limit(pushing, repo):
    spy = Spy()
    push_backup(pushing, git=spy)
    (push,) = spy.commands("push")
    sha = git(repo, "rev-parse", "refs/heads/main").stdout.strip()  # the commit itself, not the moving branch name
    assert push == ["git", "-C", str(repo), "push", "--", pushing.transcripts_remote, f"{sha}:refs/heads/main"]
    kwargs = next(kw for cmd, kw in spy.calls if "push" in cmd)
    assert kwargs["timeout"] == 60 and kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert kwargs["env"]["GCM_INTERACTIVE"] == "never"
    assert all(kw["env"]["GIT_TERMINAL_PROMPT"] == "0" for _, kw in spy.calls)
    for cmd, _ in spy.calls:
        assert not {"pull", "fetch", "--force", "-f", "--force-with-lease"} & set(cmd)


def test_wrong_push_address_not_pushed(settings, remote, repo, tmp_path):
    from dataclasses import replace

    wanted = make_bare(tmp_path / "wanted.git")
    result = push_backup(replace(settings, transcripts_remote=str(wanted)))  # origin is `remote`, not `wanted`
    assert result.state == "needs_you" and result.ahead == 1 and "TRANSCRIPTS_REMOTE" in result.message
    assert git(remote, "rev-parse", "--verify", "--quiet", "main", check=False).returncode != 0
    assert git(wanted, "rev-parse", "--verify", "--quiet", "main", check=False).returncode != 0


def test_a_different_address_in_other_spelling_is_still_a_mismatch(pushing, remote, repo):
    git(repo, "remote", "set-url", "--push", "origin", str(remote) + "/")  # nothing smarter than an exact match
    spy = Spy()
    result = push_backup(pushing, git=spy)
    assert result.state == "needs_you" and spy.commands("push") == []


def test_a_second_push_address_is_never_sent_to(pushing, remote, repo, tmp_path):
    stranger = make_bare(tmp_path / "stranger.git")
    git(repo, "remote", "set-url", "--add", "--push", "origin", str(remote))  # the expected address, first
    git(repo, "remote", "set-url", "--add", "--push", "origin", str(stranger))  # an unexpected one, second
    spy = Spy()
    result = push_backup(pushing, git=spy)
    assert result.state == "needs_you" and result.ahead == 1 and "TRANSCRIPTS_REMOTE" in result.message
    assert spy.commands("push") == []
    for bare in (remote, stranger):
        assert git(bare, "rev-parse", "--verify", "--quiet", "main", check=False).returncode != 0


def test_two_lines_that_both_equal_the_expected_address_are_fine(pushing, remote, repo):
    git(repo, "remote", "set-url", "--add", "--push", "origin", str(remote))
    git(repo, "remote", "set-url", "--add", "--push", "origin", str(remote))
    assert push_backup(pushing).state == "pushed"


def test_no_origin_at_all_needs_you(settings, repo):
    from dataclasses import replace

    spy = Spy()
    result = push_backup(replace(settings, transcripts_remote="https://example.invalid/t.git"), git=spy)
    assert result.state == "needs_you" and "origin" in result.message and spy.commands("push") == []


def test_rejected_push_needs_you(pushing, remote, repo, tmp_path):
    assert push_backup(pushing).state == "pushed"
    other = tmp_path / "other-clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True, capture_output=True)
    local_identity(other)
    (other / "from-github.md").write_text("elsewhere\n", encoding="utf-8")
    git(other, "add", "--", "from-github.md")
    git(other, "commit", "-q", "-m", "GitHub got ahead")
    git(other, "push", "-q", "origin", "main")
    (repo / "local.md").write_text("here\n", encoding="utf-8")
    git(repo, "add", "--", "local.md")
    git(repo, "commit", "-q", "-m", "local work")
    ahead_of_github = git(remote, "rev-parse", "main").stdout
    result = push_backup(pushing)
    assert result.state == "needs_you" and result.ahead == 1 and "how-to.md" in result.message
    assert git(remote, "rev-parse", "main").stdout == ahead_of_github  # nothing was forced over GitHub's commit


@pytest.mark.parametrize("stderr", [
    "fatal: unable to access 'https://github.com/x/t.git/': Could not resolve host: github.com",
    "fatal: unable to access 'https://github.com/x/t.git/': Failed to connect to github.com port 443",
    "fatal: unable to access 'https://github.com/x/t.git/': Connection timed out after 21000 milliseconds",
    "fatal: unable to access 'https://github.com/x/t.git/': Recv failure: Connection was reset",
])
def test_a_network_error_is_pending(pushing, stderr):
    fail = Spy(lambda cmd, kw: Result(128, "", stderr) if "push" in cmd else None)
    result = push_backup(pushing, git=fail)
    assert result.state == "pending" and result.ahead == 1 and "again" in result.message


@pytest.mark.parametrize("stderr", [
    "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
    "remote: Invalid username or password.\nfatal: Authentication failed for 'https://github.com/x/t.git/'",
    "fatal: unable to access 'https://github.com/x/t.git/': The requested URL returned error: 403",
    "remote: Repository not found.",
    "something git has never said before",
])
def test_authentication_and_unknown_failures_need_you(pushing, stderr):
    fail = Spy(lambda cmd, kw: Result(128, "", stderr) if "push" in cmd else None)
    result = push_backup(pushing, git=fail)
    assert result.state == "needs_you" and result.ahead == 1 and "how-to.md" in result.message


def test_hanging_git_stopped_at_limit(pushing, monkeypatch, tmp_path):
    monkeypatch.setattr(commit, "PUSH_SECONDS", 1)
    pids = tmp_path / "pids"
    monkeypatch.setenv("FAKE_GIT_PIDS", str(pids))
    # The limit is timed on the push itself: the backup's other git calls (status, counting what is ahead) are ordinary and
    # slow down when every core is busy, so timing the whole call failed twice under the full parallel run (8.5 s, 9.2 s
    # against 8 s, 2026-12-05) while the hang was stopped on time.
    pushes: list[float] = []

    def hanging_push(cmd, kw):
        if "push" not in cmd:
            return None
        began = time.monotonic()
        try:
            return run([sys.executable, str(FAKE_GIT_HANG)], **kw)
        finally:
            pushes.append(time.monotonic() - began)

    result = push_backup(pushing, git=Spy(hanging_push))
    assert result.state == "pending" and result.ahead == 1
    assert len(pushes) == 1 and pushes[0] < 6  # stopped near its 1 s limit, never left to hang (the fake sleeps far longer)
    parent, child = open_listed(pids)  # each None once ended (and not mistaken for a process given its number since)
    try:
        assert parent is None or wait_until_gone(parent, 3)  # the program and what it started are both ended
        assert child is None or wait_until_gone(child, 3)
    finally:
        stop_and_close(parent)
        stop_and_close(child)


def test_push_gives_up_on_a_push_command_that_raises(pushing):
    def broken(cmd, **kwargs):
        if "push" in cmd:
            raise FileNotFoundError("git")
        return run(cmd, **kwargs)

    result = push_backup(pushing, git=broken)
    assert result.state == "pending" and result.ahead == 1


def test_the_environment_is_passed_on_with_the_two_settings(pushing, monkeypatch):
    monkeypatch.setenv("PATH_SENTINEL", "kept")
    spy = Spy()
    push_backup(pushing, git=spy)
    env = next(kw["env"] for cmd, kw in spy.calls if "push" in cmd)
    assert env["PATH_SENTINEL"] == "kept" and env.get("PATH") == os.environ.get("PATH")


# -- what the window is told: the notes GitHub lacks, why a push needs you, why a commit waits --------------------

OFFLINE = "fatal: unable to access 'https://github.com/x/t.git/': Could not resolve host: github.com"


def offline_git():
    return Spy(lambda cmd, kw: Result(128, "", OFFLINE) if "push" in cmd else None)


def test_the_notes_github_lacks_are_counted(store, pushing, remote, repo):
    git(repo, "push", "-q", "origin", "main")  # GitHub has the first commit (the README)
    file_note(store, repo)
    file_note(store, repo, OTHER)
    assert sorted(flush_outbox(store, pushing).committed) == sorted([NOTE, OTHER])
    result = push_backup(pushing, git=offline_git())
    assert (result.state, result.ahead, result.notes) == ("pending", 1, 2)


def test_before_the_first_push_every_note_counts_and_other_files_do_not(store, pushing, repo):
    file_note(store, repo)
    flush_outbox(store, pushing)
    result = push_backup(pushing, git=offline_git())
    assert (result.ahead, result.notes) == (2, 1)  # the README's commit and the batch; a README is no note


def test_the_count_is_said_just_before_the_push(store, pushing, repo):
    file_note(store, repo)
    flush_outbox(store, pushing)
    sending: list[int] = []
    assert push_backup(pushing, on_sending=sending.append).state == "pushed"
    assert sending == [1]
    assert push_backup(pushing, on_sending=sending.append).state == "nothing" and sending == [1]  # nothing to send


def test_why_a_push_needs_you_is_named(pushing, settings, remote, repo, tmp_path):
    refused = Spy(lambda cmd, kw: Result(1, "", "remote: Invalid username or password.") if "push" in cmd else None)
    assert push_backup(pushing, git=refused).reason == "refused"
    other = make_bare(tmp_path / "other.git")
    assert push_backup(replace(settings, transcripts_remote=str(other))).reason == "address"
    git(repo, "remote", "remove", "origin")
    assert push_backup(pushing).reason == "no_origin"


def test_a_merge_or_another_branch_is_named_as_a_pause(store, settings, repo):
    merge = repo / ".git" / "MERGE_HEAD"
    merge.write_text("abc", encoding="utf-8")
    file_note(store, repo)
    assert flush_outbox(store, settings).paused == ("merge", "")
    merge.unlink()
    git(repo, "checkout", "-q", "-b", "scratch")
    assert flush_outbox(store, settings).paused == ("branch", "scratch")
    git(repo, "checkout", "-q", "main")
    result = flush_outbox(store, settings)
    assert result.paused is None and result.committed == [NOTE]


def test_a_failed_commit_is_no_pause(store, settings, repo):
    hook = Spy(lambda cmd, kw: Result(1, "", "error: pre-commit hook said no") if "commit" in cmd else None)
    file_note(store, repo)
    result = flush_outbox(store, settings, git=hook)
    assert result.refused and result.paused is None


def test_every_git_call_takes_no_optional_lock(tmp_path):
    """The tool looks at the repo in the background (the hand-change scan after every batch): a ``git status`` there
    must never hold the index lock a session's own commit needs, so every call runs with ``GIT_OPTIONAL_LOCKS=0``."""
    seen = []

    def git(cmd, env=None, timeout=None):
        seen.append(env)
        return Result(0, "", "")

    commit.hand_changes(tmp_path, git)
    assert len(seen) == 1 and seen[0]["GIT_OPTIONAL_LOCKS"] == "0"  # the scan's own status call, through _git
    commit._git(git, tmp_path, ["rev-parse", "HEAD"], 5, extra_env={"GIT_EDITOR": "true"})
    assert all(env["GIT_OPTIONAL_LOCKS"] == "0" for env in seen)
    assert seen[-1]["GIT_EDITOR"] == "true" and seen[-1]["GIT_TERMINAL_PROMPT"] == "0"


# -- Task 22 (parked finding R2-2): backup status credited to the wrong commit or repository ------------------


def test_a_replacement_backup_that_is_empty_gets_everything(pushing, remote, repo, tmp_path):
    """``origin/main`` is the old backup's record: a new address must not inherit it and call the empty destination up
    to date."""
    from dataclasses import replace

    assert push_backup(pushing).state == "pushed" and push_backup(pushing) == PushResult("nothing", 0, "")
    fresh = make_bare(tmp_path / "replacement.git")
    git(repo, "remote", "set-url", "origin", str(fresh))
    result = push_backup(replace(pushing, transcripts_remote=str(fresh)))
    assert result.state == "pushed"
    assert git(fresh, "rev-parse", "main").stdout == git(repo, "rev-parse", "main").stdout  # it got the notes
    assert push_backup(replace(pushing, transcripts_remote=str(fresh))) == PushResult("nothing", 0, "")


def test_a_replacement_that_already_holds_the_history_is_established_without_a_push(pushing, remote, repo, tmp_path):
    from dataclasses import replace

    assert push_backup(pushing).state == "pushed"
    has_it = make_bare(tmp_path / "already.git")
    git(repo, "push", "-q", str(has_it), "main")
    git(repo, "remote", "set-url", "origin", str(has_it))
    spy = Spy()
    assert push_backup(replace(pushing, transcripts_remote=str(has_it)), git=spy) == PushResult("nothing", 0, "")
    assert spy.commands("push") == []  # what it holds was read (ls-remote), nothing was sent


def test_a_replacement_that_is_behind_gets_only_what_it_lacks(store, pushing, remote, repo, tmp_path):
    from dataclasses import replace

    behind = make_bare(tmp_path / "behind.git")
    git(repo, "push", "-q", str(behind), "main")  # has the first commit only
    file_note(store, repo)
    assert flush_outbox(store, pushing).committed == [NOTE]
    git(repo, "remote", "set-url", "origin", str(behind))
    spy = Spy()
    result = push_backup(replace(pushing, transcripts_remote=str(behind)), git=spy)
    assert result.state == "pushed"
    assert git(behind, "rev-parse", "main").stdout == git(repo, "rev-parse", "main").stdout


def test_a_commit_made_while_the_push_runs_is_not_credited_as_backed_up(pushing, remote, repo):
    def during_the_push(cmd, kwargs):
        if cmd[3:4] == ["push"]:
            sent = run(cmd, **kwargs)  # the push has picked what it sends...
            (repo / "session.md").write_text("another session's commit\n", encoding="utf-8")
            git(repo, "add", "--", "session.md")
            git(repo, "commit", "-q", "-m", "made during the push")  # ...and a session commits right after
            return sent
        return None

    before = git(repo, "rev-parse", "main").stdout
    first = push_backup(pushing, git=Spy(during_the_push))
    assert first.state == "pushed" and first.ahead == 1  # one commit is still not on the backup
    assert git(remote, "rev-parse", "main").stdout == before
    second = push_backup(pushing)
    assert second.state == "pushed" and second.ahead == 0
    assert git(remote, "rev-parse", "main").stdout == git(repo, "rev-parse", "main").stdout  # it goes at the next push


def test_the_record_of_what_was_sent_is_kept_per_address(pushing, remote, repo):
    assert push_backup(pushing).state == "pushed"
    ref = commit.pushed_ref(pushing.transcripts_remote)
    assert git(repo, "rev-parse", ref).stdout == git(repo, "rev-parse", "main").stdout
    assert commit.pushed_ref("https://github.com/someone/other.git") != ref
    assert git(repo, "rev-parse", "refs/remotes/origin/main").stdout == git(repo, "rev-parse", "main").stdout


# -- Task 22 fix round: findings 10, 23 and 24 ------------------------------------------------------------------------


def test_the_push_sends_the_commit_it_captured_even_if_main_moves_before_git_reads_it(store, pushing, remote, repo):
    """Finding 23: the push names the captured commit, so what is sent, the private ref and ``origin/main`` all describe the
    same commit, whenever the branch moves."""
    file_note(store, repo)
    assert flush_outbox(store, pushing).committed == [NOTE]
    captured = git(repo, "rev-parse", "main").stdout.strip()

    def main_moves_first(cmd, kwargs):
        if cmd[3:4] == ["push"]:  # a session commits after the commit was captured and before git resolves anything
            (repo / "session.md").write_text("another session's commit\n", encoding="utf-8")
            git(repo, "add", "--", "session.md")
            git(repo, "commit", "-q", "-m", "made just before the push")
        return None

    spy = Spy(main_moves_first)
    result = push_backup(pushing, git=spy)
    (push,) = spy.commands("push")
    assert push[-1] == f"{captured}:refs/heads/main"
    assert git(remote, "rev-parse", "main").stdout.strip() == captured
    assert git(repo, "rev-parse", commit.pushed_ref(pushing.transcripts_remote)).stdout.strip() == captured
    assert git(repo, "rev-parse", "refs/remotes/origin/main").stdout.strip() == captured
    assert result.state == "pushed" and result.ahead == 1  # the session's commit still waits, and is counted as waiting


def test_a_failed_count_is_pending_never_backed_up(store, pushing, remote, repo):
    """Finding 24: ``rev-list`` failing, timing out or answering nonsense is not "nothing to send"."""
    file_note(store, repo)
    assert flush_outbox(store, pushing).committed == [NOTE]
    for answer in (Result(128, "", "fatal: bad object"), Result(-1, "", "", True), Result(0, "not a number\n", ""),
                   Result(0, "", "")):
        spy = Spy(lambda cmd, kw, answer=answer: answer if "rev-list" in cmd else None)
        result = push_backup(pushing, git=spy)
        assert (result.state, result.reason) == ("pending", "count"), answer
        assert spy.commands("push") == []
    assert git(remote, "rev-parse", "--verify", "--quiet", "main", check=False).returncode != 0  # nothing was sent


def test_a_verified_empty_history_is_still_nothing_and_a_clean_count_of_zero_too(pushing, remote, repo):
    assert push_backup(pushing).state == "pushed"
    assert push_backup(pushing) == PushResult("nothing", 0, "")  # counted, and zero
    unborn = repo.parent / "unborn"
    unborn.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(unborn)], check=True, capture_output=True)
    git(unborn, "remote", "add", "origin", str(remote))
    from dataclasses import replace

    assert push_backup(replace(pushing, transcripts=unborn)) == PushResult("nothing", 0, "")  # no main yet: verified empty


def test_a_count_that_fails_after_a_push_is_not_called_backed_up(store, pushing, remote, repo):
    file_note(store, repo)
    assert flush_outbox(store, pushing).committed == [NOTE]
    spy = Spy(lambda cmd, kw: Result(128, "", "fatal")
              if "rev-list" in cmd and any("refs/study-transcriber/pushed" in part for part in cmd) else None)
    first = push_backup(pushing, git=spy)  # counted by "main" before the push, by the record after it: that count fails
    assert (first.state, first.reason) == ("pending", "count")  # what is left was not established
    assert git(remote, "rev-parse", "main").stdout == git(repo, "rev-parse", "main").stdout  # (the push itself worked)


def test_a_backup_cleared_while_the_remote_is_being_read_is_not_sent(store, pushing, remote, repo):
    """Finding 10: the live address is looked at again right before the push, and an attempt that is no longer wanted is
    abandoned."""
    file_note(store, repo)
    assert flush_outbox(store, pushing).committed == [NOTE]
    wanted = {"yes": True}

    def cleared_during_the_lookup(cmd, kwargs):
        if "ls-remote" in cmd:
            wanted["yes"] = False  # Save with the address emptied, while the first-time lookup is out
        return None

    spy = Spy(cleared_during_the_lookup)
    result = push_backup(pushing, git=spy, still_wanted=lambda: wanted["yes"])
    assert spy.commands("push") == [] and result.state == "pending"
    assert git(remote, "rev-parse", "--verify", "--quiet", "main", check=False).returncode != 0
    wanted["yes"] = True
    assert push_backup(pushing, still_wanted=lambda: wanted["yes"]).state == "pushed"  # a wanted attempt still goes


# ---- Task 21f (live check L4): the one rule that makes ``origin`` the backup address ---------------------------------------

ADDRESS = "https://github.com/someone/transcripts.invalid.git"
OTHER_ADDRESS = "https://github.com/someone/other.invalid.git"


def push_urls(repo) -> list[str]:
    return git(repo, "remote", "get-url", "--push", "--all", "origin", check=False).stdout.split()


def test_connect_origin_adds_origin_when_there_is_none(repo):
    assert commit.connect_origin(repo, ADDRESS) == "added"
    assert push_urls(repo) == [ADDRESS]
    assert git(repo, "remote").stdout.split() == ["origin"]


def test_connect_origin_leaves_an_origin_that_already_sends_to_the_address(repo):
    git(repo, "remote", "add", "origin", ADDRESS)
    spy = Spy()
    assert commit.connect_origin(repo, ADDRESS, spy) == "present"
    assert spy.commands("add") == [] and spy.commands("set-url") == [] and push_urls(repo) == [ADDRESS]


def test_connect_origin_never_changes_a_different_origin(repo):
    git(repo, "remote", "add", "origin", OTHER_ADDRESS)
    spy = Spy()
    assert commit.connect_origin(repo, ADDRESS, spy) == "different"
    assert spy.commands("add") == [] and spy.commands("set-url") == [] and push_urls(repo) == [OTHER_ADDRESS]


def test_connect_origin_sees_a_second_push_address_that_differs(repo):
    git(repo, "remote", "add", "origin", ADDRESS)
    git(repo, "remote", "set-url", "--add", "--push", "origin", ADDRESS)
    git(repo, "remote", "set-url", "--add", "--push", "origin", OTHER_ADDRESS)
    assert ADDRESS in push_urls(repo) and OTHER_ADDRESS in push_urls(repo)  # a push by name goes to every one
    assert commit.connect_origin(repo, ADDRESS) == "different"
    assert push_urls(repo).count(OTHER_ADDRESS) == 1


def test_connect_origin_sees_a_push_address_that_differs_from_an_equal_fetch_address(repo):
    git(repo, "remote", "add", "origin", ADDRESS)
    git(repo, "remote", "set-url", "--push", "origin", OTHER_ADDRESS)
    assert commit.connect_origin(repo, ADDRESS) == "different"
    assert push_urls(repo) == [OTHER_ADDRESS]


def test_connect_origin_with_a_listing_that_has_no_address_is_a_different_origin(repo):
    spy = Spy(lambda cmd, kw: Result(0, "\n", "") if "get-url" in cmd else None)
    assert commit.connect_origin(repo, ADDRESS, spy) == "different"
    assert spy.commands("add") == []


def test_connect_origin_says_failed_when_git_cannot_add_it(repo):
    spy = Spy(lambda cmd, kw: Result(128, "", "fatal: no") if "add" in cmd else None)
    assert commit.connect_origin(repo, ADDRESS, spy) == "failed"
    assert push_urls(repo) == []


def test_connect_origin_runs_git_with_an_argument_list_a_limit_and_no_prompt(repo):
    spy = Spy()
    commit.connect_origin(repo, ADDRESS, spy)
    assert len(spy.calls) == 2  # the listing, then the add
    for command, kwargs in spy.calls:
        assert command[:3] == ["git", "-C", str(repo)] and kwargs["timeout"] and kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert kwargs["env"]["GIT_CEILING_DIRECTORIES"] == str(repo.parent)  # git never looks above the library
    assert spy.calls[1][0][3:] == ["remote", "add", "origin", ADDRESS]


def library_inside(parent_repo, name="library"):
    """A repository of its own inside another one, with the marker committed."""
    inner = parent_repo / name
    inner.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(inner)], check=True, capture_output=True)
    local_identity(inner)
    (inner / ".study-transcriber-repo").write_text("x\n", encoding="utf-8")
    git(inner, "add", "--", ".study-transcriber-repo")
    git(inner, "commit", "-q", "-m", "start")
    return inner


def test_the_origin_calls_never_search_the_folders_above_for_a_repository(repo):
    """Review finding 4: if the library's own ``.git`` is gone when git is asked, git would otherwise find the repository
    above and add ``origin`` there."""
    inner = library_inside(repo)
    (inner / ".git").rename(inner / ".git-away")
    assert commit.connect_origin(inner, ADDRESS) == "failed"
    assert commit.origin_state(inner, ADDRESS) == "none"
    assert commit.marker_committed(inner) is False
    assert git(repo, "remote").stdout == "" and push_urls(repo) == []
    (inner / ".git-away").rename(inner / ".git")  # and with it back, the same calls work in the library itself
    assert commit.connect_origin(inner, ADDRESS) == "added" and push_urls(inner) == [ADDRESS] and push_urls(repo) == []
    assert commit.marker_committed(inner) is True


def test_origin_state_says_none_present_or_different(repo):
    assert commit.origin_state(repo, ADDRESS) == "none"
    git(repo, "remote", "add", "origin", ADDRESS)
    assert commit.origin_state(repo, ADDRESS) == "present"
    assert commit.origin_state(repo, OTHER_ADDRESS) == "different"


def test_the_marker_counts_only_when_it_is_committed(repo):
    (repo / ".study-transcriber-repo").write_text("x\n", encoding="utf-8")
    assert commit.marker_committed(repo) is False  # a file that is there, never added
    git(repo, "add", "--", ".study-transcriber-repo")
    assert commit.marker_committed(repo) is False  # staged, not committed
    git(repo, "commit", "-q", "-m", "marker")
    assert commit.marker_committed(repo) is True


def test_withdraw_origin_removes_only_the_origin_it_made_for_that_address(repo):
    git(repo, "remote", "add", "origin", OTHER_ADDRESS)
    commit.withdraw_origin(repo, ADDRESS)  # somebody else's: left
    assert push_urls(repo) == [OTHER_ADDRESS]
    git(repo, "remote", "set-url", "origin", ADDRESS)
    commit.withdraw_origin(repo, ADDRESS)
    assert push_urls(repo) == [] and git(repo, "remote").stdout == ""


def test_connect_origin_lets_a_git_that_cannot_run_raise(repo):
    def broken(cmd, **kwargs):
        raise OSError("no git")

    with pytest.raises(OSError):
        commit.connect_origin(repo, ADDRESS, broken)
