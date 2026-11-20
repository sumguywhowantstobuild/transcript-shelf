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

from study_transcriber import commit
from study_transcriber.commit import FlushResult, PushResult, flush_outbox, push_backup
from study_transcriber.linestore import LineStore
from study_transcriber.proc import Result, run
from study_transcriber.settings import Settings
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
    assert git(repo, "log", "-1", "--format=%s").stdout.strip() == "transcripts: file 1 videos"
    assert store.outbox_pending() == []


def test_one_commit_for_a_batch_and_the_message_counts_the_notes(store, settings, repo):
    before = commit_count(repo)
    rels = [file_note(store, repo, rel) for rel in (NOTE, OTHER, THIRD)]
    result = flush_outbox(store, settings)
    assert result.committed == rels and result.refused is None and result.dropped == []
    assert commit_count(repo) == before + 1
    assert sorted(last_commit_files(repo)) == sorted(rels)
    assert git(repo, "log", "-1", "--format=%s").stdout.strip() == "transcripts: file 3 videos"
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
    assert commit_call[3:] == ["commit", "--only", "-m", "transcripts: file 2 videos", "--", *rels]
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


def test_a_refused_commit_keeps_the_rows(store, settings, repo):
    file_note(store, repo)
    refuse = Spy(lambda cmd, kw: Result(1, "", "error: pre-commit hook said no\nsecond line") if "commit" in cmd else None)
    result = flush_outbox(store, settings, git=refuse)
    assert result.committed == [] and result.refused == "commit: commit failed: error: pre-commit hook said no"
    assert len(store.outbox_pending()) == 1


def test_git_that_cannot_run_refuses_and_keeps_the_rows(store, settings, repo):
    file_note(store, repo)

    def broken(cmd, **kwargs):
        raise FileNotFoundError("git")

    result = flush_outbox(store, settings, git=broken)
    assert result.refused and result.refused.startswith("commit: ") and "git" in result.refused
    assert len(store.outbox_pending()) == 1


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
    assert push == ["git", "-C", str(repo), "push", "--", pushing.transcripts_remote, "main"]  # the address, not "origin"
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
    hang = Spy(lambda cmd, kw: run([sys.executable, str(FAKE_GIT_HANG)], **kw) if "push" in cmd else None)
    started = time.monotonic()
    result = push_backup(pushing, git=hang)
    elapsed = time.monotonic() - started
    assert result.state == "pending" and result.ahead == 1 and elapsed < 8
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
